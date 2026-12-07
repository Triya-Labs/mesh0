"""CalculiX solver oracle: append a material, a fixed boundary and a static load to a mesh0 deck, run `ccx` with a
timeout and grade the result.

Input (stdin JSON):
    {
      "inp": "mesh.inp",
      "material": {"E": 210000, "nu": 0.3, "density": 7.85e-9},      # default steel, mm / N / MPa / tonne
      "fixed": <selector>,                                            # all dofs of these nodes held
      "load": {"on": <selector>, "force": [0, 0, -1000]},             # total force, spread as a uniform traction
      "analytic": {"kind": "cantilever", "length": 200, "width": 20, "height": 20, "axis": 2},   # optional
      "expect": {"tip_rel": 0.05, "balance_rel": 1e-3, "max_displacement": 1.0, "tie_continuity_rel": 0.05},
      "timeout_s": 300, "workdir": "optional/dir/to/keep/files",
      "solver": "ITERATIVE CHOLESKY"      # optional: the equation solver of the *STATIC step (default: CalculiX's own
                                          # default, the direct solver SPOOLES); the report's extra names it
    }
<selector>: {"plane": {"point": [x,y,z], "normal": [nx,ny,nz], "tol": 1e-6}, "elset": "BODY_BASE"?}
            | {"surface": "NAME"} | {"locator": {"dim": 2, "point": [...], "normal": [...]}}   (a planar-face locator)
A plane selector takes the free faces of the solid mesh whose nodes all lie on the plane (optionally only faces of
elements in `elset`).
Status is `skip` (never `pass`) when `ccx` is not installed.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import numpy as np

from . import elements as E
from .common import ELEMENTS, FACE_MIDS, FACES, Report, cli
from .inp_parse import Deck, parse

STEEL = {"E": 210000.0, "nu": 0.3, "density": 7.85e-9}


def find_ccx() -> str | None:
    for name in (os.environ.get("CCX", ""), "ccx", "ccx_2.21", "ccx_2.22", "ccx_2.20"):
        if name and shutil.which(name):
            return shutil.which(name)
    return None


# ---------------------------------------------------------------------------------------------------------------
# face shape functions (face node order: corners in FACES order, then mid-side nodes in FACE_MIDS order)

def _tri_rule() -> tuple[np.ndarray, np.ndarray]:
    # 6-point degree-4 rule on the reference triangle (area 1/2)
    a, b = 0.445948490915965, 0.091576213509771
    wa, wb = 0.223381589678011 / 2, 0.109951743655322 / 2
    pts = np.array([[a, a], [1 - 2 * a, a], [a, 1 - 2 * a], [b, b], [1 - 2 * b, b], [b, 1 - 2 * b]])
    return pts, np.array([wa] * 3 + [wb] * 3)


def _quad_rule() -> tuple[np.ndarray, np.ndarray]:
    g, w = np.polynomial.legendre.leggauss(3)
    pts = np.array([[x, y] for x in g for y in g])
    return pts, np.array([wx * wy for wx in w for wy in w])


def _shape(n: int, xi: float, eta: float) -> tuple[np.ndarray, np.ndarray]:
    """N (n,) and dN/d(xi,eta) (n,2) for tri3 / tri6 / quad4 / quad8 faces."""
    if n in (3, 6):
        L = np.array([1 - xi - eta, xi, eta])
        dL = np.array([[-1, -1], [1, 0], [0, 1]], dtype=float)
        if n == 3:
            return L, dL
        N = [L[i] * (2 * L[i] - 1) for i in range(3)] + [4 * L[a] * L[b] for a, b in ((0, 1), (1, 2), (2, 0))]
        dN = [(4 * L[i] - 1) * dL[i] for i in range(3)] + [4 * (L[a] * dL[b] + L[b] * dL[a]) for a, b in ((0, 1), (1, 2), (2, 0))]
        return np.array(N), np.array(dN)
    sx = np.array([-1, 1, 1, -1], dtype=float)
    sy = np.array([-1, -1, 1, 1], dtype=float)
    if n == 4:
        N = 0.25 * (1 + sx * xi) * (1 + sy * eta)
        dN = np.column_stack([0.25 * sx * (1 + sy * eta), 0.25 * sy * (1 + sx * xi)])
        return N, dN
    N = list(0.25 * (1 + sx * xi) * (1 + sy * eta) * (sx * xi + sy * eta - 1))
    dN = [np.array([0.25 * sx[i] * (1 + sy[i] * eta) * (2 * sx[i] * xi + sy[i] * eta),
                    0.25 * sy[i] * (1 + sx[i] * xi) * (sx[i] * xi + 2 * sy[i] * eta)]) for i in range(4)]
    # mid-side nodes on edges 0-1 (eta=-1), 1-2 (xi=1), 2-3 (eta=1), 3-0 (xi=-1)
    N += [0.5 * (1 - xi ** 2) * (1 - eta), 0.5 * (1 + xi) * (1 - eta ** 2), 0.5 * (1 - xi ** 2) * (1 + eta), 0.5 * (1 - xi) * (1 - eta ** 2)]
    dN += [np.array([-xi * (1 - eta), -0.5 * (1 - xi ** 2)]), np.array([0.5 * (1 - eta ** 2), -eta * (1 + xi)]),
           np.array([-xi * (1 + eta), 0.5 * (1 - xi ** 2)]), np.array([-0.5 * (1 - eta ** 2), -eta * (1 - xi)])]
    return np.array(N), np.array(dN)


def face_weights(xyz: np.ndarray) -> np.ndarray:
    """Integral of each face shape function over the (possibly curved) face with nodes xyz (n,3)."""
    n = len(xyz)
    pts, w = _tri_rule() if n in (3, 6) else _quad_rule()
    out = np.zeros(n)
    for (xi, eta), wk in zip(pts, w):
        N, dN = _shape(n, xi, eta)
        J = dN.T @ xyz  # (2,3)
        out += wk * N * np.linalg.norm(np.cross(J[0], J[1]))
    return out


# ---------------------------------------------------------------------------------------------------------------
# selections

def free_faces(d: Deck, t: E.ElementTable) -> list[tuple[int, int, np.ndarray]]:
    """[(element id, face number, face node indices incl. mid-side)] for faces used by exactly one solid element."""
    keys, fe, fk = E.face_keys(d, t)
    if not len(keys):
        return []
    _, inv, cnt = np.unique(keys, axis=0, return_inverse=True, return_counts=True)
    free = cnt[inv.ravel()] == 1
    lookup = d.element_lookup()
    out = []
    for eid, k in zip(fe[free].tolist(), fk[free].tolist()):
        out.append((eid, k, face_nodes(d, t, lookup, eid, k)))
    return out


def face_nodes(d: Deck, t: E.ElementTable, lookup: dict, eid: int, k: int) -> np.ndarray:
    bi, row = lookup[eid]
    f, n, _, _ = ELEMENTS[d.blocks[bi].type]
    idx = t.full[bi][row]
    nodes = [idx[i] for i in FACES[f][k - 1]]
    if (f, n) in FACE_MIDS:
        nodes += [idx[i] for i in FACE_MIDS[(f, n)][k - 1]]
    return np.asarray(nodes, dtype=np.int64)


def select_faces(d: Deck, t: E.ElementTable, sel: dict[str, Any], cache: dict) -> list[np.ndarray]:
    lookup = d.element_lookup()
    if "surface" in sel:
        s = d.surfaces.get(str(sel["surface"]).upper())
        if not s:
            raise ValueError(f"surface {sel['surface']} is not in the deck")
        return [face_nodes(d, t, lookup, e, k) for e, k in s["faces"] if e in lookup]
    plane = sel.get("plane") or ({"point": sel["locator"]["point"], "normal": sel["locator"]["normal"]} if "locator" in sel else None)
    if not plane:
        raise ValueError(f"unknown selector {sel}")
    p0 = np.asarray(plane["point"], dtype=float)
    nrm = np.asarray(plane["normal"], dtype=float)
    nrm = nrm / np.linalg.norm(nrm)
    span = float(np.linalg.norm(d.coords.max(axis=0) - d.coords.min(axis=0)))
    tol = float(plane.get("tol", 1e-6 * span))
    if "free" not in cache:
        cache["free"] = free_faces(d, t)
    allowed = set(d.elsets[sel["elset"].upper()].tolist()) if sel.get("elset") else None
    out = []
    for eid, _, nodes in cache["free"]:
        if allowed is not None and eid not in allowed:
            continue
        if np.all(np.abs((d.coords[nodes] - p0) @ nrm) <= tol):
            out.append(nodes)
    return out


# ---------------------------------------------------------------------------------------------------------------
# result files

def parse_dat(path: Path) -> dict[str, Any]:
    """Blocks of a CalculiX .dat file: {"displacements": {set: {nid: [ux,uy,uz]}}, "total force": {set: [fx,fy,fz]}}."""
    out: dict[str, Any] = {"displacements": {}, "forces": {}, "total force": {}}
    lines = path.read_text(errors="replace").splitlines()
    i = 0
    hdr = re.compile(r"^\s*(displacements|forces|total force)\s*\(.*\)\s*for set\s+(\S+)\s+and time", re.I)
    while i < len(lines):
        m = hdr.match(lines[i])
        if not m:
            i += 1
            continue
        kind, sname = m.group(1).lower(), m.group(2).upper()
        i += 1
        rows = {}
        while i < len(lines) and not hdr.match(lines[i]):
            tok = lines[i].split()
            i += 1
            if not tok:
                if rows:
                    break
                continue
            try:
                vals = [float(x) for x in tok]
            except ValueError:
                break
            if kind == "total force":
                out[kind][sname] = vals[-3:]
                break
            rows[int(vals[0])] = vals[1:4]
        if kind != "total force":
            out[kind][sname] = rows
    return out


def parse_frd_disp(path: Path) -> dict[int, list[float]]:
    disp: dict[int, list[float]] = {}
    if not path.exists():
        return disp
    in_disp = False
    for line in path.read_text(errors="replace").splitlines():
        if line.startswith(" -4") and "DISP" in line:
            in_disp = True
            continue
        if in_disp and line.startswith(" -3"):
            break
        if in_disp and line.startswith(" -1"):
            try:
                disp[int(line[3:13])] = [float(line[13:25]), float(line[25:37]), float(line[37:49])]
            except ValueError:
                pass
    return disp


def cantilever_deflection(a: dict[str, Any], mat: dict[str, float], P: float) -> dict[str, float]:
    """Tip deflection of a clamped rectangular cantilever under an end shear load P: Euler-Bernoulli bending
    PL^3/3EI plus the Timoshenko shear term PL/(k G A) with Cowper's k = 10(1+nu)/(12+11nu)."""
    L, b, h = float(a["length"]), float(a["width"]), float(a["height"])  # h along the load direction
    Em, nu = mat["E"], mat["nu"]
    I = b * h ** 3 / 12.0
    G = Em / (2 * (1 + nu))
    k = 10 * (1 + nu) / (12 + 11 * nu)
    bend = P * L ** 3 / (3 * Em * I)
    shear = P * L / (k * G * b * h)
    return {"bending": bend, "shear": shear, "total": bend + shear}


