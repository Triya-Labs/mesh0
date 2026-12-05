"""M3-N1: gmsh's Blossom quad recombination segfaults on the bracket (surface_quad, linear, fineness 0.5, fixed 36 deg
curvature angle). The job manager relaunches such a job once with simple recombination; a second crash fails the job
with an actionable message; crashes of jobs that do not recombine with Blossom are not retried."""
import json
import signal
import time
from pathlib import Path

import pytest

from mesh0_mesher.jobs import BLOSSOM_RETRY_LOG, JobManager, blossom_failed_message
from mesh0_mesher.models import Job
from mesh0_mesher.worker.mesh_worker import BLOSSOM_FALLBACK_WARNING, BLOSSOM_RETRY

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "samples"

FAKE_WORKER = '''
import json, os, signal, sys
from pathlib import Path
job_dir = Path(sys.argv[1])
inp = json.loads((job_dir / "input.json").read_text())
with open(job_dir / "attempts.txt", "a") as f:
    f.write(json.dumps({"fallback": bool(inp.get("recombination_fallback"))}) + "\\n")
if inp.get("blossom"):
    print(json.dumps({"event": "recombination", "algorithm": "simple" if inp.get("recombination_fallback") else "blossom"}), flush=True)
os.kill(os.getpid(), signal.SIGSEGV)
'''


def _wait(mgr: JobManager, job: Job, timeout: float = 240) -> Job:
    end = time.time() + timeout
    while time.time() < end:
        if job.status in ("succeeded", "failed", "cancelled") and job.id not in mgr.procs:
            return job
        time.sleep(0.1)
    raise AssertionError(f"job still {job.status} after {timeout}s")


def _payload(tmp_path: Path, gs: dict) -> dict:
    return {"source_path": str(SAMPLES / "bracket.step"), "filename": "bracket.step", "settings": {"global_settings": gs},
            "out_dir": str(tmp_path / "out"), "mode": "mesh", "body_names": {"1": "Main"}, "mesh_name": "t"}


def _texts(job: Job) -> list[str]:
    return [l.text for l in job.log]


@pytest.mark.parametrize("gs", [
    {"element_type": "surface_quad", "element_order": 1, "curvature_auto": False, "fineness": 0.5},
    {"element_type": "surface_quad", "element_order": 1, "fineness": 0.1},
], ids=["fixed_angle_f0.5", "auto_angle_f0.1"])
def test_blossom_crash_retries_with_simple_recombination(tmp_path, gs):
    mgr = JobManager()
    job = mgr.create(Job(project_id="p", kind="mesh"))
    mgr.start(job, "mesh0_mesher.worker.mesh_worker", tmp_path / "job", _payload(tmp_path, gs))
    _wait(mgr, job)
    assert job.status == "succeeded", (job.error, _texts(job)[-20:])
    s = job.result["summary"]
    assert s["element_counts"].get("S4", 0) > 0
    assert BLOSSOM_FALLBACK_WARNING in s["warnings"]
    assert BLOSSOM_RETRY in s["retries"]
    assert BLOSSOM_RETRY_LOG.format(sig=signal.SIGSEGV.value) in _texts(job)
    assert json.loads((tmp_path / "job" / "input.json").read_text())["recombination_fallback"] is True


def _fake(tmp_path: Path, monkeypatch) -> str:
    pkg = tmp_path / "fakes"
    pkg.mkdir()
    (pkg / "fake_blossom_worker.py").write_text(FAKE_WORKER)
    monkeypatch.setenv("PYTHONPATH", str(pkg))
    return "fake_blossom_worker"


def _attempts(job_dir: Path) -> list[dict]:
    return [json.loads(l) for l in (job_dir / "attempts.txt").read_text().splitlines()]


def test_blossom_crash_twice_fails_with_actionable_message(tmp_path, monkeypatch):
    module = _fake(tmp_path, monkeypatch)
    mgr = JobManager()
    job = mgr.create(Job(project_id="p", kind="mesh"))
    mgr.start(job, module, tmp_path / "job", {"blossom": True, "out_dir": str(tmp_path / "out")})
    _wait(mgr, job, 60)
    assert job.status == "failed"
    assert _attempts(tmp_path / "job") == [{"fallback": False}, {"fallback": True}]
    assert job.error == blossom_failed_message(-signal.SIGSEGV.value)
    assert "triangles" in job.error and "fineness" in job.error and "automatic" in job.error
    assert job.result and "diagnostics" in job.result  # the failure still goes through the diagnostics path
    assert sum(BLOSSOM_RETRY_LOG.split("(")[0] in t for t in _texts(job)) == 1


def test_crash_without_blossom_is_not_retried(tmp_path, monkeypatch):
    module = _fake(tmp_path, monkeypatch)
    mgr = JobManager()
    job = mgr.create(Job(project_id="p", kind="mesh"))
    mgr.start(job, module, tmp_path / "job", {"blossom": False, "out_dir": str(tmp_path / "out")})
    _wait(mgr, job, 60)
    assert job.status == "failed"
    assert _attempts(tmp_path / "job") == [{"fallback": False}]
    assert job.error.startswith("The meshing engine crashed (signal")
    assert not any("Blossom" in t for t in _texts(job))


@pytest.mark.parametrize("fallback,algorithm", [(False, 1), (True, 0)])
def test_sizing_sets_recombination_algorithm(fallback, algorithm):
    import gmsh

    from mesh0_mesher.models import GlobalMeshSettings
    from mesh0_mesher.worker.sizing import apply_global

    gmsh.initialize(readConfigFiles=False)
    try:
        gs = GlobalMeshSettings(element_type="surface_quad", element_order=1)
        r = apply_global(gs, 100.0, want_volume=False, recombination_fallback=fallback)
        assert r["recombination"] == ("simple" if fallback else "blossom")
        assert gmsh.option.getNumber("Mesh.RecombinationAlgorithm") == algorithm
        assert apply_global(GlobalMeshSettings(), 100.0, want_volume=True)["recombination"] is None
    finally:
        gmsh.finalize()
