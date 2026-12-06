#!/usr/bin/env python3
"""Wave A benchmark B-KRC (docs/qa-audit/WAVE_A_PLAN.md section 6): the import of a large assembly through the OCP
kernel with instancing, measured on the geometry worker itself.

    python3 tests/agentic/pilot/bench_wave_a.py krc pilot-models/mit-corpus/krc_actuator.step
    python3 tests/agentic/pilot/bench_wave_a.py krc <file.step> --runs 3 --threads 4 --mesh --baseline <gmsh-path topology.json>

What it does:
  1. N cold geometry jobs (a fresh worker process and an empty output folder each, so no prepared files are reused),
     default healing. `seconds` of the job = time from job start to "geometry ready" (bodies, names, instance table,
     topology report and display buffers written); the median of the runs counts. The follow-on stage (gmsh import of
     the prepared model with verified tags, interface checks, validity check of the prototypes) is timed separately.
  2. Peak memory of the job: the highest resident size of any one process (VmHWM) and the highest sum over the worker
     and its forked children (Pss, so shared pages count once), sampled twice a second.
  3. "Copies are real": the file is read again with the plain STEP reader (no instancing) and every body of the report
     is compared with its own solid of the file: volume, and every face centroid.
  4. Not gated, reported: the time a mesh job needs to load the prepared geometry, and with --mesh the result of a
     default mesh job on it.

Writes bench_krc.json and BENCH_KRC.md into --out (default pilot-models/results/wave-a/krc, gitignored). Exit code 0
when every gate passes, 1 otherwise. The gates are the plan's; this script never changes one to make a run pass.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
MESHER = ROOT / "services" / "mesher"

# B-KRC gates (WAVE_A_PLAN.md section 6). Totals are those of krc_actuator.step; other files report without them.
KRC = {"sha256_prefix": "85ad9c97aecfdece", "bodies": 1607, "faces": 27798, "volume": 533011.29, "area": 294704.07}
GATE_READY_S = 45.0
GATE_PROTOTYPES = 330
GATE_TOTAL_RTOL = 1e-6
GATE_VOLUME_RTOL = 1e-6
GATE_CENTROID_DIAG = 1e-6
TARGET_RSS_MB = 1500.0


# ---- memory of a process tree ---------------------------------------------------------------------------

def _children(pid: int) -> list[int]:
    out: list[int] = []
    try:
        for task in os.listdir(f"/proc/{pid}/task"):
            with open(f"/proc/{pid}/task/{task}/children") as f:
                out += [int(x) for x in f.read().split()]
    except OSError:
        pass
    return out


def _tree(pid: int) -> list[int]:
    seen, todo = [], [pid]
    while todo:
        p = todo.pop()
        if p in seen:
            continue
        seen.append(p)
        todo += _children(p)
    return seen


def _kb(path: str, keys: tuple[str, ...]) -> dict[str, int]:
    got: dict[str, int] = {}
    try:
        with open(path) as f:
            for line in f:
                k = line.split(":", 1)[0]
                if k in keys:
                    got[k] = int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return got


class MemorySampler(threading.Thread):
    """Samples the worker and its descendants: sum of Pss (shared pages counted once), sum of Rss, and the largest
    VmHWM of any one process. `mark()` freezes the peaks seen so far under a name (used at "geometry ready")."""

    def __init__(self, pid: int, every_s: float = 0.5) -> None:
        super().__init__(daemon=True)
        self.pid, self.every = pid, every_s
        self.peak = {"tree_pss_mb": 0.0, "tree_rss_mb": 0.0, "process_hwm_mb": 0.0, "processes": 0}
        self.marks: dict[str, dict[str, float]] = {}
        self._stop = threading.Event()

    def sample(self) -> None:
        pss = rss = 0
        pids = _tree(self.pid)
        for p in pids:
            roll = _kb(f"/proc/{p}/smaps_rollup", ("Pss", "Rss"))
            pss += roll.get("Pss", 0)
            rss += roll.get("Rss", 0)
            hwm = _kb(f"/proc/{p}/status", ("VmHWM",)).get("VmHWM", 0)
            self.peak["process_hwm_mb"] = max(self.peak["process_hwm_mb"], hwm / 1024)
        self.peak["tree_pss_mb"] = max(self.peak["tree_pss_mb"], pss / 1024)
        self.peak["tree_rss_mb"] = max(self.peak["tree_rss_mb"], rss / 1024)
        self.peak["processes"] = max(self.peak["processes"], len(pids))

    def run(self) -> None:
        while not self._stop.is_set():
            self.sample()
            self._stop.wait(self.every)

    def mark(self, name: str) -> None:
        self.sample()
        self.marks[name] = {k: round(v, 1) for k, v in self.peak.items()}

    def stop(self) -> dict[str, float]:
        self._stop.set()
        self.join(timeout=5)
        return {k: round(v, 1) for k, v in self.peak.items()}


# ---- one geometry job -----------------------------------------------------------------------------------

def run_geometry(src: Path, job_dir: Path, healing: dict[str, Any], threads: int) -> dict[str, Any]:
    """One geometry_worker job in a fresh process and an empty folder. Returns its `ready` and `result` events, the
    wall time at which each arrived, the worker's exit code and the sampled memory."""
    if job_dir.exists():
        shutil.rmtree(job_dir)
    job_dir.mkdir(parents=True)
    (job_dir / "input.json").write_text(json.dumps({
        "source_path": str(src), "filename": src.name, "healing": healing, "out_dir": str(job_dir / "out"), "threads": threads}))
    env = dict(os.environ, OMP_NUM_THREADS=str(threads), PYTHONUNBUFFERED="1")
    t0 = time.perf_counter()
    proc = subprocess.Popen([sys.executable, "-m", "mesh0_mesher.worker.geometry_worker", str(job_dir)], cwd=MESHER, env=env,
                            stdout=subprocess.PIPE, stderr=open(job_dir / "stderr.txt", "w"), text=True)
    mem = MemorySampler(proc.pid)
    mem.start()
    run: dict[str, Any] = {"ready": None, "result": None, "error": None, "stages": []}
    with open(job_dir / "events.jsonl", "w") as log:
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
            if kind == "ready":
                run["ready"] = ev
                run["ready_wall_s"] = round(time.perf_counter() - t0, 2)
                mem.mark("ready")
            elif kind == "result":
                run["result"] = ev
            elif kind == "error":
                run["error"] = ev.get("message")
    run["rc"] = proc.wait()
    run["wall_s"] = round(time.perf_counter() - t0, 2)
    run["memory"] = mem.stop()
    run["memory_at_ready"] = mem.marks.get("ready")
    return run


