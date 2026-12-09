#!/usr/bin/env python3
"""Wave D benchmarks (docs/qa-audit/WAVE_D_PLAN.md section 6), one sub-command per gate.

    python3 tests/agentic/pilot/bench_wave_d.py mid --out <dir>                        # D-MID   (PR-D1, PR-D2)
    python3 tests/agentic/pilot/bench_wave_d.py mid --out <dir> pilot-models/pilot-corpus/fc_duct_*.step
    python3 tests/agentic/pilot/bench_wave_d.py shell --out <dir>                      # D-SHELL (PR-D3, PR-D4)
    python3 tests/agentic/pilot/bench_wave_d.py conn --out <dir>                       # D-CONN  (PR-D5, PR-D6)

Every job goes through the product's job manager (the FastAPI application in this process, its workers in child
processes, a data directory of its own under --out), as in bench_wave_b.py, whose helpers this file uses.

`mid` (gate D-MID; the rows PR-D1 builds are graded, the others say which PR brings them). Every part is imported
`--runs` times (6: an import has no deterministic switch, every run is graded alike). In each run the only step
taken is the one a user takes: every body is set to "Shell" (`body_methods` of the mesh settings). The topology
report and the project's Prep Recipe are then read. The truth is the manifest's `truth.midsurface`, which the corpus
generator writes in closed form from how the part is built; nothing of it comes from the kernel.

  extraction    J01, J02, J03: the recipe's `midsurface` step is "applied"; one stitched shell per body (the kernel
                reports a shell only when its faces are one connected, sewn shell and every free edge is one it
                expects); the free-edge count and the face count equal the truth; every face carries the truth's
                thickness to 1e-9; the area is within 1e-6 of the truth; every mid face names its origin faces, and
                they are faces of the body; all runs
  honesty       the same bodies report their walls (pairs with their faces and thickness), the faces without a
                partner, and a mass delta that equals the closed form to 1e-6 percent; the mid-surface is the same
                in every run (one digest)
  refusal       parts that are not thin walls are refused by the name of the reason and nothing is built: H03
                ("thick"), A05 and A06 ("no_wall_pair"); the recipe step says "failed" with that reason; no shell
                faces, no digest (no partial shell)
  general junctions   J04 (a step in thickness and a tapered wall) and J05 (a hopper: walls at 60 to 120 degrees, a
                round collar, two thicknesses), PR-D2: the same two rows. Their truth has one row per wall thickness
                (`walls`): every face carries the thickness of its row to 1e-9 (a tapered face the mean of its row),
                the faces and the area of every row equal the truth, and on J04 the thickness at every vertex of the
                tapered face equals the closed form of `taper` to 1e-6
  selections on the shell        PR-D3: not built

Files given on the command line (the sheet bodies of the pilot ducts) go through the same run once and are reported:
per body its class, the walls, whether a shell is offered and by which method ("square": walls at 90 degrees, PR-D1;
"general": PR-D2), the mass delta, or the reason of the refusal; a last line counts them over all files.

`shell` (gate D-SHELL; the rows PR-D3 builds are graded, the others say which PR brings them). J01, J02 and J03 are
meshed as shells 5 times with default settings and once deterministically, each run as a user makes it: import, every
body set to "Shell", a named selection on the held face and one on the loaded face, a mesh job.

  accuracy      the shell deck solved by CalculiX: deflection at the case's probes and von Mises stress at its gauge
                points within 2 % of the solid reference, all runs. The reference is the same part with the same
                named selections as swept C3D20R (C3D10 where it does not sweep) at two element sizes, and counts
                only when no reading changes by more than 0.5 % between them (decision D1). Load cases: SHELL_CASES
  mesh          at least 90 % quadrilaterals (counted in the deck), no inverted element, quality verdict PASS or WARN
  deck          `inp_validate` passes with its shell checks; CalculiX solves
  oracle        a plate strip as a shell cantilever within 1.5 % of beam theory (nu = 0; B01, which has a slot and
                a hole, is reported)
  thickness     J04 (PR-D2), a plate 2 thick, then 4 thick, then tapered from 4 to 2: the deck has one plain section
                per constant wall with the manifest's thickness and area, and every node of the tapered face carries on
                its *NODAL THICKNESS card the closed form's thickness at its abscissa to 1e-6; the plate held at one
                end and loaded at the other, either way round, deflects within 2 % of the closed form (the beam
                integral of the solid's own outline, nu = 0). One run with default settings and one deterministic
                run. Held at the end of the taper CalculiX 2.21 prints a wrong total reaction (J04_REACTION_NOT_READ)
  shell to solid (J06)   PR-D4: J06, a 3 mm plate welded to a solid frame and carrying a solid boss, with the plate a
                shell (its edge tied to the frame, its top side to the boss) and the rest solids: mesh and deck as
                above, every interface of the shell tied, every tie continuous (the tie oracle of ccx_check), and the
                probes and gauges within 2 % of the all-solid reference (the three boxes as a structured C3D20R mesh at
                two sizes, converged within 0.5 %). 5 runs with default settings and one deterministic run

`--ducts <files>` (reported, PR-D4): each pilot duct meshed as it is and with every body the import offers as a shell
set to "Shell" (frames and flanges stay solids), each deck through inp_validate and the pilot's quick CalculiX check.

`--control` adds the open box of the accuracy row at two wall thicknesses (reported); `--write-reference <file>`
writes the cases and the converged references (the fixture of services/mesher/tests/test_wd3_shell_deck.py).

`conn` runs D-CONN: the recognition rows (PR-D5, `bench_fasteners.py`) and then the deck rows of the connection manager
(PR-D6, `bench_connections.py`: bolts in the deck, preload and load step in CalculiX with the flanges in contact,
replay on revised CAD), each with the arguments it knows (`--out`, `--no-pilot`, `--only`, `--gate`, `--models-dir`;
`--no-solve` for the deck rows).
Exit status: 0 every gated row passes, 1 a gated row fails, 2 usage, 3 not built yet.
"""
from __future__ import annotations

import argparse
import collections
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import bench_wave_b as B  # noqa: E402  (Service, manifest, commit, NotBuilt)

CORPUS = B.CORPUS
ROOT = B.ROOT
# D-MID: the parts whose mid-surface must come out as the manifest says, and the parts that must be refused
MID_PARTS = ["J01", "J02", "J03", "J04", "J05"]
MID_REFUSED = {"H03": "thick", "A05": "no_wall_pair", "A06": "no_wall_pair"}
MID_NOT_BUILT = {"selections": "named selections carried to the shell (PR-D3)"}
THICKNESS_TOL = 1e-9
FIELD_TOL = 1e-6           # the thickness of a tapered wall at a vertex, against its closed form
AREA_REL = 1e-6
MASS_DELTA_ABS = 1e-6      # percent


def choose_shell(svc: B.Service, pid: str, topo: dict[str, Any]) -> dict[str, Any]:
    """The one user step: every body set to "Shell". Returns the project's Prep Recipe step that records it."""
    s = svc.client.get(f"/api/projects/{pid}/mesh-settings").json()
    s["body_methods"] = [{"id": "shell", "method": "shell", "bodies": [{"dim": 3, "tag": b["tag"]} for b in topo["bodies"]]}]
    r = svc.client.put(f"/api/projects/{pid}/mesh-settings", json=s)
    if r.status_code >= 400:
        return {"error": r.text[:300]}
    steps = svc.client.get(f"/api/projects/{pid}/geometry/recipe").json()["steps"]
    return next((x for x in steps if x["kind"] == "midsurface"), {"error": "the recipe has no midsurface step"})


def body_facts(b: dict[str, Any]) -> dict[str, Any]:
    """What the report says of one body's walls and mid-surface, as the tables below print it."""
    w = b.get("thin_wall") or {}
    shell = w.get("shell") or {}
    return {"body": b["tag"], "name": b.get("name"), "class": w.get("class"), "analysed": bool(w.get("analysed")), "summary": w.get("summary"),
            "walls": [{"thickness": x["thickness"], "pairs": x["pairs"]} for x in w.get("walls") or []],
            "pairs": len(w.get("pairs") or []), "unpaired_faces": len(w.get("unpaired_faces") or []),
            "offered": bool(shell.get("offered")), "method": shell.get("method"), "faces": shell.get("face_count"), "free_edges": shell.get("free_edges"),
            "junction_edges": shell.get("junction_edges"), "area": shell.get("area"), "mass_delta_percent": shell.get("mass_delta_percent"),
            "thickness_table": shell.get("thickness_table"),
            "digest": shell.get("digest"), "reason": (shell.get("reason") or {}).get("code"), "reason_text": (shell.get("reason") or {}).get("text")}


def taper_thickness(taper: dict[str, Any], x: float) -> float:
    """The closed form of J04's tapered wall: its thickness at the point of its mid-plane with abscissa x."""
    import math

    return 2.0 * (taper["apex_x"] - x) * math.tan(taper["half_angle"]) / math.cos(taper["half_angle"])


