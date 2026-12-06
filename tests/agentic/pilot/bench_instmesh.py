#!/usr/bin/env python3
"""Wave A PR-A3: mesh jobs on an instanced import, with and without instanced meshing.

    python3 tests/agentic/pilot/bench_wave_a.py krcmesh <file.step> --prepared <dir of a geometry job> --out <dir> \\
        [--variant name='{"settings json"}' ...] [--max-tets N] [--budget-s 2400]

Each variant is one mesh job started the way the service starts it (mesh_worker on the prepared geometry, the
per-part cap of the configuration unless --max-tets), with the crash guard of the job manager: a worker that dies on
a signal inside an announced stage is started once more with that stage's fallback. Without --variant two jobs run on
the default settings: "instanced" and "every_body" (settings.instancing.mode = "off").

Reported per job, nothing gated: status, error and its category, wall time, stage times, peak memory (worker and
children, Pss, sampled every 2 s), elements and nodes, quality verdict, what the instancing plan did. A worker that
is killed before its budget (the out-of-memory killer) is reported as "killed", not as a timeout. Results: <out>/instmesh.json and
INSTMESH.md.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from bench_krc import MESHER, _STAGE, MemorySampler  # noqa: E402


def _attempt(job_dir: Path, payload: dict[str, Any], threads: int, budget_s: float, out: dict[str, Any]) -> tuple[int, dict[str, Any] | None]:
    """One worker process. Returns (exit code, the risky stage it was in when it ended)."""
    (job_dir / "input.json").write_text(json.dumps(payload))
    proc = subprocess.Popen([sys.executable, "-m", "mesh0_mesher.worker.mesh_worker", str(job_dir)], cwd=MESHER, text=True,
                            env=dict(os.environ, OMP_NUM_THREADS=str(threads), PYTHONUNBUFFERED="1"),
                            stdout=subprocess.PIPE, stderr=open(job_dir / "stderr.txt", "a"))
    mem = MemorySampler(proc.pid, every_s=2.0)
    mem.start()
    def over_budget() -> None:
        out["over_budget"] = True
        proc.kill()

    timer = threading.Timer(budget_s, over_budget)
    timer.start()
    stage: dict[str, Any] | None = None
    with open(job_dir / "events.jsonl", "a") as log:
        assert proc.stdout is not None
        for line in proc.stdout:
            log.write(line)
            if not line.startswith("{"):
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            kind = ev.get("event")
            if kind == "stage":
                stage = ev if ev.get("stage") else None
            elif kind == "log":
                text = str(ev.get("text") or "")
                m = _STAGE.match(text)
                if m:
                    out["stage_seconds"][m.group(1)] = float(m.group(2))
                elif text.startswith("Instanced meshing"):
                    out["instancing_log"].append(text[:400])
            elif kind == "result":
                s = ev.get("summary") or ev
                g = s.get("gates") or {}
                inst = dict(s.get("instancing") or {})
                if "detached" in inst:
                    inst["detached"] = len(inst["detached"])
                out.update(status="succeeded", elements=s.get("num_elements"), nodes=s.get("num_nodes"), element_counts=s.get("element_counts"),
                           verdict=g.get("verdict"), failed_elements=g.get("failed_elements"), warned_elements=g.get("warned_elements"),
                           mesh_seconds=s.get("mesh_seconds"), instancing=inst or None, warnings=(s.get("warnings") or [])[:8])
            elif kind == "error":
                out.update(status="failed", error=str(ev.get("error"))[:1500], category=(ev.get("diagnostics") or {}).get("category"))
    timer.cancel()
    rc = proc.wait()
    peak = mem.stop()
    out["memory"] = peak if not out.get("memory") or peak.get("tree_pss_mb", 0) >= out["memory"].get("tree_pss_mb", 0) else out["memory"]
    return rc, stage


def mesh_job(src: Path, prepared: Path, job_dir: Path, settings: dict[str, Any], budget_s: float, max_tets: int | None) -> dict[str, Any]:
    sys.path.insert(0, str(MESHER))
    from mesh0_mesher.config import max_tets_per_part
    from mesh0_mesher.models import MeshSettings

    if job_dir.exists():
        shutil.rmtree(job_dir)
    job_dir.mkdir(parents=True)
    topo = json.loads((prepared / "topology.json").read_text())
    ms = MeshSettings.model_validate(settings)
    ms.healing = ms.healing.model_validate(topo["healing_applied"])
    payload = {"source_path": str(src), "filename": src.name, "settings": ms.model_dump(), "out_dir": str(job_dir / "out"), "mode": "mesh",
               "body_names": {str(b["tag"]): b["name"] for b in topo["bodies"]}, "mesh_name": "Mesh 1", "units": topo.get("units", "mm"),
               "max_tets_per_part": max_tets or max_tets_per_part(), "route": topo.get("kernel"), "prepared_dir": str(prepared)}
    threads = int(ms.global_settings.threads)
    out: dict[str, Any] = {"threads": threads, "status": "failed", "stage_seconds": {}, "instancing_log": [], "relaunch": None}
    t0 = time.perf_counter()
    rc, stage = _attempt(job_dir, payload, threads, budget_s, out)
    if rc < 0 and rc != -9 and stage and stage.get("fallback"):      # the job manager's crash guard (jobs.py _stage_relaunch)
        out["relaunch"] = {"stage": stage["stage"], "fallback": stage["fallback"], "signal": -rc, "after_s": round(time.perf_counter() - t0, 1)}
        out.update(status="failed", stage_seconds={}, instancing_log=[])
        rc, _ = _attempt(job_dir, {**payload, "stage_fallback": {"stage": stage["stage"], "fallback": stage["fallback"], "reason": f"signal {-rc}"}},
                         threads, max(60.0, budget_s - (time.perf_counter() - t0)), out)
    out["rc"], out["wall_s"] = rc, round(time.perf_counter() - t0, 1)
    if out["status"] != "succeeded" and "error" not in out:
        if out.get("over_budget"):
            out.update(status="timeout", error=f"stopped at the budget of {budget_s:.0f} s")
        elif rc == -9:
            # killed, and not by this script: on Linux that is the out-of-memory killer (see the peak in "memory")
            out.update(status="killed", error=f"the worker was killed (signal 9) after {out['wall_s']:.0f} s, before the budget of {budget_s:.0f} s: "
                                              "out of memory, unless someone killed it by hand")
        else:
            out.update(status="crashed", error=f"worker ended with code {rc}")
    return out


def report(data: dict[str, Any]) -> str:
    L = ["# Instanced meshing on an instanced import (Wave A PR-A3)", "",
         f"File `{data['file']}`, {data['bodies']:,} bodies, {data['cpus']} vCPU, per-part cap {data['cap']:,} tets. Not gated.", "",
         "| Job | Result | Wall s | Peak GB | Elements | Nodes | Meshed / copied bodies | Verdict |", "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for name, r in data["jobs"].items():
        i = r.get("instancing") or {}
        L.append(f"| {name} | {r['status']}{' (' + str(r.get('category')) + ')' if r.get('category') else ''} | {r['wall_s']} | {round((r.get('memory') or {}).get('tree_pss_mb', 0) / 1024, 2)} | "
                 f"{r.get('elements', ''):{',' if r.get('elements') else ''}} | {r.get('nodes', ''):{',' if r.get('nodes') else ''}} | "
                 f"{str(i.get('meshed_bodies', '')) + ' / ' + str(i.get('copied_bodies', '')) if i.get('enabled') else ('every body' if r['status'] == 'succeeded' else '')} | {r.get('verdict') or ''} |")
    for name, r in data["jobs"].items():
        L += ["", f"## {name}", "", f"Settings over the defaults: `{json.dumps(data['variants'][name])}`", ""]
        if r.get("relaunch"):
            L.append(f"* Crash guard: {json.dumps(r['relaunch'])}")
        L += [f"* {t}" for t in r.get("instancing_log", [])]
        if r.get("error"):
            L.append(f"* Error: {r['error']}")
        L.append(f"* Stage seconds: {json.dumps(r.get('stage_seconds'))}")
        if r.get("status") == "succeeded":
            L.append(f"* Elements {json.dumps(r.get('element_counts'))}, failing {r.get('failed_elements')}, warned {r.get('warned_elements')}, instancing {json.dumps(r.get('instancing'))}")
            L += [f"* Warning: {w[:300]}" for w in r.get("warnings", [])]
    return "\n".join(L) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bench_wave_a.py krcmesh", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("step", type=Path)
    ap.add_argument("--prepared", type=Path, required=True, help="output folder of a geometry job on the file (topology.json, prepared.*)")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--variant", action="append", default=[], help="name=<settings json>, laid over the default settings")
    ap.add_argument("--max-tets", type=int, default=None, help="per-part cap instead of the configured one")
    ap.add_argument("--budget-s", type=float, default=2400.0)
    a = ap.parse_args(argv)
    a.step, a.prepared, a.out = a.step.resolve(), a.prepared.resolve(), a.out.resolve()
    sys.path.insert(0, str(MESHER))
    from mesh0_mesher.config import max_tets_per_part

    variants = {v.split("=", 1)[0]: json.loads(v.split("=", 1)[1]) for v in a.variant} or {"instanced": {}, "every_body": {"instancing": {"mode": "off"}}}
    a.out.mkdir(parents=True, exist_ok=True)
    topo = json.loads((a.prepared / "topology.json").read_text())
    data: dict[str, Any] = {"file": a.step.name, "bodies": len(topo["bodies"]), "cpus": os.cpu_count(), "cap": a.max_tets or max_tets_per_part(),
                            "variants": variants, "jobs": {}}
    for name, settings in variants.items():
        data["jobs"][name] = mesh_job(a.step, a.prepared, a.out / name, settings, a.budget_s, a.max_tets)
        print(name, json.dumps(data["jobs"][name])[:2000], flush=True)
        (a.out / "instmesh.json").write_text(json.dumps(data, indent=1))
    (a.out / "INSTMESH.md").write_text(report(data))
    print(report(data))
    return 0


if __name__ == "__main__":
    sys.exit(main())
