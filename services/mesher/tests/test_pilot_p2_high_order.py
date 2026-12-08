"""PR-P2 (pilot hardening): resilient quadratic meshing.

gmsh's HighOrder optimiser aborted the worker (signal 6, "Failed to reach critical value ... ScaledJac") or ran for
minutes on the pilot's thin curved parts (knight, impeller), and its output still failed inp_validate. Quadratic
elements are now made in explicit steps: linear mesh, setOrder(2) with curved mid-side nodes, then the invalid elements
straightened (worker/high_order.py). Risky stages are announced to the job manager, which relaunches a worker that dies
on a signal (or overruns the stage budget) once with the stage's fallback. Flat linear tets, which ccx rejects, are
repaired or reported before a deck is written."""
import json
import signal
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pytest

from mesh0_mesher.jobs import STAGE_LABELS, JobManager, stage_failed_message, stage_retry_log
from mesh0_mesher.models import GlobalMeshSettings, Job
from mesh0_mesher.worker import high_order
from mesh0_mesher.worker.diagnostics import diagnose
from mesh0_mesher.worker.mesh_worker import HIGH_ORDER_RETRY

from test_pipeline import result_of, run_worker

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]
SAMPLES = ROOT / "samples"

# a filleted disc meshed coarsely without curvature sizing: curving the mid-side nodes onto the fillets inverts ~12 %
# of the quadratic tets (the knight / impeller failure in miniature)
BUILD_FILLETED_DISC = """
import sys, gmsh
gmsh.initialize(); gmsh.option.setNumber("General.Terminal", 0)
c = gmsh.model.occ.addCylinder(0, 0, 0, 0, 0, 3, 10)
gmsh.model.occ.synchronize()
gmsh.model.occ.fillet([c], [t for _, t in gmsh.model.getEntities(1)], [1.2])
gmsh.model.occ.synchronize()
gmsh.write(sys.argv[1]); gmsh.finalize()
"""
COARSE = {"size_mode": "manual", "max_size": 4, "min_size": 0.5, "capture_curvature": False, "deterministic": True}


@pytest.fixture(scope="module")
def filleted_disc(tmp_path_factory) -> Path:
    path = tmp_path_factory.mktemp("geo") / "filleted_disc.step"
    subprocess.run([sys.executable, "-c", BUILD_FILLETED_DISC, str(path)], check=True, capture_output=True)
    return path


def _payload(out: Path, source: Path, **gs) -> dict:
    return {"source_path": str(source), "filename": source.name, "settings": {"global_settings": gs}, "out_dir": str(out / "out"),
            "mode": "mesh", "body_names": {"1": "Main"}, "mesh_name": "t"}


# ---------------------------------------------------------------------------------------------------------------
# settings
# ---------------------------------------------------------------------------------------------------------------
def test_default_is_curved_and_straightened_without_gmsh_optimiser():
    assert GlobalMeshSettings().high_order_optimize == "none"
    import gmsh

    from mesh0_mesher.worker.sizing import apply_global

    gmsh.initialize()
    try:
        for opt in ("none", "optimization"):
            sizes = apply_global(GlobalMeshSettings(high_order_optimize=opt), 100.0, True)
            # gmsh never optimises inside generate(): make_quadratic runs the chosen optimiser itself, bounded
            assert gmsh.option.getNumber("Mesh.HighOrderOptimize") == 0
            assert gmsh.option.getNumber("Mesh.HighOrderPassMax") == high_order.OPTIMISER_PASS_MAX
            assert sizes["high_order"] == {"straight": False, "optimiser": opt}
        assert apply_global(GlobalMeshSettings(element_order=1), 100.0, True)["high_order"] is None
        assert apply_global(GlobalMeshSettings(element_type="hexahedral"), 100.0, True)["high_order"]["straight"] is True
    finally:
        gmsh.finalize()


# ---------------------------------------------------------------------------------------------------------------
# straightening and the zero-volume guard on hand-made elements
# ---------------------------------------------------------------------------------------------------------------
def _one_element(gmsh, nodes: list[list[float]], etype: int) -> None:
    gmsh.model.add("hand")
    v = gmsh.model.addDiscreteEntity(3)
    gmsh.model.mesh.addNodes(3, v, list(range(1, len(nodes) + 1)), [c for p in nodes for c in p])
    gmsh.model.mesh.addElementsByType(v, etype, [1], list(range(1, len(nodes) + 1)))