def grade_walls(shell: dict[str, Any], pairs: list[dict[str, Any]], t: dict[str, Any]) -> dict[str, bool]:
    """A body whose truth has one row per wall thickness (`walls`): the checks that stand for "thickness per face" and
    for the walls of the honesty row."""
    faces = shell.get("faces") or []
    rows = t["walls"]
    got: list[list[dict[str, Any]]] = [[] for _ in rows]
    stray = 0
    for f in faces:
        k = next((k for k, row in enumerate(rows) if bool(row.get("tapered")) == ("thickness_field" in f)
                  and abs(f["thickness"] - row["thickness"]) <= THICKNESS_TOL), None)
        if k is None:
            stray += 1
        else:
            got[k].append(f)
    table = shell.get("thickness_table") or []
    out = {"thickness per face": bool(faces) and stray == 0 and all(len(g) == row["faces"] for g, row in zip(got, rows)),
           "area per thickness": all(abs(sum(f["area"] for f in g) - row["area"]) <= AREA_REL * row["area"] for g, row in zip(got, rows)),
           "thickness table": len(table) == len(rows) and shell.get("thickness") is None
           and all(abs(x["thickness"] - row["thickness"]) <= THICKNESS_TOL and x["faces"] == row["faces"] and bool(x.get("tapered")) == bool(row.get("tapered"))
                   for x, row in zip(table, rows))}
    taper = t.get("taper")
    if taper:
        fields = [f["thickness_field"] for f in faces if "thickness_field" in f]
        row = next(r for r in rows if r.get("tapered"))
        out["thickness field"] = bool(fields) and all(
            abs(v["thickness"] - taper_thickness(taper, v["point"][0])) <= FIELD_TOL for fd in fields for v in fd["vertices"]) and all(
            abs(fd["min"] - row["min"]) <= FIELD_TOL and abs(fd["max"] - row["max"]) <= FIELD_TOL and len(fd["vertices"]) >= 3 for fd in fields)
    constant = [row["thickness"] for row in rows if not row.get("tapered")]
    lo = min([row["min"] for row in rows if row.get("tapered")] + constant)
    hi = max([row["max"] for row in rows if row.get("tapered")] + constant)
    out["walls"] = bool(pairs) and all(len(p["faces"]) == 2 and (any(abs(p["thickness"] - c) <= THICKNESS_TOL for c in constant)
                                                               or (p["spread"] > 0 and lo <= p["thickness"] <= hi)) for p in pairs)
    return out


def mid_run(svc: B.Service, path: Path, timeout: float) -> dict[str, Any]:
    """One import of the file with every body set to "Shell": the job, the bodies' wall entries, the recipe step."""
    res = svc.import_file(path, timeout)
    run: dict[str, Any] = {"job": res["job"]["status"], "seconds": round(res["seconds"], 3)}
    try:
        topo = res["topology"]
        if topo is None:
            run["why"] = str(res["job"].get("error") or "")[:300]
            return run
        run["wall_seconds"] = (topo.get("stats", {}).get("stage_seconds") or {}).get("thin_wall")
        run["summary"] = topo.get("thin_wall")
        run["bodies"] = topo["bodies"]
        run["step"] = choose_shell(svc, res["pid"], topo)
        return run
    finally:
        svc.drop(res["pid"])


def grade_extraction(run: dict[str, Any], truth: dict[str, Any]) -> dict[str, Any]:
    """The extraction and honesty rows of one run against `truth.midsurface` (one entry per body, in file order)."""
    why: list[str] = []
    bodies = run.get("bodies") or []
    step = run.get("step") or {}
    outcome = step.get("outcome") or {}
    if run["job"] != "succeeded" or len(bodies) != len(truth["bodies"]):
        return {"extraction": False, "honesty": False, "why": [run.get("why") or f"{len(bodies)} bodies, the truth has {len(truth['bodies'])}"]}
    extraction = outcome.get("status") == "applied"
    if not extraction:
        why.append(f"recipe step {outcome.get('status')}: {outcome.get('message') or step.get('error')}")
    honesty = True
    for b, t in zip(bodies, truth["bodies"]):
        w = b.get("thin_wall") or {}
        shell = w.get("shell") or {}
        faces = shell.get("faces") or []
        several = grade_walls(shell, w.get("pairs") or [], t) if t.get("walls") else None
        checks = {
            "class": w.get("class") == t["class"],
            "one stitched shell": shell.get("status") == "shell" and bool(shell.get("offered")),
            "free edges": shell.get("free_edges") == t["free_edges"],
            "faces": shell.get("face_count") == t["faces"] == len(faces),
            "thickness per face": several is None and bool(faces) and all(abs(f["thickness"] - t["thickness"]) <= THICKNESS_TOL for f in faces),
            "area": shell.get("area") is not None and abs(shell["area"] - t["area"]) <= AREA_REL * t["area"],
            "origin faces": bool(faces) and all(len(f["origin_faces"]) >= 2 and set(f["origin_faces"]) <= set(b["face_tags"]) for f in faces),
        }
        if several is not None:
            checks.update({k: v for k, v in several.items() if k != "walls"})
        extraction = extraction and all(checks.values())
        honest = {
            "walls": several["walls"] if several is not None else
            bool(w.get("pairs")) and all(len(p["faces"]) == 2 and abs(p["thickness"] - t["thickness"]) <= THICKNESS_TOL for p in w["pairs"]),
            "faces without a partner": isinstance(w.get("unpaired_faces"), list) and isinstance(w.get("edge_faces"), list) and bool(w.get("entities_listed")),
            "mass delta": shell.get("mass_delta_percent") is not None and abs(shell["mass_delta_percent"] - t["mass_delta_percent"]) <= MASS_DELTA_ABS,
            "shell volume": shell.get("shell_volume") is not None and abs(shell["shell_volume"] - t["shell_volume"]) <= AREA_REL * t["shell_volume"],
        }
        honesty = honesty and all(honest.values())
        why += [f"body {b['tag']}: {k}" for k, ok in {**checks, **honest}.items() if not ok]
    return {"extraction": extraction, "honesty": honesty, "why": why}


def grade_refusal(run: dict[str, Any], code: str) -> dict[str, Any]:
    """A part that is not a thin wall: every body refused by the name of the reason, nothing built, the step failed."""
    why: list[str] = []
    bodies = run.get("bodies") or []
    outcome = (run.get("step") or {}).get("outcome") or {}
    if run["job"] != "succeeded" or not bodies:
        return {"refusal": False, "why": [run.get("why") or "no bodies"]}
    for b in bodies:
        shell = (b.get("thin_wall") or {}).get("shell") or {}
        reason = shell.get("reason") or {}
        if shell.get("offered") or shell.get("status") != "refused" or reason.get("code") != code or not reason.get("text"):
            why.append(f"body {b['tag']}: {shell.get('status')} / {reason.get('code')}, expected a refusal named {code}")
        if shell.get("faces") or shell.get("face_count") or shell.get("digest"):
            why.append(f"body {b['tag']}: a partial shell is in the report")
    if outcome.get("status") != "failed" or not outcome.get("message"):
        why.append(f"recipe step {outcome.get('status')}: {outcome.get('message')!r}, expected failed with the reason")
    return {"refusal": not why, "why": why}