def summarise_run(run: dict[str, Any]) -> dict[str, Any]:
    """The numbers of one run the report uses (plain data; tested offline)."""
    res, ready = run.get("result") or {}, run.get("ready") or {}
    stages = res.get("stage_seconds") or ready.get("stage_seconds") or {}
    ready_stages = ready.get("stage_seconds") or {}
    return {
        "ok": run.get("rc") == 0 and bool(res),
        "error": run.get("error"),
        # the job's own clock: start of the job to "geometry ready"
        "ready_s": res.get("seconds", ready.get("seconds")),
        "total_s": res.get("seconds_total"),
        "interface_s": res.get("interface_seconds"),
        "wall_s": run.get("wall_s"),
        "process_start_to_ready_s": run.get("ready_wall_s"),
        "ready_stage_seconds": {k: round(float(v), 2) for k, v in ready_stages.items()},
        "stage_seconds": {k: round(float(v), 2) for k, v in stages.items()},
        "interface_status": res.get("interface_status"),
        "instancing": res.get("instancing"),
        "stats": res.get("stats") or ready.get("stats"),
        "triangles": res.get("triangles", ready.get("triangles")),
        "worker_peak_rss_mb": res.get("peak_rss_mb"),
        "memory": run.get("memory"),
        "memory_at_ready": run.get("memory_at_ready"),
    }