CORNERS = [[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]]
# gmsh tet10 mid-side nodes: edges (0,1) (1,2) (2,0) (3,0) (3,2) (3,1)
EDGES10 = [(0, 1), (1, 2), (2, 0), (3, 0), (3, 2), (3, 1)]


@pytest.mark.parametrize("pulled,inverted", [([0.5, 0.6, 0.6], True), ([0.5, -0.9, 0.4], False)],
                         ids=["inverted", "midside_off_edge"])
def test_straighten_resets_an_invalid_curved_tet(pulled, inverted):
    import gmsh

    mids = [list((np.array(CORNERS[a]) + np.array(CORNERS[b])) / 2) for a, b in EDGES10]
    # mid-side node of edge 0-1 pulled through the element (inverted), or bulging outwards by 0.98 x the edge (valid
    # Jacobian, but more than inp_validate's 0.5 x edge)
    mids[0] = pulled
    gmsh.initialize()
    try:
        _one_element(gmsh, CORNERS + mids, 11)
        assert (gmsh.model.mesh.getElementQualities([1], "minSJ")[0] < 0) == inverted
        res = high_order.straighten_invalid(3)
        assert res["straightened"] == 1 and res["invalid_left"] == 0
        xyz, _, _, _ = gmsh.model.mesh.getNode(5)
        assert np.allclose(xyz, [0.5, 0, 0])
        assert gmsh.model.mesh.getElementQualities([1], "minSJ")[0] > 0.1
        # a valid curved tet is left alone
        gmsh.model.remove()
        mids = [list((np.array(CORNERS[a]) + np.array(CORNERS[b])) / 2) for a, b in EDGES10]
        mids[0] = [0.5, -0.05, 0.0]
        _one_element(gmsh, CORNERS + mids, 11)
        assert high_order.straighten_invalid(3)["straightened"] == 0
        assert np.allclose(gmsh.model.mesh.getNode(5)[0], [0.5, -0.05, 0.0])
    finally:
        gmsh.finalize()


# gmsh's quadratic types by family: the 8- and 9-node quads are named "Quadrilateral", a word getElementType() does not
# know (it answered type 0 and every curved quadratic quad surface mesh failed with "Unknown element MSH type 0")
QUADRATIC_TYPES = {8: (2, 1), 9: (3, 3), 16: (4, 4), 10: (4, 4), 11: (4, 6), 17: (8, 12), 12: (8, 12), 18: (6, 9), 19: (5, 8)}


@pytest.mark.parametrize("etype", sorted(QUADRATIC_TYPES))
def test_straight_weights_exist_for_every_quadratic_element_type(etype):
    import gmsh

    corners, mids = QUADRATIC_TYPES[etype]
    gmsh.initialize()
    try:
        W, nc, edge = high_order._straight_weights(etype)
        nn = gmsh.model.mesh.getElementProperties(etype)[3]
        assert W.shape == (nn, corners) and nc == corners
        assert np.allclose(W.sum(axis=1), 1.0) and np.allclose(W[:corners], np.eye(corners))
        assert sum(e is not None for e in edge) == mids
    finally:
        gmsh.finalize()


QUAD = [[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0]]
EDGES8 = [(0, 1), (1, 2), (2, 3), (3, 0)]  # gmsh quad8 mid-side nodes


def _one_quad8(gmsh, mids: list[list[float]]) -> None:
    gmsh.model.add("hand")
    s = gmsh.model.addDiscreteEntity(2)
    nodes = QUAD + mids
    gmsh.model.mesh.addNodes(2, s, list(range(1, 9)), [c for p in nodes for c in p])
    gmsh.model.mesh.addElementsByType(s, 16, [1], list(range(1, 9)))