def mid_bench(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="bench_wave_d.py mid")
    ap.add_argument("files", nargs="*", type=Path, help="further CAD files (the pilot ducts): reported, not gated")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--only", default="", help="comma-separated corpus ids")
    ap.add_argument("--no-corpus", action="store_true", help="only the files given on the command line")
    ap.add_argument("--runs", type=int, default=6, help="imports per gated part")
    ap.add_argument("--timeout", type=float, default=600.0)
    a = ap.parse_args(argv)
    a.out.mkdir(parents=True, exist_ok=True)
    only = {x for x in a.only.split(",") if x}
    files = [f.resolve() for f in a.files]
    geoms = {g["id"]: g for g in B.manifest()["geometries"]}
    svc = B.Service(a.out.resolve() / "data")
    parts: list[dict[str, Any]] = []
    reported: list[dict[str, Any]] = []
    try:
        for gid in ([] if a.no_corpus else MID_PARTS + list(MID_REFUSED)):
            if only and gid not in only:
                continue
            g = geoms[gid]
            path = CORPUS / g["files"]["step"]["path"]
            part: dict[str, Any] = {"part": gid, "kind": "refusal" if gid in MID_REFUSED else "extraction", "runs": []}
            for _ in range(max(1, a.runs)):
                run = mid_run(svc, path, a.timeout)
                grade = grade_refusal(run, MID_REFUSED[gid]) if gid in MID_REFUSED else grade_extraction(run, g["truth"]["midsurface"])
                part["runs"].append({"job": run["job"], "seconds": run["seconds"], "wall_seconds": run.get("wall_seconds"),
                                     "bodies": [body_facts(b) for b in run.get("bodies") or []],
                                     "step": {k: (run.get("step") or {}).get(k) for k in ("outcome", "walls", "error")}, **grade})
            rows = [k for k in ("extraction", "honesty", "refusal") if k in part["runs"][0]]
            part["gates"] = {k: all(r[k] for r in part["runs"]) for k in rows}
            if gid not in MID_REFUSED:
                digests = {tuple(b["digest"] for b in r["bodies"]) for r in part["runs"]}
                part["gates"]["same in every run"] = len(digests) == 1 and all(d is not None for d in next(iter(digests)))
            parts.append(part)
            first = part["runs"][0]
            for b in first["bodies"]:
                print(f"{gid:6s} body {b['body']}: {b['summary']}; "
                      + (f"shell {b['faces']} faces, {b['free_edges']} free edges, {b['junction_edges']} junction edges, area {b['area']:.9g}, "
                         f"mass delta {b['mass_delta_percent']:+.4f} %" if b["offered"] else f"refused: {b['reason']} ({b['reason_text']})"), flush=True)
            failed_runs = [i for i, r in enumerate(part["runs"]) if not all(r[k] for k in rows)]
            print(f"{gid:6s} {part['gates']} in {len(part['runs']) - len(failed_runs)} of {len(part['runs'])} runs"
                  + (f"; first failure: {part['runs'][failed_runs[0]]['why'][:3]}" if failed_runs else "")
                  + f"; import {first['seconds']} s, walls {first['wall_seconds']} s", flush=True)
        for path in files:
            run = mid_run(svc, path, a.timeout)
            facts = [body_facts(b) for b in run.get("bodies") or []]
            sheets = [b for b in facts if b["class"] == "sheet"]
            row = {"file": str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path), "job": run["job"], "seconds": run["seconds"],
                   "wall_seconds": run.get("wall_seconds"), "summary": run.get("summary"), "bodies": facts,
                   "sheet_bodies": len(sheets), "shells": sum(1 for b in sheets if b["offered"]),
                   "refused": dict(collections.Counter(b["reason"] for b in sheets if not b["offered"])),
                   "step": (run.get("step") or {}).get("outcome")}
            reported.append(row)
            print(f"{path.stem:40s} {run['job']}: {len(facts)} bodies, {len(sheets)} sheet, {row['shells']} shells offered, refused {row['refused']}; "
                  f"import {run['seconds']} s, walls {run.get('wall_seconds')} s", flush=True)
            for b in sheets:
                print(f"    body {b['body']} {b['summary']}: "
                      + (f"shell ({b['method']}), {b['faces']} faces, {b['free_edges']} free edges, mass delta {b['mass_delta_percent']:+.3f} %"
                         if b["offered"] else f"refused: {b['reason_text']}"), flush=True)
    finally:
        svc.close()
    totals = None
    if reported:
        sheets = [b for r in reported for b in r["bodies"] if b["class"] == "sheet"]
        totals = {"files": len(reported), "imported": sum(1 for r in reported if r["job"] == "succeeded"),
                  "bodies": sum(len(r["bodies"]) for r in reported), "sheet_bodies": len(sheets),
                  "shells": sum(1 for b in sheets if b["offered"]),
                  "by_method": dict(collections.Counter(b["method"] for b in sheets if b["offered"])),
                  "refused": dict(collections.Counter(b["reason"] for b in sheets if not b["offered"]))}
        print(f"reported files: {totals['imported']} of {totals['files']} imported, {totals['bodies']} bodies, {totals['sheet_bodies']} sheet bodies, "
              f"{totals['shells']} shells offered {totals['by_method']}, refused {totals['refused']}", flush=True)
    failed = [p["part"] for p in parts if not all(p["gates"].values())]
    out = {"benchmark": "wave-d mid", "commit": B.commit(), "runs_per_part": a.runs,
           "gate": {"parts": len(parts), "failed": failed, "not_built": MID_NOT_BUILT},
           "parts": parts, "reported": reported, "reported_totals": totals}
    (a.out / "bench_wave_d_mid.json").write_text(json.dumps(out, indent=1, default=str) + "\n")
    print(f"mid: {len(parts) - len(failed)} of {len(parts)} gated parts pass the D-MID rows built so far"
          + (f" (failed: {', '.join(failed)})" if failed else "") + f"; not built yet: {', '.join(MID_NOT_BUILT)}; {a.out / 'bench_wave_d_mid.json'}")
    return 1 if failed else 0


# ---- D-SHELL (PR-D3; the thickness row on J04 since PR-D2; the shell-to-solid row comes with PR-D4) --------------------
SHELL_PARTS = ["J01", "J02", "J03"]
SHELL_NOT_BUILT: dict[str, str] = {}
ACCURACY_REL = 0.02        # shell against the solid reference, every probe and gauge (decision D1)
REFERENCE_REL = 0.005      # the solid reference at two sizes: converged when every reading changes by no more
QUAD_MIN = 0.90
ORACLE_REL = 0.015
FINER_FINENESS = 0.85      # the reported finer shell: about half the default element size (the default fineness is 0.5)
STRIP = (100.0, 20.0, 2.0)                # the oracle's cantilever: length, width, thickness
STEEL_NU0 = {"E": 210000.0, "nu": 0.0, "density": 7.85e-9}


def _loc(point: list[float], normal: list[float]) -> dict[str, Any]:
    return {"dim": 2, "point": point, "normal": normal}


# The load cases of decision D1 (WAVE_D_PLAN.md): steel, linear static, a face held, a face load, deflection at named
# probes on the surface of the solid, von Mises stress at gauge points at least three wall thicknesses from every
# junction, hole and support. The same named selections go into the solid job and the shell job: on the shell they are
# carried to the mid-surface (a wall face becomes the mid face, a rim becomes its edge).
#   J01  the enclosure is held by the top face of its flange (bolted down on it); 100 N on the floor, outwards
#   J02  the bracket is held by the end of its base (a cantilever bracket); 300 N on the upright, towards the base
#   J03  the tube is held at its open end; 1,000 N across the axis on the end plate
SHELL_CASES: dict[str, dict[str, Any]] = {
    "J01": {"fixed": ["lip_top"], "load": ["floor_outside"], "force": [0.0, 0.0, -100.0], "reference_sizes": [2.0, 1.5],
            "probes": {"floor_centre": [70, 40, 0], "floor_far": [100, 20, 0], "wall_mid": [60, 80, 20]},
            "gauges": {"floor": [[85, 40, 0], 4.0], "floor_side": [[70, 60, 0], 4.0], "wall": [[30, 0, 20], 4.0]}},
    "J02": {"fixed": ["base_end"], "load": ["upright_outside"], "force": [-300.0, 0.0, 0.0], "reference_sizes": [3.0, 2.0],
            "probes": {"upright_top": [100, 30, 78], "upright_side": [100, 5, 60]},
            "gauges": {"base": [[30, 30, 0], 5.0], "upright": [[100, 30, 30], 5.0]}},
    "J03": {"fixed": ["open_end"], "load": ["plate_outside"], "force": [1000.0, 0.0, 0.0], "reference_sizes": [6.0, 4.0],
            "probes": {"plate_centre": [0, 0, 0], "wall_mid": [0, -51, 100]},
            "gauges": {"wall_tension": [[51, 0, 100], 6.0], "wall_side": [[0, -51, 100], 6.0]}},
}
# the control of the accuracy row (reported): an open box 120 x 80 x 40 held by its rim, 100 N on the floor, as a shell
# and as a solid for two wall thicknesses. What a mid-surface leaves out at a junction is the size of the joint (spans
# are measured between mid-surfaces), so the difference to the solid goes with wall thickness over span.
CONTROL_BOX = (120.0, 80.0, 40.0)
CONTROL_WALLS = (1.5, 0.75)

_MAKE_STEP = """
import sys, gmsh
kind, path = sys.argv[1], sys.argv[2]
v = [float(x) for x in sys.argv[3:]]
gmsh.initialize(); gmsh.option.setNumber("General.Terminal", 0)
occ = gmsh.model.occ
if kind == "strip":
    occ.addBox(0, 0, 0, v[0], v[1], v[2])
else:
    x, y, z, t = v
    occ.cut([(3, occ.addBox(0, 0, 0, x, y, z))], [(3, occ.addBox(t, t, t, x - 2 * t, y - 2 * t, z))])
occ.synchronize(); gmsh.write(path); gmsh.finalize()
"""


def make_step(kind: str, path: Path, *values: float) -> Path:
    """A STEP file written by gmsh in a process of its own (kind "strip": a box; "box": an open box with wall t)."""
    import subprocess

    path.parent.mkdir(parents=True, exist_ok=True)
    p = subprocess.run([sys.executable, "-c", _MAKE_STEP, kind, str(path), *map(str, values)], capture_output=True, text=True)
    if p.returncode or not path.exists():
        raise RuntimeError(f"gmsh did not write {path.name}: {p.stderr[-300:]}")
    return path


def face_tags(svc: B.Service, pid: str, topo: dict[str, Any], locators: dict[str, dict[str, Any]]) -> dict[str, int]:
    """Face tags of the import at the locators, by the audit's locator rule on the viewport tessellation."""
    _, common, _, _ = B.oracles()
    from oracles import locate

    tess = common.read_m0b(svc.client.get(f"/api/projects/{pid}/geometry/tessellation").content)
    g = locate.Geometry(topo, tess)
    out = {}
    for name, loc in locators.items():
        tag, info = g.resolve(loc)
        if tag is None:
            raise RuntimeError(f"locator {name}: {info.get('error')}")
        out[name] = tag
    return out


def case_settings(case: dict[str, Any], tags: dict[str, int], shell_bodies: list[int] | None) -> dict[str, Any]:
    """The mesh settings of a case: the named selections "fixed" and "load", and "Shell" on the bodies given."""
    st: dict[str, Any] = {"named_selections": [{"id": f"sel_{k}", "name": k, "entities": [{"dim": 2, "tag": tags[n]} for n in case[k]]}
                                               for k in ("fixed", "load")]}
    if shell_bodies:
        st["body_methods"] = [{"id": "shell", "method": "shell", "bodies": [{"dim": 3, "tag": b} for b in shell_bodies]}]
    return st


