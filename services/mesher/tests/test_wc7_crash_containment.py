"""Wave C, PR-C7: crash containment (worker/crash_guard.py, jobs.py, high_order.guard_zero_volume).

The tests of docs/qa-audit/WAVE_C_PLAN.md section 5 (PR-C7) that fit the PR gate; the krc_actuator rows, the stress row
(10 impeller recipe jobs, two at a time) and the SO-ARM moving jaw need pilot files and live in
tests/agentic/pilot/bench_wave_c.py (`hex`, `stress`):
  1. A planted crash in each mesher stage is relaunched once with that stage's fallback and the summary says which path
     produced the mesh (mesh_2d and mesh_3d of a deterministic run, mesh_3d twice, the inflation layers, the repair
     loop's re-mesh with a finer local size).
  2. A planted crash in one prototype of G01 leaves the other bodies meshed and names the body with its reason: the
     job takes the ladder to "isolate", the body ends alone in a fork, the verdict is FAIL. A second body whose flat
     tetrahedra make the repair pass crash is meshed again on its own in a fork: left out the same way when that
     fails too, delivered with its new mesh when it comes out clean.
  3. No relaunch loop: at most the announced attempts, never the same fallback twice, never more than MAX_RELAUNCHES.
Then what the design rests on: the ladder, a fork that dies / raises / overruns, the repair pass for flat tetrahedra in
a fork and on one body only, isolated meshing giving the mesh of the normal path, and the verdict row.
"""
from __future__ import annotations

import json
import os
import signal
import time
from pathlib import Path

import numpy as np
import pytest

from mesh0_mesher import jobs
from mesh0_mesher.jobs import MAX_RELAUNCHES, JobManager, stage_failed_message, stage_retry_log
from mesh0_mesher.models import Job
from mesh0_mesher.worker import crash_guard as cg
from mesh0_mesher.worker import high_order
from mesh0_mesher.worker.quality import gate_summary
from test_pipeline import result_of, run_worker
from test_wa2_assembly_instancing import G01, ON, geometry
from test_wa3_instanced_mesh import mesh_payload

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "samples"
CORPUS = ROOT.parents[1] / "tests" / "corpus"
A06 = CORPUS / "A" / "A06_cantilever_200x20x20.step"
SEGV = signal.SIGSEGV.value
KILL = signal.SIGKILL.value   # for forks of the test process itself: pytest's fault handler would print a trace on SIGSEGV
BOLT, BLOCK = 2, 14      # G01: body 2 is the bolt placed 12 times (bodies 2..13); bodies 14..17 are four equal blocks

pytestmark = pytest.mark.skipif(not G01.exists(), reason="QA corpus not present")


def _wait(mgr: JobManager, job: Job, timeout: float = 240) -> Job:
    end = time.time() + timeout
    while time.time() < end:
        if job.status in ("succeeded", "failed", "cancelled") and job.id not in mgr.procs:
            return job
        time.sleep(0.05)
    raise AssertionError(f"job still {job.status} after {timeout}s")


def _attempts(job_dir: Path) -> list:
    return [json.loads(ln) for ln in (job_dir / "attempts.txt").read_text().splitlines()]


def _fakes(tmp_path: Path, monkeypatch, **modules: str) -> None:
    pkg = tmp_path / "fakes"
    pkg.mkdir(exist_ok=True)
    for name, text in modules.items():
        (pkg / f"{name}.py").write_text(text)
    monkeypatch.setenv("PYTHONPATH", str(pkg))


def _payload(out: Path, source: Path, settings: dict | None = None, **gs) -> dict:
    return {"source_path": str(source), "filename": source.name, "settings": {**(settings or {}), "global_settings": gs},
            "out_dir": str(out / "out"), "mode": "mesh", "body_names": {"1": "Main"}, "mesh_name": "t"}


