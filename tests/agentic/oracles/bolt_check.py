"""CalculiX oracle for beam bolts (Wave D PR-D6, gate D-CONN "runs cleanly"): a preload step and a load step on a
mesh0 deck with a connection block, graded by force balance.

Input (stdin JSON):
    {
      "inp": "mesh.inp",
      "bolts": [{"id": 1, "nodes": {"head": 101, "cut": 103, "end": 102, "pretension": 104}, "preload": 25200.0,
                 "axis": [0, 0, 1], "stiffness": {"axial": 6.9e5}}, ...],      # the `bolts` of the mesh summary's
                                                                             # `connections` report, as they are
      "fixed": <selector of ccx_check>,                                      # held in every step
      "load": {"on": <selector>, "force": [fx, fy, fz]},                     # optional, applied in the second step
      "material": {"E": 210000, "nu": 0.3},
      "expect": {"bolt_rel": 0.01, "interface_rel": 0.01, "interface": true},
      "timeout_s": 600, "workdir": "optional/dir/to/keep/files", "threads": 4
    }
Steps: (1) the preload of every bolt as a `*CLOAD` on dof 1 of its pre-tension node; (2) every pre-tension node fixed
where it is (`*BOUNDARY, FIXED`), plus the load when one is given. A deck with no contact pair gets `NLGEOM` on both
steps: CalculiX 2.21 locks a pre-tension node correctly only in a nonlinear step (in a linear step the mesh stays
undeformed and the reaction on J07 read 19 to 34 % high); `extra.nlgeom` says which was run.
Checks:
  * solver_accepted: exit 0, no *ERROR; no_singular_matrix: the log has no "singular" and no "zero pivot" message;
  * bolt[k].preload: in step 1 the force in the bolt's axial spring (stiffness times the stretch between the cut node
    and the head reference node along the axis, an independent reading of the bolt force) equals the preload;
  * bolt[k].locked: in step 2 without a load the reaction at the fixed pre-tension node equals the preload (with a
    load it is reported as the bolt force of that step, not graded);
  * interface: the contact pairs of the deck together carry the sum of the preloads in step 1 (only when the deck has
    contact pairs; a tied or merged interface has no such reading and the row is not written).
Status is `skip` (never `pass`) when `ccx` is not installed.
"""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import numpy as np

from . import elements as E
from .ccx_check import STEEL, face_weights, find_ccx, select_faces
from .common import ELEMENTS, Report, cli
from .inp_parse import parse

BAD_PIVOT = re.compile(r"singular|zero pivot", re.I)


def _steps(dat: Path) -> list[dict[str, Any]]:
    """Per step of a .dat file: {"u": {node: [ux, uy, uz]}, "rf": {node: [fx, fy, fz]}, "contact": {(slave, master):
    [fx, fy, fz]}, "total": {set: [fx, fy, fz]}}. A new block starts when a kind and set seen before comes again; of
    several blocks at one time only the last is a step (CalculiX can end a contact step with one more increment of
    1e-6 of the step time and prints both under the same time)."""
    lines = dat.read_text(errors="replace").splitlines()
    steps: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    seen: set[tuple[str, str]] = set()
    hdr = re.compile(r"^\s*(displacements|forces|total force)\s*\(.*?\)\s*for set\s+(\S+)\s+and time", re.I)
    chdr = re.compile(r"^\s*statistics for slave set\s+(\S+),\s*master set\s+(\S+)\s+and time", re.I)
    i = 0

    def begin(key: tuple[str, str], line: str) -> dict[str, Any]:
        nonlocal cur
        if cur is None or key in seen:
            cur = {"u": {}, "rf": {}, "contact": {}, "total": {}, "time": line.split()[-1]}
            if steps and steps[-1]["time"] == cur["time"]:
                steps.pop()
            steps.append(cur)
            seen.clear()
        seen.add(key)
        return cur

    while i < len(lines):
        m, c = hdr.match(lines[i]), chdr.match(lines[i])
        if c:
            step = begin(("contact", c.group(1).upper() + "/" + c.group(2).upper()), lines[i])
            j = i + 1
            while j < len(lines) and "total surface force" not in lines[j]:
                j += 1
            k = j + 1
            while k < len(lines) and not lines[k].strip():
                k += 1
            if k < len(lines):
                try:
                    step["contact"][(c.group(1).upper(), c.group(2).upper())] = [float(x) for x in lines[k].split()[:3]]
                except ValueError:
                    pass
            i = k + 1
            continue
        if not m:
            i += 1
            continue
        kind, sname = m.group(1).lower(), m.group(2).upper()
        step = begin((kind, sname), lines[i])
        i += 1
        while i < len(lines) and not hdr.match(lines[i]) and not chdr.match(lines[i]):
            tok = lines[i].split()
            i += 1
            if not tok:
                continue
            try:
                vals = [float(x) for x in tok]
            except ValueError:
                break
            if kind == "total force":
                step["total"][sname] = vals[-3:]
                break
            step["u" if kind == "displacements" else "rf"][int(vals[0])] = vals[1:4]
    return steps