def case_solve(inp: Path, case: dict[str, Any], workdir: Path, material: dict[str, float] | None = None,
               reference: dict[str, float] | None = None) -> dict[str, Any]:
    """CalculiX on a deck of the case (solid or shell): {status, checks that failed, values: every probe and gauge}."""
    ccx_check, _, _, _ = B.oracles()
    spec: dict[str, Any] = {"inp": str(inp), "fixed": {"surface": "fixed"}, "load": {"on": {"surface": "load"}, "force": case["force"]},
                            "probes": [{"name": k, "point": p} for k, p in case["probes"].items()],
                            "gauges": [{"name": k, "point": p, "radius": r} for k, (p, r) in case["gauges"].items()],
                            "workdir": str(workdir), "expect": {"max_displacement": 1e6}, "timeout_s": 900}
    if material:
        spec["material"] = material
    if reference:
        spec["reference"] = {"probes": {k: reference[k] for k in case["probes"]}, "gauges": {k: reference[k] for k in case["gauges"]}, "rel": ACCURACY_REL}
    try:
        rep = ccx_check.run(spec)
    except Exception as e:                                   # a selection that is not in the deck, a deck ccx_check cannot load
        return {"status": "error", "failed": [f"{type(e).__name__}: {e}"[:300]], "values": {}}
    values = {**{k: v["u"] for k, v in (rep.extra.get("probes") or {}).items()}, **{k: v["mises"] for k, v in (rep.extra.get("gauges") or {}).items()}}
    return {"status": rep.status, "failed": [c["name"] for c in rep.checks if c["status"] == "fail"], "values": values,
            "solved": any(c["name"] == "solver_accepted" and c["status"] == "pass" for c in rep.checks)}


def solid_reference(svc: B.Service, pid: str, case: dict[str, Any], tags: dict[str, int], out: Path, timeout: float) -> dict[str, Any]:
    """The solid reference of decision D1: the part as swept C3D20R (C3D10 where it does not sweep) at the case's two
    element sizes; converged when no reading changes by more than REFERENCE_REL from the coarser to the finer."""
    ref: dict[str, Any] = {"meshes": [], "converged": False, "values": None}
    for kind in ("hexahedral", "tetrahedral"):
        meshes = []
        for h in case["reference_sizes"]:
            res = B.mesh_job(svc, pid, {"element_type": kind, "element_order": 2, "size_mode": "manual", "max_size": h}, out / f"{kind}_{h:g}",
                             timeout=timeout, **case_settings(case, tags, None))
            if res["status"] != "succeeded":
                meshes.append({"size": h, "job": res["status"], "why": res["error"][:200]})
                break
            s = res["summary"]
            swept = set(s["element_counts"]) == {"C3D20R"} and not s.get("ties")
            if kind == "hexahedral" and not swept:
                meshes.append({"size": h, "job": "not swept", "element_counts": s["element_counts"]})
                break
            sol = case_solve(res["inp"], case, out / f"{kind}_{h:g}" / "ccx")
            meshes.append({"size": h, "job": res["status"], "element_counts": s["element_counts"], "nodes": s["num_nodes"],
                           "seconds": round(res["seconds"], 1), "ccx": sol["status"], "failed": sol["failed"], "values": sol["values"]})
            if sol["status"] != "pass":
                break
        ref["meshes"] += [{"elements": kind, **m} for m in meshes]
        if len(meshes) == len(case["reference_sizes"]) and all(m.get("ccx") == "pass" for m in meshes):
            coarse, fine = meshes[-2]["values"], meshes[-1]["values"]
            change = {k: coarse[k] / fine[k] - 1.0 for k in fine}
            ref.update(values=fine, change=change, elements=kind, converged=all(abs(v) <= REFERENCE_REL for v in change.values()))
            return ref
    return ref


def shell_run(svc: B.Service, path: Path, case: dict[str, Any], locators: dict[str, Any], reference: dict[str, float] | None, out: Path,
              gs: dict[str, Any], timeout: float, material: dict[str, float] | None = None) -> dict[str, Any]:
    """One run as a user makes it: import, every body set to "Shell" (or the bodies of the case's "shell" locators: the
    others stay solids, PR-D4), the two named selections, a mesh job. Graded on the rows of D-SHELL: mesh, deck and,
    with a reference, accuracy. A mixed model's deck counts only when every interface of a shell is tied and every
    tie is continuous (the tie oracle of ccx_check)."""
    _, _, _, inp_validate = B.oracles()
    imp = svc.import_file(path, timeout)
    run: dict[str, Any] = {"import": imp["job"]["status"], "mesh": False, "deck": False, "accuracy": None if reference is None else False, "why": []}
    try:
        topo = imp["topology"]
        if topo is None:
            run["why"].append(f"import: {str(imp['job'].get('error'))[:200]}")
            return run
        named = case["fixed"] + case["load"] + list(case.get("shell") or [])
        tags = face_tags(svc, imp["pid"], topo, {n: locators[n] for n in named})
        shells = [tags[n] for n in case["shell"]] if case.get("shell") else [b["tag"] for b in topo["bodies"]]
        res = B.mesh_job(svc, imp["pid"], gs, out, timeout=timeout, **case_settings(case, tags, shells))
        run.update(job=res["status"], seconds=round(res["seconds"], 2))
        if res["status"] != "succeeded":
            run["why"].append(f"mesh job: {res['error'][:200]}")
            return run
        s = res["summary"]
        sh = s.get("shell") or {}
        run.update(element_counts=s["element_counts"], nodes=s["num_nodes"], verdict=(s.get("gates") or {}).get("verdict"), warnings=s["warnings"],
                   quad_fraction=sh.get("quad_fraction"), face_rules=sh.get("face_rules"), normals=sh.get("normals"),
                   interfaces=[{k: r.get(k) for k in ("shell_name", "other_name", "kind", "tied", "tie", "reason")} for r in sh.get("interfaces") or []],
                   selections=sh.get("selections"), stage_seconds=sh.get("seconds"),
                   mass_delta_percent=[b.get("mass_delta_percent") for b in sh.get("bodies") or []],
                   sha256=__import__("hashlib").sha256(res["inp"].read_bytes()).hexdigest())
        if not sh:
            run["why"].append("the job did not mesh the body as a shell: " + "; ".join(s["warnings"])[:300])
            return run
        val = inp_validate.validate({"inp": str(res["inp"]), "summary": s, "expect": {"min_quad_fraction": QUAD_MIN}})
        failed = [c["name"] for c in val.checks if c["status"] == "fail"]
        stats = (val.extra.get("stats") or {}).get("shell") or {}
        run["deck_stats"] = stats
        run["mesh"] = (stats.get("quad_fraction", 0.0) >= QUAD_MIN and "shell_elements_not_inverted" not in failed
                       and str(run["verdict"]).upper() in ("PASS", "WARN"))
        if not run["mesh"]:
            run["why"].append(f"mesh: quad fraction {stats.get('quad_fraction')}, verdict {run['verdict']}, {failed}")
        sol = case_solve(res["inp"], case, out / "ccx", material, reference)
        run.update(ccx=sol["status"], values=sol["values"])
        solved = bool(sol.get("solved")) and not [f for f in sol["failed"] if not f.startswith(("probe[", "gauge["))]
        untied = [r for r in sh.get("interfaces") or [] if not r.get("tied")]
        run["deck"] = val.status == "pass" and solved and not untied
        if not run["deck"]:
            run["why"].append(f"deck: inp_validate {failed or val.status}; CalculiX {sol['failed'] or sol['status']}"
                              + (f"; not tied: {[(r['shell_name'], r['other_name'], r['kind']) for r in untied]}" if untied else ""))
        if reference is not None and sol["values"]:
            run["error"] = {k: sol["values"][k] / reference[k] - 1.0 for k in reference if k in sol["values"]}
            run["accuracy"] = len(run["error"]) == len(reference) and all(abs(v) <= ACCURACY_REL for v in run["error"].values())
            if not run["accuracy"]:
                worst = max(run["error"], key=lambda k: abs(run["error"][k])) if run["error"] else None
                run["why"].append(f"accuracy: {worst} {100.0 * run['error'][worst]:+.2f} %" if worst else "accuracy: nothing read")
        return run
    finally:
        svc.drop(imp["pid"])


# ---- shell to solid (PR-D4) ------------------------------------------------------------------------------------------
# J06: the plate a shell, the frame and the boss solids; held at the back of the frame, 100 N down on the boss. The
# reference is the all-solid part as a structured C3D20R mesh of its three boxes (decision D1: swept C3D20R, proven
# converged): "reference_sizes" are (in-plane element size, layers across the plate). Probes on the solid's surfaces
# (the shell's deck is read in 3D, OUTPUT=3D), gauges 13 plate thicknesses from the frame and 9 from the boss.
MIXED_CASES: dict[str, dict[str, Any]] = {
    "J06": {"shell": ["plate"], "fixed": ["frame_back"], "load": ["boss_top"], "force": [0.0, 0.0, -100.0],
            "reference_sizes": [[2.0, 2], [1.5, 2]],
            "probes": {"tip": [160, 30, 3], "plate_mid": [80, 30, 0], "boss_top": [120, 30, 18]},
            "gauges": {"plate_top": [[40, 30, 3], 4.0], "plate_under": [[80, 30, 0], 4.0]}},
}
# C3D20R node order as offsets on the lattice of corner and mid-side points; element faces S1..S6 by (axis, side)
_HEX20 = [(0, 0, 0), (2, 0, 0), (2, 2, 0), (0, 2, 0), (0, 0, 2), (2, 0, 2), (2, 2, 2), (0, 2, 2), (1, 0, 0), (2, 1, 0), (1, 2, 0), (0, 1, 0),
          (1, 0, 2), (2, 1, 2), (1, 2, 2), (0, 1, 2), (0, 0, 1), (2, 0, 1), (2, 2, 1), (0, 2, 1)]
_HEX_FACE = {(2, -1): 1, (2, 1): 2, (1, -1): 3, (0, 1): 4, (1, 1): 5, (0, -1): 6}