# ---------------------------------------------------------------------------------------------------------------
# the ladder
# ---------------------------------------------------------------------------------------------------------------
def test_ladder_gives_each_fallback_once():
    fb = lambda *names: [{"stage": "mesh_3d", "fallback": n, "reason": "signal 11"} for n in names]   # noqa: E731
    # a single part: one thread and Delaunay, then another surface algorithm / no volume optimisation, then nothing
    assert cg.ladder("mesh_3d", [], False) == cg.DETERMINISTIC
    assert cg.ladder("mesh_3d", fb(cg.DETERMINISTIC), True) == cg.NO_OPTIMISATION
    assert cg.ladder("mesh_2d", fb(cg.DETERMINISTIC), True) == cg.OTHER_SURFACE
    assert cg.ladder("mesh_3d", fb(cg.DETERMINISTIC, cg.NO_OPTIMISATION), True) is None
    assert cg.ladder("mesh_2d", fb(cg.DETERMINISTIC, cg.OTHER_SURFACE), True) is None
    # a run that was asked to be deterministic starts one rung down: it has a second attempt too (it had none)
    assert cg.ladder("mesh_3d", [], True) == cg.NO_OPTIMISATION and cg.ladder("mesh_2d", [], True) == cg.OTHER_SURFACE
    # a large assembly: every body in a fork, and after that the forks contain what is left
    assert cg.ladder("mesh_2d", [], False, True) == cg.DETERMINISTIC
    assert cg.ladder("mesh_2d", fb(cg.DETERMINISTIC), True, True) == cg.ISOLATE == cg.ladder("mesh_3d", [], True, True)
    assert cg.ladder("mesh_3d", fb(cg.DETERMINISTIC, cg.ISOLATE), True, True) is None
    # input.json: the list, or the single entry an older job manager wrote
    one = {"stage": "mesh_2d", "fallback": "deterministic", "reason": "signal 11"}
    assert cg.fallbacks({"stage_fallback": one}) == [one] and cg.fallbacks({}) == []
    assert cg.fallbacks({"stage_fallback": one, "stage_fallbacks": fb("a", "b")}) == fb("a", "b")
    for name in (cg.ISOLATE, cg.OTHER_SURFACE, cg.NO_OPTIMISATION, cg.WITHOUT_LAYERS):
        assert name in jobs.FALLBACK_LABELS      # the retry line of the job log names every fallback in words


# ---------------------------------------------------------------------------------------------------------------
# a fork that dies, raises or overruns leaves the caller alive with the reason
# ---------------------------------------------------------------------------------------------------------------
def test_in_child_reports_value_error_signal_and_timeout(tmp_path):
    ok = cg.in_child(lambda: {"a": np.arange(3), "pid": os.getpid()}, scratch=str(tmp_path))
    assert ok.ok and ok.value["a"].tolist() == [0, 1, 2] and ok.value["pid"] != os.getpid()

    def boom():
        raise RuntimeError("PLC Error: a segment and a facet intersect")
    err = cg.in_child(boom, scratch=str(tmp_path))
    assert err.status == "error" and err.why() == "PLC Error: a segment and a facet intersect"
    dead = cg.in_child(lambda: os.kill(os.getpid(), signal.SIGKILL), scratch=str(tmp_path))
    assert dead.status == "signal" and dead.signal == KILL and dead.why() == f"the meshing engine crashed on it (signal {KILL})"
    t0 = time.time()
    late = cg.in_child(lambda: time.sleep(60), budget_s=0.3, scratch=str(tmp_path))
    assert late.status == "timeout" and time.time() - t0 < 5 and "did not end within" in late.why()
    assert list(tmp_path.iterdir()) == []       # no answer file is left behind


# ---------------------------------------------------------------------------------------------------------------
# 3. no relaunch loop
# ---------------------------------------------------------------------------------------------------------------
FAKE_LADDER = '''
import json, os, signal, sys
from pathlib import Path
from mesh0_mesher.worker import crash_guard as cg
inp = json.loads((Path(sys.argv[1]) / "input.json").read_text())
fbs = cg.fallbacks(inp)
open(Path(sys.argv[1]) / "attempts.txt", "a").write(json.dumps([f["fallback"] for f in fbs]) + "\\n")
mode = {mode!r}
fallback = f"new_{{len(fbs)}}" if mode == "hostile" else cg.ladder("mesh_3d", fbs, False, mode == "large")
print(json.dumps({{"event": "stage", "stage": "mesh_3d", "fallback": fallback}}), flush=True)
os.kill(os.getpid(), signal.SIGSEGV)
'''


