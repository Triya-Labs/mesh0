"""PR-17 (F-37, F-17, F-26, M1-N1): deterministic meshing option, parity metadata in the summary, and the single
deterministic retry policy with the non-finite node guard. Twin: apps/web/tests/m2-pr17-deterministic.test.ts."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import gmsh
import numpy as np
import pytest

from mesh0_mesher.models import GlobalMeshSettings, MeshSettings, MeshSummary
from mesh0_mesher.worker.mesh_worker import NonFiniteNodesError, non_finite_nodes
from mesh0_mesher.worker.sizing import algorithm_3d_for, apply_global, runs_deterministic, threads_for
from test_pipeline import result_of, run_worker

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "samples"


def _payload(tmp: Path, sample: str = "bracket", **gs) -> dict:
    return {"source_path": str(SAMPLES / f"{sample}.step"), "filename": f"{sample}.step", "out_dir": str(tmp / "out"), "mode": "mesh",
            "settings": {"global_settings": {"element_order": 1, "fineness": 0.2, **gs}}}


def _forced(tmp: Path, payload: dict, bad_calls: int) -> tuple[int, list[dict], int]:
    """Run mesh_worker.main with _collect_mesh patched to put NaN in the first node on its first `bad_calls` calls.
    Returns (exit code, events, number of _collect_mesh calls)."""
    tmp.mkdir(parents=True, exist_ok=True)
    (tmp / "input.json").write_text(json.dumps(payload))
    code = f"""
import sys
import numpy as np
from mesh0_mesher.worker import mesh_worker as mw
real = mw._collect_mesh
calls = [0]
def patched(order):
    calls[0] += 1
    coords, lut, blocks, dim = real(order)
    if calls[0] <= {bad_calls}:
        coords = coords.copy(); coords[0, 1] = np.nan
    return coords, lut, blocks, dim
mw._collect_mesh = patched
try:
    mw.main({str(tmp)!r})
finally:
    sys.stderr.write(f"COLLECT_CALLS={{calls[0]}}\\n")