def structured_deck(path: Path, boxes: list[tuple[float, ...]], h: float, layers: dict[tuple[int, float, float], int],
                    surfaces: dict[str, tuple[int, float, int]]) -> dict[str, int]:
    """A conformal C3D20R deck of a union of axis-aligned boxes (x, y, z, dx, dy, dz): one lattice through every box
    side, steps of at most h (an interval in `layers`, (axis, from, to), gets that many), a cell kept where its centre
    is inside a box. surfaces: name -> (axis, value, side): the element faces on that plane on the side -1 (low) or +1
    (high) of their element. Returns {"elements", "nodes"}."""
    import math

    lines = []
    for ax in range(3):
        v = sorted({b[ax] for b in boxes} | {b[ax] + b[ax + 3] for b in boxes})
        pts = [v[0]]
        for lo, hi in zip(v, v[1:]):
            n = layers.get((ax, lo, hi)) or max(1, math.ceil((hi - lo) / h - 1e-9))
            pts += [lo + (hi - lo) * (i + 1) / n for i in range(n)]
        full = [pts[0]]
        for a, b in zip(pts, pts[1:]):
            full += [(a + b) / 2, b]
        lines.append(full)
    cells = [(i, j, k) for i in range(0, len(lines[0]) - 2, 2) for j in range(0, len(lines[1]) - 2, 2) for k in range(0, len(lines[2]) - 2, 2)
             if any(all(b[a] <= lines[a][(i, j, k)[a] + 1] <= b[a] + b[a + 3] for a in range(3)) for b in boxes)]
    used: dict[tuple[int, int, int], int] = {}
    conn = []
    for i, j, k in cells:
        conn.append([used.setdefault((i + di, j + dj, k + dk), len(used) + 1) for di, dj, dk in _HEX20])
    with open(path, "w") as f:
        f.write("*HEADING\nStructured C3D20R reference (tests/agentic/pilot/bench_wave_d.py)\n*NODE, NSET=NALL\n")
        for (i, j, k), n in sorted(used.items(), key=lambda kv: kv[1]):
            f.write(f"{n}, {lines[0][i]:.12g}, {lines[1][j]:.12g}, {lines[2][k]:.12g}\n")
        f.write("*ELEMENT, TYPE=C3D20R, ELSET=EALL\n")
        for e, row in enumerate(conn, start=1):
            f.write(f"{e}, " + ", ".join(map(str, row[:15])) + ",\n" + ", ".join(map(str, row[15:])) + "\n")
        for name, (ax, value, side) in surfaces.items():
            f.write(f"*SURFACE, NAME={name.upper()}, TYPE=ELEMENT\n")
            for e, c in enumerate(cells, start=1):
                if abs(lines[ax][c[ax] + (2 if side > 0 else 0)] - value) < 1e-9:
                    f.write(f"{e}, S{_HEX_FACE[(ax, side)]}\n")
    return {"elements": len(cells), "nodes": len(used)}


def j06_boxes() -> list[tuple[float, ...]]:
    sys.path.insert(0, str(CORPUS))
    import generate_corpus as G                       # the boxes the corpus part is built from

    return [G.J06_FRAME, G.J06_PLATE, G.J06_BOSS]


def mixed_reference(gid: str, case: dict[str, Any], out: Path) -> dict[str, Any]:
    """The all-solid reference of a mixed case: the structured C3D20R deck at the case's two sizes, solved by
    ccx_check with the same selections; converged when no reading changes by more than REFERENCE_REL."""
    boxes = j06_boxes()
    frame, _, boss = boxes
    surfaces = {"fixed": (0, frame[0], -1), "load": (2, boss[2] + boss[5], 1)}
    ref: dict[str, Any] = {"elements": "C3D20R (structured)", "meshes": [], "converged": False, "values": None}
    for h, layers in case["reference_sizes"]:
        d = out / f"structured_{h:g}_{layers}"
        d.mkdir(parents=True, exist_ok=True)
        counts = structured_deck(d / "reference.inp", boxes, h, {(2, 0.0, 3.0): int(layers)}, surfaces)
        sol = case_solve(d / "reference.inp", case, d / "ccx")
        ref["meshes"].append({"size": h, "layers": layers, "element_counts": {"C3D20R": counts["elements"]}, "nodes": counts["nodes"],
                              "ccx": sol["status"], "failed": sol["failed"], "values": sol["values"]})
        if sol["status"] != "pass":
            return ref
    coarse, fine = ref["meshes"][-2]["values"], ref["meshes"][-1]["values"]
    change = {k: coarse[k] / fine[k] - 1.0 for k in fine}
    ref.update(values=fine, change=change, converged=all(abs(v) <= REFERENCE_REL for v in change.values()))
    return ref


def mixed_rows(svc: B.Service, geoms: dict[str, Any], out: Path, timeout: float, runs: int) -> list[dict[str, Any]]:
    """The row "shell to solid" of D-SHELL (PR-D4): J06 with the plate a shell beside the solid frame and boss, `runs`
    normal runs and one deterministic run; each must mesh (quads, verdict), give a deck that inp_validate passes and
    CalculiX solves with every shell interface tied and every tie continuous, and read within ACCURACY_REL of the
    all-solid reference."""
    parts = []
    for gid, case in MIXED_CASES.items():
        g = geoms[gid]
        ref = mixed_reference(gid, case, out / "decks" / gid / "reference")
        values = ref["values"] if ref["converged"] else None
        part: dict[str, Any] = {"part": gid, "case": case, "reference": ref, "runs": []}
        for i in range(max(1, runs) + 1):
            det = i >= max(1, runs)
            run = shell_run(svc, CORPUS / g["files"]["step"]["path"], case, g["locators"], values, out / "decks" / gid / f"run_{i}",
                            {"deterministic": True} if det else {}, timeout)
            run["deterministic"] = det
            part["runs"].append(run)
        part["gates"] = {k: all(r[k] is True for r in part["runs"]) for k in ("accuracy", "mesh", "deck")}
        parts.append(part)
    return parts


def duct_rows(svc: B.Service, files: list[Path], out: Path, timeout: float, ccx_timeout: float) -> list[dict[str, Any]]:
    """The pilot ducts (reported): imported with default settings, every body the import offers as a shell set to
    "Shell", the rest (frames, flanges) solids, one mesh job with default settings; the deck through inp_validate and
    the pilot's quick CalculiX check (held at the bottom, gravity). Compared with the same model meshed as it is."""
    _, _, _, inp_validate = B.oracles()
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import run_pilot as P

    rows = []
    for path in files:
        row: dict[str, Any] = {"model": path.stem}
        imp = svc.import_file(path, timeout)
        try:
            topo = imp["topology"]
            if topo is None:
                row.update(status="import failed", why=str(imp["job"].get("error"))[:300])
                rows.append(row)
                continue
            bodies = topo["bodies"]
            offered = [b["tag"] for b in bodies if ((b.get("thin_wall") or {}).get("shell") or {}).get("offered")]
            row.update(bodies=len(bodies), sheet=sum(1 for b in bodies if (b.get("thin_wall") or {}).get("class") == "sheet"), offered=len(offered))
            for label, chosen in (("as_is", []), ("shells", offered)):
                st: dict[str, Any] = {}
                if chosen:
                    st["body_methods"] = [{"id": "shell", "method": "shell", "bodies": [{"dim": 3, "tag": t} for t in chosen]}]
                elif label == "shells":
                    row[label] = {"job": "nothing offered"}
                    continue
                res = B.mesh_job(svc, imp["pid"], {}, out / "ducts" / path.stem / label, timeout=timeout, **st)
                r: dict[str, Any] = {"job": res["status"], "seconds": round(res["seconds"], 1)}
                row[label] = r
                if res["status"] != "succeeded":
                    r["why"] = (res.get("error") or "")[:300]
                    continue
                s = res["summary"]
                sh = s.get("shell") or {}
                r.update(element_counts=s["element_counts"], nodes=s["num_nodes"], verdict=(s.get("gates") or {}).get("verdict"),
                         shell_bodies=len(sh.get("bodies") or []), solid_bodies=sh.get("solid_bodies"), ties=sh.get("ties"),
                         interfaces={k: sum(1 for x in sh.get("interfaces") or [] if x["kind"] == k and x["tied"]) for k in
                                     sorted({x["kind"] for x in sh.get("interfaces") or []})},
                         not_tied=[{k: x.get(k) for k in ("shell_name", "other_name", "kind", "reason")} for x in sh.get("interfaces") or [] if not x["tied"]],
                         warnings=[w[:200] for w in s["warnings"]][:8])
                val = inp_validate.validate({"inp": str(res["inp"]), "summary": s, "expect": {}})
                r["inp_validate"] = val.status
                r["inp_validate_failed"] = [c["name"] for c in val.checks if c["status"] == "fail"]
                q = P.ccx_quick({"id": f"{path.stem}_{label}", "mesh": {"deck": str(res["inp"]), "nodes": s["num_nodes"]}}, out / "ducts", ccx_timeout, 2_000_000)
                r["ccx"] = {k: (q or {}).get(k) for k in ("status", "solver", "seconds", "errors", "findings", "max_displacement", "reason")}
        finally:
            svc.drop(imp["pid"])
        rows.append(row)
    return rows