@pytest.mark.parametrize("mode,expected", [
    ("part", [[], ["deterministic"], ["deterministic", "no_optimisation"]]),
    ("large", [[], ["deterministic"], ["deterministic", "isolate"]]),
    ("hostile", [[f"new_{i}" for i in range(n)] for n in range(MAX_RELAUNCHES + 1)]),
])
def test_a_worker_that_always_crashes_is_launched_at_most_the_announced_times(tmp_path, monkeypatch, mode, expected):
    _fakes(tmp_path, monkeypatch, fake_ladder=FAKE_LADDER.format(mode=mode))
    mgr = JobManager()
    job = mgr.create(Job(project_id="p", kind="mesh"))
    mgr.start(job, "fake_ladder", tmp_path / "job", _payload(tmp_path, SAMPLES / "bracket.step"))
    _wait(mgr, job)
    assert job.status == "failed"
    assert _attempts(tmp_path / "job") == expected          # every launch has one fallback more, none twice
    assert len(expected) <= 1 + MAX_RELAUNCHES
    assert job.error == stage_failed_message("mesh_3d", -SEGV, len(expected) - 1)
    lines = [l.text for l in job.log]
    for names in expected[1:]:
        assert stage_retry_log("mesh_3d", names[-1], -SEGV, None) in lines
    # the relaunch carries the whole list, and the newest entry where the older workers read it
    inp = json.loads((tmp_path / "job" / "input.json").read_text())
    assert [f["fallback"] for f in inp["stage_fallbacks"]] == expected[-1] and inp["stage_fallback"] == inp["stage_fallbacks"][-1]


# ---------------------------------------------------------------------------------------------------------------
# 1. a planted crash in each stage is relaunched once and the summary says so
# ---------------------------------------------------------------------------------------------------------------
FAKE_STAGE = '''
import json, os, signal, sys
from pathlib import Path
from mesh0_mesher.worker import crash_guard as cg, mesh_worker as mw
inp = json.loads((Path(sys.argv[1]) / "input.json").read_text())
fbs = cg.fallbacks(inp)
open(Path(sys.argv[1]) / "attempts.txt", "a").write(json.dumps([f["fallback"] for f in fbs]) + "\\n")
plan = inp["plant"]
real = mw.announce
def fake(stage, fallback=None, budget_s=None):
    real(stage, fallback, budget_s)
    if stage == plan["stage"] and len(fbs) < plan["crashes"]:
        os.kill(os.getpid(), signal.SIGSEGV)
mw.announce = fake
if plan["stage"] == "repair_remesh":
    # the repair loop asks for its last operator (the re-mesh with a finer local size) whenever the job offers it
    from mesh0_mesher.worker import repair_stage as rs
    run = rs.run
    def fake_run(*a, **k):
        if k.get("remesh") is not None:
            settle = k["remesh"]([([0.0, 0.0, 0.0], 1.0, 1.0)])
            if settle is not None:
                settle(False)
        return run(*a, **k)
    rs.run = fake_run
mw.main(sys.argv[1])
'''
LAYERS = {"inflation_controls": [{"id": "inf_1", "name": "layers", "scope": "body", "entities": [{"dim": 3, "tag": 1}],
                                  "first_layer_thickness": 0.2, "growth_rate": 1.2, "num_layers": 3, "method": "prism_layers"}]}
STAGE_CASES = {
    # name: (source, settings, global settings, stage, crashes, the fallbacks the job takes)
    "surface_det": (SAMPLES / "bracket.step", None, {"deterministic": True}, "mesh_2d", 1, [cg.OTHER_SURFACE]),
    "volume_det": (SAMPLES / "bracket.step", None, {"deterministic": True}, "mesh_3d", 1, [cg.NO_OPTIMISATION]),
    "volume_twice": (SAMPLES / "bracket.step", None, {}, "mesh_3d", 2, [cg.DETERMINISTIC, cg.NO_OPTIMISATION]),
    "layers": (A06, LAYERS, {}, "inflation", 1, [cg.WITHOUT_LAYERS]),
    "repair_remesh": (SAMPLES / "bracket.step", None, {}, "repair_remesh", 1, [cg.WITHOUT_LOCAL_REMESH]),
}