def test_straighten_resets_an_invalid_curved_quad():
    import gmsh

    straight = [list((np.array(QUAD[a]) + np.array(QUAD[b])) / 2) for a, b in EDGES8]
    gmsh.initialize()
    try:
        _one_quad8(gmsh, [[0.5, 0.9, 0.0]] + straight[1:])  # mid-side node of edge 0-1 pulled across the element
        assert gmsh.model.mesh.getElementQualities([1], "minSJ")[0] < high_order.MIN_SCALED_JACOBIAN
        res = high_order.straighten_invalid(2)
        assert res == {**res, "straightened": 1, "invalid_left": 0, "elements": 1}
        assert np.allclose(gmsh.model.mesh.getNode(5)[0], [0.5, 0, 0])
        # a valid curved quad is left alone
        gmsh.model.remove()
        _one_quad8(gmsh, [[0.5, -0.05, 0.0]] + straight[1:])
        assert high_order.straighten_invalid(2)["straightened"] == 0
        assert np.allclose(gmsh.model.mesh.getNode(5)[0], [0.5, -0.05, 0.0])
    finally:
        gmsh.finalize()


@pytest.mark.parametrize("element_type,expected", [("surface_quad", "S8"), ("surface_tri", "S6")])
def test_quadratic_surface_mesh_of_a_curved_part(tmp_path, filleted_disc, element_type, expected):
    # audit rows element_types/A01/quad2 and B02/quad2: the quadratic step of a quad surface mesh stopped the job
    r = result_of(run_worker("mesh0_mesher.worker.mesh_worker", tmp_path,
                             _payload(tmp_path, filleted_disc, element_type=element_type, element_order=2, deterministic=True)))
    counts = r["summary"]["element_counts"]
    assert counts.get(expected, 0) >= 0.9 * sum(counts.values()), counts
    assert set(counts) <= {"S8", "S6"}
    ho = r["summary"]["high_order"]
    assert ho["mode"].startswith("curved") and ho["optimiser"] is None


def test_zero_volume_guard_names_the_flat_tet():
    import gmsh

    gmsh.initialize()
    try:
        _one_element(gmsh, [[0, 0, 0], [1, 0, 0], [0, 1, 0], [0.3, 0.3, 0.0]], 4)  # all four corners in z = 0
        flat = high_order.flat_tets()
        assert [f["element"] for f in flat] == [1]
        with pytest.raises(high_order.ZeroVolumeError) as e:
            high_order.guard_zero_volume(lambda _t: None, [], repair=False)
        msg = str(e.value)
        assert "zero volume" in msg and "element 1" in msg and "volume 1" in msg
        d = diagnose(msg, [])
        assert {"dim": 3, "tag": 1} in d["entities"]  # Locate is enabled on the failing volume
        gmsh.model.remove()
        _one_element(gmsh, CORNERS, 4)
        assert high_order.flat_tets() == []
        assert high_order.guard_zero_volume(lambda _t: None, []) == 0
    finally:
        gmsh.finalize()


# ---------------------------------------------------------------------------------------------------------------
# the worker on a part whose curving inverts elements
# ---------------------------------------------------------------------------------------------------------------
def test_curved_part_gives_no_invalid_element_and_passes_inp_validate(tmp_path, filleted_disc):
    r = result_of(run_worker("mesh0_mesher.worker.mesh_worker", tmp_path, _payload(tmp_path, filleted_disc, **COARSE)))
    s = r["summary"]
    ho = s["high_order"]
    assert ho["mode"] == "curved_straightened" and ho["straightened"] > 0 and ho["invalid_left"] == 0, ho
    assert ho["optimiser"] is None
    assert any("use straight edges instead" in w for w in s["warnings"])
    assert s["element_counts"].get("C3D10", 0) > 0 and not s["retries"]

    import gmsh

    gmsh.initialize()
    try:
        gmsh.open(str(tmp_path / "out" / "mesh.msh"))
        _, tags, _ = gmsh.model.mesh.getElements(3)
        sj = np.asarray(gmsh.model.mesh.getElementQualities(np.concatenate(tags).tolist(), "minSJ"))
        assert sj.min() > 0  # no inverted quadratic element
    finally:
        gmsh.finalize()

    sys.path.insert(0, str(REPO))
    try:
        from tests.agentic.oracles import inp_validate
    except Exception as e:  # pragma: no cover - the oracles live in the repository, outside the service package
        pytest.skip(f"oracles not importable: {e}")
    rep = inp_validate.validate({"inp": str(tmp_path / "out" / "mesh.inp"), "quality": False})
    failed = [c["name"] for c in rep.checks if c["status"] == "fail"]
    assert not failed, failed


