"""Wave A, PR-A4: the defeaturing rows of benchmark B-IMP (docs/qa-audit/WAVE_A_PLAN.md section 6) on the impeller.

    python3 tests/agentic/pilot/bench_wave_a.py imp-defeature [pilot-models/mit-corpus/impeller_gmn50.step] [--out DIR] [--no-mesh]

Measures, with the real workers (geometry_worker, mesh_worker) and default settings:
  * volume: the automatic text / logo step, its volume change in percent (gate: absolute change under 0.5 %),
    features found / removed / failed, engine, validity, seconds;
  * selections: one named selection per face, placed before defeaturing. After it, every face that still exists
    (untouched or rebuilt, the blade faces among them) must resolve through the kernel's history, and every face
    the step removed must be reported as removed; the same remap without the history is run for comparison;
  * mesh (reported, not gated here: the failing elements of this part sit on strip faces, which PR-A5 collapses):
    default mesh (C3D10, fineness 0.5) without the step, with it, and with it plus PR-A5's strip suppression (both
    suggested operations at the suggested limit): verdict, failing and warned elements, seconds.
Writes bench_wave_a_defeature.json into --out (default pilot-models/results) and prints the table.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
MESHER = REPO / "services" / "mesher"
sys.path.insert(0, str(MESHER))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from bench_imp import round_limit_up  # noqa: E402  (the limit the workspace stores when the suggestion is accepted)

STEP = {"id": "df_text", "name": "Text and logos", "kind": "defeature", "enabled": True, "feature": "text", "max_size": None, "faces": []}


def run_worker(module: str, job: Path, payload: dict) -> tuple[dict, float]:
    job.mkdir(parents=True, exist_ok=True)
    (job / "input.json").write_text(json.dumps(payload))
    t0 = time.monotonic()
    p = subprocess.run([sys.executable, "-m", module, str(job)], cwd=MESHER, capture_output=True, text=True)
    seconds = time.monotonic() - t0
    events = [json.loads(line) for line in p.stdout.splitlines() if line.startswith("{")]
    result = next((e for e in events if e.get("event") == "result"), None)
    if p.returncode != 0 or result is None:
        err = next((e.get("error") for e in events if e.get("event") == "error"), p.stderr[-800:])
        raise RuntimeError(f"{module} failed: {err}")
    return result, seconds


def gate_counts(summary: dict) -> dict:
    g = summary.get("gates") or {}
    rules = {c["id"]: c.get("count", 0) for c in g.get("rules", [])}
    return {"verdict": g.get("verdict"), "failed_elements": g.get("failed_elements"), "sicn_fail": rules.get("sicn_fail"), "inverted": rules.get("inverted"),
            "warned_elements": g.get("warned_elements"), "elements": sum(summary.get("element_counts", {}).values())}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("model", nargs="?", default=str(REPO / "pilot-models" / "mit-corpus" / "impeller_gmn50.step"))
    ap.add_argument("--out", default=str(REPO / "pilot-models" / "results"))
    ap.add_argument("--no-mesh", action="store_true", help="skip the default mesh jobs")
    args = ap.parse_args(argv)
    src = Path(args.model).resolve()   # the workers run in services/mesher: a relative path would not be found there
    if not src.exists():
        print(f"{src} is not there (python3 -I tests/agentic/pilot/fetch_mit_corpus.py fetches the pilot models)")
        return 2
    from mesh0_mesher.models import MeshSettings
    from mesh0_mesher.remap import fingerprint_of, remap_settings

    out = Path(args.out) / "bench_wave_a_defeature"
    shutil.rmtree(out, ignore_errors=True)   # cold: no prepared geometry from an earlier run
    res: dict = {"model": src.name, "step": STEP}

    # before: the part as designed (gmsh path)
    g0 = out / "geometry_before"
    _, t = run_worker("mesh0_mesher.worker.geometry_worker", g0, {"source_path": str(src), "filename": src.name, "healing": {}, "out_dir": str(g0 / "out")})
    topo0 = json.loads((g0 / "out" / "topology.json").read_text())
    res["before"] = {"faces": topo0["stats"]["faces"], "volume": topo0["stats"]["volume"], "seconds": round(t, 1)}

    # after: the automatic text step
    g1 = out / "geometry_after"
    _, t = run_worker("mesh0_mesher.worker.geometry_worker", g1, {"source_path": str(src), "filename": src.name, "healing": {}, "operations": [STEP], "out_dir": str(g1 / "out")})
    topo1 = json.loads((g1 / "out" / "topology.json").read_text())
    history = json.loads((g1 / "out" / "defeatured.json").read_text())["report"]["history"]
    d = topo1["defeature"]
    tot = d["totals"]
    res["defeature"] = {"volume_before": tot["volume_before"], "volume_after": tot["volume_after"], "volume_delta_percent": tot["volume_delta_percent"],
                        "features_found": tot["features_found"], "features_removed": tot["features_removed"], "features_failed": tot["features_failed"],
                        "features_skipped": tot["features_skipped"], "faces_before": tot["faces_before"], "faces_after": tot["faces_after"],
                        "engines": d["engines"], "valid": d["valid"], "defeature_seconds": d.get("seconds"), "job_seconds": round(t, 1),
                        "auto_size": d.get("auto_size"), "gate_volume_under_0p5_percent": abs(tot["volume_delta_percent"]) < 0.5}

    # one selection per face of the part as designed
    by_status = {"removed": 0, "modified": 0}
    for h in history["face"]:
        by_status[h["status"]] += 1
    settings = MeshSettings.model_validate({"named_selections": [
        {"id": f"sel_{f['tag']}", "name": f"FACE_{f['tag']}", "entities": [{"dim": 2, "tag": f["tag"], "fingerprint": fingerprint_of(topo0, 2, f["tag"])}]}
        for f in topo0["faces"]]}).model_dump()
    remapped, report = remap_settings(settings, topo0, topo1, history)
    blind, blind_report = remap_settings(settings, topo0, topo1)
    resolved = [s for s in remapped["named_selections"] if s["entities"] and not s["outdated"]]
    lost = [s for s in remapped["named_selections"] if not s["entities"]]
    removed_ids = {i["owner_id"] for i in report["items"] if i["status"] == "removed"}
    curved = {f["tag"] for f in topo0["faces"] if f["type"] != "Plane"}
    res["selections"] = {
        "faces_before": len(topo0["faces"]), "history_removed": by_status["removed"], "history_modified": by_status["modified"],
        "resolve_after": len(resolved), "reported_removed": len(removed_ids), "lost_without_report": len([s for s in lost if s["id"] not in removed_ids]),
        "curved_faces_surviving_that_resolve": len([s for s in resolved if int(s["id"][4:]) in curved]),
        "curved_faces_surviving": len([s for s in remapped["named_selections"] if int(s["id"][4:]) in curved and s["id"] not in removed_ids]),
        "targets_are_faces_of_the_new_geometry": all(e["tag"] in {f["tag"] for f in topo1["faces"]} for s in resolved for e in s["entities"]),
        "without_history": {"resolve_after": len([s for s in blind["named_selections"] if s["entities"] and not s["outdated"]]), "unmatched": blind_report["counts"]["unmatched"]},
        "counts": report["counts"]}
    sel_ok = (res["selections"]["lost_without_report"] == 0 and res["selections"]["reported_removed"] == by_status["removed"]
              and res["selections"]["resolve_after"] == len(topo0["faces"]) - by_status["removed"] and res["selections"]["targets_are_faces_of_the_new_geometry"])
    res["selections"]["gate_every_surviving_face_resolves"] = sel_ok

    if not args.no_mesh:
        # the third row adds PR-A5's strip suppression at the limit the import suggests (what the workspace offers)
        sug = ((topo1.get("suggested") or {}).get("virtual_topology") or {}).get("limit")
        limit = round_limit_up(sug) if sug else None
        strips = [{"id": "op_strips", "kind": "merge_faces", "max_width": limit}, {"id": "op_edges", "kind": "collapse_edges", "max_length": limit}] if sug else []
        res["strip_limit"] = limit
        rows = [("mesh_before", [], [], None), ("mesh_after", [STEP], [], str(g1 / "out"))]
        if strips:
            rows.append(("mesh_after_with_strips", [STEP], strips, str(g1 / "out")))
        for name, steps, operations, prepared in rows:
            job = out / name
            try:
                # prepared_dir: the defeatured shape of the geometry job, as the service passes it to its mesh jobs
                r, t = run_worker("mesh0_mesher.worker.mesh_worker", job, {"source_path": str(src), "filename": src.name, "out_dir": str(job / "out"), "mode": "mesh",
                                                                         "mesh_name": name, "prepared_dir": prepared,
                                                                         "settings": {"defeature_steps": steps, "operations": operations}})
                vt = r["summary"].get("virtual_topology") or {}
                worst = min(r["summary"].get("worst_elements") or [{}], key=lambda e: e.get("sicn", 9.0))
                res[name] = {**gate_counts(r["summary"]), "strip_faces_suppressed": vt.get("strip_faces"), "worst_sicn": worst.get("sicn"),
                             "worst_at": worst.get("centroid"), "seconds": round(t, 1)}
            except RuntimeError as e:
                res[name] = {"error": str(e)[:400]}

    Path(args.out).mkdir(parents=True, exist_ok=True)
    (Path(args.out) / "bench_wave_a_defeature.json").write_text(json.dumps(res, indent=1))
    print(json.dumps(res, indent=1))
    ok = res["defeature"]["gate_volume_under_0p5_percent"] and res["defeature"]["valid"] and sel_ok
    print("B-IMP defeaturing rows:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