def test_a_planted_crash_in_each_stage_is_relaunched_and_the_summary_says_so(tmp_path, monkeypatch):
    _fakes(tmp_path, monkeypatch, fake_stage=FAKE_STAGE)
    mgr = JobManager()
    running = {}
    for name, (src, settings, gs, stage, crashes, _) in STAGE_CASES.items():     # the five jobs run side by side
        job = mgr.create(Job(project_id="p", kind="mesh"))
        payload = _payload(tmp_path / name, src, settings, element_order=1, fineness=0.2, **gs)
        mgr.start(job, "fake_stage", tmp_path / name / "job", {**payload, "plant": {"stage": stage, "crashes": crashes}})
        running[name] = job
    for name, (_, _, gs, stage, crashes, taken) in STAGE_CASES.items():
        job = _wait(mgr, running[name])
        assert job.status == "succeeded", (name, job.error, [l.text for l in job.log][-20:])
        # one relaunch per crash, each with one fallback more
        assert _attempts(tmp_path / name / "job") == [taken[:i] for i in range(crashes + 1)], name
        s = job.result["summary"]
        c = s["containment"]
        assert c["attempts"] == crashes + 1 and c["path"] == taken[-1] and c["unmeshed"] == [] and c["isolated"] is None
        assert [(f["stage"], f["fallback"], f["reason"]) for f in c["fallbacks"]] == [(stage, t, f"signal {SEGV}") for t in taken]
        assert len(s["retries"]) == crashes and all(r.startswith(f"{stage}_crash: ") for r in s["retries"])
        lines = [l.text for l in job.log]
        for t in taken:
            assert stage_retry_log(stage, t, -SEGV, None) in lines
        assert sum("The meshing engine crashed during" in w for w in s["warnings"]) == crashes
        assert s["gates"]["verdict"] in ("pass", "warn", "fail") and not any(r["id"] == "unmeshed_bodies" for r in s["gates"]["rules"])
    s = {name: running[name].result["summary"] for name in STAGE_CASES}
    assert any("MeshAdapt surface algorithm" in w for w in s["surface_det"]["warnings"])
    assert any("without optimisation of the volume mesh" in w for w in s["volume_det"]["warnings"])
    assert s["volume_twice"]["deterministic"] is True and s["volume_twice"]["algorithm_3d_used"] == "delaunay"
    assert any("again; remeshed without optimisation" in w for w in s["volume_twice"]["warnings"])
    assert not any(t in ("C3D6", "C3D15") for t in s["layers"]["element_counts"])
    assert any("without inflation layers on any body" in w for w in s["layers"]["warnings"])
    # the repair loop's re-mesh (PR-C2) is a second meshing pass inside the job: the relaunch is the job as asked
    assert s["repair_remesh"]["deterministic"] is False and s["repair_remesh"]["retries"] == [
        f"repair_remesh_crash: repaired without the finer re-mesh (signal {SEGV})"]
    assert any("the repair loop ran without that operator" in w for w in s["repair_remesh"]["warnings"])


# ---------------------------------------------------------------------------------------------------------------
# 2. one prototype of a large assembly kills the mesher: the rest is delivered, the body is named
# ---------------------------------------------------------------------------------------------------------------
FAKE_PROTOTYPE = '''
import json, os, signal, sys
from pathlib import Path
import gmsh
from mesh0_mesher.worker import crash_guard as cg, high_order as ho, mesh_worker as mw
inp = json.loads((Path(sys.argv[1]) / "input.json").read_text())
fbs = cg.fallbacks(inp)
open(Path(sys.argv[1]) / "attempts.txt", "a").write(json.dumps([f["fallback"] for f in fbs]) + "\\n")
BOLT, BLOCK = inp["plant"]["bolt"], inp["plant"]["block"]
generate, flat_tets = gmsh.model.mesh.generate, ho.flat_tets
def fake_generate(dim=3):
    # the volume mesher dies whenever the bolt is among the bodies it is given
    if dim == 3 and (3, BOLT) in gmsh.model.getEntities(3) and gmsh.model.getVisibility(3, BOLT):
        os.kill(os.getpid(), signal.SIGSEGV)
    return generate(dim)
def fake_flat():
    # the block's mesh holds a flat tetrahedron for as long as the block is in the model ...
    if (3, BLOCK) not in gmsh.model.getEntities(3):
        return flat_tets()
    tag = int(gmsh.model.mesh.getElements(3, BLOCK)[1][0][0])
    return [{{"element": tag, "volume_entity": BLOCK, "centroid": [0.0, 0.0, 0.0], "relative_volume": 0.0}}]
def fake_pass(volume):
    # ... and the repair pass on it ends the process
    os.kill(os.getpid(), signal.SIGSEGV)
gmsh.model.mesh.generate = staticmethod(fake_generate)
ho.flat_tets = fake_flat
ho._repair_pass = fake_pass
mw.main(sys.argv[1])
'''


