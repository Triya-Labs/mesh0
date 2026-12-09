#!/usr/bin/env python3
"""Connection manager benchmark (Wave D PR-D6; gate D-CONN, deck rows of docs/qa-audit/WAVE_D_PLAN.md).

    python3 tests/agentic/pilot/bench_connections.py --out <dir>                # every row (about 25 min with the pilot)
    python3 tests/agentic/pilot/bench_connections.py --out <dir> --no-pilot     # corpus rows only (about 12 min)
    python3 tests/agentic/pilot/bench_connections.py --out <dir> --no-solve     # no CalculiX row (about 1 min)
    python3 tests/agentic/pilot/bench_connections.py --out <dir> --gate         # exit code 1 when a gated row misses

Every job goes through the product's job manager (the FastAPI application in this process, its workers in child
processes, a data directory of its own under --out), as in bench_wave_b.py, whose Service this file uses. The one user
step of every row is the page's "Idealise selected": every group the import pre-selected is accepted, one choice per
kind, with no preload given (the rule of the size applies).

Rows (gated unless said otherwise):
  J07 deck        default import, the nine joints accepted, default mesh settings: 9 beam bolts, 18 couplings, 9
                  pre-tension nodes, the 34 fastener bodies of `truth.fasteners` left out by name; the deck validator
                  passes with its connection rows; the recipe's `connections` step is "applied" with those numbers.
  J07 fused       CalculiX on that deck (the flanges share their nodes): preload step, then the bolts locked. Every
                  bolt within 1 % of its preload in both steps; no singular matrix, no zero pivot.
  J07 contact     decision D2's reading of "runs cleanly". Each flange with its washers (and the stud in its thread) is
                  a share-topology group of its own, so the flanges keep their faces and the washer footprints are
                  still faces; "contact" is chosen for the pair. CalculiX: the preload step and the locked step solve,
                  every bolt within 1 % of its preload, the contact pair carries the sum of the preloads within 1 %,
                  no singular matrix; then the same two steps with a load on the hub of flange B (20 kN along the axis
                  away from flange A and 5 kN across): the load step solves and the reactions balance the load
                  (the bolt forces and the interface force of that step are reported).
  J07 moved bolt  revised CAD: one bolt with its washers, nut and holes 10 degrees further round the bolt circle (the
                  file is made from J07 by the kernel). Replace geometry in the project of the first row: every
                  accepted bolt is attached again, the moved one as "remapped"; the mesh has 9 beam bolts again.
  C01 contact     two stacked blocks that keep their own faces, contact with friction 0.2 chosen: the deck solves
                  under 1 kN of pressure and 100 N of shear, reactions in balance.
  so101_assembly, odri_biped_6dof, krc_actuator   (reported, never gated) default import, every pre-selected group
                  accepted, default mesh: how many beam bolts the deck has, how many fasteners were only left out, how
                  many were not idealised and why, the bodies left out, the verdict of the mesh and of the deck
                  validator. Models are fetched with tests/agentic/pilot/fetch_pilot_corpus.py (gitignored).
Writes bench_connections.json and BENCH_CONNECTIONS.md into --out. Exit status: 0, or 1 with --gate when a gated row
misses (CalculiX missing counts as a miss).
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import bench_wave_b as B  # noqa: E402  (Service, manifest, commit)

REPO = B.ROOT
CORPUS = B.CORPUS
MESHER = REPO / "services" / "mesher"
PILOT = ("so101_assembly", "odri_biped_6dof", "krc_actuator")
BOLT_REL = INTERFACE_REL = 0.01
MOVED_DEGREES = 10.0
LOAD = [5000.0, 0.0, 20000.0]          # on the end face of flange B's hub: across, and along the axis away from flange A
sys.path.insert(0, str(REPO))


# ---- the user's steps ---------------------------------------------------------------------------------------------------
def idealise_selected(svc: B.Service, pid: str, topo: dict[str, Any], extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """The page's "Idealise selected" with the rows as they come: every pre-selected group, one choice per kind."""
    by_kind: dict[str, list[dict[str, Any]]] = {}
    for g in (topo.get("fasteners") or {}).get("groups") or []:
        if g.get("preselected"):
            by_kind.setdefault(g["kind"], []).append({"dim": 3, "tag": g["bolt"]})
    s = svc.client.get(f"/api/projects/{pid}/mesh-settings").json()
    s["connections"] = {**s.get("connections", {}), "fasteners": [{"id": f"fst_{k}", "name": k, "bolts": v} for k, v in by_kind.items()], **(extra or {})}
    r = svc.client.put(f"/api/projects/{pid}/mesh-settings", json=s)
    if r.status_code >= 400:
        raise RuntimeError(f"settings refused: {r.text[:300]}")
    return r.json()


