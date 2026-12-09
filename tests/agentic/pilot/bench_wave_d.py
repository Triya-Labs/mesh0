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

`conn` runs the recognition rows of D-CONN (PR-D5): it is `bench_fasteners.py` with the same arguments (`--no-pilot`,
`--only`, `--gate`, `--models-dir`); the rows of the connection manager come with PR-D6. `shell` is built by PR-D3 /
PR-D4: until then it stops with exit status 3.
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


def shell_bench(argv: list[str]) -> int:
    raise B.NotBuilt("D-SHELL: the shell mesher and the shell deck come with PR-D3, shell to solid with PR-D4")


def conn_bench(argv: list[str]) -> int:
    """D-CONN, the recognition rows (PR-D5): bench_fasteners.py with the same arguments (J07, G01 and the three pilot
    assemblies). The rows of the connection manager (bolts in the deck, preload, contact) come with PR-D6."""
    import bench_fasteners

    status = bench_fasteners.main(argv)
    print("D-CONN rows not built yet: the connection manager (PR-D6)")
    return status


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