# the block's first mesh holds a flat tetrahedron and the repair pass on it ends the process; a mesh of the block made
# after the first was thrown away (crash_guard._clear) is clean
FAKE_RESCUE = '''
import json, os, signal, sys
from pathlib import Path
import gmsh
from mesh0_mesher.worker import crash_guard as cg, high_order as ho, mesh_worker as mw
inp = json.loads((Path(sys.argv[1]) / "input.json").read_text())
open(Path(sys.argv[1]) / "attempts.txt", "a").write(json.dumps([f["fallback"] for f in cg.fallbacks(inp)]) + "\\n")
BLOCK = inp["plant"]["block"]
flat_tets, clear, cleared = ho.flat_tets, cg._clear, set()
def fake_clear(bodies):
    cleared.update(int(b) for b in bodies)
    return clear(bodies)
def fake_flat():
    if BLOCK in cleared:
        return flat_tets()
    tag = int(gmsh.model.mesh.getElements(3, BLOCK)[1][0][0])
    return [{"element": tag, "volume_entity": BLOCK, "centroid": [0.0, 0.0, 0.0], "relative_volume": 0.0}]
def fake_pass(volume):
    os.kill(os.getpid(), signal.SIGSEGV)
cg._clear = fake_clear
ho.flat_tets = fake_flat
ho._repair_pass = fake_pass
mw.main(sys.argv[1])
'''


@pytest.fixture(scope="module")
def g01(tmp_path_factory) -> dict:
    base = tmp_path_factory.mktemp("wc7")
    topo, _, out = geometry(base, G01, ON, "geometry")
    return {"base": base, "topo": topo, "prepared": out}


