#!/usr/bin/env python3
"""Wave A benchmark B-IMP, virtual-topology rows (docs/qa-audit/WAVE_A_PLAN.md section 6; PR-A5).

The impeller pilot model through the real service (FastAPI app in this process, worker subprocesses, the job
crash guard included), as the workspace does it:

  1. import, read the topology report's virtual-topology suggestion,
  2. accept it: the `merge_faces` and `collapse_edges` operations at the suggested limit, geometry rebuilt,
  3. default mesh (C3D10, fineness 0.5, automatic sizes): `--hxt-runs` runs on 4 threads and one deterministic run,
  4. inp_validate and the pilot's quick ccx check on the deterministic run's deck.

Gate (plan): PASS or WARN in every run with sicn_fail = inverted = jacobian_fail = non_finite = 0; volume change
under 0.5 %; quality gate constants as pinned below; deck valid and accepted by ccx. `--baseline` adds one mesh of
the part as imported, for the before / after row. Writes bench_imp.json and bench_imp.md into --out.

`--defeature` runs the plan's whole automatic recipe (PR-A6 gate run): the automatic "Text and logos" defeature step
(PR-A4) is applied first, the geometry rebuilt, and the virtual-topology suggestion of the DEFEATURED part accepted;
the volume gate then counts the change of both steps against the part as imported.

    python3 tests/agentic/pilot/bench_imp.py pilot-models/mit-corpus/impeller_gmn50.step --out /tmp/bench_imp --baseline
    python3 tests/agentic/pilot/bench_imp.py pilot-models/mit-corpus/impeller_gmn50.step --out /tmp/bench_imp_full --defeature

Exit code 0 when every gate row passes, 1 when one fails, 2 when the harness broke.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
HERE = Path(__file__).resolve().parent
SHA256_PREFIX = "108a9c32124e4558"      # impeller_gmn50.step of the MIT pilot corpus
FAIL_RULES = ("sicn_fail", "inverted", "jacobian_fail", "non_finite")
# worker/quality.py on main 402d62f (the plan's reference): the gate must be met with these, unchanged
GATE_CONSTANTS = {"JACOBIAN_FAIL": 0.025, "JACOBIAN_WARN": 0.1, "SICN_FAIL": 0.01, "ASPECT_WARN": 10.0, "ASPECT_HARD": 30.0,
                  "SHAPE_FACTOR_WARN": 1e-4, "SKEWNESS_WARN": 0.9, "LAYER_ASPECT_WARN": 100.0, "WARN_FRACTION": 0.0005}


def round_limit_up(v: float) -> float:
    """Three significant digits, rounded up: what the workspace stores when the suggestion is accepted
    (apps/web/src/lib/virtualTopology.ts roundLimitUp)."""
    p = 10 ** (math.floor(math.log10(v)) - 2)
    return float(f"{math.ceil(v / p - 1e-9) * p:.3g}")


def guard_cell(g: dict | None) -> str:
    """The curve guard column of the table: elements that failed only when curved, straightened, largest node move."""
    if g is None:
        return "did not run"
    if not g.get("curved_only"):
        return "nothing to do"
    return f"{g['straightened']} of {g['curved_only']} straightened, largest move {g['largest_move']:.3g}" + (f", {g['left']} left" if g.get("left") else "")


class Service:
    """The FastAPI app in this process with a throwaway data directory."""

    def __init__(self, data_dir: Path):
        os.environ["MESH0_DATA_DIR"] = str(data_dir)
        sys.path.insert(0, str(ROOT / "services" / "mesher"))
        from fastapi.testclient import TestClient

        from mesh0_mesher.main import app
        self.client = TestClient(app)
        self.client.__enter__()

    def close(self) -> None:
        self.client.__exit__(None, None, None)

    def wait(self, job_id: str, timeout: float) -> dict:
        t0 = time.time()
        while time.time() - t0 < timeout:
            j = self.client.get(f"/api/jobs/{job_id}").json()
            if j["status"] in ("succeeded", "failed", "cancelled"):
                return j
            time.sleep(0.5)
        self.client.post(f"/api/jobs/{job_id}/cancel")
        return {"status": "timeout", "error": f"no result in {timeout:.0f} s", "log": []}


def mesh_run(svc: Service, pid: str, settings: dict, name: str, deterministic: bool, timeout: float) -> dict:
    gs = {**settings.get("global_settings", {}), "deterministic": deterministic}
    t0 = time.time()
    m = svc.client.post(f"/api/projects/{pid}/meshes", json={"name": name, "settings": {**settings, "global_settings": gs}}).json()
    j = svc.wait(m["id"], timeout)
    row: dict = {"name": name, "deterministic": deterministic, "status": j["status"], "wall_seconds": round(time.time() - t0, 1)}
    if j["status"] != "succeeded":
        row["error"] = str(j.get("error") or "")[:600]
        return row
    s = j["result"]["summary"]
    rules = {r["id"]: r["count"] for r in s["gates"]["rules"]}
    row.update(mesh_id=next(x["id"] for x in svc.client.get(f"/api/projects/{pid}/meshes").json() if x["name"] == name),
               verdict=s["gates"]["verdict"], failed_elements=s["gates"]["failed_elements"], warned_elements=s["gates"]["warned_elements"],
               fail_rules={k: rules.get(k, 0) for k in FAIL_RULES}, elements=s["num_elements"], nodes=s["num_nodes"],
               job_seconds=s["wall_seconds"], algorithm_3d=s.get("algorithm_3d_used"), threads=s.get("threads_used"),
               retries=s.get("retries", []), high_order=(s.get("high_order") or {}).get("mode"),
               virtual_topology={k: (s.get("virtual_topology") or {}).get(k) for k in ("strip_faces", "short_edges", "max_deviation", "volume_delta_percent")})
    row["worst_sicn"] = next((q.get("min") for q in s.get("quality") or [] if q.get("name") == "sicn"), None)
    # Wave C PR-C3: what the curve guard did in this run (None: it did not run), and the repair report's outcome
    guard = (s.get("high_order") or {}).get("curve_guard")
    row["curve_guard"] = guard and {k: guard.get(k) for k in ("curved_only", "straightened", "left", "over_allowed_move", "straight_failing", "nodes_moved", "largest_move", "rounds")}
    row["repair"] = s.get("repair") and {"mode": s["repair"].get("mode"), "status": s["repair"].get("status"), "changed": s["repair"].get("changed"), "curved_only": s["repair"].get("curved_only")}
    row["gate"] = row["verdict"] in ("pass", "warn") and not any(row["fail_rules"].values())
    return row


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("model", type=Path)
    ap.add_argument("--out", type=Path, default=Path(tempfile.gettempdir()) / "bench_imp")
    ap.add_argument("--hxt-runs", type=int, default=5)
    ap.add_argument("--baseline", action="store_true", help="also mesh the part as imported (one HXT run)")
    ap.add_argument("--defeature", action="store_true", help="the whole automatic recipe: the text / logo defeature step first, then the suggestion")
    ap.add_argument("--timeout", type=float, default=900.0, help="per job, seconds")
    ap.add_argument("--any-file", action="store_true", help="do not insist on the impeller's sha256")
    a = ap.parse_args(argv)
    src = a.model.resolve()
    sha = hashlib.sha256(src.read_bytes()).hexdigest()
    if not sha.startswith(SHA256_PREFIX) and not a.any_file:
        print(f"{src.name}: sha256 {sha[:16]}… is not the benchmark input {SHA256_PREFIX}… (use --any-file)", file=sys.stderr)
        return 2
    a.out.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(ROOT))
    sys.path.insert(0, str(HERE))
    svc = Service(Path(tempfile.mkdtemp(prefix="mesh0_bench_imp_")))
    from mesh0_mesher.worker import quality as Q

    res: dict = {"benchmark": "B-IMP (automatic recipe: text defeature + virtual topology)" if a.defeature else "B-IMP (virtual topology rows)", "input": src.name, "sha256": sha, "cpu_count": os.cpu_count(),
                 "gate_constants": {k: getattr(Q, k) for k in GATE_CONSTANTS}, "runs": []}
    try:
        c = svc.client
        pid = c.post("/api/projects", json={"name": "bench B-IMP"}).json()["id"]
        t0 = time.time()
        with src.open("rb") as f:
            j = svc.wait(c.post(f"/api/projects/{pid}/geometry", files={"file": (src.name, f, "application/step")}).json()["id"], a.timeout)
        if j["status"] != "succeeded":
            print(f"import failed: {j.get('error')}", file=sys.stderr)
            return 2
        topo = c.get(f"/api/projects/{pid}/geometry/topology").json()
        sug = topo["suggested"].get("virtual_topology")
        res["import"] = {"seconds": round(time.time() - t0, 1), "stats": {k: topo["stats"][k] for k in ("bodies", "faces", "edges", "vertices", "volume", "area")},
                         "diagonal": topo["diagonal"], "suggestion": sug and {"limit": sug["limit"], "strip_faces": len(sug["strip_faces"]), "short_edges": len(sug["short_edges"]),
                                                                              "widths": sorted(round(s["width"], 6) for s in sug["strip_faces"])}}
        settings = c.get(f"/api/projects/{pid}/mesh-settings").json()
        if a.baseline:
            res["baseline"] = mesh_run(svc, pid, settings, "baseline", False, a.timeout)
            print("baseline", json.dumps(res["baseline"])[:400], flush=True)
        if a.defeature:
            # the automatic text / logo step (max_size None = healing.small_feature_fraction x diagonal), as the Defeature panel adds it
            settings["defeature_steps"] = [{"id": "df_text", "name": "Text and logos", "kind": "defeature", "enabled": True, "feature": "text", "max_size": None, "faces": []}]
            assert c.put(f"/api/projects/{pid}/mesh-settings", json=settings).status_code == 200
            t0 = time.time()
            j = svc.wait(c.post(f"/api/projects/{pid}/geometry/reprocess", json=settings["healing"]).json()["id"], a.timeout)
            if j["status"] != "succeeded":
                print(f"rebuild with the defeature step failed: {j.get('error')}", file=sys.stderr)
                return 2
            topo_d = c.get(f"/api/projects/{pid}/geometry/topology").json()
            d = topo_d.get("defeature") or {}
            tot = d.get("totals") or {}
            res["defeature"] = {"seconds": round(time.time() - t0, 1), "valid": d.get("valid"), "engines": d.get("engines"),
                                **{k: tot.get(k) for k in ("features_found", "features_removed", "features_failed", "features_skipped", "faces_before", "faces_after",
                                                           "volume_before", "volume_after", "volume_delta_percent")}}
            print("defeature", json.dumps(res["defeature"]), flush=True)
            if not d.get("valid") or not tot.get("features_removed"):
                print("the defeature step removed nothing or left an invalid solid", file=sys.stderr)
                return 2
            sug = topo_d["suggested"].get("virtual_topology")
            res["suggestion_after_defeature"] = sug and {"limit": sug["limit"], "strip_faces": len(sug["strip_faces"]), "short_edges": len(sug["short_edges"])}
            settings = c.get(f"/api/projects/{pid}/mesh-settings").json()
        if not sug:
            print("the topology report suggests no virtual-topology operation for this file", file=sys.stderr)
            return 2
        limit = round_limit_up(sug["limit"])
        scale = topo.get("scale_applied") or 1.0
        settings["operations"] = [{"id": "op_bench_faces", "kind": "merge_faces", "max_width": limit, "scale": scale},
                                  {"id": "op_bench_edges", "kind": "collapse_edges", "max_length": limit, "scale": scale}]
        assert c.put(f"/api/projects/{pid}/mesh-settings", json=settings).status_code == 200
        t0 = time.time()
        j = svc.wait(c.post(f"/api/projects/{pid}/geometry/reprocess", json=settings["healing"]).json()["id"], a.timeout)
        if j["status"] != "succeeded":
            print(f"rebuild with the operations failed: {j.get('error')}", file=sys.stderr)
            return 2
        after = c.get(f"/api/projects/{pid}/geometry/topology").json()
        vt = after.get("virtual_topology") or {}
        res["accepted"] = {"limit": limit, "seconds": round(time.time() - t0, 1), "stage_seconds": after["stats"].get("stage_seconds", {}).get("virtual_topology"),
                           "operations": [{k: o.get(k) for k in ("id", "kind", "status", "message", "engine")} for o in after["operations"]],
                           "stats": {k: after["stats"][k] for k in ("bodies", "faces", "edges", "vertices", "volume", "area")},
                           "report": {k: vt.get(k) for k in ("engine", "applied", "strip_faces", "short_edges", "max_deviation", "volume_before", "volume_after",
                                                             "volume_delta_percent", "counts_before", "counts_after", "passes", "seconds")},
                           "collapsed": vt.get("collapsed"), "skipped": vt.get("skipped"),
                           "warnings": [w for w in after["warnings"] if w.startswith("Virtual topology")]}
        print("accepted", json.dumps(res["accepted"]["operations"]), flush=True)
        settings = c.get(f"/api/projects/{pid}/mesh-settings").json()
        for i in range(a.hxt_runs):
            res["runs"].append(mesh_run(svc, pid, settings, f"hxt {i + 1}", False, a.timeout))
            print(json.dumps(res["runs"][-1])[:500], flush=True)
        det = mesh_run(svc, pid, settings, "deterministic", True, a.timeout)
        res["runs"].append(det)
        print(json.dumps(det)[:500], flush=True)
        if det.get("mesh_id"):
            import run_pilot  # tests/agentic/pilot/run_pilot.py: validate_deck, ccx_quick

            deck = a.out / "impeller_vt_deterministic.inp"
            deck.write_bytes(c.get(f"/api/projects/{pid}/meshes/{det['mesh_id']}/export/inp").content)
            row = {"id": "impeller_vt", "mesh": {"deck": str(deck), "nodes": det["nodes"]}}
            res["inp_validate"] = run_pilot.validate_deck(row)
            res["ccx"] = run_pilot.ccx_quick(row, a.out, 600.0, 400_000)
    finally:
        svc.close()

    runs = res["runs"]
    dv = abs((res["accepted"]["report"].get("volume_delta_percent") or 0.0))
    if res.get("defeature"):   # both steps against the part as imported (CAD volume of the import report)
        v0 = res["import"]["stats"]["volume"]
        res["volume_total"] = {"imported": v0, "after_recipe": res["accepted"]["stats"]["volume"], "defeature_percent": res["defeature"]["volume_delta_percent"],
                               "virtual_topology_percent": res["accepted"]["report"].get("volume_delta_percent")}
        dv = abs(res["accepted"]["stats"]["volume"] / v0 - 1.0) * 100.0
    res["gate"] = {
        "verdict": {"pass": len(runs) == a.hxt_runs + 1 and all(r.get("gate") for r in runs), "runs": [r.get("verdict", r["status"]) for r in runs],
                    "failing": [r.get("failed_elements") for r in runs]},
        "volume": {"pass": dv < 0.5, "abs_change_percent": float(f"{dv:.4g}")},
        "thresholds": {"pass": res["gate_constants"] == GATE_CONSTANTS},
        "deck": {"pass": (res.get("inp_validate") or {}).get("status") == "pass" and (res.get("ccx") or {}).get("status") in ("pass", "warn"),
                 "inp_validate": (res.get("inp_validate") or {}).get("status"), "checks": (res.get("inp_validate") or {}).get("checks"), "ccx": (res.get("ccx") or {}).get("status")},
    }
    ok = all(g["pass"] for g in res["gate"].values())
    (a.out / "bench_imp.json").write_text(json.dumps(res, indent=1))
    lines = [f"# B-IMP, {'automatic recipe (text defeature + virtual topology)' if a.defeature else 'virtual topology rows'}: {'PASS' if ok else 'FAIL'}", "",
             f"Input `{res['input']}` (sha256 `{sha[:16]}…`), {res['cpu_count']} CPUs. Limit accepted: {res['accepted']['limit']:g} "
             f"({res['accepted']['report'].get('strip_faces')} strip faces, {res['accepted']['report'].get('short_edges')} short edges suppressed, "
             f"largest deviation {res['accepted']['report'].get('max_deviation'):.3g}, kernel volume change {res['accepted']['report'].get('volume_delta_percent'):+.4f} %).", "",
             *([f"Defeature step first: {res['defeature']['features_removed']} of {res['defeature']['features_found']} text features removed, faces "
                f"{res['defeature']['faces_before']} to {res['defeature']['faces_after']}, volume {res['defeature']['volume_delta_percent']:+.4f} %, {res['defeature']['seconds']} s.", ""]
               if res.get("defeature") else []),
             "| run | verdict | failing | warned | sicn_fail / inverted / jacobian_fail / non_finite | worst SICN | elements | job s | retries | curve guard |", "|---|---|---|---|---|---|---|---|---|---|"]
    for r in ([res["baseline"]] if res.get("baseline") else []) + runs:
        fr = r.get("fail_rules") or {}
        lines.append(f"| {r['name']} | {str(r.get('verdict', r['status'])).upper()} | {r.get('failed_elements', '')} | {r.get('warned_elements', '')} | "
                     f"{' / '.join(str(fr.get(k, '')) for k in FAIL_RULES)} | {(format(r['worst_sicn'], '.3g') if r.get('worst_sicn') is not None else '')} | {r.get('elements', '')} | {r.get('job_seconds', r['wall_seconds'])} | {'; '.join(r.get('retries') or []) or 'none'} | {guard_cell(r.get('curve_guard'))} |")
    lines += ["", "| gate | result |", "|---|---|"] + [f"| {k} | {'pass' if g['pass'] else 'FAIL'}: {json.dumps({x: y for x, y in g.items() if x != 'pass'})} |" for k, g in res["gate"].items()]
    (a.out / "bench_imp.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