def mesh(svc: B.Service, pid: str, out: Path, name: str, timeout: float, gs: dict[str, Any] | None = None) -> dict[str, Any]:
    """A mesh job with the project's settings: {status, seconds, summary, inp, error, recipe}."""
    s = svc.client.get(f"/api/projects/{pid}/mesh-settings").json()
    if gs:
        s["global_settings"] = {**s["global_settings"], **gs}
    t0 = time.time()
    job = svc.wait(svc.client.post(f"/api/projects/{pid}/meshes", json={"name": name, "settings": s}).json()["id"], timeout)
    row: dict[str, Any] = {"status": job["status"], "seconds": round(time.time() - t0, 1), "error": str(job.get("error") or "")[:400] or None}
    if job["status"] != "succeeded":
        row["log_tail"] = [str(x.get("text") or x)[:300] for x in (job.get("log") or [])[-12:]]
        row["connection_log"] = [str(x.get("text"))[:300] for x in job.get("log") or [] if "astener" in str(x.get("text")) or "onnection" in str(x.get("text"))][:6]
        return row
    mid = job["result"]["mesh_id"]
    row["summary"] = svc.client.get(f"/api/projects/{pid}/meshes/{mid}").json()
    d = out / name
    d.mkdir(parents=True, exist_ok=True)
    row["inp"] = d / "mesh.inp"
    row["inp"].write_bytes(svc.client.get(f"/api/projects/{pid}/meshes/{mid}/export/inp").content)
    steps = svc.client.get(f"/api/projects/{pid}/geometry/recipe").json()["steps"]
    row["recipe"] = next((x for x in steps if x["kind"] == "connections"), None)
    return row


def validate(inp: Path, summary: dict[str, Any]) -> dict[str, Any]:
    from tests.agentic.oracles import inp_validate

    c = summary["connections"]["summary"]
    r = inp_validate.validate({"inp": str(inp), "summary": summary,
                               "expect": {"connections": {"bolts": c["bolts"], "couplings": c["couplings"], "contact_pairs": c["contact_pairs"]}}})
    return {"status": r.status, "checks": len(r.checks), "failed": sorted(x["name"] for x in r.checks if x["status"] == "fail")[:12],
            "connection_rows": {x["name"]: x["status"] for x in r.checks if x["name"].startswith("connections.")}}


def solve(inp: Path, summary: dict[str, Any], work: Path, fixed_z: float, load: dict[str, Any] | None = None, timeout: float = 1800.0) -> dict[str, Any]:
    """The preload step and the locked step (tests/agentic/oracles/bolt_check.py) on a deck of this benchmark."""
    from tests.agentic.oracles import bolt_check

    t0 = time.time()
    args = {"inp": str(inp), "bolts": summary["connections"]["bolts"], "workdir": str(work), "threads": 4, "timeout_s": timeout,
            "fixed": {"plane": {"point": [0, 0, fixed_z], "normal": [0, 0, 1], "tol": 1e-6}},
            "expect": {"bolt_rel": BOLT_REL, "interface_rel": INTERFACE_REL}}
    if load:
        args["load"] = load
    r = bolt_check.run(args)
    rows = {c["name"]: c for c in r.checks}
    bolts = sorted(k for k in rows if k.startswith("bolt[") and k.endswith(".preload"))
    worst = max((abs(rows[k]["actual"] / rows[k]["expected"] - 1.0) for k in bolts if isinstance(rows[k].get("actual"), (int, float))), default=None)
    locked = [rows[k]["actual"] for k in sorted(rows) if k.endswith(".locked")]
    return {"status": r.status, "seconds": round(time.time() - t0, 1), "failed": [c["name"] for c in r.checks if c["status"] == "fail"],
            "no_singular_matrix": (rows.get("no_singular_matrix") or {}).get("status"), "bolts": len(bolts),
            "worst_bolt_rel_preload_step": worst, "locked_step_forces": locked or r.extra.get("bolt_force_step2"),
            "interface": {k: rows["interface.preload"].get(k) for k in ("expected", "actual", "status")} if "interface.preload" in rows else None,
            "balance": (rows.get("load_step.reaction_balance") or {}).get("detail"),
            **{k: r.extra.get(k) for k in ("nodes", "iterations", "nlgeom", "contact_pairs", "preload_total", "interface_force", "bolt_force_step2")}}