def test_chosen_optimiser_is_bounded_and_followed_by_straightening(tmp_path, filleted_disc):
    r = result_of(run_worker("mesh0_mesher.worker.mesh_worker", tmp_path,
                             _payload(tmp_path, filleted_disc, high_order_optimize="fast_curving", **COARSE)))
    ho = r["summary"]["high_order"]
    assert ho["optimiser"] == "fast_curving" and ho["mode"].startswith("optimized") and ho["invalid_left"] == 0


def test_linear_mesh_has_no_high_order_entry(tmp_path):
    r = result_of(run_worker("mesh0_mesher.worker.mesh_worker", tmp_path,
                             _payload(tmp_path, SAMPLES / "bracket.step", element_order=1, fineness=0.2)))
    assert r["summary"]["high_order"] is None


# ---------------------------------------------------------------------------------------------------------------
# crash guard: a worker dying (or stalling) in an announced stage is relaunched once with the stage fallback
# ---------------------------------------------------------------------------------------------------------------
FAKE_HIGH_ORDER = '''
import json, os, signal, sys, time
from pathlib import Path
from mesh0_mesher.worker import high_order as ho, mesh_worker as mw
MODE = {mode!r}
inp = json.loads((Path(sys.argv[1]) / "input.json").read_text())
with open(Path(sys.argv[1]) / "attempts.txt", "a") as f:
    f.write(json.dumps(inp.get("stage_fallback")) + "\\n")
real = ho.make_quadratic
def fake(dim, optimiser, straight, log, warnings, announce=None, budget_s=None, **guard):  # PR-C3: contract, repaired_nodes
    if MODE == "always" or not inp.get("stage_fallback"):
        announce("high_order", "straight" if optimiser == "none" else "straighten", 1.0 if MODE == "stall" else None)
        if MODE == "stall":
            time.sleep(120)  # a native call that never returns
        os.kill(os.getpid(), signal.SIGABRT)
    return real(dim, optimiser, straight, log, warnings, announce=announce, budget_s=budget_s, **guard)
ho.make_quadratic = fake
mw.main(sys.argv[1])
'''


def _fake(tmp_path: Path, monkeypatch, mode: str) -> str:
    pkg = tmp_path / "fakes"
    pkg.mkdir()
    (pkg / "fake_high_order_worker.py").write_text(FAKE_HIGH_ORDER.format(mode=mode))
    monkeypatch.setenv("PYTHONPATH", str(pkg))
    return "fake_high_order_worker"


def _wait(mgr: JobManager, job: Job, timeout: float = 240) -> Job:
    end = time.time() + timeout
    while time.time() < end:
        if job.status in ("succeeded", "failed", "cancelled") and job.id not in mgr.procs:
            return job
        time.sleep(0.1)
    raise AssertionError(f"job still {job.status} after {timeout}s")


def _attempts(job_dir: Path) -> list:
    return [json.loads(ln) for ln in (job_dir / "attempts.txt").read_text().splitlines()]


@pytest.mark.parametrize("optimiser,fallback", [("none", "straight"), ("optimization", "straighten")])
def test_sigabrt_in_high_order_relaunches_once_with_fallback(tmp_path, monkeypatch, optimiser, fallback):
    module = _fake(tmp_path, monkeypatch, "once")
    mgr = JobManager()
    job = mgr.create(Job(project_id="p", kind="mesh"))
    mgr.start(job, module, tmp_path / "job", _payload(tmp_path, SAMPLES / "bracket.step", high_order_optimize=optimiser))
    _wait(mgr, job)
    assert job.status == "succeeded", (job.error, [l.text for l in job.log][-20:])
    s = job.result["summary"]
    assert _attempts(tmp_path / "job") == [None, {"stage": "high_order", "fallback": fallback, "reason": f"signal {signal.SIGABRT.value}"}]
    assert [r for r in s["retries"] if r.startswith(HIGH_ORDER_RETRY[fallback])]
    assert stage_retry_log("high_order", fallback, -signal.SIGABRT.value, None) in [l.text for l in job.log]
    want = high_order.STRAIGHT_FALLBACK_WARNING if fallback == "straight" else high_order.OPTIMISER_FALLBACK_WARNING
    assert want in s["warnings"]
    assert s["high_order"]["mode"] == ("straight" if fallback == "straight" else s["high_order"]["mode"])
    assert s["high_order"]["optimiser"] is None


