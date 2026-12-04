"""Profile the server mesher on F03 (perforated block) at the pwa_parity perf-ladder rungs, without the lane.

    python tools/profile_f03.py [--factors 0.15 0.1] [--repeat 1] [--set key=value ...]

Each rung: manual max/min size = the topology's suggested sizes x factor (as tests/agentic/suites/pwa_parity/perf.test.ts
does), every other setting at its default. The worker's log lines are timestamped as they arrive, so the gaps give the
stage timings (surface, volume, optimisation, high order, quality, export). Prints one JSON line per rung, then a table.
PR-20 (MILESTONE_3_PLAN.md): the 120 s server budget of F03 x0.15 / x0.1."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GMSH_STAGE = re.compile(r"Meshing [123]D|Done meshing|Optimiz|High order|Smoothing|Tetrahedrizing|Reconstructing|Recombin")
F03 = ROOT.parents[1] / "tests" / "corpus" / "F" / "F03_perforated_block_100.step"


def run(module: str, job: Path, payload: dict) -> tuple[list[tuple[float, dict]], float]:
    job.mkdir(parents=True, exist_ok=True)
    (job / "input.json").write_text(json.dumps(payload))
    t0 = time.perf_counter()
    p = subprocess.Popen([sys.executable, "-u", "-m", module, str(job)], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    events = []
    for line in p.stdout:  # type: ignore[union-attr]
        if line.startswith("{"):
            try:
                events.append((time.perf_counter() - t0, json.loads(line)))
            except json.JSONDecodeError:
                pass
        elif GMSH_STAGE.search(line):  # gmsh's own stage lines (General.Terminal = 1)
            events.append((time.perf_counter() - t0, {"event": "gmsh", "text": "gmsh: " + line.strip()}))
    p.wait()
    return events, time.perf_counter() - t0


def stages(events: list[tuple[float, dict]]) -> list[tuple[float, float, str]]:
    """(start, seconds until the next event, text) for log/progress events, longest first."""
    rows = [(t, e.get("text") or f"[progress {e.get('progress')}] {e.get('phase', '')} {e.get('message', '')}") for t, e in events if e["event"] in ("log", "progress", "gmsh")]
    out = [(t, (rows[i + 1][0] if i + 1 < len(rows) else events[-1][0]) - t, txt) for i, (t, txt) in enumerate(rows)]
    return sorted(out, key=lambda r: -r[1])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--factors", type=float, nargs="+", default=[0.15, 0.1])
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--set", nargs="*", default=[], help="extra global settings, key=json-value")
    ap.add_argument("--top", type=int, default=8)
    a = ap.parse_args()
    extra = {k: json.loads(v) for k, v in (s.split("=", 1) for s in a.set)}
    tmp = Path(tempfile.mkdtemp(prefix="profile_f03_"))
    ev, _ = run("mesh0_mesher.worker.geometry_worker", tmp / "geo", {"source_path": str(F03), "filename": F03.name, "healing": {}, "out_dir": str(tmp / "geo" / "out")})
    topo = json.loads((tmp / "geo" / "out" / "topology.json").read_text())
    sug = topo["suggested"]
    summary = []
    for f in a.factors:
        for k in range(a.repeat):
            gs = {"size_mode": "manual", "max_size": sug["max_size"] * f, "min_size": sug["min_size"] * f, **extra}
            job = tmp / f"m{f}_{k}"
            ev, wall = run("mesh0_mesher.worker.mesh_worker", job, {"source_path": str(F03), "filename": F03.name, "out_dir": str(job / "out"),
                                                                     "mode": "mesh", "settings": {"global_settings": gs}})
            res = next((e for _, e in ev if e["event"] == "result"), None)
            err = next((e for _, e in ev if e["event"] == "error"), None)
            s = res["summary"] if res else {}
            row = {"factor": f, "run": k, "wall_s": round(wall, 1), "mesh_s": s.get("mesh_seconds"), "elements": s.get("num_elements"),
                   "nodes": s.get("num_nodes"), "verdict": (s.get("gates") or {}).get("verdict"), "threads": s.get("threads_used"),
                   "algorithm_3d": s.get("algorithm_3d_used"), "error": err and err.get("message"), "settings": gs}
            print(json.dumps(row), flush=True)
            for t, dt, txt in stages(ev)[: a.top]:
                print(f"    {dt:7.1f} s  (at {t:6.1f} s)  {txt[:140]}", flush=True)
            summary.append(row)
    print("\nfactor  run  wall_s  mesh_s  elements  verdict")
    for r in summary:
        print(f"{r['factor']:>6}  {r['run']:>3}  {r['wall_s']:>6}  {r['mesh_s']!s:>6}  {r['elements']!s:>8}  {r['verdict']}")


if __name__ == "__main__":
    main()