# ---- "copies are real": every body against its own solid of the file ------------------------------------

def verify_against_file(src: Path, topo: dict[str, Any]) -> dict[str, Any]:
    """Reads the file with the plain STEP reader (no XCAF, no instancing) and compares every body of the report with
    one solid of the file: volume (relative) and every face centroid (distance over the model diagonal). Bodies are
    paired by centroid, faces by centroid and area, each used once."""
    import numpy as np

    sys.path.insert(0, str(MESHER))
    from mesh0_mesher.geometry_kernel import shapes

    t0 = time.perf_counter()
    shape = shapes.read_step(str(src))
    scale = float(topo.get("scale_applied") or 1.0)
    if abs(scale - 1.0) > 1e-12:
        shape = shapes.scaled(shape, scale)
    solids = shapes.subshapes(shape, "body")
    read_s = time.perf_counter() - t0
    diag = float(topo["diagonal"])
    vol = np.empty(len(solids))
    cen = np.empty((len(solids), 3))
    for i, s in enumerate(solids):
        m = shapes.mass_properties(s, 3)
        vol[i], cen[i] = m["mass"], m["centroid"]
    faces = {f["tag"]: f for f in topo["faces"]}
    used = np.zeros(len(solids), dtype=bool)
    worst = {"volume_rel": 0.0, "centroid_over_diag": 0.0, "face_centroid_over_diag": 0.0, "face_area_rel": 0.0}
    failed: list[dict[str, Any]] = []
    checked_faces = 0
    for b in topo["bodies"]:
        d = np.linalg.norm(cen - np.array(b["centroid"]), axis=1)
        d[used] = np.inf
        rel = np.abs(vol - b["volume"]) / max(abs(b["volume"]), 1e-300)
        d[rel > 1e-3] = np.inf           # never pair with a body of another size
        i = int(np.argmin(d))
        if not np.isfinite(d[i]):
            failed.append({"body": b["tag"], "name": b["name"], "why": "no solid of the file with this volume near its centroid"})
            continue
        used[i] = True
        worst["volume_rel"] = max(worst["volume_rel"], float(rel[i]))
        worst["centroid_over_diag"] = max(worst["centroid_over_diag"], float(d[i] / diag))
        fs = shapes.subshapes(solids[i], "face")
        props = [shapes.mass_properties(f, 2) for f in fs]
        fc = np.array([p["centroid"] for p in props], dtype=float).reshape(-1, 3)
        fa = np.array([p["mass"] for p in props], dtype=float)
        why = None
        if len(fs) != len(b["face_tags"]):
            why = f"{len(b['face_tags'])} faces in the report, {len(fs)} in the file"
        else:
            taken = np.zeros(len(fs), dtype=bool)
            body_worst = 0.0
            for t in b["face_tags"]:
                f = faces[t]
                dist = np.linalg.norm(fc - np.array(f["centroid"]), axis=1) / diag
                arel = np.abs(fa - f["area"]) / max(abs(f["area"]), 1e-300)
                # faces can share a centroid (coaxial cylinders): among those at the same place take the nearest area
                cost = np.where(taken, np.inf, dist + np.where(dist <= GATE_CENTROID_DIAG, 0.0, 1.0) + 1e-9 * np.minimum(arel, 1.0))
                j = int(np.argmin(cost))
                taken[j] = True
                body_worst = max(body_worst, float(dist[j]))
                worst["face_area_rel"] = max(worst["face_area_rel"], float(arel[j]))
            checked_faces += len(fs)
            worst["face_centroid_over_diag"] = max(worst["face_centroid_over_diag"], body_worst)
            if body_worst > GATE_CENTROID_DIAG:
                why = f"a face centroid is {body_worst:.3g} of the diagonal away"
        if rel[i] > GATE_VOLUME_RTOL:
            why = (why + "; " if why else "") + f"volume differs by {rel[i]:.3g} relative"
        if why:
            failed.append({"body": b["tag"], "name": b["name"], "why": why})
    return {"solids_in_file": len(solids), "bodies_in_report": len(topo["bodies"]), "bodies_checked": int(used.sum()), "faces_checked": checked_faces,
            "unpaired_solids": int((~used).sum()), "worst": worst, "failed": failed[:50], "failed_count": len(failed),
            "read_seconds": round(read_s, 1), "seconds": round(time.perf_counter() - t0, 1)}


