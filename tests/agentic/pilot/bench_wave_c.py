#!/usr/bin/env python3
"""Wave C benchmarks (docs/qa-audit/WAVE_C_PLAN.md section 6), one sub-command per gate.

    python3 tests/agentic/pilot/bench_wave_c.py repair --out <dir>                     # C-REPAIR on the corpus rows
    python3 tests/agentic/pilot/bench_wave_c.py repair --out <dir> pilot-models/mit-corpus/impeller_gmn50.step ...
    python3 tests/agentic/pilot/bench_wave_c.py wrap --out <dir>                       # C-WRAP   (PR-C4)
    python3 tests/agentic/pilot/bench_wave_c.py hex --out <dir>                        # C-HEX    (PR-C6, PR-C7)

Every job goes through the product's job manager (the FastAPI application in this process, its workers in child
processes, a data directory of its own under --out), as in bench_wave_b.py, whose helpers this file uses.

`repair` (the operators: PR-C2 and PR-C3): every part is meshed with default settings
`--runs` times normally and once deterministically, with `repair: "off"` and with `repair: "auto"`. Per run: the
verdict, failing and warned elements, the repair report (status, failing elements before and after by cause,
operators, largest node move, volume change, time of the stage) and the deck's hash. Rows of the C-REPAIR gate:

  untouched     a run in which the repair stage changed nothing gives, deterministically, the deck of `repair: "off"`
                bit for bit (gated from PR-C1)
  never_worse   failing and warned elements with repair are at most those without, deterministic pair (gated from PR-C1)
  never_worse_sum  the same pair: the failing count, and the failing and warned counts together, are at most those
                without repair. This is the rule the loop's patch operators keep since PR-C2 (a rescued element is, as
                a rule, a warned one afterwards, so the warned count alone can rise while no element got worse: PR-C3's
                finding)
  never_worse_verdict  the same pair: no more failing elements and no worse verdict. The rule of the last operator: the
                re-mesh with a finer local size may bring warned elements only when it takes the mesh from elements
                that fail the gate to none (the FreeCAD blower of the pilot suite: 45 failing to 0, 200 warned to 529)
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

The krc row of `hex` is not built yet: it exits 3 with the PR that brings it, like bench_wave_b.py's rows did before
their PRs. `hex` runs the carried rows of Wave B (B03, G03 after its recipe, B04 after its recipe) with
bench_wave_b.py's own B-HEX protocol.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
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
        gates["never_worse"] = det["auto"]["failed"] <= det["off"]["failed"] and det["auto"]["warned"] <= det["off"]["warned"]
        # reported beside the row (PR-C3): an element lifted over the fail line is, as a rule, a warned one afterwards, so
        # the warned count alone can rise while no element got worse; the sum of both says whether one did
        part["never_worse_counts"] = {k: {"off": det["off"][k], "auto": det["auto"][k]} for k in ("failed", "warned")}
        part["never_worse_counts"]["failed_or_warned"] = {m: det[m]["failed"] + det[m]["warned"] for m in ("off", "auto")}
        gates["never_worse_sum"] = (det["auto"]["failed"] <= det["off"]["failed"]
                                    and det["auto"]["failed"] + det["auto"]["warned"] <= det["off"]["failed"] + det["off"]["warned"])
        # the third reading, the rule of the last operator: the verdict is not worse and no more elements fail (the
        # re-mesh with a finer local size may bring warned elements when it takes the mesh from FAIL to not FAIL)
        order = ("pass", "warn", "fail")
        gates["never_worse_verdict"] = (det["auto"]["failed"] <= det["off"]["failed"]
                                        and order.index(det["auto"]["verdict"]) <= order.index(det["off"]["verdict"]))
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
    pairs = [p for p in parts if "never_worse_sum" in p.get("gates", {})]
    sweep = {"parts": len(parts), "meshed_both_ways": len(pairs),
             "never_worse": sum(bool(p["gates"]["never_worse"]) for p in pairs), "never_worse_sum": sum(bool(p["gates"]["never_worse_sum"]) for p in pairs),
             "changed": [p["part"] for p in pairs if "untouched" not in p["gates"]],
             "unchanged_bit_for_bit": sum(bool(p["gates"].get("untouched")) for p in pairs),
             "not_never_worse_sum": [p["part"] for p in pairs if not p["gates"]["never_worse_sum"]],
             "not_meshed_both_ways": [p["part"] for p in parts if p not in pairs]}
    print(f"never worse: {sweep['never_worse_sum']} of {sweep['meshed_both_ways']} parts meshed both ways (failed, and failed + warned, not above repair off); "
          f"{sweep['unchanged_bit_for_bit']} decks bit for bit unchanged, changed: {', '.join(sweep['changed']) or 'none'}")
    out = {"benchmark": "wave-c repair", "commit": B.commit(),
           "gate": {"parts": len(gated), "failed": failed, "rescue_reported_not_gated": not_gated_yet,
                    "rows_built": ["untouched", "never_worse", "never_worse_sum", "never_worse_verdict", "rescue", "conformal", "deck"],
                    "rows_in_pytest": ["contract", "selections"]},
           "never_worse_sweep": sweep, "parts": parts}
    (a.out / "bench_wave_c_repair.json").write_text(json.dumps(out, indent=1, default=str) + "\n")
    print(f"repair: {len(gated) - len(failed)} of {len(gated)} gated parts pass the rows built so far"
          + (f"; rescue reported, not gated: {', '.join(not_gated_yet)}" if not_gated_yet else "")
          + f"; {a.out / 'bench_wave_c_repair.json'}")
    return 1 if failed else 0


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


def hex_bench(argv: list[str]) -> int:
    """C-HEX: the rows carried from Wave B through bench_wave_b.py's B-HEX protocol (5 normal runs and 1
    deterministic run per part and order). Since PR-C6 the three rows pass 12 of 12. The solver of each deck check is
    the oracle's choice by deck size (ccx_check.solver_for): B04's decks of 227,180 and 276,272 nodes take the
    iterative solver (about 7 minutes each, 1.4 GB), B03's of 111,601 nodes the direct one (about 5 minutes, 9.6 GB:
    run nothing else that is large beside it). The krc_actuator row is PR-C7's."""
    ap = argparse.ArgumentParser(prog="bench_wave_c.py hex")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--only", default=",".join(HEX_CARRIED), help="comma-separated corpus ids (default: the carried rows)")
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--krc", type=Path, default=None, help="krc_actuator.step: the crash row (PR-C7)")
    a = ap.parse_args(argv)
    if a.krc is not None:
        raise B.NotBuilt("C-HEX krc_actuator row: crash containment comes with PR-C7")
    return B.hex_bench(["--out", str(a.out), "--only", a.only, "--runs", str(a.runs), "--no-compare"])


BENCHMARKS = {"repair": repair_bench, "wrap": wrap_bench, "hex": hex_bench}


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