def strip_oracle(svc: B.Service, out: Path, timeout: float) -> dict[str, Any]:
    """The oracle row: a plate strip 100 x 20 x 2 as a shell cantilever (held at one end, 10 N across the plate on the
    edge of the other end) against beam theory, with Poisson's ratio 0: a plate that wide is a plate, not a beam, and
    with nu = 0.3 no shell and no solid of it is within 1.5 % of the beam formula. B01 itself has a slot and a hole and
    is reported next to it."""
    ccx_check, _, _, _ = B.oracles()
    L, W, T = STRIP
    path = make_step("strip", out / "strip.step", L, W, T)
    imp = svc.import_file(path, timeout)
    row: dict[str, Any] = {"id": "strip", "status": "fail", "tolerance": ORACLE_REL}
    try:
        tags = face_tags(svc, imp["pid"], imp["topology"], {"fixed": _loc([0, W / 2, T / 2], [-1, 0, 0]), "load": _loc([L, W / 2, T / 2], [1, 0, 0])})
        case = {"fixed": ["fixed"], "load": ["load"]}
        res = B.mesh_job(svc, imp["pid"], {}, out / "strip", timeout=timeout, **case_settings(case, tags, [b["tag"] for b in imp["topology"]["bodies"]]))
        if res["status"] != "succeeded" or not (res["summary"].get("shell")):
            return {**row, "why": f"mesh job {res['status']}: {res['error'][:200]} {(res.get('summary') or {}).get('warnings')}"}
        rep = ccx_check.run({"inp": str(res["inp"]), "material": STEEL_NU0, "fixed": {"surface": "fixed"}, "load": {"on": {"surface": "load"}, "force": [0, 0, -10.0]},
                             "analytic": {"kind": "cantilever", "length": L, "width": W, "height": T, "axis": 2}, "expect": {"tip_rel": ORACLE_REL, "max_displacement": 1e6},
                             "workdir": str(out / "strip" / "ccx")})
        c = rep.extra.get("cantilever") or {}
        row.update(element_counts=res["summary"]["element_counts"], reference=c.get("total"), tip=c.get("fe"), ratio=c.get("ratio"), ccx=rep.status,
                   status="pass" if rep.status == "pass" and c.get("ratio") and abs(c["ratio"] - 1.0) <= ORACLE_REL else "fail")
        return row
    finally:
        svc.drop(imp["pid"])


def j04_closed_form(g: dict[str, Any], force: float, material: dict[str, float], held: str) -> float:
    """J04 as a beam held at one end ("taper_end", x = 140, or "thin_end", x = 0) and loaded across the plate at the
    other: the deflection of the loaded end, the integral of force arm(x)^2 / (E I(x)) with I = width t(x)^3 / 12 and
    the thickness of the solid's own outline (2, then 4, then from 4 down to 2 measured across the plate). It does not
    use the kernel's thickness field."""
    width, x1, x2, x3, t1, t2 = 100.0, 40.0, 80.0, 140.0, 2.0, 4.0      # the outline of generate_corpus.J04
    assert abs(g["truth"]["midsurface"]["bodies"][0]["taper"]["x_to"] - x3) < 1e-9
    stretches = ((0.0, x1, lambda x: t1), (x1, x2, lambda x: t2), (x2, x3, lambda x: t2 - (t2 - t1) * (x - x2) / (x3 - x2)))
    total = 0.0
    for lo, hi, t in stretches:                                         # Simpson on each stretch (the thickness jumps between them)
        n = 2000
        h = (hi - lo) / n
        f = [((lo + i * h) if held == "taper_end" else (x3 - lo - i * h)) ** 2 / t(lo + i * h) ** 3 for i in range(n + 1)]
        total += h / 3.0 * (f[0] + f[-1] + 4.0 * sum(f[1:-1:2]) + 2.0 * sum(f[2:-1:2]))
    return 12.0 * force * total / (material["E"] * width)


J04_CASES = (("taper_end", "thin_end"), ("thin_end", "taper_end"))      # (held, loaded)
# CalculiX 2.21 prints a wrong total reaction for a clamped edge whose nodes carry *NODAL THICKNESS (1.66 N of 10 N on
# J04 held at the end of its taper) while the displacements are those of the closed form; held at the other end the
# same deck balances. The row therefore reads the deflection in both cases and the balance where the solver prints it.
J04_REACTION_NOT_READ = {"taper_end": ("reaction_balance",), "thin_end": ()}


def thickness_row(svc: B.Service, g: dict[str, Any], out: Path, timeout: float) -> dict[str, Any]:
    """The thickness row on J04: per-region and nodal thickness of the deck against the manifest, and the deflection of
    the stepped and tapered cantilever against its closed form, held at either end. Two jobs (default settings,
    deterministic), two load cases on each deck."""
    ccx_check, _, inp_parse, inp_validate = B.oracles()
    t = g["truth"]["midsurface"]["bodies"][0]
    taper = t["taper"]
    plain = sorted((w["thickness"], w["area"]) for w in t["walls"] if not w.get("tapered"))
    force = 10.0
    want = {held: j04_closed_form(g, force, STEEL_NU0, held) for held, _ in J04_CASES}
    row: dict[str, Any] = {"id": "J04", "status": "fail", "tolerance": ACCURACY_REL, "reference": want, "runs": []}
    for i, gs in enumerate(({}, {"deterministic": True})):
        imp = svc.import_file(CORPUS / g["files"]["step"]["path"], timeout)
        run: dict[str, Any] = {"deterministic": bool(gs), "sections": False, "nodal": False, "deck": False, "deflection": False, "why": []}
        row["runs"].append(run)
        try:
            tags = face_tags(svc, imp["pid"], imp["topology"], {n: g["locators"][n] for n in ("taper_end", "thin_end")})
            res = B.mesh_job(svc, imp["pid"], gs, out / f"run_{i}", timeout=timeout,
                             **case_settings({"fixed": ["taper_end"], "load": ["thin_end"]}, tags, [b["tag"] for b in imp["topology"]["bodies"]]))
            sh = (res.get("summary") or {}).get("shell") or {}
            if res["status"] != "succeeded" or not sh:
                run["why"].append(f"mesh job {res['status']}: {res['error'][:200]} {(res.get('summary') or {}).get('warnings')}")
                continue
            d = inp_parse.parse(str(res["inp"]))
            sections = sh["bodies"][0]["sections"]
            got = sorted((x["thickness"], x["area"]) for x in sections if not x["nodal"])
            run["sections"] = (len(got) == len(plain) and all(abs(a[0] - b[0]) <= THICKNESS_TOL and abs(a[1] - b[1]) <= 1e-6 * b[1] for a, b in zip(got, plain))
                               and sorted(x["thickness"] for x in inp_parse.shell_sections(d) if not x["nodal"]) == [p[0] for p in plain])
            nodal, index = inp_parse.nodal_thickness(d), d.node_index()
            worst = max((abs(v - taper_thickness(taper, float(d.coords[index[n]][0]))) for n, v in nodal.items()), default=None)
            xs = [float(d.coords[index[n]][0]) for n in nodal]
            run.update(nodal_thickness_nodes=len(nodal), nodal_worst=worst, element_counts=res["summary"]["element_counts"],
                       sha256=__import__("hashlib").sha256(res["inp"].read_bytes()).hexdigest())
            run["nodal"] = (worst is not None and worst <= FIELD_TOL and len(nodal) == sh.get("nodal_thickness_nodes")
                            and abs(min(xs) - taper["x_from"]) <= FIELD_TOL and abs(max(xs) - taper["x_to"]) <= FIELD_TOL
                            and sum(1 for x in sections if x["nodal"]) == 1)
            val = inp_validate.validate({"inp": str(res["inp"]), "summary": res["summary"], "expect": {"min_quad_fraction": QUAD_MIN}})
            run["cases"] = {}
            solved = True
            for held, loaded in J04_CASES:
                names = {"taper_end": "fixed", "thin_end": "load"}          # the selections the job carried to the mid-surface
                rep = ccx_check.run({"inp": str(res["inp"]), "material": STEEL_NU0, "fixed": {"surface": names[held]},
                                     "load": {"on": {"surface": names[loaded]}, "force": [0, 0, -force]},
                                     "analytic": {"kind": "cantilever", "length": 140, "width": 100, "height": 2, "axis": 2},
                                     "expect": {"tip_rel": 1e3, "max_displacement": 1e6}, "workdir": str(out / f"run_{i}" / f"ccx_{held}")})
                tip = (rep.extra.get("cantilever") or {}).get("fe")
                failed = [c["name"] for c in rep.checks if c["status"] == "fail"]
                run["cases"][held] = {"tip": tip, "reference": want[held], "ratio": tip / want[held] if tip else None, "ccx": rep.status, "failed": failed}
                solved = solved and not [f for f in failed if f not in J04_REACTION_NOT_READ[held]]
            run["deck"] = val.status == "pass" and solved
            run["deflection"] = all(c["ratio"] is not None and abs(c["ratio"] - 1.0) <= ACCURACY_REL for c in run["cases"].values())
            for k, text in (("sections", f"sections {got} against {plain}"), ("nodal", f"nodal thickness: {len(nodal)} nodes, worst {worst}"),
                            ("deck", f"inp_validate {[c['name'] for c in val.checks if c['status'] == 'fail'] or val.status}; CalculiX "
                                     f"{ {h: c['failed'] or c['ccx'] for h, c in run['cases'].items()} }"),
                            ("deflection", f"deflection { {h: c['ratio'] for h, c in run['cases'].items()} } of the closed form")):
                if not run[k]:
                    run["why"].append(text)
        except Exception as e:
            run["why"].append(f"{type(e).__name__}: {e}"[:300])
        finally:
            svc.drop(imp["pid"])
    row["status"] = "pass" if all(r[k] for r in row["runs"] for k in ("sections", "nodal", "deck", "deflection")) else "fail"
    return row


