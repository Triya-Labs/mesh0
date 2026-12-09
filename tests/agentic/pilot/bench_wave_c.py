#!/usr/bin/env python3
"""Wave C benchmarks (docs/qa-audit/WAVE_C_PLAN.md section 6), one sub-command per gate.

    python3 tests/agentic/pilot/bench_wave_c.py repair --out <dir>                     # C-REPAIR on the corpus rows
    python3 tests/agentic/pilot/bench_wave_c.py repair --out <dir> pilot-models/mit-corpus/impeller_gmn50.step ...
    python3 tests/agentic/pilot/bench_wave_c.py wrap --out <dir>                       # C-WRAP   (PR-C4)
    python3 tests/agentic/pilot/bench_wave_c.py hex --out <dir>                        # C-HEX    (PR-C6, PR-C7)
    python3 tests/agentic/pilot/bench_wave_c.py hex --out <dir> --only "" --krc pilot-models/pilot-corpus/krc_actuator.step [--krc-control]
    python3 tests/agentic/pilot/bench_wave_c.py stress --out <dir> --impeller pilot-models/pilot-corpus/impeller_gmn50.step \
            --jaw pilot-models/pilot-corpus/so101_moving_jaw.step                      # crash containment under load (PR-C7)

Every job goes through the product's job manager (the FastAPI application in this process, its workers in child
processes, a data directory of its own under --out), as in bench_wave_b.py, whose helpers this file uses.

`repair` (the operators: PR-C2 and PR-C3): every part is meshed with default settings
`--runs` times normally and once deterministically, with `repair: "off"` and with `repair: "auto"`. Per run: the
verdict, failing and warned elements, the repair report (status, failing elements before and after by cause,
operators, largest node move, volume change, time of the stage) and the deck's hash. Rows of the C-REPAIR gate:

  untouched     a run in which the repair stage changed nothing gives, deterministically, the deck of `repair: "off"`
                bit for bit (gated from PR-C1)
  never_worse   the deterministic pair, as worded in decision D4 of the Wave D plan (PR-D7): the failing count with
                repair is not higher, failing plus warned is not higher except where the re-mesh with a finer local
                size was kept and takes the mesh from verdict FAIL to not FAIL (C02, the FreeCAD blower of the pilot
                suite: 45 failing to 0, 200 warned to 529), and the verdict is not worse. Graded by
                `mesh0_mesher.repair.report.never_worse`; its readings are in `never_worse_readings`, with the Wave C
                plan's first wording (failing and warned each at most those without repair, false whenever a rescued
                element becomes a warned one) as the reported column `as_first_worded`
  rescue        verdict FAIL without repair, PASS or WARN with it, in every run (gated: REPAIR_API >= 2)
  conformal     the deterministic repaired deck: no element face is used by more than two elements, and the faces
                used once form closed surfaces (every edge of them is used an even number of times)
  deck          the deterministic repaired deck passes inp_validate and the quick CalculiX check (run_pilot.ccx_quick)
  contract, selections: graded in services/mesher/tests/test_wc2_sliver_repair.py (tests 4 and 7), where the
                contract and the named selections are set; a default-settings run has neither

Corpus rows: G03 as imported and I01 (the rescue parts) and, as parts with nothing to repair, A06 and C04. Files given on the
command line (the impeller as imported, pilot models) are run the same way and reported; `--gate-files` gates them too.
`--all-corpus --runs 0` runs every corpus part with a STEP file once deterministically with and without repair (the
plan's "never worse on every corpus part"): reported in `never_worse_sweep`, minutes, not on the PR gate.

The curve guard's rows (PR-C3; benchmark rows, not on the PR gate). The guard is the operator of the cause
"curved_only": its row is in the report's operators and `changed` is true when it straightened an element.
  ODRI foot structure (fails only when curved: 24 elements without repair, 0 with it):
    python3 tests/agentic/pilot/bench_wave_c.py repair --no-corpus --out <dir> pilot-models/pilot-corpus/odri_foot_structure.step
  impeller, the whole Wave A recipe, 6 runs (carried row A6-1: PASS or WARN in 6 of 6):
    python3 tests/agentic/pilot/bench_wave_a.py imp --defeature pilot-models/mit-corpus/impeller_gmn50.step --out <dir>

`wrap` (PR-C4, gate C-WRAP): every part is meshed with default settings once without the wrap and `--runs` times with
`wrap: true` ("Wrap and mesh"). Per run: the verdict, the wrap's report (volume, reference, volume delta, largest and
mean distance from the source, thin walls, seconds of the stage), and from the exported deck, with the audit's code
and none of the product's: whether the skin of the tetrahedra is closed, the volume (isoparametric, inp_validate),
inp_validate's status and the pilot's quick CalculiX run. Rows of the gate:

  D05 leaky    closed mesh, volume within 1 % of the sphere (r 40), verdict PASS or WARN, deck valid and solved,
               the job under 60 s
  F01, I02     without the wrap the job fails and its diagnostics offer the wrap; with it: verdict PASS or WARN, deck
               valid and solved, the largest distance from the source reported
  every part   the banner and the summary carry the volume delta (or say that the source has no volume) and the
               largest distance; no job without the flag carries a wrap
I03 (holes, flipped and doubled triangles) and files given on the command line (pilot models such as chess_bishop)
are run the same way and reported, not gated. A wrapped pilot model counts in C-PILOT only under 1 % volume delta.

`hex` runs the carried rows of Wave B (B03, G03 after its recipe, B04 after its recipe) with bench_wave_b.py's own
B-HEX protocol, and with `--krc` the krc_actuator row (PR-C7, finding B6-4): the instanced import, then the hex job at
the Wave A sizes (min 0.15, max 5.81, extend off) `--krc-runs` times normally and as often deterministically. A run
passes when the job ends without a crash and every body is in the mesh or named with its reason (left out because its
surface mesh crosses itself, or left without a mesh because the meshing engine failed on it). `--krc-control` adds the
tetrahedral control (deterministic, repair off; Wave A and B: 1,488,501 C3D10). One krc job takes 10 to 25 minutes.

`stress` (PR-C7): crash containment under load. `--impeller`: the impeller with its whole Wave A recipe (text
defeature + suggested virtual topology), `--jobs` mesh jobs with `--at-once` of them running at a time (the raw worker
died with signal 11 in 4 of 11 such runs before the job manager's ladder); gate: every job ends with a mesh. `--jaw`:
the SO-ARM moving jaw (signal 11 in the volume mesher in half the raw runs), `--jaw-runs` default jobs; gate: every
job ends with a mesh or with a named reason, never with a bare signal.
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import json
import math
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import bench_wave_b as B  # noqa: E402  (Service, mesh_job, manifest, commit, NotBuilt, hex_bench)

CORPUS = B.CORPUS
ROOT = B.ROOT
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))          # tests.agentic.oracles, as run_pilot.py does
# C-REPAIR corpus rows: the part the loop must rescue, and parts it must leave alone (one body, three tied bodies)
REPAIR_RESCUE = ["G03", "I01"]
REPAIR_UNTOUCHED = ["A06", "C04"]
# C-WRAP rows: (corpus id, file key, volume the wrap must match or None, percent). I03 is reported, not gated
WRAP_GATED = [("D05", "stl_leaky", 4.0 / 3.0 * math.pi * 40.0 ** 3, 1.0), ("F01", "step", None, None), ("I02", "step", None, None)]
WRAP_REPORTED = [("I03", "stl", None, None)]
WRAP_D05_SECONDS = 60.0
# C-HEX rows carried from Wave B (findings B6-1 to B6-3); the krc_actuator row (B6-4) comes with PR-C7
HEX_CARRIED = ["B03", "G03", "B04"]


def gate_counts(summary: dict[str, Any]) -> dict[str, Any]:
    g = summary.get("gates") or {}
    return {"verdict": g.get("verdict"), "failed": g.get("failed_elements"), "warned": g.get("warned_elements")}


def repair_facts(summary: dict[str, Any]) -> dict[str, Any]:
    """The repair report of a summary, as one flat row."""
    r = summary.get("repair")
    if not r:
        return {"status": None}
    before, after = r.get("before") or {}, r.get("after") or {}
    v0, v1 = r.get("volume_before"), r.get("volume_after")
    return {"api": r.get("api"), "status": r.get("status"), "changed": bool(r.get("changed")),
            "failing_before": before.get("failing"), "failing_after": after.get("failing"),
            "by_cause": {k: v for k, v in (before.get("by_cause") or {}).items() if v}, "curved_only": r.get("curved_only"),
            "min_sicn_before": before.get("min_sicn"), "min_sicn_after": after.get("min_sicn"),
            "operators": [{k: o.get(k) for k in ("name", "cause", "elements_touched", "failing_before", "failing_after", "largest_node_move", "kept", "seconds")}
                          for o in r.get("operators") or []],
            "largest_node_move": r.get("largest_node_move"),
            "volume_change_percent": None if not v0 or v1 is None else 100.0 * (v1 - v0) / v0,
            "patches": r.get("patches"), "stage_seconds": r.get("seconds")}


def conformal(inp: Path) -> dict[str, Any]:
    """The corner skeleton of a deck's tetrahedra: how many faces are used more than twice (must be none) and how many
    edges of the faces used once are used an odd number of times (must be none: the skin is closed)."""
    import numpy as np

    from tests.agentic.oracles import inp_parse
    deck = inp_parse.parse(inp)
    index = deck.node_index()
    tets = [np.vectorize(index.__getitem__)(b.conn[:, :4]) for b in deck.blocks if b.type.upper().startswith("C3D4") or b.type.upper().startswith("C3D10")]
    if not tets:
        return {"tetrahedra": 0, "ok": True}
    t = np.concatenate(tets)
    faces = np.sort(np.concatenate([t[:, list(f)] for f in ((0, 1, 2), (0, 1, 3), (0, 2, 3), (1, 2, 3))]), axis=1)
    uniq, count = np.unique(faces, axis=0, return_counts=True)
    skin = uniq[count == 1]
    edges = np.concatenate([skin[:, [0, 1]], skin[:, [1, 2]], skin[:, [0, 2]]])
    _, edge_count = np.unique(edges, axis=0, return_counts=True)
    over, odd = int((count > 2).sum()), int((edge_count % 2 == 1).sum())
    return {"tetrahedra": len(t), "faces_used_more_than_twice": over, "skin_faces": len(skin), "skin_edges_used_odd_times": odd, "ok": over == 0 and odd == 0}


CCX_MAX_NODES = 2_000_000      # --ccx-max-nodes: above it the quick CalculiX run is skipped and the row says so


def deck_checks(inp: Path, summary: dict[str, Any], out: Path, timeout: float) -> dict[str, Any]:
    """inp_validate and the pilot's quick CalculiX run on one deck. A deck above CCX_MAX_NODES is validated and not
    solved ("solved": None; the pilot run solves those decks)."""
    import run_pilot as RP

    from tests.agentic.oracles import inp_validate
    rep = inp_validate.validate({"inp": str(inp), "summary": summary, "expect": {"order": summary.get("order", 2)}})
    failed = [c["name"] for c in rep.checks if c["status"] == "fail"]
    row = {"id": hashlib.sha256(str(inp).encode()).hexdigest()[:12], "mesh": {"deck": str(inp), "nodes": summary.get("num_nodes")}}
    ccx = RP.ccx_quick(row, out, min(timeout, 600.0), CCX_MAX_NODES) or {"status": "skip", "reason": "no deck"}
    skipped = ccx.get("status") == "skip" and "--ccx-max-nodes" in str(ccx.get("reason"))
    solved = None if skipped else ccx.get("status") in ("pass", "warn")          # "warn" = CalculiX answered and printed a *WARNING
    return {"inp_validate_failed": failed, "ccx": ccx, "solved": solved, "ok": not failed and solved is not False}


def repair_run(svc: B.Service, pid: str, out: Path, mode: str, deterministic: bool, timeout: float) -> dict[str, Any]:
    res = B.mesh_job(svc, pid, {"repair": mode, "deterministic": deterministic}, out, timeout=timeout, keep_project_settings=True)
    row: dict[str, Any] = {"repair": mode, "deterministic": deterministic, "job": res["status"], "seconds": round(res["seconds"], 2)}
    if res["status"] != "succeeded":
        row["why"] = res["error"]
        return row
    s = res["summary"]
    row.update(elements=s["num_elements"], nodes=s["num_nodes"], **gate_counts(s), report=repair_facts(s),
               deck_sha256=hashlib.sha256(res["inp"].read_bytes()).hexdigest())
    if mode == "auto" and deterministic and row["report"].get("changed"):      # the rows of a repaired deck (PR-C2)
        row["conformal"] = conformal(res["inp"])
        row["deck"] = deck_checks(res["inp"], s, out, timeout)
    return row


def repair_part(svc: B.Service, path: Path, label: str, out: Path, runs: int, timeout: float, expect: str | None) -> dict[str, Any]:
    """One part: `runs` normal runs and one deterministic run, each with repair off and auto. expect: "rescue" (the
    part fails without repair and must not with it), "untouched" (nothing to repair), None (reported, graded on
    what the runs show)."""
    imp = svc.import_file(path, timeout=timeout)
    part: dict[str, Any] = {"part": label, "file": str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path),
                            "expect": expect, "import": imp["job"]["status"], "runs": []}
    try:
        if imp["topology"] is None:
            part.update(gates={"import": False}, why=str(imp["job"].get("error") or "")[:300])
            return part
        for i in range(runs + 1):
            deterministic = i == runs
            for mode in ("off", "auto"):
                part["runs"].append(repair_run(svc, imp["pid"], out / label / f"{'det' if deterministic else i}_{mode}", mode, deterministic, timeout))
    finally:
        svc.drop(imp["pid"])
    rows = part["runs"]
    ok = [r for r in rows if r["job"] == "succeeded"]
    det = {r["repair"]: r for r in ok if r["deterministic"]}
    auto = [r for r in ok if r["repair"] == "auto"]
    off = [r for r in ok if r["repair"] == "off"]
    gates: dict[str, Any] = {"jobs": len(ok) == len(rows)}
    if len(det) == 2:
        if not det["auto"]["report"].get("changed"):
            gates["untouched"] = det["auto"]["deck_sha256"] == det["off"]["deck_sha256"]
        # "never worse" as worded in decision D4 of the Wave D plan (PR-D7; mesh0_mesher.repair.report.never_worse): the
        # failing count never higher, failing plus warned never higher except where the finer re-mesh takes the mesh
        # from FAIL to not FAIL, the verdict never worse. The readings are reported beside the row, with the Wave C
        # plan's first wording as its own column (false whenever a rescued element becomes a warned one: PR-C3)
        from mesh0_mesher.repair.report import never_worse

        graded = never_worse(det["off"], det["auto"], det["auto"].get("report"))
        gates["never_worse"] = graded["ok"]
        part["never_worse_readings"] = graded
        part["never_worse_counts"] = {k: {"off": det["off"][k], "auto": det["auto"][k]} for k in ("failed", "warned", "verdict")}
        part["never_worse_counts"]["failed_or_warned"] = {m: det[m]["failed"] + det[m]["warned"] for m in ("off", "auto")}
        for key in ("conformal", "deck"):
            if key in det["auto"]:
                gates[key] = bool(det["auto"][key]["ok"])
    fails_without = bool(off) and all(r["verdict"] == "fail" for r in off)
    rescued = bool(auto) and all(r["verdict"] in ("pass", "warn") for r in auto)
    api = max((r["report"].get("api") or 0 for r in auto), default=0)
    part["rescue"] = {"fails_without_repair": fails_without, "passes_with_repair": rescued, "gated": api >= 2 and expect == "rescue"}
    if part["rescue"]["gated"]:
        gates["rescue"] = fails_without and rescued
    if expect == "untouched":
        gates["nothing_to_repair"] = all(r["report"].get("status") == "clean" and not r["report"].get("changed") for r in auto)
    part["gates"] = gates
    return part


def repair_bench(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="bench_wave_c.py repair")
    ap.add_argument("files", nargs="*", type=Path, help="further CAD files (the impeller, pilot models): reported")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--only", default="", help="comma-separated corpus ids")
    ap.add_argument("--no-corpus", action="store_true", help="only the files given on the command line")
    ap.add_argument("--runs", type=int, default=5, help="normal runs per part (the plan: 5), plus 1 deterministic run")
    ap.add_argument("--timeout", type=float, default=1800.0)
    ap.add_argument("--gate-files", action="store_true", help="gate the files of the command line as rescue parts")
    ap.add_argument("--all-corpus", action="store_true", help="every corpus part with a STEP file (never worse on the whole corpus: reported; use --runs 0)")
    ap.add_argument("--ccx-max-nodes", type=int, default=CCX_MAX_NODES, help="repaired decks above this are validated, not solved (the pilot run solves them)")
    ap.add_argument("--table", type=Path, default=None, help="also write the never-worse counts of every part meshed both ways as one small "
                    "JSON table (with --all-corpus --runs 0: services/mesher/tests/fixtures/wd7_never_worse_corpus.json, read by test_wd7_carried.py)")
    a = ap.parse_args(argv)
    a.out.mkdir(parents=True, exist_ok=True)
    globals()["CCX_MAX_NODES"] = a.ccx_max_nodes
    only = {x for x in a.only.split(",") if x}
    geoms = {g["id"]: g for g in B.manifest()["geometries"]}
    todo: list[tuple[Path, str, str | None]] = []
    if not a.no_corpus:
        for gid, expect in [(g, "rescue") for g in REPAIR_RESCUE] + [(g, "untouched") for g in REPAIR_UNTOUCHED]:
            if not only or gid in only:
                todo.append((CORPUS / geoms[gid]["files"]["step"]["path"], gid, expect))
    if a.all_corpus:
        listed = {label for _, label, _ in todo}
        todo += [(CORPUS / g["files"]["step"]["path"], gid, None) for gid, g in geoms.items() if "step" in g["files"] and gid not in listed]
    todo += [(f.resolve(), f.stem, "rescue" if a.gate_files else None) for f in a.files]
    svc = B.Service(a.out.resolve() / "data")
    parts = []
    try:
        for path, label, expect in todo:
            part = repair_part(svc, path, label, a.out.resolve(), a.runs, a.timeout, expect)
            parts.append(part)
            for r in part["runs"]:
                rep = r.get("report") or {}
                print(f"{label:22s} {'det' if r['deterministic'] else 'run':3s} repair {r['repair']:4s} {r['job']:9s} "
                      + (f"{r['verdict']:4s} failed {r['failed']:>5} warned {r['warned']:>6} | stage {rep.get('status')}: failing {rep.get('failing_before')} -> "
                         f"{rep.get('failing_after')} {rep.get('by_cause') or ''} curved only {rep.get('curved_only')} | {r['seconds']} s (stage {rep.get('stage_seconds')} s)"
                         if r["job"] == "succeeded" else r.get("why", "")), flush=True)
            print(f"{label:22s} gates {part['gates']}  rescue {part['rescue'] if 'rescue' in part else ''}", flush=True)
    finally:
        svc.close()
    gated = [p for p in parts if p["expect"] is not None]
    failed = [p["part"] for p in gated if not all(p["gates"].values())]
    not_gated_yet = [p["part"] for p in parts if p["expect"] == "rescue" and not p.get("rescue", {}).get("gated")]
    # never worse over everything that was run: the parts whose deterministic pair gave two meshes
    pairs = [p for p in parts if "never_worse" in p.get("gates", {})]
    sweep = {"parts": len(parts), "meshed_both_ways": len(pairs),
             "never_worse": sum(bool(p["gates"]["never_worse"]) for p in pairs),
             "as_first_worded": sum(bool(p["never_worse_readings"]["as_first_worded"]) for p in pairs),
             "remesh_exception": [p["part"] for p in pairs if p["never_worse_readings"]["remesh_exception"]],
             "changed": [p["part"] for p in pairs if "untouched" not in p["gates"]],
             "unchanged_bit_for_bit": sum(bool(p["gates"].get("untouched")) for p in pairs),
             "not_never_worse": [p["part"] for p in pairs if not p["gates"]["never_worse"]],
             "not_as_first_worded": [p["part"] for p in pairs if not p["never_worse_readings"]["as_first_worded"]],
             "not_meshed_both_ways": [p["part"] for p in parts if p not in pairs]}
    print(f"never worse (decision D4): {sweep['never_worse']} of {sweep['meshed_both_ways']} parts meshed both ways"
          f"{' (finer re-mesh exception: ' + ', '.join(sweep['remesh_exception']) + ')' if sweep['remesh_exception'] else ''}; "
          f"as first worded (reported): {sweep['as_first_worded']}; "
          f"{sweep['unchanged_bit_for_bit']} decks bit for bit unchanged, changed: {', '.join(sweep['changed']) or 'none'}")
    out = {"benchmark": "wave-c repair", "commit": B.commit(),
           "gate": {"parts": len(gated), "failed": failed, "rescue_reported_not_gated": not_gated_yet,
                    "rows_built": ["untouched", "never_worse", "rescue", "conformal", "deck"],
                    "rows_in_pytest": ["contract", "selections"]},
           "never_worse_sweep": sweep, "parts": parts}
    (a.out / "bench_wave_c_repair.json").write_text(json.dumps(out, indent=1, default=str) + "\n")
    if a.table is not None:
        a.table.write_text(json.dumps(never_worse_table(out), indent=1) + "\n")
    print(f"repair: {len(gated) - len(failed)} of {len(gated)} gated parts pass the rows built so far"
          + (f"; rescue reported, not gated: {', '.join(not_gated_yet)}" if not_gated_yet else "")
          + f"; {a.out / 'bench_wave_c_repair.json'}")
    return 1 if failed else 0


def never_worse_table(result: dict[str, Any]) -> dict[str, Any]:
    """The deterministic pairs of a repair benchmark as one small table: per part the gate counts without and with
    repair and the operators the repair kept or refused (what repair/report.never_worse grades)."""
    parts = {}
    for p in result["parts"]:
        det = {r["repair"]: r for r in p["runs"] if r["job"] == "succeeded" and r["deterministic"]}
        if len(det) != 2:
            continue
        parts[p["part"]] = {**{m: {k: det[m][k] for k in ("failed", "warned", "verdict")} for m in ("off", "auto")},
                            "operators": [{"name": o["name"], "kept": bool(o["kept"])} for o in det["auto"]["report"].get("operators") or []]}
    sweep = result["never_worse_sweep"]
    return {"from": "tests/agentic/pilot/bench_wave_c.py repair --all-corpus --runs 0 --table <this file>", "commit": result["commit"],
            "settings": "the product's defaults (C3D10, fineness 0.5), deterministic, repair off and auto",
            "changed": sweep["changed"], "remesh_exception": sweep["remesh_exception"], "not_as_first_worded": sweep["not_as_first_worded"],
            "not_meshed_both_ways": sweep["not_meshed_both_ways"], "parts": parts}


def deck_skin(inp: Path) -> dict[str, Any]:
    """The skin of the deck's tetrahedra, read with the audit's parser: faces used once, and how many of their edges
    are not used exactly twice (0: the mesh is closed and its skin is a manifold)."""
    import numpy as np

    _, _, inp_parse, _ = B.oracles()
    d = inp_parse.parse(str(inp))
    corners = np.concatenate([np.asarray(b.conn)[:, :4] for b in d.blocks if b.type in ("C3D4", "C3D10")])
    faces = np.sort(np.concatenate([corners[:, list(f)] for f in ((0, 1, 2), (0, 1, 3), (0, 2, 3), (1, 2, 3))]), axis=1)
    uniq, count = np.unique(faces, axis=0, return_counts=True)
    skin = uniq[count == 1]
    edges = np.concatenate([skin[:, [0, 1]], skin[:, [0, 2]], skin[:, [1, 2]]])
    _, used = np.unique(edges, axis=0, return_counts=True)
    return {"tetrahedra": int(len(corners)), "skin_triangles": int(len(skin)), "faces_used_more_than_twice": int((count > 2).sum()),
            "skin_edges_not_used_twice": int((used != 2).sum())}


def wrap_job(svc: B.Service, pid: str, gs: dict[str, Any], out: Path, timeout: float) -> dict[str, Any]:
    """One mesh job with the project's default settings and these: as B.mesh_job, and the failed job's diagnostics."""
    import time

    t0 = time.time()
    r = svc.client.post(f"/api/projects/{pid}/meshes", json={"name": "bench", "settings": {"global_settings": gs}})
    if r.status_code >= 400:
        return {"status": "rejected", "error": r.text[:500], "seconds": time.time() - t0, "summary": None, "inp": None, "diagnostics": None}
    job = svc.wait(r.json()["id"], timeout)
    res: dict[str, Any] = {"status": job["status"], "error": str(job.get("error") or "")[:500], "seconds": time.time() - t0, "summary": None,
                           "inp": None, "diagnostics": (job.get("result") or {}).get("diagnostics")}
    if job["status"] == "succeeded":
        mid = job["result"]["mesh_id"]
        res["summary"] = svc.client.get(f"/api/projects/{pid}/meshes/{mid}").json()
        out.mkdir(parents=True, exist_ok=True)
        res["inp"] = out / "mesh.inp"
        res["inp"].write_bytes(svc.client.get(f"/api/projects/{pid}/meshes/{mid}/export/inp").content)
        (out / "mesh.summary.json").write_text(json.dumps(res["summary"]))
        svc.client.delete(f"/api/projects/{pid}/meshes/{mid}")
    return res


def wrap_run(svc: B.Service, pid: str, label: str, out: Path, volume: float | None, percent: float | None, timeout: float,
             ccx_timeout: float) -> dict[str, Any]:
    """One job with `wrap: true` at default settings, graded on its summary and on its deck."""
    import run_pilot

    _, _, _, inp_validate = B.oracles()
    res = wrap_job(svc, pid, {"wrap": True}, out, timeout)
    row: dict[str, Any] = {"job": res["status"], "seconds": round(res["seconds"], 2)}
    if res["status"] != "succeeded":
        row["why"] = res["error"]
        return row
    s = res["summary"]
    w = s.get("wrap") or {}
    dist = w.get("distance") or {}
    row.update(elements=s["num_elements"], nodes=s["num_nodes"], **gate_counts(s),
               wrap={k: w.get(k) for k in ("api", "size", "volume", "reference_volume", "reference", "reference_exact", "volume_delta_percent",
                                           "closed", "units", "source_kind", "faces", "not_applied", "seconds_stage", "banner", "midside")},
               distance={k: dist.get(k) for k in ("max", "mean")}, thin_walls=len(w.get("thin_walls") or []),
               source={k: (w.get("source") or {}).get(k) for k in ("triangles", "closed", "open_edges", "nonmanifold_edges", "flipped_edges", "duplicates_dropped", "triangles_turned", "oriented_closed")})
    row["deck_skin"] = deck_skin(res["inp"])
    expect = {"volume": volume, "volume_rel": (percent or 1.0) / 100.0} if volume else {}
    try:
        v = inp_validate.validate({"inp": str(res["inp"]), "summary": s, "expect": expect, "quality": False})
        stats = v.extra.get("stats", {})
        row["deck"] = {"status": v.status, "checks": len(v.checks), "volume": stats.get("volume"), "volume_method": stats.get("volume_method"),
                       "failed": [{"name": c["name"], "expected": c["expected"], "actual": c["actual"]} for c in v.checks if c["status"] == "fail"][:8]}
    except Exception as e:  # the validator broke on this deck: a finding
        row["deck"] = {"status": "error", "error": f"{type(e).__name__}: {e}"[:500]}
    if volume and row["deck"].get("volume"):
        row["deck"]["volume_vs_truth_percent"] = (row["deck"]["volume"] - volume) / volume * 100.0
    row["ccx"] = run_pilot.ccx_quick({"id": label, "mesh": {"deck": str(res["inp"]), "nodes": s["num_nodes"]}}, out, ccx_timeout, 10 ** 9)
    banner = w.get("banner") or ""
    delta = w.get("volume_delta_percent")
    row["rows"] = {
        "job": True, "verdict": row["verdict"] in ("pass", "warn"),
        "closed": row["deck_skin"]["skin_edges_not_used_twice"] == 0 and row["deck_skin"]["faces_used_more_than_twice"] == 0 and w.get("closed") is True,
        "deck_valid": row["deck"]["status"] in ("pass", "warn"), "solved": (row["ccx"] or {}).get("status") in ("pass", "warn"),
        "distance_reported": isinstance(dist.get("max"), (int, float)) and math.isfinite(dist["max"]),
        # the banner is the first warning of the summary and names the numbers the report holds
        "banner": bool(banner) and (s.get("warnings") or [None])[0] == banner and f"{dist.get('max'):.3g}" in banner
                  and ((f"{delta:+.2f} %" in banner) if delta is not None else "delta not available" in banner),
    }
    if volume:
        row["rows"]["volume"] = row["deck"]["status"] != "error" and abs(row["deck"].get("volume_vs_truth_percent", 1e9)) <= percent
    return row


def wrap_part(svc: B.Service, path: Path, label: str, out: Path, runs: int, volume: float | None, percent: float | None,
              timeout: float, ccx_timeout: float, time_limit: float | None) -> dict[str, Any]:
    imp = svc.import_file(path, timeout=timeout)
    part: dict[str, Any] = {"part": label, "file": str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path),
                            "import": imp["job"]["status"], "import_seconds": round(imp["seconds"], 2), "runs": []}
    try:
        if imp["topology"] is None:
            part.update(gates={"import": False}, why=str(imp["job"].get("error") or "")[:300])
            return part
        plain = wrap_job(svc, imp["pid"], {}, out / label / "plain", timeout)
        offer = (plain["diagnostics"] or {}).get("wrap") if plain["status"] != "succeeded" else None
        part["without_wrap"] = {"job": plain["status"], "seconds": round(plain["seconds"], 2), "why": plain["error"][:300],
                                "category": (plain["diagnostics"] or {}).get("category"), "offer": offer,
                                "wrap_in_summary": bool((plain["summary"] or {}).get("wrap"))}
        if plain["summary"]:
            part["without_wrap"].update(gate_counts(plain["summary"]), elements=plain["summary"]["num_elements"])
        for i in range(runs):
            part["runs"].append(wrap_run(svc, imp["pid"], label, out / label / f"wrap_{i}", volume, percent, timeout, ccx_timeout))
    finally:
        svc.drop(imp["pid"])
    ok = [r for r in part["runs"] if r["job"] == "succeeded"]
    gates: dict[str, Any] = {"jobs": len(ok) == len(part["runs"]) and bool(ok)}
    for name in ("verdict", "closed", "deck_valid", "solved", "distance_reported", "banner", "volume"):
        if any(name in r["rows"] for r in ok):
            gates[name] = all(r["rows"].get(name) for r in ok)
    w0 = part["without_wrap"]
    # never unasked: the job without the flag carries no wrap; where it fails, the failure is offered the wrap and no more
    gates["never_unasked"] = not w0["wrap_in_summary"] and (w0["job"] == "succeeded" or bool(offer and offer.get("offered")))
    if time_limit is not None:
        gates["time"] = bool(ok) and max(r["seconds"] for r in ok) < time_limit
    part["gates"] = gates
    return part


def wrap_bench(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="bench_wave_c.py wrap")
    ap.add_argument("files", nargs="*", type=Path, help="further files (pilot models that do not mesh): reported")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--only", default="", help="comma-separated corpus ids")
    ap.add_argument("--no-corpus", action="store_true", help="only the files given on the command line")
    ap.add_argument("--runs", type=int, default=3, help="wrap runs per part")
    ap.add_argument("--timeout", type=float, default=900.0)
    ap.add_argument("--ccx-timeout", type=float, default=600.0)
    a = ap.parse_args(argv)
    a.out.mkdir(parents=True, exist_ok=True)
    only = {x for x in a.only.split(",") if x}
    geoms = {g["id"]: g for g in B.manifest()["geometries"]}
    todo: list[tuple[Path, str, bool, float | None, float | None]] = []
    if not a.no_corpus:
        for gated, rows in ((True, WRAP_GATED), (False, WRAP_REPORTED)):
            for gid, key, volume, percent in rows:
                if not only or gid in only:
                    todo.append((CORPUS / geoms[gid]["files"][key]["path"], gid, gated, volume, percent))
    todo += [(f.resolve(), f.stem, False, None, None) for f in a.files]
    svc = B.Service(a.out.resolve() / "data")
    parts = []
    try:
        for path, label, gated, volume, percent in todo:
            part = wrap_part(svc, path, label, a.out.resolve(), a.runs, volume, percent, a.timeout, a.ccx_timeout,
                             WRAP_D05_SECONDS if label == "D05" else None)
            part["gated"] = gated
            parts.append(part)
            w0 = part.get("without_wrap") or {}
            print(f"{label:22s} without the wrap: {w0.get('job')} {w0.get('verdict') or ''} {('[' + str(w0.get('category')) + '] ') if w0.get('category') else ''}"
                  f"{(w0.get('why') or '')[:110]} | offer {bool(w0.get('offer'))}", flush=True)
            for r in part["runs"]:
                if r["job"] != "succeeded":
                    print(f"{label:22s} wrap {r['job']}: {r.get('why', '')[:200]}", flush=True)
                    continue
                w, d = r["wrap"], r["deck"]
                delta = w["volume_delta_percent"]
                print(f"{label:22s} wrap {r['verdict']:4s} {r['elements']:>7,} el failed {r['failed']} warned {r['warned']} | volume {w['volume']:.6g} "
                      + (f"delta {delta:+.3f} %" if delta is not None else "no delta")
                      + (f" (deck vs truth {d['volume_vs_truth_percent']:+.3f} %)" if d.get("volume_vs_truth_percent") is not None else "")
                      + f" | distance max {r['distance']['max']:.4g} mean {r['distance']['mean']:.4g} | deck {d['status']} ccx {(r['ccx'] or {}).get('status')} "
                        f"({(r['ccx'] or {}).get('seconds')} s) | job {r['seconds']} s (stage {w['seconds_stage']} s)", flush=True)
            print(f"{label:22s} {'gates' if gated else 'rows (reported)'} {part['gates']}", flush=True)
    finally:
        svc.close()
    gated_parts = [p for p in parts if p["gated"]]
    failed = [p["part"] for p in gated_parts if not all(p["gates"].values())]
    out = {"benchmark": "wave-c wrap", "commit": B.commit(), "runs_per_part": a.runs,
           "gate": {"parts": len(gated_parts), "failed": failed,
                    "reported_not_gated": {p["part"]: all(p["gates"].values()) for p in parts if not p["gated"]}},
           "parts": parts}
    (a.out / "bench_wave_c_wrap.json").write_text(json.dumps(out, indent=1, default=str) + "\n")
    print(f"wrap: {len(gated_parts) - len(failed)} of {len(gated_parts)} gated parts pass C-WRAP"
          + (f" (failed: {', '.join(failed)})" if failed else "") + f"; {a.out / 'bench_wave_c_wrap.json'}")
    return 1 if failed else 0


KRC_SIZES = {"element_order": 2, "extend_size_from_boundary": False, "size_mode": "manual", "max_size": 5.81, "min_size": 0.15,
             "size_floor_from_defeature": False}      # the sizes of the Wave A full mesh (bench_instmesh.py)
KRC_CONTROL_C3D10 = 1_488_501                         # the tetrahedral job at these sizes (Wave A, Wave B, plan 3.7)
KRC_CONTROL_REPAIR = "off"                            # ... which was measured before the repair loop existed: the control
#                                                       pins it off (finding C8-11); with "auto" the loop changes the count
CROSSING = re.compile(r"^([\d,]+) bod(?:y was|ies were) left out of the volume mesh because")
BARE_SIGNAL = re.compile(r"crashed \(signal \d+\)")


def containment_facts(summary: dict[str, Any]) -> dict[str, Any]:
    """The crash-containment block of a summary as one flat row (None: the first launch made the whole mesh)."""
    c = summary.get("containment")
    if not c:
        return {"path": "as_asked", "attempts": 1, "fallbacks": [], "remeshed": [], "unmeshed": [], "unmeshed_bodies": 0}
    return {"path": c.get("path"), "attempts": c.get("attempts"), "fallbacks": [f.get("fallback") for f in c.get("fallbacks") or []],
            "isolated": c.get("isolated"), "unmeshed_bodies": c.get("unmeshed_bodies") or 0,
            "remeshed": [{k: u.get(k) for k in ("tag", "name", "reason")} for u in c.get("remeshed") or []],
            "unmeshed": [{k: u.get(k) for k in ("tag", "name", "reason")} | {"bodies": len(u.get("bodies") or [])} for u in c.get("unmeshed") or []]}


def krc_run(svc: B.Service, pid: str, bodies: int, out: Path, element_type: str, deterministic: bool, timeout: float,
            repair: str | None = None) -> dict[str, Any]:
    """One krc_actuator job at the Wave A sizes. ok: the job ended without a crash and every body is in the mesh or
    named with its reason. `repair`: the repair setting of the job (None: the product's default)."""
    gs = {**KRC_SIZES, "element_type": element_type, "deterministic": deterministic}
    if repair is not None:
        gs["repair"] = repair
    if element_type == "hexahedral":
        gs["hex_method"] = "auto"
    res = B.mesh_job(svc, pid, gs, out, timeout=timeout, keep_project_settings=True)
    row: dict[str, Any] = {"element_type": element_type, "deterministic": deterministic, "repair": gs.get("repair", "auto"),
                           "job": res["status"], "seconds": round(res["seconds"], 1)}
    if res["status"] != "succeeded":
        row.update(why=res["error"], crashed=bool(BARE_SIGNAL.search(res["error"] or "")), ok=False)
        return row
    s = res["summary"]
    crossing = sum(int(m.group(1).replace(",", "")) for w in s.get("warnings") or [] for m in [CROSSING.match(w)] if m)
    meshed = sum(1 for b in s["per_body"] if b["elements"] > 0)
    c = containment_facts(s)
    hexes = s.get("hex") or {}
    row.update(elements=s["num_elements"], nodes=s["num_nodes"], element_counts=s["element_counts"], **gate_counts(s),
               bodies=bodies, meshed_bodies=meshed, empty_bodies=len(s["per_body"]) - meshed, crossing_bodies=crossing,
               containment=c, retries=s.get("retries") or [], swept_bodies=hexes.get("swept_bodies"), hex_fraction=hexes.get("hex_fraction"),
               reasons=dict(collections.Counter((b.get("reason") or {}).get("code") for b in s["per_body"] if b.get("method") == "tet")),
               deck_bytes=res["inp"].stat().st_size)
    row["accounted"] = meshed + crossing + c["unmeshed_bodies"] == bodies and row["empty_bodies"] == 0
    row["ok"] = bool(row["accounted"])
    return row


def krc_bench(path: Path, out: Path, runs: int, control: bool, timeout: float) -> dict[str, Any]:
    """The krc_actuator row of C-HEX: `runs` normal and `runs` deterministic hex jobs, and the tetrahedral control
    (deterministic, repair off: the job that made 1,488,501 C3D10 in Wave A and Wave B).

    The jobs run under the product's own time limit (Wave D decision D5 b: 30 minutes and 4 s per distinct body of an
    instanced job, at most 2 hours; krc_actuator: 313 distinct bodies, 3,052 s), relaunches included. Set
    MESH0_JOB_TIMEOUT_S to measure with another limit; `timeout` is only how long this script waits."""
    svc = B.Service(out / "krc_data")
    row: dict[str, Any] = {"file": path.name, "job_timeout_s": os.environ.get("MESH0_JOB_TIMEOUT_S") or "product rule (decision D5 b)", "runs": []}
    try:
        imp = svc.import_file(path, healing=B.LARGE, timeout=timeout)
        row.update({"import": imp["job"]["status"], "import_seconds": round(imp["seconds"], 1)})
        if imp["topology"] is None:
            row.update(gate=False, why=str(imp["job"].get("error") or "")[:300])
            return row
        bodies = len(imp["topology"]["bodies"])
        row["bodies"] = bodies
        todo = [("hexahedral", d) for d in [False] * runs + [True] * runs] + ([("tetrahedral", True)] if control else [])
        for i, (et, det) in enumerate(todo):
            r = krc_run(svc, imp["pid"], bodies, out / "krc_decks" / str(i), et, det, timeout,
                        repair=KRC_CONTROL_REPAIR if et == "tetrahedral" else None)
            row["runs"].append(r)
            c = r.get("containment") or {}
            print(f"krc_actuator {et[:3]} {'det' if det else 'run'} {r['job']:9s} {r['seconds']:>7} s "
                  + (f"{r['elements']:,} elements {r['element_counts']} verdict {r['verdict']} | bodies {r['meshed_bodies']} meshed, "
                     f"{r['crossing_bodies']} crossing, {c.get('unmeshed_bodies')} unmeshed {[(u['name'], u['reason']) for u in c.get('unmeshed', [])]} | "
                     f"meshed again alone {[u['name'] for u in c.get('remeshed', [])]} | "
                     f"path {c.get('path')} attempts {c.get('attempts')} | swept {r.get('swept_bodies')}"
                     if r["job"] == "succeeded" else r.get("why", "")), flush=True)
            (out / "bench_wave_c_krc.json").write_text(json.dumps(row, indent=1, default=str) + "\n")
    finally:
        svc.close()
    hexes = [r for r in row["runs"] if r["element_type"] == "hexahedral"]
    ctl = [r for r in row["runs"] if r["element_type"] == "tetrahedral"]
    row["gates"] = {"normal": sum(r["ok"] for r in hexes if not r["deterministic"]) == runs,
                    "deterministic": sum(r["ok"] for r in hexes if r["deterministic"]) == runs}
    if ctl:
        row["gates"]["control"] = all(r["job"] == "succeeded" and (r.get("element_counts") or {}).get("C3D10") == KRC_CONTROL_C3D10 for r in ctl)
    row["gate"] = all(row["gates"].values())
    (out / "bench_wave_c_krc.json").write_text(json.dumps(row, indent=1, default=str) + "\n")
    return row


def hex_bench(argv: list[str]) -> int:
    """C-HEX: the rows carried from Wave B through bench_wave_b.py's B-HEX protocol (5 normal runs and 1
    deterministic run per part and order). Since PR-C6 the three rows pass 12 of 12. The solver of each deck check is
    the oracle's choice by deck size (ccx_check.solver_for): B04's decks of 227,180 and 276,272 nodes take the
    iterative solver (about 7 minutes each, 1.4 GB), B03's of 111,601 nodes the direct one (about 5 minutes, 9.6 GB:
    run nothing else that is large beside it). --krc: the krc_actuator row (PR-C7), see the module text."""
    ap = argparse.ArgumentParser(prog="bench_wave_c.py hex")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--only", default=",".join(HEX_CARRIED), help="comma-separated corpus ids (default: the carried rows; \"\" for none)")
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--krc", type=Path, default=None, help="krc_actuator.step: the crash row (PR-C7)")
    ap.add_argument("--krc-runs", type=int, default=3, help="normal runs, and as many deterministic ones (the gate: 3)")
    ap.add_argument("--krc-control", action="store_true", help="also the tetrahedral control at the same sizes")
    ap.add_argument("--krc-timeout", type=float, default=3600.0)
    a = ap.parse_args(argv)
    code = B.hex_bench(["--out", str(a.out), "--only", a.only, "--runs", str(a.runs), "--no-compare"]) if a.only else 0
    if a.krc is not None:
        a.out.mkdir(parents=True, exist_ok=True)
        row = krc_bench(a.krc.resolve(), a.out.resolve(), a.krc_runs, a.krc_control, a.krc_timeout)
        print(f"krc_actuator in hex: gates {row.get('gates')}; {a.out / 'bench_wave_c_krc.json'}")
        code = code or (0 if row.get("gate") else 1)
    return code


# ---- crash containment under load (PR-C7) --------------------------------------------------------------------------------
TEXT_STEP = {"id": "df_text", "name": "Text and logos", "kind": "defeature", "enabled": True, "feature": "text", "max_size": None, "faces": []}


def impeller_recipe(svc: B.Service, path: Path, timeout: float) -> str:
    """A project with the impeller and its whole Wave A recipe (as bench_imp.py --defeature builds it): the automatic
    text defeature step, then the virtual-topology suggestion of the defeatured part. Returns the project id."""
    from bench_imp import round_limit_up

    c = svc.client
    imp = svc.import_file(path, timeout=timeout)
    if imp["topology"] is None:
        raise RuntimeError(f"import failed: {imp['job'].get('error')}")
    pid = imp["pid"]

    def rebuild(settings: dict[str, Any]) -> dict[str, Any]:
        assert c.put(f"/api/projects/{pid}/mesh-settings", json=settings).status_code == 200
        j = svc.wait(c.post(f"/api/projects/{pid}/geometry/reprocess", json=settings["healing"]).json()["id"], timeout)
        if j["status"] != "succeeded":
            raise RuntimeError(f"rebuild failed: {j.get('error')}")
        return c.get(f"/api/projects/{pid}/geometry/topology").json()

    settings = c.get(f"/api/projects/{pid}/mesh-settings").json()
    settings["defeature_steps"] = [TEXT_STEP]
    topo = rebuild(settings)
    sug = (topo.get("suggested") or {}).get("virtual_topology")
    if not sug:
        raise RuntimeError("the topology report suggests no virtual-topology operation after the defeature step")
    limit, scale = round_limit_up(sug["limit"]), imp["topology"].get("scale_applied") or 1.0
    settings = c.get(f"/api/projects/{pid}/mesh-settings").json()
    settings["operations"] = [{"id": "op_bench_faces", "kind": "merge_faces", "max_width": limit, "scale": scale},
                              {"id": "op_bench_edges", "kind": "collapse_edges", "max_length": limit, "scale": scale}]
    rebuild(settings)
    return pid


def job_row(j: dict[str, Any], seconds: float) -> dict[str, Any]:
    """How a mesh job ended: with a mesh, with a named reason, or with a bare signal."""
    row: dict[str, Any] = {"job": j["status"], "seconds": round(seconds, 1)}
    if j["status"] == "succeeded":
        s = j["result"]["summary"]
        row.update(outcome="mesh", elements=s["num_elements"], **gate_counts(s), containment=containment_facts(s), retries=s.get("retries") or [])
    else:
        err = str(j.get("error") or "")
        row.update(outcome="bare_signal" if BARE_SIGNAL.search(err) or j["status"] != "failed" else "named_reason", why=err[:400])
    return row


def stress_bench(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="bench_wave_c.py stress")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--impeller", type=Path, default=None, help="impeller_gmn50.step: jobs of its whole recipe, several at a time")
    ap.add_argument("--jobs", type=int, default=10)
    ap.add_argument("--at-once", type=int, default=2)
    ap.add_argument("--jaw", type=Path, default=None, help="so101_moving_jaw.step: default jobs, one at a time")
    ap.add_argument("--jaw-runs", type=int, default=4)
    ap.add_argument("--timeout", type=float, default=1800.0)
    a = ap.parse_args(argv)
    # absolute before the service starts: it changes the working directory
    a.out, a.impeller, a.jaw = a.out.resolve(), a.impeller and a.impeller.resolve(), a.jaw and a.jaw.resolve()
    a.out.mkdir(parents=True, exist_ok=True)
    out: dict[str, Any] = {"benchmark": "wave-c stress (crash containment under load)", "commit": B.commit(), "gates": {}}
    svc = B.Service(a.out.resolve() / "data")
    try:
        c = svc.client
        if a.impeller is not None:
            pids = [impeller_recipe(svc, a.impeller.resolve(), a.timeout) for _ in range(a.at_once)]   # a project runs one mesh job at a time
            rows: list[dict[str, Any]] = []
            while len(rows) < a.jobs:
                batch = []
                for pid in pids[: a.jobs - len(rows)]:
                    settings = c.get(f"/api/projects/{pid}/mesh-settings").json()
                    batch.append((pid, time.time(), c.post(f"/api/projects/{pid}/meshes", json={"name": f"stress {len(rows) + len(batch)}", "settings": settings}).json()["id"]))
                for pid, t0, job_id in batch:
                    j = svc.wait(job_id, a.timeout)
                    rows.append({"side_by_side": len(batch), **job_row(j, time.time() - t0)})
                    if j["status"] == "succeeded":
                        c.delete(f"/api/projects/{pid}/meshes/{j['result']['mesh_id']}")
                    print(f"impeller recipe job {len(rows):2d}: {json.dumps(rows[-1], default=str)[:420]}", flush=True)
            out["impeller"] = {"file": a.impeller.name, "jobs": rows, "at_once": a.at_once,
                               "with_a_mesh": sum(r["outcome"] == "mesh" for r in rows), "relaunched": sum(r.get("containment", {}).get("attempts", 1) > 1 for r in rows)}
            out["gates"]["impeller_every_job_ends_with_a_mesh"] = out["impeller"]["with_a_mesh"] == a.jobs
        if a.jaw is not None:
            imp = svc.import_file(a.jaw.resolve(), timeout=a.timeout)
            rows = []
            for i in range(a.jaw_runs if imp["topology"] is not None else 0):
                t0 = time.time()
                settings = c.get(f"/api/projects/{imp['pid']}/mesh-settings").json()
                j = svc.wait(c.post(f"/api/projects/{imp['pid']}/meshes", json={"name": f"jaw {i}", "settings": settings}).json()["id"], a.timeout)
                rows.append(job_row(j, time.time() - t0))
                rows[-1]["relaunches"] = sum("retrying once with" in l["text"] for l in j.get("log") or [])
                print(f"moving jaw job {i + 1}: {json.dumps(rows[-1], default=str)[:420]}", flush=True)
            out["jaw"] = {"file": a.jaw.name, "import": imp["job"]["status"], "jobs": rows, "outcomes": dict(collections.Counter(r["outcome"] for r in rows))}
            out["gates"]["jaw_never_a_bare_signal"] = bool(rows) and all(r["outcome"] in ("mesh", "named_reason") for r in rows)
    finally:
        svc.close()
    (a.out / "bench_wave_c_stress.json").write_text(json.dumps(out, indent=1, default=str) + "\n")
    print(f"stress: gates {out['gates']}; {a.out / 'bench_wave_c_stress.json'}")
    return 0 if out["gates"] and all(out["gates"].values()) else 1


BENCHMARKS = {"repair": repair_bench, "wrap": wrap_bench, "hex": hex_bench, "stress": stress_bench}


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