def run(args: dict[str, Any]) -> Report:
    r = Report("ccx_check")
    ccx = find_ccx()
    if not ccx:
        r.skip("ccx_available", "CalculiX (ccx) is not installed; solver checks skipped")
        return r
    src = Path(args["inp"])
    d = parse(src)
    t = E.build(d)
    solid_types = [b.type for b in d.blocks if ELEMENTS[b.type][3] == 3]
    if not solid_types or len(solid_types) != len(d.blocks):
        r.check("solid_deck", False, "solid elements only", sorted({b.type for b in d.blocks}), "ccx_check supports solid meshes")
        return r
    mat = {**STEEL, **(args.get("material") or {})}
    expect = args.get("expect") or {}
    cache: dict = {}
    fixed_faces = select_faces(d, t, args["fixed"], cache)
    if not r.check("fixed_selection", len(fixed_faces) > 0, "> 0 faces", len(fixed_faces)):
        return r
    fixed_nodes = np.unique(np.concatenate(fixed_faces))
    load = args.get("load") or {}
    force = np.asarray(load.get("force", [0, 0, 0]), dtype=float)
    load_faces = select_faces(d, t, load["on"], cache) if load.get("on") else []
    if not r.check("load_selection", len(load_faces) > 0, "> 0 faces", len(load_faces)):
        return r
    # consistent nodal forces of a uniform traction F / A
    weights: dict[int, float] = {}
    area = 0.0
    for nodes in load_faces:
        w = face_weights(d.coords[nodes])
        area += float(w.sum())
        for nidx, wi in zip(nodes.tolist(), w.tolist()):
            weights[nidx] = weights.get(nidx, 0.0) + wi
    traction = force / area
    load_nodes = np.array(sorted(weights), dtype=np.int64)

    work = Path(args["workdir"]) if args.get("workdir") else Path(tempfile.mkdtemp(prefix="ccx-oracle-"))
    work.mkdir(parents=True, exist_ok=True)
    nid = d.node_ids

    def nset(name: str, idx: np.ndarray) -> str:
        ids = nid[idx]
        rows = [", ".join(str(int(v)) for v in ids[i:i + 16]) for i in range(0, len(ids), 16)]
        return f"*NSET, NSET={name}\n" + "\n".join(rows) + "\n"

    tie_sets = []
    lookup = d.element_lookup()
    extra = []
    for k, tie in enumerate(d.ties):
        for role in ("slave", "master"):
            s = d.surfaces.get(tie[role])
            if s:
                nodes = np.unique(np.concatenate([face_nodes(d, t, lookup, e, f) for e, f in s["faces"] if e in lookup]))
                extra.append(nset(f"ORACLE_T{k}{role[0].upper()}", nodes))
                tie_sets.append((k, role, nodes))
    solid_ids = t.ids
    eall = [", ".join(str(int(v)) for v in solid_ids[i:i + 16]) for i in range(0, len(solid_ids), 16)]
    cl = []
    for n in load_nodes.tolist():
        for dof in range(3):
            v = traction[dof] * weights[n]
            if v != 0.0:
                cl.append(f"{int(nid[n])}, {dof + 1}, {v:.12g}")
    deck = src.read_text()
    deck = deck.rstrip() + "\n** ---- appended by tests/agentic/oracles/ccx_check.py ----\n"
    deck += "*ELSET, ELSET=ORACLE_SOLID\n" + "\n".join(eall) + "\n"
    deck += nset("ORACLE_FIX", fixed_nodes) + nset("ORACLE_LOAD", load_nodes) + "".join(extra)
    deck += (f"*MATERIAL, NAME=ORACLE_STEEL\n*ELASTIC\n{mat['E']:.12g}, {mat['nu']:.12g}\n*DENSITY\n{mat['density']:.12g}\n"
             "*SOLID SECTION, ELSET=ORACLE_SOLID, MATERIAL=ORACLE_STEEL\n"
             "*BOUNDARY\nORACLE_FIX, 1, 3, 0.\n*STEP\n*STATIC" + (f", SOLVER={args['solver']}" if args.get("solver") else "") + "\n*CLOAD\n" + "\n".join(cl) + "\n"
             "*NODE PRINT, NSET=ORACLE_LOAD\nU\n*NODE PRINT, NSET=ORACLE_FIX, TOTALS=ONLY\nRF\n")
    deck += "".join(f"*NODE PRINT, NSET=ORACLE_T{k}{role[0].upper()}\nU\n" for k, role, _ in tie_sets)
    deck += "*NODE FILE\nU\n*END STEP\n"
    (work / "job.inp").write_text(deck)
    timeout = float(args.get("timeout_s", 300))
    env = {**os.environ, "OMP_NUM_THREADS": str(args.get("threads", 2)), "CCX_NPROC_EQUATION_SOLVER": str(args.get("threads", 2))}
    try:
        p = subprocess.run([ccx, "-i", "job"], cwd=work, capture_output=True, text=True, timeout=timeout, env=env)
        log = p.stdout + p.stderr
        rc = p.returncode
    except subprocess.TimeoutExpired:
        r.check("ccx_finished", False, f"<= {timeout} s", "timeout")
        r.extra["workdir"] = str(work)
        return r
    (work / "ccx.log").write_text(log)
    errors = [ln.strip() for ln in log.splitlines() if "*ERROR" in ln]
    dat = work / "job.dat"
    ok = r.check("solver_accepted", rc == 0 and not errors and dat.exists(), "exit 0, no *ERROR", {"exit": rc, "errors": errors[:10]},
                 log[-1500:] if (rc or errors) else "")
    r.extra["workdir"] = str(work)
    r.extra["solver"] = str(args.get("solver") or "default")
    r.extra["applied_force"] = force.tolist()
    r.extra["load_area"] = area
    if not ok:
        return r
    res = parse_dat(dat)
    rf = res["total force"].get("ORACLE_FIX")
    fnorm = float(np.linalg.norm(force))
    if rf is None:
        r.check("reaction_balance", False, "total RF of ORACLE_FIX in .dat", None)
    else:
        resid = float(np.linalg.norm(np.asarray(rf) + force))
        r.check("reaction_balance", resid <= float(expect.get("balance_rel", 1e-3)) * max(fnorm, 1e-30),
                (-force).tolist(), rf, f"|RF + F| / |F| = {resid / max(fnorm, 1e-30):.3g}")
    U = parse_frd_disp(work / "job.frd")
    if U:
        umax = float(max(np.linalg.norm(v) for v in U.values()))
        finite = all(np.isfinite(v).all() for v in U.values())
        r.check("displacements_finite", finite, True, finite)
        r.extra["max_displacement"] = umax
        if "max_displacement" in expect:
            r.check("max_displacement", umax <= float(expect["max_displacement"]), f"<= {expect['max_displacement']}", umax)
    disp = res["displacements"].get("ORACLE_LOAD", {})
    a = args.get("analytic")
    if a and a.get("kind") == "cantilever":
        P = fnorm
        ref = cantilever_deflection(a, mat, P)
        dirv = force / max(fnorm, 1e-30)
        # mean displacement of the loaded face along the load (the analytic value is the beam-axis deflection)
        tip = float(np.mean([np.dot(v, dirv) for v in disp.values()])) if disp else float("nan")
        r.extra["cantilever"] = {**ref, "fe": tip, "ratio": tip / ref["total"] if ref["total"] else None}
        r.close(float(expect.get("tip_rel", 0.05)), ref["total"], tip, "cantilever_tip_deflection",
                f"PL^3/3EI = {ref['bending']:.5g}, shear term {ref['shear']:.5g}")
    # tie continuity: each slave node moves like the nearest master node
    rel = float(expect.get("tie_continuity_rel", 0.05))
    for k, tie in enumerate(d.ties):
        sd = res["displacements"].get(f"ORACLE_T{k}S", {})
        md = res["displacements"].get(f"ORACLE_T{k}M", {})
        if not sd or not md:
            r.check(f"tie[{tie['name']}].continuity", False, "slave and master displacements", None)
            continue
        mid = np.array(sorted(md))
        index = {int(v): i for i, v in enumerate(d.node_ids)}
        mxyz = d.coords[[index[i] for i in mid]]
        mu = np.array([md[i] for i in mid])
        diffs = []
        for sid, u in sd.items():
            j = int(np.argmin(((mxyz - d.coords[index[sid]]) ** 2).sum(axis=1)))
            diffs.append(np.linalg.norm(np.asarray(u) - mu[j]))
        scale = max(float(np.abs(mu).max()), float(np.abs(np.array(list(sd.values()))).max()), 1e-30)
        r.check(f"tie[{tie['name']}].continuity", float(np.mean(diffs)) <= rel * scale, f"mean |u_s - u_m| <= {rel} x max|u|",
                float(np.mean(diffs)) / scale, f"max {float(np.max(diffs)) / scale:.3g} x max|u|")
    return r


if __name__ == "__main__":
    cli("ccx_check", run)