def b01_reported(svc: B.Service, g: dict[str, Any], out: Path, timeout: float) -> dict[str, Any]:
    """B01 (120 x 60 x 1 with a slot and a hole) as a shell cantilever against the beam formula of the plain plate,
    nu = 0: reported. The difference is what the slot and the hole take from the plate, not an error of the shell."""
    ccx_check, _, _, _ = B.oracles()
    imp = svc.import_file(CORPUS / g["files"]["step"]["path"], timeout)
    row: dict[str, Any] = {"id": "B01"}
    try:
        tags = face_tags(svc, imp["pid"], imp["topology"], {"fixed": _loc([0, 30, 0.5], [-1, 0, 0]), "load": _loc([120, 30, 0.5], [1, 0, 0])})
        res = B.mesh_job(svc, imp["pid"], {}, out / "B01", timeout=timeout,
                         **case_settings({"fixed": ["fixed"], "load": ["load"]}, tags, [b["tag"] for b in imp["topology"]["bodies"]]))
        if res["status"] != "succeeded" or not res["summary"].get("shell"):
            return {**row, "why": f"mesh job {res['status']}: {res['error'][:200]}"}
        rep = ccx_check.run({"inp": str(res["inp"]), "material": STEEL_NU0, "fixed": {"surface": "fixed"}, "load": {"on": {"surface": "load"}, "force": [0, 0, -1.0]},
                             "analytic": {"kind": "cantilever", "length": 120, "width": 60, "height": 1, "axis": 2}, "expect": {"tip_rel": 1.0, "max_displacement": 1e6},
                             "workdir": str(out / "B01" / "ccx")})
        c = rep.extra.get("cantilever") or {}
        return {**row, "element_counts": res["summary"]["element_counts"], "reference": c.get("total"), "tip": c.get("fe"), "ratio": c.get("ratio"), "ccx": rep.status}
    except Exception as e:
        return {**row, "why": f"{type(e).__name__}: {e}"[:300]}
    finally:
        svc.drop(imp["pid"])


def control_rows(svc: B.Service, out: Path, timeout: float) -> list[dict[str, Any]]:
    """The open box as a solid (two sizes) and as a shell (half the default size), for each wall of CONTROL_WALLS."""
    X, Y, Z = CONTROL_BOX
    rows = []
    for t in CONTROL_WALLS:
        path = make_step("box", out / f"control_{t:g}" / f"open_box_t{t:g}.step", X, Y, Z, t)
        locators = {"rim": _loc([X / 2, t / 2, Z], [0, 0, 1]), "floor": _loc([X / 2, Y / 2, 0], [0, 0, -1])}
        case = {"fixed": ["rim"], "load": ["floor"], "force": [0.0, 0.0, -100.0], "reference_sizes": [2.0, 1.5],
                "probes": {"floor_centre": [X / 2, Y / 2, 0], "floor_off_centre": [90, 25, 0]}, "gauges": {"floor": [[85, 40, 0], 4.0]}}
        row: dict[str, Any] = {"wall": t, "span_over_wall": round((Y - t) / t, 1)}
        imp = svc.import_file(path, timeout)
        try:
            tags = face_tags(svc, imp["pid"], imp["topology"], locators)
            ref = solid_reference(svc, imp["pid"], case, tags, out / f"control_{t:g}" / "reference", timeout)
        finally:
            svc.drop(imp["pid"])
        row["reference"] = {k: ref.get(k) for k in ("elements", "converged", "change", "values")}
        if ref["values"]:
            run = shell_run(svc, path, case, locators, ref["values"], out / f"control_{t:g}" / "shell", {"size_mode": "manual", "max_size": 2.5}, timeout)
            row.update(shell={k: run.get(k) for k in ("element_counts", "error", "why")})
        rows.append(row)
    return rows