def separate_groups(topo: dict[str, Any], a: int, b: int) -> list[dict[str, Any]]:
    """Share-topology groups that give bodies a and b their own faces and keep each with the fastener bodies that touch
    it alone (washers, a stud in its thread), so that their footprints stay faces of the body they bear on."""
    fastener = {x for g in topo["fasteners"]["groups"] for x in g["bodies"]}
    touch: dict[int, set[int]] = {}
    for i in topo["interfaces"]:
        if i["kind"] == "contact":
            touch.setdefault(i["body_a"], set()).add(i["body_b"])
            touch.setdefault(i["body_b"], set()).add(i["body_a"])
    out = []
    for name, own, other in (("A", a, b), ("B", b, a)):
        with_it = sorted(x for x in touch.get(own, ()) if x in fastener and other not in touch.get(x, ()))
        out.append({"name": f"Side {name}", "bodies": [{"dim": 3, "tag": t} for t in [own, *with_it]]})
    return out


# the revised CAD of the "moved bolt" row: J07 with the bolt nearest to (0, 56), its washers, its nut and the two holes
# turned by argv[4] degrees about z. argv: source STEP, target STEP, a scratch directory, the angle
MOVED = r"""
import json, math, sys
from pathlib import Path
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
from OCP.gp import gp_Ax1, gp_Ax2, gp_Dir, gp_Pnt, gp_Trsf
from mesh0_mesher.geometry_kernel import assembly, shapes

src, dst, tmp, angle = sys.argv[1], sys.argv[2], Path(sys.argv[3]), math.radians(float(sys.argv[4]))
asm = assembly.read_step_assembly(src)
x0, y0, r_hole = 0.0, 56.0, 6.0
x1, y1 = x0 * math.cos(angle) - y0 * math.sin(angle), x0 * math.sin(angle) + y0 * math.cos(angle)
turn = gp_Trsf()
turn.SetRotation(gp_Ax1(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1)), angle)
cyl = lambda x, y, z, h, r: BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(x, y, z), gp_Dir(0, 0, 1)), r, h).Shape()
parts, moved = [], []
for k, b in enumerate(asm.bodies):
    s, name = b["shape"], b["name"]
    c = shapes.mass_properties(s, 3)["centroid"]
    if name.startswith("Flange"):
        z = -12.0 if c[2] < 0 else 0.0
        plugged = BRepAlgoAPI_Fuse(s, cyl(x0, y0, z, 12.0, r_hole)).Shape()
        u = ShapeUpgrade_UnifySameDomain(plugged, True, True, True)
        u.Build()
        s = BRepAlgoAPI_Cut(u.Shape(), cyl(x1, y1, z - 1.0, 14.0, r_hole)).Shape()
        s = shapes.subshapes(s, "body")[0]
    elif math.hypot(c[0] - x0, c[1] - y0) < 1.0:
        s = BRepBuilderAPI_Transform(s, turn, True).Shape()
        moved.append(name)
    path = tmp / f"part_{k}.brep"
    shapes.write_brep(s, str(path))
    parts.append({"name": name, "brep": str(path), "color": None, "faces": []})
assembly.write_step_assembly(dst, "J07_moved_bolt", parts, [{"part": k, "matrix": None} for k in range(len(parts))])
print(json.dumps({"moved": moved, "bodies": len(parts), "to": [x1, y1]}))
"""


def moved_file(work: Path) -> tuple[Path, dict[str, Any]]:
    work.mkdir(parents=True, exist_ok=True)
    dst = work / "J07_moved_bolt.step"
    src = CORPUS / "J" / "J07_bolted_flange_pair.step"
    p = subprocess.run([sys.executable, "-c", MOVED, str(src), str(dst), str(work), str(MOVED_DEGREES)], cwd=MESHER, capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"the revised file was not made: {p.stderr[-800:]}")
    return dst, json.loads(p.stdout.strip().splitlines()[-1])