def compare_with_baseline(topo: dict[str, Any], base: dict[str, Any]) -> dict[str, Any]:
    """The report against the topology report of the gmsh import path (same file, same healing): counts, totals,
    bodies paired by centroid (volume, area), interfaces / overlaps / gaps."""
    import numpy as np

    diag = float(base["diagonal"])
    cen = np.array([b["centroid"] for b in base["bodies"]], dtype=float).reshape(-1, 3)
    used = np.zeros(len(cen), dtype=bool)
    worst = {"volume_rel": 0.0, "area_rel": 0.0, "centroid_over_diag": 0.0}
    for b in topo["bodies"]:
        d = np.linalg.norm(cen - np.array(b["centroid"]), axis=1)
        d[used] = np.inf
        i = int(np.argmin(d))
        used[i] = True
        o = base["bodies"][i]
        worst["centroid_over_diag"] = max(worst["centroid_over_diag"], float(d[i] / diag))
        worst["volume_rel"] = max(worst["volume_rel"], abs(o["volume"] - b["volume"]) / max(abs(o["volume"]), 1e-300))
        worst["area_rel"] = max(worst["area_rel"], abs(o["area"] - b["area"]) / max(abs(o["area"]), 1e-300))
    kinds = lambda t: {"contacts": sum(1 for i in t["interfaces"] if i["kind"] == "contact"), "overlaps": sum(1 for i in t["interfaces"] if i["kind"] == "overlap"), "gaps": len(t["gaps"])}  # noqa: E731
    return {"counts": {k: [topo["stats"].get(k), base["stats"].get(k)] for k in ("bodies", "faces", "edges", "vertices")},
            "volume_rel": abs(topo["stats"]["volume"] - base["stats"]["volume"]) / abs(base["stats"]["volume"]),
            "area_rel": abs(topo["stats"]["area"] - base["stats"]["area"]) / abs(base["stats"]["area"]),
            "bodies_worst": worst, "interfaces": [kinds(topo), kinds(base)],
            "same_interface_pairs": sorted((i["kind"], i["body_a"], i["body_b"]) for i in topo["interfaces"]) == sorted((i["kind"], i["body_a"], i["body_b"]) for i in base["interfaces"])}


# ---- mesh job: load the prepared geometry, and optionally a default mesh --------------------------------

_LOAD = r"""
import json, sys, time
import gmsh
from mesh0_mesher.models import HealingSettings
from mesh0_mesher.worker.geometry_io import load_geometry
src, prepared, threads = sys.argv[1], sys.argv[2], int(sys.argv[3])
topo = json.load(open(prepared + "/topology.json"))
gmsh.initialize(); gmsh.option.setNumber("General.Terminal", 0); gmsh.model.add("mesh")
t = time.perf_counter()
notes = load_geometry(src, HealingSettings.model_validate(topo["healing_applied"]), log=lambda *a, **k: None, route=topo.get("kernel"), prepared_dir=prepared, threads=threads)
dt = time.perf_counter() - t
print("BENCH " + json.dumps({"seconds": round(dt, 2), "stage_seconds": {k: round(v, 2) for k, v in notes["stage_seconds"].items()},
      "bodies": len(gmsh.model.getEntities(3)), "faces": len(gmsh.model.getEntities(2)), "kernel": {k: v for k, v in (notes.get("kernel") or {}).items() if k in ("engine", "instanced", "prepared")}}))
"""


_STAGE = re.compile(r"Stage (\w+): .* took ([0-9.]+) s")