def test_a_prototype_that_kills_the_mesher_is_named_and_the_rest_is_delivered(g01, tmp_path, monkeypatch):
    _fakes(tmp_path, monkeypatch, fake_prototype=FAKE_PROTOTYPE.format(), fake_rescue=FAKE_RESCUE)
    gs = {"global_settings": {"element_order": 2, "fineness": 0.3}}
    payload = mesh_payload(tmp_path / "job", G01, g01["topo"], g01["prepared"], gs)
    mgr = JobManager()
    job = mgr.create(Job(project_id="p", kind="mesh"))
    mgr.start(job, "fake_prototype", tmp_path / "job", {**payload, "plant": {"bolt": BOLT, "block": BLOCK}})
    # beside it: a job whose block comes out clean when it is meshed again on its own
    rescue = mgr.create(Job(project_id="p", kind="mesh"))
    mgr.start(rescue, "fake_rescue", tmp_path / "rescue", {**mesh_payload(tmp_path / "rescue", G01, g01["topo"], g01["prepared"], gs), "plant": {"block": BLOCK}})
    _wait(mgr, job)
    _wait(mgr, rescue)
    assert job.status == "succeeded", (job.error, [l.text for l in job.log][-30:])
    # the ladder of a large assembly: as asked, deterministic, every body in a fork. Three launches, no more
    assert _attempts(tmp_path / "job") == [[], ["deterministic"], ["deterministic", "isolate"]]
    lines = [l.text for l in job.log]
    assert stage_retry_log("mesh_3d", "deterministic", -SEGV, None) in lines and stage_retry_log("mesh_3d", "isolate", -SEGV, None) in lines
    s = job.result["summary"]
    c = s["containment"]
    assert c["attempts"] == 3 and c["path"] == "isolated" and len(s["retries"]) == 2
    # the fork with all five meshed bodies dies, its halves are tried, the bolt ends alone and dies again
    assert any("a fork with 5 bodies failed" in t and f"signal {SEGV}" in t for t in lines)
    assert c["isolated"]["crashes"] >= 2 and c["isolated"]["bodies"] == 4
    rows = {r["tag"]: r for r in c["unmeshed"]}
    assert sorted(rows) == [BOLT, BLOCK]
    assert rows[BOLT]["bodies"] == list(range(2, 14)) and rows[BOLT]["reason"] == f"the meshing engine crashed on it (signal {SEGV})"
    assert rows[BLOCK]["bodies"] == [14, 15, 16, 17]
    assert rows[BLOCK]["reason"].startswith("its mesh has 1 flat (zero-volume) tetrahedron that the repair pass could not remove: "
                                            f"the pass crashed the meshing engine (signal {SEGV})")
    assert rows[BLOCK]["reason"].endswith(f"; meshed again on its own in a child process: the meshing engine crashed on it (signal {SEGV})")
    assert c["unmeshed_bodies"] == 16 and c["remeshed"] == []
    # named in the warnings, with the bodies that would have carried their mesh
    w = [w for w in s["warnings"] if "left without a mesh because the meshing engine failed" in w]
    assert len(w) == 2 and w[0].startswith("12 bodies were left without a mesh") and w[1].startswith("4 bodies were left without a mesh")
    assert f"'{rows[BOLT]['name']}' (volume 2, with the 11 other bodies of its shape): the meshing engine crashed on it" in w[0]
    assert f"'{rows[BLOCK]['name']}' (volume 14, with the 3 other bodies of its shape): its mesh has 1 flat" in w[1]
    assert all("its verdict is FAIL" in x for x in w)
    assert any(w == high_order.REPAIR_PASS_NOTE.format(n=1, y="y", it="it", its="its") for w in s["warnings"])
    # the verdict is FAIL and says why
    rule = next(r for r in s["gates"]["rules"] if r["id"] == "unmeshed_bodies")
    assert s["gates"]["verdict"] == "fail" and rule == {**cg.unmeshed_gate_row(16)}
    # the rest of the assembly is delivered: the plate and the two other bodies, quadratic, in a deck
    left = {b["tag"]: b for b in s["per_body"]}
    assert sorted(left) == [1, 18, 19] and all(b["elements"] > 0 for b in left.values())
    assert s["num_elements"] == sum(b["elements"] for b in left.values()) and set(s["element_counts"]) == {"C3D10"}
    deck = (Path(payload["out_dir"]) / "mesh.inp").read_text()
    assert deck.count("*ELSET, ELSET=BODY_") == 3

    # the second job: one launch; the block's first mesh is replaced by the one made on its own, nothing is left out
    assert rescue.status == "succeeded", (rescue.error, [l.text for l in rescue.log][-30:])
    assert _attempts(tmp_path / "rescue") == [[]]
    s2 = rescue.result["summary"]
    c2 = s2["containment"]
    assert (c2["attempts"], c2["path"], c2["unmeshed"], c2["unmeshed_bodies"], c2["isolated"]) == (1, "as_asked", [], 0, None)
    assert [(r["tag"], r["name"]) for r in c2["remeshed"]] == [(BLOCK, rows[BLOCK]["name"])]
    assert c2["remeshed"][0]["reason"] == ("its mesh has 1 flat (zero-volume) tetrahedron that the repair pass could not remove: "
                                           f"the pass crashed the meshing engine (signal {SEGV})")
    assert any(w.startswith("1 body was meshed again on its own in a child process") and f"'{rows[BLOCK]['name']}' (volume {BLOCK})" in w
               for w in s2["warnings"])
    assert any(f"Volume {BLOCK} meshed again on its own in a fork" in l.text and "replaces the first" in l.text for l in rescue.log)
    assert not any(r["id"] == "unmeshed_bodies" for r in s2["gates"]["rules"]) and s2["retries"] == []
    every = {b["tag"]: b for b in s2["per_body"]}
    assert sorted(every) == list(range(1, 20)) and all(b["elements"] > 0 for b in every.values())
    assert {every[b]["elements"] for b in (14, 15, 16, 17)} == {every[14]["elements"]}
    assert (tmp_path / "rescue" / "out" / "mesh.inp").read_text().count("*ELSET, ELSET=BODY_") == 19