def test_high_order_crash_twice_fails_with_actionable_message(tmp_path, monkeypatch):
    module = _fake(tmp_path, monkeypatch, "always")
    mgr = JobManager()
    job = mgr.create(Job(project_id="p", kind="mesh"))
    mgr.start(job, module, tmp_path / "job", _payload(tmp_path, SAMPLES / "bracket.step"))
    _wait(mgr, job)
    assert job.status == "failed"
    assert len(_attempts(tmp_path / "job")) == 2  # one relaunch, never a loop
    assert job.error == stage_failed_message("high_order", -signal.SIGABRT.value)


def test_stage_overrun_is_killed_and_relaunched(tmp_path, monkeypatch):
    module = _fake(tmp_path, monkeypatch, "stall")
    mgr = JobManager()
    job = mgr.create(Job(project_id="p", kind="mesh"))
    t0 = time.time()
    mgr.start(job, module, tmp_path / "job", _payload(tmp_path, SAMPLES / "bracket.step", high_order_optimize="optimization"))
    _wait(mgr, job)
    assert job.status == "succeeded", (job.error, [l.text for l in job.log][-20:])
    assert time.time() - t0 < 100  # not the 120 s sleep
    assert _attempts(tmp_path / "job")[1] == {"stage": "high_order", "fallback": "straighten", "reason": "overrun"}
    assert stage_retry_log("high_order", "straighten", -9, 1.0) in [l.text for l in job.log]


def test_crash_outside_announced_stages_is_not_retried(tmp_path, monkeypatch):
    pkg = tmp_path / "fakes"
    pkg.mkdir()
    (pkg / "fake_plain_crash.py").write_text(
        "import json, os, signal, sys\nfrom pathlib import Path\n"
        "open(Path(sys.argv[1]) / 'attempts.txt', 'a').write('null\\n')\n"
        "print(json.dumps({'event': 'stage', 'stage': 'mesh_3d', 'fallback': 'deterministic'}), flush=True)\n"
        "print(json.dumps({'event': 'stage', 'stage': None}), flush=True)\n"
        "os.kill(os.getpid(), signal.SIGSEGV)\n")
    monkeypatch.setenv("PYTHONPATH", str(pkg))
    mgr = JobManager()
    job = mgr.create(Job(project_id="p", kind="mesh"))
    mgr.start(job, "fake_plain_crash", tmp_path / "job", _payload(tmp_path, SAMPLES / "bracket.step"))
    _wait(mgr, job)
    assert job.status == "failed" and len(_attempts(tmp_path / "job")) == 1


def test_mesh_stage_crash_relaunches_deterministically(tmp_path, monkeypatch):
    pkg = tmp_path / "fakes"
    pkg.mkdir()
    (pkg / "fake_mesh3d_crash.py").write_text(
        "import json, os, signal, sys\nfrom pathlib import Path\n"
        "from mesh0_mesher.worker import mesh_worker as mw\n"
        "inp = json.loads((Path(sys.argv[1]) / 'input.json').read_text())\n"
        "real = mw.announce\n"
        "def fake(stage, fallback=None, budget_s=None):\n"
        "    real(stage, fallback, budget_s)\n"
        "    if stage == 'mesh_3d' and not inp.get('stage_fallback'):\n"
        "        os.kill(os.getpid(), signal.SIGSEGV)\n"
        "mw.announce = fake\n"
        "mw.main(sys.argv[1])\n")
    monkeypatch.setenv("PYTHONPATH", str(pkg))
    mgr = JobManager()
    job = mgr.create(Job(project_id="p", kind="mesh"))
    mgr.start(job, "fake_mesh3d_crash", tmp_path / "job", _payload(tmp_path, SAMPLES / "bracket.step", element_order=1, fineness=0.2))
    _wait(mgr, job)
    assert job.status == "succeeded", (job.error, [l.text for l in job.log][-20:])
    s = job.result["summary"]
    assert s["deterministic"] is True and s["algorithm_3d_used"] == "delaunay"
    assert s["retries"] == [f"mesh_3d_crash: remeshed deterministically (signal {signal.SIGSEGV.value})"]
    assert any(STAGE_LABELS["mesh_3d"] in w and "deterministically" in w for w in s["warnings"])
    assert stage_retry_log("mesh_3d", "deterministic", -signal.SIGSEGV.value, None) in [l.text for l in job.log]