# ---- rows -----------------------------------------------------------------------------------------------------------------
def j07_rows(svc: B.Service, out: Path, do_solve: bool) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    path = CORPUS / "J" / "J07_bolted_flange_pair.step"
    truth = next(g for g in B.manifest()["geometries"] if g["id"] == "J07")["truth"]["fasteners"]
    res = svc.import_file(path)
    topo, pid = res["topology"], res["pid"]
    names = {b["tag"]: b["name"] for b in topo["bodies"]}
    tag = {n: t for t, n in names.items()}
    settings = idealise_selected(svc, pid, topo)
    accepted = sorted(b["tag"] for f in settings["connections"]["fasteners"] for b in f["bolts"])
    m = mesh(svc, pid, out, "j07_deck", 600.0)
    row: dict[str, Any] = {"row": "J07 deck", "gated": True, "import_seconds": round(res["seconds"], 1), "mesh": m["status"], "mesh_seconds": m["seconds"]}
    if m["status"] == "succeeded":
        c = m["summary"]["connections"]
        left = sorted(re.sub(r" \(\d+\)$", "", r["name"]) for r in c["left_out"])
        fastener_bodies = sorted(x for g in topo["fasteners"]["groups"] for x in g["bodies"])
        row.update({k: c["summary"][k] for k in ("bolts", "couplings", "pretension_nodes", "bodies_left_out", "contact_pairs", "removed_volume", "preload_total")})
        row.update(nodes=m["summary"]["num_nodes"], elements=m["summary"]["num_elements"], verdict=m["summary"]["gates"]["verdict"],
                   left_out_names=dict(Counter(left)), validate=validate(m["inp"], m["summary"]),
                   recipe={"status": (m["recipe"] or {}).get("outcome", {}).get("status"), "numbers": (m["recipe"] or {}).get("outcome", {}).get("numbers")},
                   meshed_bodies=sorted(r["name"] for r in m["summary"]["per_body"]))
        row["pass"] = (row["bolts"] == 9 and row["couplings"] == 18 and row["pretension_nodes"] == 9 and row["bodies_left_out"] == truth["counts"]["fastener_bodies"] == 34
                       and sorted(r["tag"] for r in c["left_out"]) == fastener_bodies and row["meshed_bodies"] == ["Flange_A", "Flange_B"]
                       and row["validate"]["status"] == "pass" and row["recipe"]["status"] == "applied" and row["recipe"]["numbers"].get("bolts") == 9.0)
    else:
        row.update({"pass": False, "error": m["error"]})
    rows.append(row)
    print("J07 deck: done", flush=True)

    if do_solve and m["status"] == "succeeded":
        s = solve(m["inp"], m["summary"], out / "j07_fused_ccx", -32.0)
        s.update(row="J07 fused", gated=True, **{"pass": s["status"] == "pass" and s["bolts"] == 9})
        rows.append(s)
        print("J07 fused: done", flush=True)

    # the revised CAD, in the same project
    try:
        new_path, made = moved_file(out / "j07_moved")
        with open(new_path, "rb") as f:
            job = svc.wait(svc.client.post(f"/api/projects/{pid}/geometry", files={"file": (new_path.name, f, "application/octet-stream")}).json()["id"], 600.0)
        row = {"row": "J07 moved bolt", "gated": True, "moved": made["moved"], "import": job["status"]}
        if job["status"] == "succeeded":
            report = (svc.client.get(f"/api/projects/{pid}").json().get("geometry") or {}).get("mapping") or {}
            items = [i for i in report.get("items", []) if i["owner_kind"] == "fastener"]
            s2 = svc.client.get(f"/api/projects/{pid}/mesh-settings").json()
            topo2 = svc.client.get(f"/api/projects/{pid}/geometry/topology").json()
            again = sorted(b["tag"] for f in s2["connections"]["fasteners"] for b in f["bolts"])
            groups2 = sorted(g["bolt"] for g in topo2["fasteners"]["groups"])
            m2 = mesh(svc, pid, out, "j07_moved_deck", 600.0)
            c2 = (m2.get("summary") or {}).get("connections") or {"summary": {}}
            row.update(accepted_before=len(accepted), accepted_after=len(again), all_are_groups=set(again) <= set(groups2), groups_after=len(groups2),
                       outdated=[f["id"] for f in s2["connections"]["fasteners"] if f.get("outdated")],
                       mapping=[{k: i[k] for k in ("old_tag", "new_tag", "status")} for i in items], mapping_counts=report.get("counts"), mesh=m2["status"],
                       bolts=c2["summary"].get("bolts"), bodies_left_out=c2["summary"].get("bodies_left_out"),
                       validate=validate(m2["inp"], m2["summary"])["status"] if m2["status"] == "succeeded" else None)
            row["pass"] = (len(again) == 9 and row["all_are_groups"] and not row["outdated"] and any(i["status"] == "remapped" for i in items)
                           and row["bolts"] == 9 and row["bodies_left_out"] == 34 and row["validate"] == "pass")
        else:
            row.update({"pass": False, "error": str(job.get("error") or "")[:300]})
    except Exception as e:  # noqa: BLE001
        row = {"row": "J07 moved bolt", "gated": True, "pass": False, "error": f"{type(e).__name__}: {e}"[:400]}
    rows.append(row)
    svc.drop(pid)
    print("J07 moved bolt: done", flush=True)

    # the flanges in contact
    a, b = tag["Flange_A"], tag["Flange_B"]
    res = svc.import_file(path, healing={"body_groups": separate_groups(topo, a, b)})
    topo, pid = res["topology"], res["pid"]
    row = {"row": "J07 contact", "gated": True}
    pair = next((i for i in topo["interfaces"] if {i["body_a"], i["body_b"]} == {a, b}), None)
    row["interface"] = {k: pair.get(k) for k in ("tied", "faces_a", "faces_b")} if pair else None
    idealise_selected(svc, pid, topo, {"interfaces": [{"id": "ifc_flanges", "body_a": {"dim": 3, "tag": a}, "body_b": {"dim": 3, "tag": b}, "kind": "contact"}]})
    m = mesh(svc, pid, out, "j07_contact", 600.0)
    row.update(mesh=m["status"], mesh_seconds=m["seconds"])
    if m["status"] == "succeeded":
        c = m["summary"]["connections"]
        row.update(bolts=c["summary"]["bolts"], contact_pairs=c["summary"]["contact_pairs"], nodes=m["summary"]["num_nodes"],
                   ends=dict(Counter(e["method"] for x in c["bolts"] for e in x["ends"])), validate=validate(m["inp"], m["summary"]))
        ok = row["bolts"] == 9 and row["contact_pairs"] == 1 and row["validate"]["status"] == "pass"
        if do_solve:
            row["preload_then_locked"] = solve(m["inp"], m["summary"], out / "j07_contact_ccx", -32.0)
            p = row["preload_then_locked"]
            ok = ok and p["status"] == "pass" and p["bolts"] == 9 and (p["interface"] or {}).get("status") == "pass"
            print("J07 contact, preload: done", flush=True)
            row["with_load"] = solve(m["inp"], m["summary"], out / "j07_contact_load_ccx", -32.0,
                                     {"on": {"plane": {"point": [0, 0, 32], "normal": [0, 0, 1], "tol": 1e-6}}, "force": LOAD})
            q = row["with_load"]
            ok = ok and q["status"] == "pass" and q["no_singular_matrix"] == "pass"
        row["pass"] = ok and do_solve
        if not do_solve:
            row["not_solved"] = "--no-solve"
    else:
        row.update({"pass": False, "error": m["error"]})
    rows.append(row)
    svc.drop(pid)
    print("J07 contact: done", flush=True)

    # the import of large assemblies: one shape per prototype, no conformal merge, rings on unsplit flange faces
    res = svc.import_file(path, healing={"large_assembly": "on"})
    topo, pid = res["topology"], res["pid"]
    tag = {x["name"]: x["tag"] for x in topo["bodies"]}
    a, b = tag["Flange_A"], tag["Flange_B"]
    row = {"row": "J07 instanced", "gated": True, "instanced": bool((topo.get("kernel") or {}).get("instanced")), "groups": len(topo["fasteners"]["groups"])}
    idealise_selected(svc, pid, topo, {"interfaces": [{"id": "ifc_flanges", "body_a": {"dim": 3, "tag": a}, "body_b": {"dim": 3, "tag": b}, "kind": "contact"}]})
    m = mesh(svc, pid, out, "j07_instanced", 600.0)
    row.update(mesh=m["status"], mesh_seconds=m["seconds"])
    if m["status"] == "succeeded":
        c = m["summary"]["connections"]
        areas = [e["area_delta_percent"] for x in c["bolts"] for e in x["ends"] if e.get("area_delta_percent") is not None]
        row.update({k: c["summary"][k] for k in ("bolts", "couplings", "pretension_nodes", "bodies_left_out", "contact_pairs")})
        row.update(nodes=m["summary"]["num_nodes"], ends=dict(Counter(e["method"] for x in c["bolts"] for e in x["ends"])),
                   ring_area_delta_percent=[min(areas), max(areas)] if areas else None,
                   dropped_faces=sum(e.get("dropped") or 0 for x in c["bolts"] for e in x["ends"]), validate=validate(m["inp"], m["summary"]))
        row["pass"] = (row["instanced"] and row["bolts"] == 9 and row["couplings"] == 18 and row["pretension_nodes"] == 9 and row["bodies_left_out"] == 34
                       and row["contact_pairs"] == 1 and row["validate"]["status"] == "pass")
    else:
        row.update({"pass": False, "error": m["error"]})
    rows.append(row)
    svc.drop(pid)
    print("J07 instanced: done", flush=True)
    return rows