def test_isolated_meshing_gives_the_mesh_of_the_normal_path(g01, tmp_path):
    """Every body meshed in a fork and written back into the model is the mesh the worker makes itself: the forks start
    from the same model, on one thread."""
    gs = {"global_settings": {"element_order": 1, "fineness": 0.2, "deterministic": True}}
    runs = {}
    for name, extra in (("normal", {}), ("isolated", {"stage_fallbacks": [{"stage": "mesh_3d", "fallback": "isolate", "reason": f"signal {SEGV}"}]})):
        ev = run_worker("mesh0_mesher.worker.mesh_worker", tmp_path / name, mesh_payload(tmp_path / name, G01, g01["topo"], g01["prepared"], gs, **extra))
        runs[name] = result_of(ev)["summary"]
    a, b = runs["normal"], runs["isolated"]
    assert b["containment"]["path"] == "isolated" and b["containment"]["isolated"] == {**b["containment"]["isolated"], "crashes": 0, "bodies": 5}
    assert "containment" not in a and a["retries"] == []      # the first launch says nothing about containment
    assert (a["num_elements"], a["num_nodes"], a["element_counts"]) == (b["num_elements"], b["num_nodes"], b["element_counts"])
    assert [(r["tag"], r["elements"]) for r in a["per_body"]] == [(r["tag"], r["elements"]) for r in b["per_body"]]
    assert a["gates"]["failed_elements"] == b["gates"]["failed_elements"] and a["gates"]["verdict"] == b["gates"]["verdict"]

    def deck(name: str) -> str:   # the heading carries no run-specific text; the warnings of the fallback are not in the deck
        return (tmp_path / name / "out" / "mesh.inp").read_text()
    assert deck("normal") == deck("isolated")


# ---------------------------------------------------------------------------------------------------------------
# the repair pass for flat tetrahedra: on the body that holds them, in a fork first
# ---------------------------------------------------------------------------------------------------------------
def _two_boxes(gmsh) -> None:
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.add("wc7")
    gmsh.model.occ.addBox(0, 0, 0, 1, 1, 1)
    gmsh.model.occ.addBox(2, 0, 0, 1, 1, 1)
    gmsh.model.occ.synchronize()
    gmsh.option.setNumber("Mesh.MeshSizeMax", 0.25)
    gmsh.option.setNumber("Mesh.Optimize", 0)
    gmsh.model.mesh.generate(3)


def _tets(gmsh, v: int) -> np.ndarray:
    """Where the tetrahedra of a body are (node tags move when another body gains nodes; centres do not)."""
    return np.asarray(gmsh.model.mesh.getBarycenters(4, v, False, False)).copy()


def test_the_repair_pass_touches_one_body_and_a_fork_that_dies_costs_only_that_pass(monkeypatch, tmp_path):
    import gmsh

    gmsh.initialize()
    try:
        _two_boxes(gmsh)
        before = {v: _tets(gmsh, v) for v in (1, 2)}
        # the pass on body 1 leaves body 2 as it was (gmsh's optimize() has no entity list for these optimisers)
        assert high_order._repair_pass(1) == 0
        assert not np.array_equal(_tets(gmsh, 1), before[1]) and np.array_equal(_tets(gmsh, 2), before[2])
        # ... and body 2 can still be optimised afterwards: the mark was taken off again
        high_order._repair_pass(2)
        assert not np.array_equal(_tets(gmsh, 2), before[2])

        # a flat tetrahedron in body 2 whose repair pass ends the process
        now = {v: _tets(gmsh, v) for v in (1, 2)}
        flat = [{"element": 7, "volume_entity": 2, "centroid": [2.5, 0.5, 0.5], "relative_volume": 0.0}]
        monkeypatch.setattr(high_order, "flat_tets", lambda: list(flat))
        monkeypatch.setattr(high_order, "_repair_pass", lambda v: os.kill(os.getpid(), signal.SIGKILL))
        log, warnings = [], []
        with pytest.raises(high_order.ZeroVolumeError) as e:       # a single part: the job's own error, not a signal
            high_order.guard_zero_volume(log.append, warnings, scratch=str(tmp_path))
        assert "zero volume" in str(e.value) and "volume 2" in str(e.value)
        assert any(f"ended in its fork with signal {KILL}" in t for t in log)
        assert warnings == [high_order.REPAIR_PASS_NOTE.format(n=1, y="y", it="it", its="its")]
        # a large assembly: the caller is told which body to leave out, and why
        left, warnings = {}, []
        assert high_order.guard_zero_volume(log.append, warnings, leave_out=left.update, scratch=str(tmp_path)) == 1
        assert list(left) == [2] and left[2].endswith(f"the pass crashed the meshing engine (signal {KILL})")
        assert not any("repaired by an extra optimisation pass" in w for w in warnings)
        # nothing was touched in this process
        assert all(np.array_equal(_tets(gmsh, v), now[v]) for v in (1, 2))
    finally:
        gmsh.finalize()