"""
    p = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
    events = [json.loads(ln) for ln in p.stdout.splitlines() if ln.startswith("{")]
    calls = int(next(ln for ln in p.stderr.splitlines() if ln.startswith("COLLECT_CALLS=")).split("=")[1])
    return p.returncode, events, calls


def test_setting_defaults_off_and_old_summaries_still_load():
    assert GlobalMeshSettings().deterministic is False
    old = {"id": "msh_x", "project_id": "p", "name": "m", "created_at": "2026-01-01T00:00:00Z", "settings": MeshSettings().model_dump(),
           "num_nodes": 1, "num_elements": 1, "element_counts": {}, "per_body": [], "quality": [], "worst_elements": [],
           "wall_seconds": 1.0, "cpu_cores": 4, "cost_credits": 0.0, "exports": []}
    s = MeshSummary.model_validate(old)
    assert s.deterministic is None and s.threads_used is None and s.algorithm_3d_used is None and s.gmsh_version is None and s.retries == []


@pytest.mark.parametrize("gs,threads,algo,det", [
    ({}, 4, "hxt", False),
    ({"deterministic": True}, 1, "delaunay", True),
    ({"deterministic": True, "algorithm_3d": "frontal", "threads": 8}, 1, "delaunay", True),
    ({"threads": 1, "algorithm_3d": "delaunay"}, 1, "delaunay", True),  # how the PWA always meshes
    ({"threads": 1, "algorithm_3d": "hxt"}, 1, "hxt", False),
    ({"element_type": "hexahedral"}, 4, "delaunay", False),
])
def test_deterministic_means_one_thread_and_delaunay(gs, threads, algo, det):
    g = GlobalMeshSettings(**gs)
    assert (threads_for(g), algorithm_3d_for(g), runs_deterministic(g)) == (threads, algo, det)
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        apply_global(g, 100.0, True)
        o = gmsh.option.getNumber
        assert [o("General.NumThreads"), o("Mesh.MaxNumThreads1D"), o("Mesh.MaxNumThreads2D"), o("Mesh.MaxNumThreads3D")] == [threads] * 4
        assert o("Mesh.Algorithm3D") == {"hxt": 10, "delaunay": 1, "frontal": 4}[algo]
        # nothing else changes: same optimisation options as the default path (D6)
        assert o("Mesh.OptimizeNetgen") == 0 and o("Mesh.Optimize") == 1
    finally:
        gmsh.finalize()


def test_non_finite_node_count():
    c = np.zeros((5, 3))
    assert non_finite_nodes(c) == 0
    c[1, 0] = np.nan
    c[3, 2] = np.inf
    c[3, 1] = -np.inf
    assert non_finite_nodes(c) == 2
    assert non_finite_nodes(np.zeros((0, 3))) == 0
    assert str(NonFiniteNodesError(2)) == "2 nodes have non-finite coordinates; no deck was written"
    assert str(NonFiniteNodesError(1)) == "1 node has non-finite coordinates; no deck was written"


def test_deterministic_runs_are_identical_and_report_what_ran(tmp_path):
    runs = []
    for i in range(2):
        r = result_of(run_worker("mesh0_mesher.worker.mesh_worker", tmp_path / f"r{i}", _payload(tmp_path / f"r{i}", deterministic=True)))["summary"]
        runs.append(r)
    a, b = runs
    assert (a["num_elements"], a["num_nodes"], a["gates"]["verdict"]) == (b["num_elements"], b["num_nodes"], b["gates"]["verdict"])
    assert a["deterministic"] is True and a["threads_used"] == 1 and a["algorithm_3d_used"] == "delaunay"
    assert a["gmsh_version"] == gmsh.__version__ and a["retries"] == [] and a["cpu_cores"] == 1


def test_default_run_reports_hxt_and_threads(tmp_path):
    r = result_of(run_worker("mesh0_mesher.worker.mesh_worker", tmp_path, _payload(tmp_path)))["summary"]
    assert r["deterministic"] is False and r["threads_used"] == 4 and r["algorithm_3d_used"] == "hxt" and r["retries"] == []


def test_surface_mesh_reports_no_3d_algorithm(tmp_path):
    r = result_of(run_worker("mesh0_mesher.worker.mesh_worker", tmp_path, _payload(tmp_path, element_type="surface_tri")))["summary"]
    assert r["algorithm_3d_used"] is None and r["dim"] == 2


def test_non_finite_nodes_retry_once_then_fail_loudly_without_a_deck(tmp_path):
    code, events, calls = _forced(tmp_path, _payload(tmp_path), bad_calls=99)
    assert code == 2
    assert calls == 2, "exactly one retry"
    err = [e for e in events if e["event"] == "error"]
    assert len(err) == 1 and err[0]["error"] == "1 node has non-finite coordinates; no deck was written"
    assert not [e for e in events if e["event"] == "result"]
    logs = [e["text"] for e in events if e["event"] == "log" and e.get("level") == "warning"]
    assert any("retrying once deterministically" in t for t in logs)
    out = tmp_path / "out"
    assert not list(out.glob("*.inp")) and not list(out.glob("*.msh")) and not list(out.glob("*.m0b")) and not (out / "summary.json").exists()


def test_non_finite_nodes_recovered_by_the_deterministic_retry(tmp_path):
    code, events, calls = _forced(tmp_path, _payload(tmp_path), bad_calls=1)
    assert code == 0 and calls == 2
    s = result_of(events)["summary"]
    assert s["retries"] == ["non_finite_nodes: 1"]
    assert s["deterministic"] is True and s["threads_used"] == 1 and s["algorithm_3d_used"] == "delaunay"
    assert s["warnings"][0].startswith("1 node(s) came out with non-finite coordinates; retrying once deterministically")
    deck = (tmp_path / "out" / "mesh.inp").read_text()
    assert "nan" not in deck.lower()


def test_deterministic_job_is_not_retried(tmp_path):
    """A deterministic run would give the same nodes again: fail straight away."""
    code, events, calls = _forced(tmp_path, _payload(tmp_path, deterministic=True), bad_calls=99)
    assert code == 2 and calls == 1
    assert [e["error"] for e in events if e["event"] == "error"] == ["1 node has non-finite coordinates; no deck was written"]


def test_hxt_failure_retries_deterministically_once(tmp_path):
    """self_intersecting.step always fails 3D meshing: HXT fails, one deterministic Delaunay retry, then a loud failure."""
    tmp_path.mkdir(exist_ok=True)
    payload = {"source_path": str(SAMPLES / "self_intersecting.step"), "filename": "self_intersecting.step", "out_dir": str(tmp_path / "out"),
               "mode": "mesh", "settings": {"global_settings": {"element_order": 1}}}
    (tmp_path / "input.json").write_text(json.dumps(payload))
    p = subprocess.run([sys.executable, "-m", "mesh0_mesher.worker.mesh_worker", str(tmp_path)], cwd=ROOT, capture_output=True, text=True)
    events = [json.loads(ln) for ln in p.stdout.splitlines() if ln.startswith("{")]
    assert p.returncode == 2
    retry_logs = [e["text"] for e in events if e["event"] == "log" and "retrying with the Delaunay algorithm on one thread" in e.get("text", "")]
    assert len(retry_logs) == 1
    err = [e for e in events if e["event"] == "error"]
    assert len(err) == 1 and err[0]["error"].startswith("Volume meshing failed:")