def run(args: dict[str, Any]) -> Report:
    r = Report("bolt_check")
    ccx = find_ccx()
    if not ccx:
        r.skip("ccx_available", "CalculiX (ccx) is not installed; solver checks skipped")
        return r
    src = Path(args["inp"])
    d = parse(src)
    t = E.build(d)
    bolts = list(args.get("bolts") or [])
    if not r.check("bolts_given", len(bolts) > 0 and len(bolts) == len(d.connections.get("pretension") or []),
                   f"{len(d.connections.get('pretension') or [])} (the deck's pre-tension sections)", len(bolts)):
        return r
    if any(ELEMENTS[b.type][3] != 3 for b in d.blocks):
        r.check("solid_deck", False, "solid elements only", sorted({b.type for b in d.blocks}))
        return r
    mat = {**STEEL, **(args.get("material") or {})}
    expect = args.get("expect") or {}
    cache: dict = {}
    fixed_faces = select_faces(d, t, args["fixed"], cache)
    if not r.check("fixed_selection", len(fixed_faces) > 0, "> 0 faces", len(fixed_faces)):
        return r
    fixed_nodes = np.unique(np.concatenate(fixed_faces))
    load = args.get("load") or {}
    cl: list[str] = []
    force = np.asarray(load.get("force", [0, 0, 0]), dtype=float)
    if load.get("on"):
        load_faces = select_faces(d, t, load["on"], cache)
        if not r.check("load_selection", len(load_faces) > 0, "> 0 faces", len(load_faces)):
            return r
        weights: dict[int, float] = {}
        for nodes in load_faces:
            for nidx, wi in zip(nodes.tolist(), face_weights(d.coords[nodes]).tolist()):
                weights[nidx] = weights.get(nidx, 0.0) + wi
        area = sum(weights.values())
        for n in sorted(weights):
            for dof in range(3):
                v = force[dof] / area * weights[n]
                if v != 0.0:
                    cl.append(f"{int(d.node_ids[n])}, {dof + 1}, {v:.12g}")
    loaded = bool(cl)
    nid = d.node_ids

    def rows(ids) -> str:
        ids = [int(v) for v in ids]
        return "\n".join(", ".join(str(v) for v in ids[i:i + 16]) for i in range(0, len(ids), 16)) + "\n"

    pre = [int(b["nodes"]["pretension"]) for b in bolts]
    ends = sorted({int(b["nodes"][k]) for b in bolts for k in ("head", "cut", "end")})
    pairs = [(c["slave"], c["master"]) for c in d.connections.get("contact_pairs") or []]
    out = "*NODE PRINT, NSET=ORACLE_PRE\nU, RF\n*NODE PRINT, NSET=ORACLE_BOLT_ENDS\nU\n*NODE PRINT, NSET=ORACLE_FIX, TOTALS=ONLY\nRF\n"
    out += "".join(f"*CONTACT PRINT, SLAVE={s}, MASTER={m}\nCF\n" for s, m in pairs) + "*NODE FILE\nU\n"
    deck = src.read_text().rstrip() + "\n** ---- appended by tests/agentic/oracles/bolt_check.py ----\n"
    deck += "*ELSET, ELSET=ORACLE_SOLID\n" + rows(t.ids)
    deck += "*NSET, NSET=ORACLE_FIX\n" + rows(nid[fixed_nodes]) + "*NSET, NSET=ORACLE_PRE\n" + rows(pre) + "*NSET, NSET=ORACLE_BOLT_ENDS\n" + rows(ends)
    deck += (f"*MATERIAL, NAME=ORACLE_STEEL\n*ELASTIC\n{mat['E']:.12g}, {mat['nu']:.12g}\n"
             "*SOLID SECTION, ELSET=ORACLE_SOLID, MATERIAL=ORACLE_STEEL\n*BOUNDARY\nORACLE_FIX, 1, 3, 0.\n")
    nlgeom = not pairs if args.get("nlgeom") is None else bool(args["nlgeom"])
    step = "*STEP, INC=100" + (", NLGEOM" if nlgeom else "") + "\n*STATIC\n"
    deck += step + "*CLOAD\n" + "".join(f"{p}, 1, {float(b['preload']):.12g}\n" for p, b in zip(pre, bolts)) + out + "*END STEP\n"
    deck += (step + "*BOUNDARY, FIXED\nORACLE_PRE, 1, 1\n*CLOAD\n" + "".join(f"{p}, 1, 0.\n" for p in pre)
             + "\n".join(cl) + ("\n" if cl else "") + out + "*END STEP\n")
    work = Path(args["workdir"]) if args.get("workdir") else Path(tempfile.mkdtemp(prefix="bolt-oracle-"))
    work.mkdir(parents=True, exist_ok=True)
    # "reuse": a work directory that already holds the results of this very deck is graded again without a solve
    stored = (bool(args.get("reuse")) and all((work / f).exists() for f in ("job.inp", "job.dat", "ccx.log", "exit"))
              and (work / "job.inp").read_text() == deck)
    (work / "job.inp").write_text(deck)
    timeout = float(args.get("timeout_s", 600))
    threads = str(args.get("threads", 2))
    env = {**os.environ, "OMP_NUM_THREADS": threads, "CCX_NPROC_EQUATION_SOLVER": threads}
    r.extra.update(workdir=str(work), nodes=int(len(nid)), bolts=len(bolts), contact_pairs=len(pairs), loaded=loaded, nlgeom=nlgeom)
    if stored:
        log, code = (work / "ccx.log").read_text(), int((work / "exit").read_text())
        r.extra["reused"] = True
    else:
        (work / "exit").unlink(missing_ok=True)
        try:
            p = subprocess.run([ccx, "-i", "job"], cwd=work, capture_output=True, text=True, timeout=timeout, env=env)
        except subprocess.TimeoutExpired:
            r.check("ccx_finished", False, f"<= {timeout} s", "timeout")
            return r
        log, code = p.stdout + p.stderr, p.returncode
        (work / "ccx.log").write_text(log)
        (work / "exit").write_text(str(code))
    errors = [ln.strip() for ln in log.splitlines() if "*ERROR" in ln]
    dat = work / "job.dat"
    finished = log.count("Job finished") == 1
    ok = r.check("solver_accepted", code == 0 and not errors and dat.exists() and finished, "exit 0, no *ERROR, job finished",
                 {"exit": code, "errors": errors[:10], "finished": finished}, log[-1500:] if (code or errors or not finished) else "")
    pivots = sorted({ln.strip()[:100] for ln in log.splitlines() if BAD_PIVOT.search(ln)})
    r.check("no_singular_matrix", not pivots, "no 'singular' or 'zero pivot' message", pivots[:5])
    r.extra["iterations"] = len(re.findall(r"^ iteration \d+", log, re.M))
    if not ok:
        return r
    steps = _steps(dat)
    if not r.check("two_steps_in_results", len(steps) == 2, 2, len(steps)):
        return r
    s1, s2 = steps
    rel_b = float(expect.get("bolt_rel", 0.01))
    spring: list[float] = []
    locked: list[float] = []
    for b in bolts:
        k = b.get("id", len(spring) + 1)
        n = np.asarray(b["axis"], dtype=float)
        um, ua = s1["u"].get(int(b["nodes"]["cut"])), s1["u"].get(int(b["nodes"]["head"]))
        want = float(b["preload"])
        if um is None or ua is None:
            r.check(f"bolt[{k}].preload", False, want, None, "displacements of the bolt's nodes are not in the results")
            continue
        # the pre-tension shortens the bolt: the cut node M moves towards the far end, away from the head node A
        f1 = float(b["stiffness"]["axial"]) * float(np.dot(np.asarray(ua) - np.asarray(um), n))
        spring.append(f1)
        r.close(rel_b, want, f1, f"bolt[{k}].preload", "force in the bolt's axial spring after the preload step")
        rf = s2["rf"].get(int(b["nodes"]["pretension"]))
        f2 = float(rf[0]) if rf else float("nan")
        locked.append(f2)
        if not loaded:
            r.close(rel_b, want, f2, f"bolt[{k}].locked", "reaction at the fixed pre-tension node in the second step")
    total = float(sum(float(b["preload"]) for b in bolts))
    r.extra.update(preload_total=total, bolt_force_step1=spring, bolt_force_step2=locked)
    if pairs and expect.get("interface", True):
        # the mean bolt axis: the contact force is read along it (the bolts of a flange are parallel)
        axes = np.array([b["axis"] for b in bolts], dtype=float)
        ref = axes[0]
        mean = (axes * np.sign(axes @ ref)[:, None]).mean(axis=0)
        mean /= np.linalg.norm(mean)
        forces = []
        for st in (s1, s2):
            f = np.zeros(3)
            for pair in pairs:
                f += np.asarray(st["contact"].get(pair, [np.nan] * 3))
            forces.append(f)
        r.extra["interface_force"] = [f.tolist() for f in forces]
        r.close(float(expect.get("interface_rel", 0.01)), total, abs(float(forces[0] @ mean)), "interface.preload",
                f"contact force of {len(pairs)} pair(s) along the bolt axis after the preload step; the sum of the preloads")
    if loaded:
        tot = s2["total"].get("ORACLE_FIX")
        if tot is not None:
            resid = float(np.linalg.norm(np.asarray(tot) + force))
            fn = max(float(np.linalg.norm(force)), 1e-30)
            r.check("load_step.reaction_balance", resid <= float(expect.get("balance_rel", 1e-3)) * fn, (-force).tolist(), tot,
                    f"|RF + F| / |F| = {resid / fn:.3g}")
    return r


if __name__ == "__main__":
    cli("bolt_check", run)