def _mesh_state(gmsh) -> list:
    out = []
    for d, t in gmsh.model.getEntities():
        nt, xyz, par = gmsh.model.mesh.getNodes(d, t, includeBoundary=False, returnParametricCoord=True)
        et, tg, nd = gmsh.model.mesh.getElements(d, t)
        order = np.argsort(nt)
        out.append((d, t, np.asarray(nt)[order].tolist(), np.asarray(xyz).reshape(-1, 3)[order].tolist(),
                    np.asarray(par).reshape(len(nt), -1)[order].tolist() if len(nt) and d in (1, 2) else [],
                    [(int(e), np.asarray(a).tolist(), np.asarray(b).tolist()) for e, a, b in zip(et, tg, nd)]))
    return out


def test_unused_nodes_leave_through_one_file_with_the_mesh_of_the_slow_path(tmp_path):
    """What the repair loop leaves behind on a large assembly: nodes no element uses. Above a few thousand blocks the
    mesh is put back through one MSH file (one gmsh call per vertex, edge and face took over half an hour on
    krc_actuator); the result is the mesh of the call-by-call path, same tags, same parametric coordinates."""
    import gmsh

    from mesh0_mesher.worker import mesh_worker as mw

    states = {}
    for name, by_file in (("calls", False), ("file", True)):
        gmsh.initialize()
        try:
            _two_boxes(gmsh)
            gmsh.model.mesh.setOrder(2)
            top = int(gmsh.model.mesh.getMaxNodeTag())
            gmsh.model.mesh.addNodes(3, 1, [top + 1, top + 5], [0.5, 0.5, 0.5, 0.2, 0.2, 0.2])
            gmsh.model.mesh.addNodes(2, 3, [top + 9], [0.1, 0.1, 0.1], [0.1, 0.1])
            assert mw._purge_unused_gmsh_nodes(scratch=str(tmp_path), by_file=by_file) == 3
            assert mw._purge_unused_gmsh_nodes(scratch=str(tmp_path), by_file=by_file) == 0
            states[name] = _mesh_state(gmsh)
            # the model still works as a mesh: gmsh finds its elements by tag and writes it
            el = states[name][-1][5][0][1][0]
            assert gmsh.model.mesh.getElement(el)[0] == 11 and len(gmsh.model.mesh.getNodes()[0]) == sum(len(e[2]) for e in states[name])
        finally:
            gmsh.finalize()
    assert states["calls"] == states["file"]
    assert list(tmp_path.iterdir()) == []          # the file is removed
    assert mw.PURGE_BY_FILE_ABOVE == 2000


def test_a_body_left_without_a_mesh_makes_the_verdict_fail():
    status = np.zeros(10, dtype=np.uint8)
    assert gate_summary(status, [])["verdict"] == "pass"
    row = cg.unmeshed_gate_row(3)
    assert row["level"] == "fail" and row["count"] == 3 and row["unit"] == "bodies"
    assert gate_summary(status, [row])["verdict"] == "fail"
    assert gate_summary(status, [cg.unmeshed_gate_row(0)])["verdict"] == "pass"