def c01_row(svc: B.Service, out: Path, do_solve: bool) -> dict[str, Any]:
    from tests.agentic.oracles import ccx_check

    path = CORPUS / "C" / "C01_stack_touching.step"
    res = svc.import_file(path, healing={"conformal_assembly": False})
    pid, topo = res["pid"], res["topology"]
    s = svc.client.get(f"/api/projects/{pid}/mesh-settings").json()
    s["connections"] = {"interfaces": [{"id": "ifc_1", "body_a": {"dim": 3, "tag": 1}, "body_b": {"dim": 3, "tag": 2}, "kind": "contact", "friction": 0.2}]}
    svc.client.put(f"/api/projects/{pid}/mesh-settings", json=s)
    m = mesh(svc, pid, out, "c01_contact", 300.0, {"fineness": 0.25})
    row: dict[str, Any] = {"row": "C01 contact", "gated": True, "mesh": m["status"], "interfaces": len(topo["interfaces"])}
    if m["status"] == "succeeded":
        row.update(contact_pairs=m["summary"]["connections"]["summary"]["contact_pairs"], nodes=m["summary"]["num_nodes"], validate=validate(m["inp"], m["summary"]))
        ok = row["contact_pairs"] == 1 and row["validate"]["status"] == "pass"
        if do_solve:
            t0 = time.time()
            r = ccx_check.run({"inp": str(m["inp"]), "fixed": {"plane": {"point": [0, 0, 0], "normal": [0, 0, 1], "tol": 1e-6}}, "timeout_s": 900,
                               "workdir": str(out / "c01_ccx"), "load": {"on": {"plane": {"point": [0, 0, 100], "normal": [0, 0, 1], "tol": 1e-6}}, "force": [100.0, 0.0, -1000.0]}})
            row["solve"] = {"status": r.status, "seconds": round(time.time() - t0, 1), "failed": [c["name"] for c in r.checks if c["status"] == "fail"],
                            "balance": next((c.get("detail") for c in r.checks if c["name"] == "reaction_balance"), None)}
            ok = ok and r.status == "pass"
        row["pass"] = ok and do_solve
    else:
        row.update({"pass": False, "error": m["error"]})
    svc.drop(pid)
    print("C01 contact: done", flush=True)
    return row