def mesh_job_import(src: Path, prepared: Path, threads: int) -> dict[str, Any]:
    """What a mesh job does first: load the geometry of the import from its prepared files (tags verified)."""
    p = subprocess.run([sys.executable, "-c", _LOAD, str(src), str(prepared), str(threads)], cwd=MESHER, capture_output=True, text=True,
                       env=dict(os.environ, OMP_NUM_THREADS=str(threads)))
    for line in p.stdout.splitlines():
        if line.startswith("BENCH "):
            return json.loads(line[6:])
    return {"error": (p.stderr or p.stdout)[-800:]}


def default_mesh(src: Path, prepared: Path, job_dir: Path, budget_s: float) -> dict[str, Any]:
    """A default mesh job (the project's default settings) on the prepared geometry, as the service would start it."""
    sys.path.insert(0, str(MESHER))
    from mesh0_mesher.models import MeshSettings
    from mesh0_mesher.config import max_tets_per_part

    if job_dir.exists():
        shutil.rmtree(job_dir)
    job_dir.mkdir(parents=True)
    topo = json.loads((prepared / "topology.json").read_text())
    ms = MeshSettings()
    ms.healing = ms.healing.model_validate(topo["healing_applied"])
    (job_dir / "input.json").write_text(json.dumps({
        "source_path": str(src), "filename": src.name, "settings": ms.model_dump(), "out_dir": str(job_dir / "out"), "mode": "mesh",
        "body_names": {str(b["tag"]): b["name"] for b in topo["bodies"]}, "mesh_name": "Mesh 1", "units": topo.get("units", "mm"),
        "max_tets_per_part": max_tets_per_part(), "route": topo.get("kernel"), "prepared_dir": str(prepared)}))
    threads = int(ms.global_settings.threads)
    t0 = time.perf_counter()
    out: dict[str, Any] = {"threads": threads, "status": "failed", "import_s": None}
    proc = subprocess.Popen([sys.executable, "-m", "mesh0_mesher.worker.mesh_worker", str(job_dir)], cwd=MESHER, text=True,
                            env=dict(os.environ, OMP_NUM_THREADS=str(threads), PYTHONUNBUFFERED="1"),
                            stdout=subprocess.PIPE, stderr=open(job_dir / "stderr.txt", "w"))
    mem = MemorySampler(proc.pid, every_s=2.0)
    mem.start()
    timer = threading.Timer(budget_s, proc.kill)
    timer.start()
    stages: dict[str, float] = {}
    with open(job_dir / "events.jsonl", "w") as log:
        assert proc.stdout is not None
        for line in proc.stdout:
            log.write(line)
            if not line.startswith("{"):
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if ev.get("event") == "log":
                m = _STAGE.match(str(ev.get("text") or ""))
                if m:
                    stages[m.group(1)] = float(m.group(2))
            elif ev.get("event") == "result":
                s = ev.get("summary") or ev
                out.update(status="succeeded", elements=s.get("num_elements"), nodes=s.get("num_nodes"), verdict=(s.get("gates") or {}).get("verdict"),
                           warnings=(s.get("warnings") or ev.get("warnings") or [])[:8])
            elif ev.get("event") == "error":
                out.update(status="failed", error=str(ev.get("error"))[:1500], category=(ev.get("diagnostics") or {}).get("category"),
                           part_cap=[{k: r.get(k) for k in ("body", "name", "elements", "cap")} for r in (ev.get("part_cap") or [])[:5]] or None)
    timer.cancel()
    out["stage_seconds"] = stages
    # what the job spent loading the geometry before it started on sizes and meshing
    out["import_s"] = round(sum(stages.get(k, 0.0) for k in ("units", "import", "synchronize")), 1) if "import" in stages else None
    out["rc"] = proc.wait()
    out["wall_s"] = round(time.perf_counter() - t0, 1)
    out["memory"] = mem.stop()
    if out["rc"] == -9 and out["status"] != "succeeded" and "error" not in out:
        out.update(status="timeout", error=f"stopped at the budget of {budget_s:.0f} s")
    return out


# ---- gates and report -----------------------------------------------------------------------------------