def shell_bench(argv: list[str]) -> int:
    """D-SHELL, the rows PR-D3 builds: accuracy, mesh, deck on J01, J02, J03 (5 normal runs and 1 deterministic run
    each, the deterministic run made twice to see that its deck repeats) and the cantilever oracle. The reference of
    each part is made once: the solid at two sizes, proven converged. The graded runs use the default mesh settings
    (the mesh a user gets). Reported: one shell per part at about half the element size (fineness FINER_FINENESS), to
    show where the shell itself converges; B01; with --control the open box."""
    ap = argparse.ArgumentParser(prog="bench_wave_d.py shell")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--only", default="", help="comma-separated corpus ids")
    ap.add_argument("--runs", type=int, default=5, help="normal runs per part (one deterministic run is added)")
    ap.add_argument("--timeout", type=float, default=900.0)
    ap.add_argument("--control", action="store_true", help="also run the open-box control of the accuracy row (about 4 minutes)")
    ap.add_argument("--write-reference", type=Path, default=None,
                    help="write the cases and the converged references as JSON (the fixture test_wd3_shell_deck.py reads)")
    ap.add_argument("--write-mixed-reference", type=Path, default=None,
                    help="write the mixed cases (J06) and their all-solid references as JSON (the fixture test_wd4_mixed.py reads)")
    ap.add_argument("--ducts", type=Path, nargs="*", default=[], help="pilot ducts to mesh with their sheet bodies as shells (reported)")
    ap.add_argument("--ccx-timeout", type=float, default=600.0, help="seconds for the quick CalculiX check of a duct deck")
    a = ap.parse_args(argv)
    out = a.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    reference_file = a.write_reference.resolve() if a.write_reference is not None else None     # the service changes directory
    mixed_file = a.write_mixed_reference.resolve() if a.write_mixed_reference is not None else None
    duct_files = [f.resolve() for f in a.ducts]
    mixed: list[dict[str, Any]] = []
    ducts: list[dict[str, Any]] = []
    ccx_check, _, _, _ = B.oracles()
    if not ccx_check.find_ccx():
        print("D-SHELL needs CalculiX (ccx), which is not installed")
        return 2
    only = {x for x in a.only.split(",") if x}
    geoms = {g["id"]: g for g in B.manifest()["geometries"]}
    svc = B.Service(out / "data")
    parts: list[dict[str, Any]] = []
    reported: dict[str, Any] = {}
    oracle: dict[str, Any] | None = None
    thickness: dict[str, Any] | None = None
    try:
        for gid in SHELL_PARTS:
            if only and gid not in only:
                continue
            g, case = geoms[gid], SHELL_CASES[gid]
            path = CORPUS / g["files"]["step"]["path"]
            imp = svc.import_file(path, a.timeout)
            try:
                tags = face_tags(svc, imp["pid"], imp["topology"], {n: g["locators"][n] for n in case["fixed"] + case["load"]})
                ref = solid_reference(svc, imp["pid"], case, tags, out / "decks" / gid / "reference", a.timeout)
            finally:
                svc.drop(imp["pid"])
            part: dict[str, Any] = {"part": gid, "case": case, "reference": ref, "runs": []}
            parts.append(part)
            last = ref["meshes"][-1] if ref["meshes"] else {}
            print(f"{gid:4s} reference: {ref.get('elements')} at sizes {case['reference_sizes']}, finest {sum((last.get('element_counts') or {}).values()):,} elements; "
                  + (f"largest change from the coarser one {100.0 * max(abs(v) for v in ref['change'].values()):.2f} % "
                     f"({'converged' if ref['converged'] else 'NOT converged'}, limit {100.0 * REFERENCE_REL:g} %)" if ref["values"] else "NOT made"), flush=True)
            values = ref["values"] if ref["converged"] else None
            for i in range(max(1, a.runs) + 2):
                det = i >= max(1, a.runs)
                run = shell_run(svc, path, case, g["locators"], values, out / "decks" / gid / f"run_{i}", {"deterministic": True} if det else {}, a.timeout)
                run["deterministic"] = det
                part["runs"].append(run)
            graded = part["runs"][:-1]                 # the second deterministic run only shows that the deck repeats
            part["gates"] = {k: all(r[k] is True for r in graded) for k in ("accuracy", "mesh", "deck")}
            part["deterministic_repeats"] = part["runs"][-1].get("sha256") is not None and part["runs"][-1].get("sha256") == part["runs"][-2].get("sha256")
            first = part["runs"][0]
            if first.get("job") == "succeeded":
                fine = shell_run(svc, path, case, g["locators"], values, out / "decks" / gid / "finer", {"fineness": FINER_FINENESS}, a.timeout)
                part["finer_shell"] = {k: fine.get(k) for k in ("element_counts", "error", "quad_fraction")}
            print(f"{gid:4s} shell: {first.get('element_counts')}, quads {100.0 * (first.get('quad_fraction') or 0.0):.1f} %, verdict {first.get('verdict')}, "
                  f"{first.get('seconds')} s; " + ("against the reference: " + ", ".join(f"{k} {100.0 * v:+.2f} %" for k, v in (first.get('error') or {}).items())
                                                   if first.get("error") else "no reference to compare with"), flush=True)
            if part.get("finer_shell", {}).get("error"):
                print(f"     finer shell {part['finer_shell']['element_counts']}: " + ", ".join(f"{k} {100.0 * v:+.2f} %" for k, v in part["finer_shell"]["error"].items()), flush=True)
            n = len(graded)
            print(f"{gid:4s} " + ", ".join(f"{k} {sum(1 for r in graded if r[k] is True)} of {n}" for k in ("accuracy", "mesh", "deck"))
                  + f"; the deterministic deck {'repeats' if part['deterministic_repeats'] else 'DOES NOT repeat'}"
                  + (f"; first failure: {next(r['why'] for r in graded if r['why'])[:2]}" if any(r["why"] for r in graded) else ""), flush=True)
        if not only or "oracle" in only:
            oracle = strip_oracle(svc, out / "decks" / "oracle", a.timeout)
            print(f"oracle {oracle['status']}: plate strip as a shell cantilever {oracle.get('element_counts')}: tip {oracle.get('tip')} against {oracle.get('reference')} "
                  f"(ratio {oracle.get('ratio')}, gate {100.0 * ORACLE_REL:g} %)" + (f"; {oracle['why']}" if oracle.get("why") else ""), flush=True)
            reported["B01"] = b01_reported(svc, geoms["B01"], out / "decks" / "oracle", a.timeout)
            b = reported["B01"]
            print(f"B01 (reported): as a shell cantilever {b.get('element_counts')}: tip {b.get('tip')} against the plain plate's {b.get('reference')} "
                  f"(ratio {b.get('ratio')})" + (f"; {b['why']}" if b.get("why") else ""), flush=True)
        if not only or "J04" in only:
            thickness = thickness_row(svc, geoms["J04"], out / "decks" / "J04", a.timeout)
            r0 = thickness["runs"][0]
            print(f"thickness {thickness['status']}: J04 {r0.get('element_counts')}: {r0.get('nodal_thickness_nodes')} nodes with a thickness of their own, "
                  f"worst against the closed form {r0.get('nodal_worst')}; deflection against the closed form: "
                  + ", ".join(f"held at {h} {c['tip']} of {c['reference']:.6g} (ratio {c['ratio']}{', not read: ' + ', '.join(c['failed']) if c['failed'] else ''})"
                              for h, c in (r0.get("cases") or {}).items())
                  + f" (gate {100.0 * ACCURACY_REL:g} %)" + "".join(f"; {w}" for r in thickness["runs"] for w in r["why"][:2]), flush=True)
        if not only or "J06" in only:
            mixed = mixed_rows(svc, geoms, out, a.timeout, a.runs)
            for part in mixed:
                ref = part["reference"]
                print(f"{part['part']:4s} reference: {ref['elements']} at sizes {part['case']['reference_sizes']}, finest "
                      f"{sum((ref['meshes'][-1].get('element_counts') or {}).values()):,} elements; "
                      + (f"largest change from the coarser one {100.0 * max(abs(v) for v in ref['change'].values()):.2f} % "
                         f"({'converged' if ref['converged'] else 'NOT converged'})" if ref.get("values") else "NOT made"), flush=True)
                first = part["runs"][0]
                print(f"{part['part']:4s} shell beside solids: {first.get('element_counts')}, interfaces "
                      f"{[(r['kind'], r['tie'] or r['reason']) for r in first.get('interfaces') or []]}; against the reference: "
                      + ", ".join(f"{k} {100.0 * v:+.2f} %" for k, v in (first.get("error") or {}).items()), flush=True)
                n = len(part["runs"])
                print(f"{part['part']:4s} " + ", ".join(f"{k} {sum(1 for r in part['runs'] if r[k] is True)} of {n}" for k in ("accuracy", "mesh", "deck"))
                      + (f"; first failure: {next(r['why'] for r in part['runs'] if r['why'])[:2]}" if any(r["why"] for r in part["runs"]) else ""), flush=True)
        if duct_files:
            ducts = duct_rows(svc, duct_files, out, a.timeout, a.ccx_timeout)
            for r in ducts:
                sh, plain = r.get("shells") or {}, r.get("as_is") or {}
                print(f"duct {r['model']}: {r.get('bodies')} bodies, {r.get('offered')} offered as shells; as it is: {plain.get('job')} "
                      f"{(plain.get('ccx') or {}).get('status', '')}; with shells: {sh.get('job')} {sh.get('element_counts', '')} "
                      f"ties {sh.get('interfaces', '')} not tied {len(sh.get('not_tied') or [])}, inp_validate {sh.get('inp_validate')}, "
                      f"CalculiX {(sh.get('ccx') or {}).get('status')}" + (f"; {sh['why'][:160]}" if sh.get("why") else ""), flush=True)
        if a.control:
            reported["control"] = control_rows(svc, out / "decks", a.timeout)
            for r in reported["control"]:
                err = (r.get("shell") or {}).get("error") or {}
                print(f"control (reported): open box, wall {r['wall']:g} (span / wall {r['span_over_wall']}): reference {r['reference'].get('elements')} "
                      f"{'converged' if r['reference'].get('converged') else 'not converged'}; shell " + ", ".join(f"{k} {100.0 * v:+.2f} %" for k, v in err.items()), flush=True)
    finally:
        svc.close()
    rows = {k: [p["part"] for p in parts if not p["gates"][k]] for k in ("accuracy", "mesh", "deck")}
    if oracle is not None:
        rows["oracle"] = [] if oracle["status"] == "pass" else ["strip"]
    if thickness is not None:
        rows["thickness"] = [] if thickness["status"] == "pass" else ["J04"]
    if mixed:
        rows["shell_to_solid"] = [p["part"] for p in mixed if not all(p["gates"].values())]
    failed = sorted({x for v in rows.values() for x in v})
    result = {"benchmark": "wave-d shell", "commit": B.commit(), "runs_per_part": {"normal": a.runs, "deterministic": 1},
              "limits": {"accuracy_rel": ACCURACY_REL, "reference_rel": REFERENCE_REL, "quad_min": QUAD_MIN, "oracle_rel": ORACLE_REL},
              "gate": {"rows": {k: {"failed": v} for k, v in rows.items()}, "failed": failed, "not_built": SHELL_NOT_BUILT},
              "parts": parts, "oracle": oracle, "thickness": thickness, "mixed": mixed, "ducts": ducts, "reported": reported}
    (out / "bench_wave_d_shell.json").write_text(json.dumps(result, indent=1, default=str) + "\n")
    if reference_file is not None:
        fixture = {"written_by": "tests/agentic/pilot/bench_wave_d.py shell --write-reference", "commit": B.commit(),
                   "rule": f"solid reference at two element sizes, every reading within {100.0 * REFERENCE_REL:g} % (decision D1 of WAVE_D_PLAN.md)",
                   "parts": {p["part"]: {"case": p["case"], "elements": p["reference"].get("elements"), "converged": p["reference"]["converged"],
                                         "meshes": [{k: m.get(k) for k in ("elements", "size", "element_counts", "nodes")} for m in p["reference"]["meshes"]],
                                         "change": p["reference"].get("change"), "values": p["reference"]["values"],
                                         "shell_error_default_mesh": p["runs"][0].get("error")} for p in parts}}
        reference_file.parent.mkdir(parents=True, exist_ok=True)
        reference_file.write_text(json.dumps(fixture, indent=1) + "\n")
    if mixed_file is not None and mixed:
        fixture = {"written_by": "tests/agentic/pilot/bench_wave_d.py shell --only J06 --write-mixed-reference", "commit": B.commit(),
                   "rule": f"all-solid reference (structured C3D20R) at two sizes, every reading within {100.0 * REFERENCE_REL:g} % (decision D1)",
                   "parts": {p["part"]: {"case": p["case"], "elements": p["reference"]["elements"], "converged": p["reference"]["converged"],
                                         "meshes": [{k: m.get(k) for k in ("size", "layers", "element_counts", "nodes")} for m in p["reference"]["meshes"]],
                                         "change": p["reference"].get("change"), "values": p["reference"]["values"],
                                         "mixed_error_default_mesh": p["runs"][0].get("error")} for p in mixed}}
        mixed_file.parent.mkdir(parents=True, exist_ok=True)
        mixed_file.write_text(json.dumps(fixture, indent=1) + "\n")
    print("D-SHELL: " + "; ".join(f"{k} {'passes' if not v else 'FAILS on ' + ', '.join(v)}" for k, v in rows.items())
          + (f"; not built yet: {', '.join(SHELL_NOT_BUILT)}" if SHELL_NOT_BUILT else "") + f"; {out / 'bench_wave_d_shell.json'}")
    return 1 if failed else 0


def conn_bench(argv: list[str]) -> int:
    """D-CONN: the recognition rows (PR-D5, bench_fasteners.py: J07, G01 and the three pilot assemblies) and the deck
    rows of the connection manager (PR-D6, bench_connections.py). --out is the directory of both; each takes the
    arguments it knows."""
    import bench_connections
    import bench_fasteners

    def only(flags: tuple[str, ...], valued: tuple[str, ...]) -> list[str]:
        out, k = [], 0
        while k < len(argv):
            a = argv[k]
            name = a.split("=", 1)[0]
            if name in valued:
                out += [a] if "=" in a else argv[k: k + 2]
                k += 1 if "=" in a else 2
                continue
            if name in flags:
                out.append(a)
            k += 1
        return out

    status = bench_fasteners.main(only(("--no-pilot", "--gate"), ("--out", "--models-dir", "--only")))
    return max(status, bench_connections.main(only(("--no-pilot", "--gate", "--no-solve"), ("--out", "--models-dir", "--pilot-timeout"))))


BENCHMARKS = {"mid": mid_bench, "shell": shell_bench, "conn": conn_bench}


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] not in BENCHMARKS:
        print(__doc__)
        print("benchmarks:", ", ".join(sorted(BENCHMARKS)))
        return 2
    try:
        return BENCHMARKS[argv[0]](argv[1:])
    except B.NotBuilt as e:
        print(f"not built yet: {e}")
        return 3


if __name__ == "__main__":
    sys.exit(main())