def pilot_row(svc: B.Service, model: str, path: Path, out: Path, timeout: float) -> dict[str, Any]:
    row: dict[str, Any] = {"row": model, "gated": False}
    res = svc.import_file(path, timeout=1800.0)
    topo, pid = res["topology"], res["pid"]
    row.update(import_seconds=round(res["seconds"], 1), import_status=res["job"]["status"])
    if topo is None:
        row["error"] = str(res["job"].get("error") or "")[:300]
        return row
    f = topo.get("fasteners") or {}
    row.update(bodies=len(topo["bodies"]), fasteners=f.get("status"), groups=len(f.get("groups") or []), joints=sum(1 for g in f.get("groups") or [] if g["joint"]),
               instanced=bool((topo.get("kernel") or {}).get("instanced")))
    if not f.get("groups"):
        row["error"] = "no fastener group to accept"
        svc.drop(pid)
        return row
    idealise_selected(svc, pid, topo)
    m = mesh(svc, pid, out, f"pilot_{model}", timeout)
    row.update(mesh=m["status"], mesh_seconds=m["seconds"])
    if m["status"] == "succeeded":
        c = m["summary"]["connections"]
        row.update({k: c["summary"][k] for k in ("bolts", "couplings", "bodies_left_out", "left_out_only", "not_idealised", "removed_volume", "preload_total")})
        row.update(not_idealised_by_reason=dict(Counter(r["code"] for r in c["not_idealised"])),
                   ends=dict(Counter(e["method"] for x in c["bolts"] for e in x["ends"])),
                   end_kinds=dict(Counter(f"{e['side']}/{e['kind']}" for x in c["bolts"] for e in x["ends"])),
                   dropped_faces=sum(e.get("dropped") or 0 for x in c["bolts"] for e in x["ends"]),
                   nodes=m["summary"]["num_nodes"], elements=m["summary"]["num_elements"], verdict=m["summary"]["gates"]["verdict"],
                   connection_warnings=[w for w in m["summary"]["warnings"] if "BOLT" in w or "astener" in w][:6],
                   validate=validate(m["inp"], m["summary"]))
    else:
        row.update(error=m["error"], log_tail=m.get("log_tail"), connection_log=m.get("connection_log"))
    svc.drop(pid)
    return row