def gates(runs: list[dict[str, Any]], topo: dict[str, Any] | None, verify: dict[str, Any] | None, expect: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The B-KRC gate table. `expect`: the file's known totals (KRC) or None for another file (those rows are then
    reported without a verdict). A gate with nothing measured fails."""
    out: list[dict[str, Any]] = []
    times = [r["ready_s"] for r in runs if r.get("ok") and r.get("ready_s") is not None]
    all_ok = bool(runs) and len(times) == len(runs)
    med = statistics.median(times) if times else None
    out.append({"gate": "import time", "pass_when": f"median of {len(runs)} cold runs < {GATE_READY_S:.0f} s",
                "measured": f"median {med:.1f} s ({', '.join(f'{t:.1f}' for t in times)})" if med is not None else "no run finished",
                "pass": bool(all_ok and med is not None and med < GATE_READY_S)})
    inst = (topo or {}).get("instancing") or {}
    protos, bodies = inst.get("prototypes"), inst.get("bodies")
    out.append({"gate": "instances", "pass_when": f"unique prototypes <= {GATE_PROTOTYPES}",
                "measured": f"{protos} prototypes for {bodies} bodies" if protos is not None else "the import was not instanced",
                "pass": bool(protos is not None and protos <= GATE_PROTOTYPES)})
    stats = (topo or {}).get("stats") or {}
    if expect:
        rel_v = abs(stats.get("volume", 0.0) - expect["volume"]) / expect["volume"]
        rel_a = abs(stats.get("area", 0.0) - expect["area"]) / expect["area"]
        # the plan gives the totals to two decimals: the comparison cannot be finer than that rounding
        tol_v = GATE_TOTAL_RTOL + 0.005 / expect["volume"]
        tol_a = GATE_TOTAL_RTOL + 0.005 / expect["area"]
        ok = stats.get("bodies") == expect["bodies"] and stats.get("faces") == expect["faces"] and rel_v <= tol_v and rel_a <= tol_a
        out.append({"gate": "nothing lost", "pass_when": f"{expect['bodies']} bodies, {expect['faces']} faces, volume {expect['volume']} and area {expect['area']} within {GATE_TOTAL_RTOL:g} relative",
                    "measured": f"{stats.get('bodies')} bodies, {stats.get('faces')} faces, volume {stats.get('volume'):.4f} ({rel_v:.1e}), area {stats.get('area'):.4f} ({rel_a:.1e})" if stats else "no report",
                    "pass": bool(ok)})
    else:
        out.append({"gate": "nothing lost", "pass_when": "known totals of the file (only krc_actuator.step has them here)",
                    "measured": f"{stats.get('bodies')} bodies, {stats.get('faces')} faces, volume {stats.get('volume')}, area {stats.get('area')}", "pass": None})
    if verify is None:
        out.append({"gate": "copies are real", "pass_when": "every body verified against its solid of the file", "measured": "not run (--no-verify)", "pass": False})
    else:
        w = verify["worst"]
        ok = verify["failed_count"] == 0 and verify["bodies_checked"] == verify["bodies_in_report"] == verify["solids_in_file"] and verify["unpaired_solids"] == 0 \
            and w["volume_rel"] <= GATE_VOLUME_RTOL and w["face_centroid_over_diag"] <= GATE_CENTROID_DIAG
        out.append({"gate": "copies are real", "pass_when": f"every body against its STEP solid: volume {GATE_VOLUME_RTOL:g} relative, face centroids within {GATE_CENTROID_DIAG:g} of the diagonal",
                    "measured": f"{verify['bodies_checked']} of {verify['bodies_in_report']} bodies, {verify['faces_checked']} faces; worst volume {w['volume_rel']:.1e}, worst face centroid {w['face_centroid_over_diag']:.1e} of the diagonal; {verify['failed_count']} failed",
                    "pass": bool(ok)})
    peaks = [r["memory"]["tree_pss_mb"] for r in runs if r.get("memory")]
    hwm = [r["memory"]["process_hwm_mb"] for r in runs if r.get("memory")]
    out.append({"gate": "memory", "pass_when": f"peak reported (target under {TARGET_RSS_MB:.0f} MB)",
                "measured": f"worker and children together {max(peaks):.0f} MB (Pss), largest single process {max(hwm):.0f} MB" if peaks else "not measured",
                "pass": bool(peaks), "target_met": bool(peaks and max(peaks) < TARGET_RSS_MB)})
    return out


def _mark(p: bool | None) -> str:
    return "n/a" if p is None else "pass" if p else "FAIL"


def report_md(data: dict[str, Any]) -> str:
    runs = data["runs"]
    L = [f"# Wave A benchmark B-KRC: {data['file']}", "",
         f"sha256 `{data['sha256'][:16]}…`, {data['threads']} threads, {'default healing' if not data.get('healing') else 'healing ' + json.dumps(data['healing'])}, {len(runs)} cold geometry jobs, commit `{data.get('commit', '?')}`, {data.get('cpus')} CPUs.", "",
         "## Gates", "", "| gate | pass when | measured | result |", "|---|---|---|---|"]
    for g in data["gates"]:
        extra = "" if g.get("target_met") is None else (" (target met)" if g["target_met"] else " (above the target)")
        L.append(f"| {g['gate']} | {g['pass_when']} | {g['measured']} | {_mark(g['pass'])}{extra} |")
    L += ["", "## Runs", "", "| run | geometry ready (s) | follow-on (s) | job total (s) | peak, worker + children (MB) | largest process (MB) | interface status |", "|---|---|---|---|---|---|---|"]
    for i, r in enumerate(runs, 1):
        m = r.get("memory") or {}
        L.append(f"| {i} | {r.get('ready_s')} | {r.get('interface_s')} | {r.get('total_s')} | {m.get('tree_pss_mb')} | {m.get('process_hwm_mb')} | {r.get('interface_status') or r.get('error')} |")
    med = data.get("median_run")
    if med:
        L += ["", "## Stage table (median run)", "", "| stage | seconds | part of |", "|---|---|---|"]
        ready = med.get("ready_stage_seconds") or {}
        for k, v in (med.get("stage_seconds") or {}).items():
            L.append(f"| {k} | {v} | {'geometry ready' if k in ready else 'follow-on'} |")
        inst = med.get("instancing") or {}
        L += ["", "## Instances", "",
              f"{inst.get('prototypes')} prototypes for {inst.get('bodies')} bodies: {inst.get('repeated_prototypes')} shapes are used more than once ({inst.get('instanced_bodies')} bodies), "
              f"{inst.get('file_instances')} copies placed by the file, {inst.get('geometric_instances')} found by shape, {inst.get('candidates_rejected')} candidates rejected by the verification, "
              f"largest deviation of an accepted copy {inst.get('max_deviation'):.3g} model units." if inst else "The import was not instanced."]
    if data.get("verify"):
        v = data["verify"]
        L += ["", "## Every body against its solid of the file", "",
              f"Plain STEP read (no instancing): {v['solids_in_file']} solids. {v['bodies_checked']} bodies and {v['faces_checked']} faces compared in {v['seconds']} s. "
              f"Worst: volume {v['worst']['volume_rel']:.2e} relative, body centroid {v['worst']['centroid_over_diag']:.2e} of the diagonal, face centroid {v['worst']['face_centroid_over_diag']:.2e} of the diagonal, face area {v['worst']['face_area_rel']:.2e} relative. "
              f"{v['failed_count']} bodies failed."]
        for f in v["failed"][:20]:
            L.append(f"* body {f['body']} ({f['name']}): {f['why']}")
    if data.get("baseline"):
        b = data["baseline"]
        L += ["", "## Against the gmsh import path", "",
              f"Counts (this, gmsh path): {b['counts']}. Total volume differs by {b['volume_rel']:.1e}, area by {b['area_rel']:.1e}. Bodies paired by centroid: worst volume {b['bodies_worst']['volume_rel']:.1e}, "
              f"area {b['bodies_worst']['area_rel']:.1e}, centroid {b['bodies_worst']['centroid_over_diag']:.1e} of the diagonal. Interfaces (this, gmsh path): {b['interfaces']}; same body pairs: {b['same_interface_pairs']}."]
    L += ["", "## Reported, not gated", ""]
    if data.get("mesh_import"):
        L.append(f"* Mesh job, loading the prepared geometry: {json.dumps(data['mesh_import'])}")
    if data.get("mesh"):
        L.append(f"* Default mesh job on the instanced import: {json.dumps(data['mesh'])}")
    if med:
        L.append(f"* Interface checks as the follow-on stage: {med.get('interface_s')} s after geometry ready (status {med.get('interface_status')}).")
    if data.get("warnings"):
        L += ["", "## Warnings of the report", ""] + [f"* {w}" for w in data["warnings"][:20]]
    return "\n".join(L) + "\n"


def sha256(path: Path) -> str:
    import hashlib

    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bench_wave_a.py krc", description=__doc__.split("\n\n")[0])
    ap.add_argument("file", type=Path)
    ap.add_argument("--out", type=Path, default=ROOT / "pilot-models" / "results" / "wave-a" / "krc")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--healing", default="{}", help="healing settings as JSON (default: the project's defaults)")
    ap.add_argument("--no-verify", action="store_true", help="skip the comparison of every body with the file (the gate then fails)")
    ap.add_argument("--baseline", type=Path, help="topology.json of the same file from the gmsh import path, to compare with")
    ap.add_argument("--mesh", action="store_true", help="also run a default mesh job on the instanced import")
    ap.add_argument("--mesh-budget-s", type=float, default=2400.0)
    a = ap.parse_args(argv)
    src = a.file.resolve()
    a.out.mkdir(parents=True, exist_ok=True)
    digest = sha256(src)
    expect = KRC if digest.startswith(KRC["sha256_prefix"]) else None
    commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    data: dict[str, Any] = {"file": src.name, "sha256": digest, "threads": a.threads, "commit": commit, "cpus": os.cpu_count(), "runs": []}
    healing = json.loads(a.healing)
    data["healing"] = healing
    for i in range(a.runs):
        raw = run_geometry(src, a.out / f"run{i + 1}", healing, a.threads)
        r = summarise_run(raw)
        data["runs"].append(r)
        print(f"run {i + 1}: ready {r['ready_s']} s, follow-on {r['interface_s']} s, total {r['total_s']} s, peak {r['memory']}, {r['error'] or r['interface_status']}", flush=True)
    done = [(r["ready_s"], i) for i, r in enumerate(data["runs"]) if r["ok"] and r["ready_s"] is not None]
    topo = None
    if done:
        mid = sorted(done)[len(done) // 2][1]
        data["median_run"] = data["runs"][mid]
        prepared = a.out / f"run{mid + 1}" / "out"
        topo = json.loads((prepared / "topology.json").read_text())
        data["warnings"] = topo.get("warnings", [])
        if not a.no_verify:
            data["verify"] = verify_against_file(src, topo)
            print("verify:", json.dumps({k: v for k, v in data["verify"].items() if k != "failed"}), flush=True)
        if a.baseline:
            data["baseline"] = compare_with_baseline(topo, json.loads(a.baseline.read_text()))
        data["mesh_import"] = mesh_job_import(src, prepared, a.threads)
        print("mesh job import:", json.dumps(data["mesh_import"]), flush=True)
        if a.mesh:
            data["mesh"] = default_mesh(src, prepared, a.out / "mesh", a.mesh_budget_s)
            print("default mesh:", json.dumps(data["mesh"])[:1500], flush=True)
    data["gates"] = gates(data["runs"], topo, data.get("verify"), expect)
    (a.out / "bench_krc.json").write_text(json.dumps(data, indent=1))
    (a.out / "BENCH_KRC.md").write_text(report_md(data))
    for g in data["gates"]:
        print(f"{_mark(g['pass']):>4}  {g['gate']}: {g['measured']}")
    print(f"report: {a.out / 'BENCH_KRC.md'}")
    return 0 if all(g["pass"] is not False for g in data["gates"]) else 1


if __name__ == "__main__":
    sys.exit(main())