# ---- report ---------------------------------------------------------------------------------------------------------------
def table(rows: list[dict[str, Any]]) -> str:
    f = lambda v, d=1: "n/a" if v is None else f"{v:,.{d}f}"   # noqa: E731
    out = ["# Connection manager benchmark (Wave D PR-D6, gate D-CONN deck rows)", "",
           "| Row | Gate | Result | Verdict |", "|---|---|---|---|"]
    for r in rows:
        v = "reported" if not r["gated"] else ("PASS" if r.get("pass") else "FAIL")
        if r.get("error"):
            out.append(f"| {r['row']} | {'gated' if r['gated'] else 'reported only'} | {r['error']} | {v} |")
        elif r["row"] == "J07 deck":
            out.append(f"| J07 deck | 9 beams, 18 couplings, 9 pre-tension nodes, 34 bodies left out by name, deck valid | {r['bolts']} beams, {r['couplings']} couplings, "
                       f"{r['pretension_nodes']} pre-tension nodes, {r['bodies_left_out']} bodies left out ({f(r['removed_volume'], 0)} mm³), validator {r['validate']['status']} "
                       f"({r['validate']['checks']} checks), recipe step {r['recipe']['status']}; mesh {r['elements']:,} elements in {r['mesh_seconds']} s | {v} |")
        elif r["row"] == "J07 fused":
            out.append(f"| J07 fused (shared nodes) | every bolt within 1 % in both steps, no singular matrix | worst bolt {100 * (r['worst_bolt_rel_preload_step'] or 0):.4f} % off "
                       f"in the preload step; locked step {f(min(r['locked_step_forces']), 1)} to {f(max(r['locked_step_forces']), 1)} N; singular matrix: "
                       f"{'none' if r['no_singular_matrix'] == 'pass' else 'REPORTED'}; {r['nodes']:,} nodes, {r['iterations']} iterations, {r['seconds']} s | {v} |")
        elif r["row"] == "J07 contact":
            p, q = r.get("preload_then_locked"), r.get("with_load")
            if p:
                text = (f"preload step: worst bolt {100 * (p['worst_bolt_rel_preload_step'] or 0):.4f} % off, interface {f((p['interface'] or {}).get('actual'), 1)} N of "
                        f"{f(p['preload_total'], 1)} N; locked step {f(min(p['locked_step_forces']), 1)} to {f(max(p['locked_step_forces']), 1)} N; singular matrix: "
                        f"{'none' if p['no_singular_matrix'] == 'pass' else 'REPORTED'}; {p['nodes']:,} nodes, {p['iterations']} iterations, {p['seconds']} s")
                if q:
                    forces = q.get("bolt_force_step2") or []
                    text += (f". With {LOAD[2] / 1000:g} kN along the axis and {LOAD[0] / 1000:g} kN across: {q['status']}, {q['balance']}, bolts "
                             f"{f(min(forces), 0) if forces else 'n/a'} to {f(max(forces), 0) if forces else 'n/a'} N, {q['iterations']} iterations, {q['seconds']} s")
            else:
                text = f"deck only: {r.get('bolts')} bolts, {r.get('contact_pairs')} contact pair, validator {(r.get('validate') or {}).get('status')}"
            out.append(f"| J07 contact (flanges keep their faces) | preload and load step solve, bolts within 1 %, interface carries the sum within 1 %, no singular matrix | {text} | {v} |")
        elif r["row"] == "J07 moved bolt":
            out.append(f"| J07 moved bolt (revised CAD) | every accepted bolt found again, 9 beam bolts | {r.get('accepted_after')} of {r.get('accepted_before')} attached "
                       f"({', '.join(str(i['old_tag']) + ' → ' + str(i['new_tag']) + ' ' + i['status'] for i in r.get('mapping') or []) or 'all kept'}), "
                       f"mesh: {r.get('bolts')} beam bolts, {r.get('bodies_left_out')} bodies left out, validator {r.get('validate')} | {v} |")
        elif r["row"] == "J07 instanced":
            ra = r.get("ring_area_delta_percent")
            out.append(f"| J07 instanced (large-assembly import, contact chosen) | 9 beams, 18 couplings, 34 bodies left out, 1 contact pair, deck valid | {r.get('bolts')} beams, "
                       f"{r.get('couplings')} couplings, {r.get('bodies_left_out')} bodies left out, {r.get('contact_pairs')} contact pair, validator "
                       f"{(r.get('validate') or {}).get('status')}; rings found by {', '.join(f'{k} x {n}' for k, n in (r.get('ends') or {}).items())}"
                       f"{f', meshed ring area {ra[0]:+.1f} to {ra[1]:+.1f} % of the exact ring' if ra else ''}, {r.get('dropped_faces')} element faces left out of a coupling; "
                       f"{(r.get('nodes') or 0):,} nodes, mesh in {r.get('mesh_seconds')} s | {v} |")
        elif r["row"] == "C01 contact":
            sv = r.get("solve") or {}
            out.append(f"| C01 contact (friction 0.2) | the deck solves | {r.get('contact_pairs')} contact pair, validator {(r.get('validate') or {}).get('status')}, "
                       f"solver {sv.get('status', 'not run')} ({sv.get('balance') or ''}; {r.get('nodes'):,} nodes, {sv.get('seconds')} s) | {v} |")
        else:
            reasons = ", ".join(f"{n} {k}" for k, n in (r.get("not_idealised_by_reason") or {}).items()) or "none"
            out.append(f"| {r['row']} ({r.get('bodies')} bodies, {r.get('groups')} groups, {r.get('joints')} joints) | reported only | mesh {r.get('mesh')} in {r.get('mesh_seconds')} s: "
                       f"{r.get('bolts')} beam bolts, {r.get('left_out_only')} only left out, {r.get('not_idealised')} not idealised ({reasons}), {r.get('bodies_left_out')} bodies left out; "
                       f"{(r.get('elements') or 0):,} elements, verdict {r.get('verdict')}, validator {(r.get('validate') or {}).get('status')} "
                       f"{(r.get('validate') or {}).get('failed') or ''} | {v} |")
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=REPO / "pilot-models" / "results" / "wave-d" / "connections")
    ap.add_argument("--models-dir", type=Path, default=REPO / "pilot-models" / "pilot-corpus")
    ap.add_argument("--no-pilot", action="store_true", help="corpus rows only")
    ap.add_argument("--no-solve", action="store_true", help="no CalculiX row (the solver rows then count as missed)")
    ap.add_argument("--only", help="comma-separated rows: j07, c01, or pilot model names")
    ap.add_argument("--pilot-timeout", type=float, default=3600.0, help="seconds for the mesh job of a pilot model")
    ap.add_argument("--gate", action="store_true", help="exit code 1 when a gated row misses")
    args = ap.parse_args(argv)
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    models_dir = args.models_dir.resolve()
    want = set(args.only.split(",")) if args.only else None
    do_solve = not args.no_solve and shutil.which("ccx") is not None
    svc = B.Service(out / "data")
    rows: list[dict[str, Any]] = []
    try:
        if want is None or "j07" in want:
            rows += j07_rows(svc, out, do_solve)
        if want is None or "c01" in want:
            rows.append(c01_row(svc, out, do_solve))
        for model in ([] if args.no_pilot else [m for m in PILOT if want is None or m in want]):
            path = models_dir / f"{model}.step"
            if not path.exists():
                rows.append({"row": model, "gated": False, "error": f"{path.name} not found: run tests/agentic/pilot/fetch_pilot_corpus.py"})
                continue
            try:
                rows.append(pilot_row(svc, model, path, out, args.pilot_timeout))
            except Exception as e:  # noqa: BLE001
                rows.append({"row": model, "gated": False, "error": f"{type(e).__name__}: {e}"[:400]})
            print(f"{model}: done", flush=True)
    finally:
        svc.close()
    for r in rows:
        r.pop("inp", None)
    result = {"benchmark": "connections", "commit": B.commit(), "ccx": shutil.which("ccx") is not None, "solved": do_solve,
              "gate": {"bolt_rel": BOLT_REL, "interface_rel": INTERFACE_REL}, "rows": rows,
              "pass": all(r.get("pass") for r in rows if r["gated"])}
    (out / "bench_connections.json").write_text(json.dumps(result, indent=1, ensure_ascii=False, default=str))
    text = table(rows)
    (out / "BENCH_CONNECTIONS.md").write_text(text)
    print(text)
    return 1 if args.gate and not result["pass"] else 0


if __name__ == "__main__":
    sys.exit(main())
