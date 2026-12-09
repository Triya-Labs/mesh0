"""Wave D, PR-D7: the items carried from Wave C (docs/qa-audit/WAVE_D_PLAN.md section 5 PR-D7, decisions D4 and D5).

  1. "Never worse" as worded in decision D4 (repair/report.never_worse): failing never higher; failing plus warned never
     higher except where the finer re-mesh takes a mesh from FAIL to not FAIL; verdict never worse. The old wording is
     a reported column. The 34 corpus parts that mesh both ways are graded from the counts the benchmark recorded
     (fixtures/wd7_never_worse_corpus.json, written from `bench_wave_c.py repair --all-corpus --runs 0`; the sweep
     itself takes minutes and stays in the benchmark); test_wc2_sliver_repair.py grades seven live pairs by the same
     function.
  2. The pilot's quick solver check (decision D5 a): a deck of tetrahedra takes the direct solver first while its
     estimated memory is under 12 GB, the iterative one otherwise, and the other when the first gives no answer; any
     other deck keeps the node rule of Wave C's decision D4 (b), as the oracle does.
  3. The job time limit (decision D5 b): 30 minutes, 4 s more per distinct body of an instanced job, at most 2 hours;
     MESH0_JOB_TIMEOUT_S overrides; the job manager stops a job at its own limit.
  4. The wrap: a stage of the containment ladder (a planted crash is relaunched once on one thread, a second one
     fails with the stage's name); refused with the reason, and no mesh written, when it keeps under 90 % of the
     source's volume (C01, an assembly, at a coarse size) or has over 110 % of it (B01, a 1 mm plate); outside 1 % a
     finer size is proposed, and the largest distance is given in element sizes.
  5. The two duct imports: a conformal merge that returns damaged bodies (the square-to-round duct: a body inside
     out) is refused and the bodies come in as the file has them; narrow faces (the insulation's 0.4 mm end rings of
     the circular bend) are meshed before the parallel pass of the display mesh, and a face crossed by an internal
     edge is drawn.

The wrap jobs run once, side by side, in one module fixture (linear elements, one thread); the module's share of the
Wave D test budget is 10 s on 4 vCPU.
"""
from __future__ import annotations

import json
import math
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import gmsh
import numpy as np
import pytest

from mesh0_mesher import config
from mesh0_mesher import jobs as J
from mesh0_mesher.models import HealingSettings, Job
from mesh0_mesher.repair import report as RR
from mesh0_mesher.worker import crash_guard as cg
from mesh0_mesher.worker import geometry_io as GIO
from mesh0_mesher.worker import geometry_worker as GW
from mesh0_mesher.worker import mesh_worker as MW
from mesh0_mesher.worker import wrap_stage as WS
from test_wb2_sweep_one_to_one import GEOMS, REPO, corpus, service, wait, worker  # noqa: F401 (service: fixture)
from test_wc7_crash_containment import FAKE_STAGE, SEGV, _attempts, _fakes, _payload, _wait

pytestmark = pytest.mark.skipif(not GEOMS or "I02" not in GEOMS, reason="QA corpus not present")

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "wd7_never_worse_corpus.json"
LINEAR = {"element_order": 1, "threads": 1}


def pilot():
    for p in (str(REPO), str(REPO / "tests" / "agentic" / "pilot")):
        if p not in sys.path:
            sys.path.insert(0, p)
    import run_pilot

    return run_pilot


# ---- 1. never worse, as worded in decision D4 ---------------------------------------------------------------------------
def counts(failed: int, warned: int, verdict: str) -> dict:
    return {"failed": failed, "warned": warned, "verdict": verdict}


REMESH = {"operators": [{"name": RR.REMESH_OPERATOR, "kept": True}]}
NO_REMESH = {"operators": [{"name": "collapse", "kept": True}, {"name": RR.REMESH_OPERATOR, "kept": False}]}


def test_1_the_rule_as_worded_in_decision_d4():
    same = RR.never_worse(counts(0, 137, "warn"), counts(0, 137, "warn"))
    assert same == {"failing": True, "failing_or_warned": True, "remesh_exception": False, "verdict": True, "ok": True, "as_first_worded": True}
    # a rescued element that is now a warned one: never worse (the sum does not rise), not so as first worded
    g = RR.never_worse(counts(108, 0, "fail"), counts(0, 3, "warn"), NO_REMESH)
    assert g["ok"] and g["failing_or_warned"] and not g["remesh_exception"] and not g["as_first_worded"]
    # the one exception: the finer re-mesh was kept and took the mesh from FAIL to not FAIL (FreeCAD blower, C02)
    blower = RR.never_worse(counts(45, 200, "fail"), counts(0, 529, "warn"), REMESH)
    assert blower["ok"] and blower["remesh_exception"] and blower["failing_or_warned"] and not blower["as_first_worded"]
    c02 = RR.never_worse(counts(1, 4, "fail"), counts(0, 6, "pass"), REMESH)
    assert c02["ok"] and c02["remesh_exception"]
    # ... and only that: the same counts without the re-mesh, a mesh that stays FAIL, or one that was not FAIL
    assert not RR.never_worse(counts(45, 200, "fail"), counts(0, 529, "warn"), NO_REMESH)["ok"]
    assert not RR.never_worse(counts(45, 200, "fail"), counts(0, 529, "warn"))["ok"]
    assert not RR.never_worse(counts(45, 200, "fail"), counts(3, 529, "fail"), REMESH)["ok"]
    assert not RR.never_worse(counts(0, 200, "warn"), counts(0, 529, "warn"), REMESH)["ok"]
    # failing never higher and verdict never worse, whatever the sum does
    up = RR.never_worse(counts(2, 50, "fail"), counts(3, 10, "fail"), REMESH)
    assert not up["failing"] and not up["ok"]
    worse = RR.never_worse(counts(0, 0, "pass"), counts(0, 0, "warn"))
    assert worse["failing"] and worse["failing_or_warned"] and not worse["verdict"] and not worse["ok"]
    assert RR.never_worse(counts(0, 5, "warn"), counts(0, 5, "pass"))["ok"]
    assert RR.remesh_kept(REMESH) and not RR.remesh_kept(NO_REMESH) and not RR.remesh_kept(None) and not RR.remesh_kept({})


def test_1_the_34_corpus_parts_are_never_worse_as_reworded():
    table = json.loads(FIXTURE.read_text())
    parts = table["parts"]
    assert len(parts) == 34 and set(parts) <= set(GEOMS)
    assert sorted(set(GEOMS) & set(table["not_meshed_both_ways"])) == sorted(table["not_meshed_both_ways"])
    graded = {gid: RR.never_worse(p["off"], p["auto"], {"operators": p["operators"]}) for gid, p in parts.items()}
    assert [gid for gid, g in graded.items() if not g["ok"]] == []
    # the old wording stays a reported column: it is false where a rescued mesh trades warnings (the re-mesh exception)
    exceptions = sorted(gid for gid, g in graded.items() if g["remesh_exception"])
    assert exceptions == table["remesh_exception"] == ["C02"]
    assert sorted(gid for gid, g in graded.items() if not g["as_first_worded"]) == table["not_as_first_worded"] == ["C02"]
    assert parts["C02"]["off"]["verdict"] == "fail" and parts["C02"]["auto"]["verdict"] != "fail" and parts["C02"]["auto"]["failed"] == 0
    # the rescued parts are in the table, and a part the loop did not touch has the same counts both ways
    assert parts["G03"]["off"]["failed"] > 100 and parts["G03"]["auto"]["failed"] == 0 and parts["I01"]["auto"]["failed"] == 0
    changed = {gid for gid, p in parts.items() if p["off"] != p["auto"]}
    assert changed == set(table["changed"]) == {"G03", "I01", "C02"}


# ---- 2. the quick check's solver ----------------------------------------------------------------------------------------
# CalculiX's direct solver (two threads) on 13 decks of the pilot suite, C3D10 at the default settings, with the quick
# check's own load case, measured for this PR on 4 vCPU: (model, nodes, tetrahedra, peak resident GB, seconds)
MEASURED_DIRECT = [
    ("chess_rook", 65_866, 44_136, 3.49, 78), ("so101_motor_holder_base", 116_512, 67_841, 2.92, 34), ("so101_base", 145_797, 82_712, 3.21, 38),
    ("odri_pulley_center", 150_006, 103_636, 11.38, 396), ("fc_pvc_elbow_32", 173_932, 96_431, 4.42, 51),
    ("odri_foot_structure", 173_142, 101_434, 5.38, 81), ("so_plug_camera_mount", 191_050, 114_048, 4.81, 59),
    ("odri_lower_leg_base", 206_846, 115_350, 5.73, 70), ("fc_flange_dn15_stamped", 205_054, 121_268, 6.01, 76),
    ("so_4040_base_mount", 215_152, 131_801, 7.14, 119), ("so101_wrist_roll_follower", 212_951, 139_118, 12.41, 378),
    ("so_d405_holder", 240_259, 152_063, 10.87, 249), ("so101_base_motor_holder", 275_400, 170_735, 9.31, 150)]


def test_2_a_deck_of_tetrahedra_takes_the_direct_solver_while_it_fits_in_memory():
    P = pilot()
    assert P.DIRECT_MEMORY_LIMIT_GB == 12 and P.ITERATIVE_ABOVE_NODES == 150_000
    # by element type: tetrahedra only, counted as quadratic ones
    assert P.tets_of({"C3D10": 1000}) == 1000 and P.tets_of({"C3D4": 8000}) == 1000 and P.tets_of({"C3D4": 800, "C3D10": 50}) == 150
    assert P.tets_of({"C3D10": 1000, "C3D20R": 1}) is None and P.tets_of({"C3D8I": 10}) is None and P.tets_of({}) is None and P.tets_of(None) is None
    # by estimated memory: the estimate is within a third of every measured peak ...
    for name, nodes, tets, gb, _ in MEASURED_DIRECT:
        assert 0.9 < P.direct_memory_gb(nodes, tets) / gb < 1.35, (name, gb, P.direct_memory_gb(nodes, tets))
    # ... it grows with the deck, and with how solid the part is at the same size (size alone does not say it: the
    # thin-walled base of 145,797 nodes took 3.2 GB, the solid pulley of 150,006 took 11.4 GB)
    assert P.direct_memory_gb(100_000, 60_000) < P.direct_memory_gb(200_000, 120_000) < P.direct_memory_gb(400_000, 240_000)
    assert P.direct_memory_gb(150_000, 85_000) < 0.5 * P.direct_memory_gb(150_000, 103_000)
    first = {name: P.solver_for(nodes, None, tets) for name, nodes, tets, _, _ in MEASURED_DIRECT}
    # the decks of 173,000 to 276,000 nodes that the direct solver takes in 51 to 249 s under 11 GB: direct first
    # (by size alone the iterative solver ran first there and answered 0 of 10 in 300 s: Wave C gate run)
    for name, nodes, tets, gb, seconds in MEASURED_DIRECT:
        if gb < 11 and seconds < 300:
            assert first[name] is None and P.solver_plan(nodes, None, tets) == [None, "ITERATIVE CHOLESKY"], name
    # the solid pulley, 11.4 GB and 396 s with the direct solver: the iterative one first, the direct one second
    assert first["odri_pulley_center"] == "ITERATIVE CHOLESKY" and P.solver_plan(150_006, None, 103_636) == ["ITERATIVE CHOLESKY", None]
    assert "estimated at 13.0 GB, not under 12 GB, so the iterative solver runs first" in P.solver_rule(150_006, None, 103_636)
    assert "estimated at 3.9 GB, under 12 GB, so it runs first" in P.solver_rule(145_797, None, 82_712)
    assert P.solver_for(150_006, None, 103_636, memory_limit_gb=16) is None
    # a deck that is not all tetrahedra keeps the node rule of Wave C's decision D4 (b) ...
    assert P.solver_plan(150_000) == [None, "ITERATIVE CHOLESKY"] and P.solver_plan(150_001) == ["ITERATIVE CHOLESKY", None]
    assert P.solver_for(227_180) == "ITERATIVE CHOLESKY"                                    # B04 after its recipe: hexahedra
    assert P.solver_for(227_180, None, 130_000) is None                                     # a thin-walled deck of tetrahedra of that size
    # ... which the oracle keeps for every deck
    ccx_check = __import__("tests.agentic.oracles.ccx_check", fromlist=["solver_for"])
    assert ccx_check.solver_for(150_001)[0] == "ITERATIVE CHOLESKY" and ccx_check.solver_for(150_000)[0] is None


DECKS = {"tet": ("C3D4", "1, 1, 2, 3, 4"), "hex": ("C3D8", "1, 1, 2, 3, 4, 5, 6, 7, 8")}
NODES = "*NODE\n1, 0., 0., 0.\n2, 1., 0., 0.\n3, 1., 1., 0.\n4, 0., 1., 0.\n5, 0., 0., 1.\n6, 1., 0., 1.\n7, 1., 1., 1.\n8, 0., 1., 1.\n"


def quick_check(monkeypatch, tmp_path, kind: str, outcomes: dict, **kw) -> tuple[dict, list]:
    """run_pilot.ccx_quick on a one-element deck with the ccx runs replaced: `outcomes` maps a solver to (status, exit)."""
    P = pilot()
    etype, row = DECKS[kind]
    deck = tmp_path / f"{kind}.inp"
    deck.write_text(NODES + f"*ELEMENT, TYPE={etype}, ELSET=EALL\n{row}\n")
    calls = []

    def attempt(ccx, work, text, solver, timeout_s, memory_gb):
        name = solver or "direct"
        calls.append((name, memory_gb))
        status, code = outcomes[name]
        if status == "ran" and code == 0:
            (work / "job.frd").write_text("")
        return {"solver": name, "status": status, "seconds": 1.0, "exit": code, "log": ""}

    import tests.agentic.oracles.ccx_check as C
    monkeypatch.setattr(C, "find_ccx", lambda: "ccx")
    monkeypatch.setattr(P, "_ccx_attempt", attempt)
    return P.ccx_quick({"id": kind, "mesh": {"deck": str(deck), "nodes": 8}}, tmp_path, 300.0, 400_000, **kw), calls


def test_2_the_quick_check_runs_them_in_that_order_and_takes_the_other_on_no_answer(tmp_path, monkeypatch):
    P = pilot()
    ok, timeout = ("ran", 0), ("timeout", None)
    # tetrahedra, estimate under 12 GB: the direct solver, held to 12 GB of address space (the estimate can be wrong)
    r, calls = quick_check(monkeypatch, tmp_path, "tet", {"direct": ok})
    assert r["status"] == "pass" and r["solver"] == "direct" and calls == [("direct", P.DIRECT_MEMORY_LIMIT_GB)]
    assert r["solver_rule"].startswith("tetrahedra only, 8 nodes: the direct solver is estimated at")
    # ... it gives no answer: the iterative solver gets one run
    r, calls = quick_check(monkeypatch, tmp_path, "tet", {"direct": timeout, "ITERATIVE CHOLESKY": ok})
    assert r["status"] == "pass" and r["solver"] == "ITERATIVE CHOLESKY" and [c[0] for c in calls] == ["direct", "ITERATIVE CHOLESKY"]
    # tetrahedra, estimate not under 12 GB: the iterative solver first, then the direct one under the limit
    monkeypatch.setattr(P, "DIRECT_MEMORY_FIT", (1e9, 1.0, 0.0))
    r, calls = quick_check(monkeypatch, tmp_path, "tet", {"ITERATIVE CHOLESKY": ok})
    assert r["solver"] == "ITERATIVE CHOLESKY" and calls == [("ITERATIVE CHOLESKY", None)] and "not under 12 GB" in r["solver_rule"]
    r, calls = quick_check(monkeypatch, tmp_path, "tet", {"ITERATIVE CHOLESKY": timeout, "direct": ok})
    assert r["status"] == "pass" and calls == [("ITERATIVE CHOLESKY", None), ("direct", P.DIRECT_MEMORY_LIMIT_GB)]
    # hexahedra: the node rule, whatever the memory estimate says
    r, calls = quick_check(monkeypatch, tmp_path, "hex", {"direct": ok})
    assert r["solver"] == "direct" and calls == [("direct", None)] and "up to 150,000 nodes" in r["solver_rule"]
    # --ccx-iterative-above N: every deck under the node rule with N
    r, calls = quick_check(monkeypatch, tmp_path, "tet", {"ITERATIVE CHOLESKY": ok}, iterative_above=3)
    assert calls == [("ITERATIVE CHOLESKY", None)] and "above 3 nodes" in r["solver_rule"]


# ---- 3. the job time limit ----------------------------------------------------------------------------------------------
def test_3_an_instanced_job_gets_four_seconds_per_distinct_body_up_to_two_hours(monkeypatch):
    monkeypatch.delenv("MESH0_JOB_TIMEOUT_S", raising=False)
    monkeypatch.setattr(J, "settings", config.Settings())
    assert (J.settings.job_timeout_s, J.JOB_LIMIT_PER_DISTINCT_BODY_S, J.JOB_LIMIT_CAP_S) == (1800, 4, 7200)
    assert J.job_time_limit() == J.job_time_limit(None) == J.job_time_limit(0) == 1800          # a part: 30 minutes
    assert J.job_time_limit(1) == 1804 and J.job_time_limit(313) == 3052                        # krc_actuator: 50.9 minutes
    assert J.job_time_limit(1350) == 7200 and J.job_time_limit(100_000) == 7200                 # at most 2 hours
    # the distinct bodies are the prototypes of an instanced import, and only of one
    assert J.distinct_bodies({"instancing": {"enabled": True, "bodies": 1607, "prototypes": 313}}) == 313
    assert J.distinct_bodies({"instancing": {"enabled": False, "reason": "small"}}) is None
    assert J.distinct_bodies({"instancing": None}) is None and J.distinct_bodies({}) is None and J.distinct_bodies(None) is None
    # MESH0_JOB_TIMEOUT_S still overrides, for every job
    monkeypatch.setenv("MESH0_JOB_TIMEOUT_S", "600")
    monkeypatch.setattr(J, "settings", config.Settings())
    assert J.job_time_limit() == 600 and J.job_time_limit(313) == 600 and J.job_time_limit(100_000) == 600
    monkeypatch.setenv("MESH0_JOB_TIMEOUT_S", "10800")
    monkeypatch.setattr(J, "settings", config.Settings())
    assert J.job_time_limit(313) == 10800


def test_3_the_job_manager_stops_a_job_at_its_own_limit(tmp_path, monkeypatch):
    mgr = J.JobManager()

    def sleeper(job, module, job_dir, payload):
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, start_new_session=True)
        mgr.procs[job.id] = proc
        return proc

    monkeypatch.setattr(mgr, "_spawn", sleeper)
    slow = mgr.create(Job(project_id="p", kind="mesh"))
    usual = mgr.create(Job(project_id="p", kind="mesh"))
    t0 = time.monotonic()
    mgr.start(slow, "none", tmp_path / "slow", {}, time_limit_s=1)
    mgr.start(usual, "none", tmp_path / "usual", {})
    assert mgr.limits[slow.id] == 1 and mgr.limits[usual.id] == J.settings.job_timeout_s
    done = _wait(mgr, slow, timeout=10)
    assert done.status == "failed" and 0.9 < time.monotonic() - t0 < 6
    assert done.error == "Job exceeded the 1s time limit"
    assert usual.status == "running"                      # the other job keeps its own limit
    mgr.cancel(usual.id)
    _wait(mgr, usual, timeout=10)


def test_3_the_mesh_job_of_an_instanced_project_is_started_with_its_limit(service, monkeypatch):
    from mesh0_mesher.routers import meshes

    seen = []
    path = corpus("A06")
    pid = service.post("/api/projects", json={"name": "wd7 A06"}).json()["id"]
    try:
        with open(path, "rb") as fh:
            job = service.post(f"/api/projects/{pid}/geometry", files={"file": (path.name, fh, "application/octet-stream")}).json()
        assert wait(service, job["id"])["status"] == "succeeded"
        # the mesh jobs are not run: what the router hands the job manager is the claim
        monkeypatch.setattr(J.manager, "start", lambda job, module, job_dir, payload, *a, **k: seen.append((module, k.get("time_limit_s"))) or job)
        settings = {"global_settings": {"element_order": 1, "fineness": 0.0}}
        first = service.post(f"/api/projects/{pid}/meshes", json={"name": "part", "settings": settings})
        assert first.status_code == 202
        J.manager.cancel(first.json()["id"])                      # one mesh job per project at a time
        topology = meshes._topology
        monkeypatch.setattr(meshes, "_topology", lambda p: {**topology(p), "instancing": {"enabled": True, "bodies": 1607, "prototypes": 313}})
        assert service.post(f"/api/projects/{pid}/meshes", json={"name": "assembly", "settings": settings}).status_code == 202
    finally:
        service.delete(f"/api/projects/{pid}")
    assert seen == [("mesh0_mesher.worker.mesh_worker", J.job_time_limit(None)), ("mesh0_mesher.worker.mesh_worker", J.job_time_limit(313))]
    assert J.job_time_limit(313) > J.job_time_limit(None) or "job_timeout_s" in J.settings.model_fields_set


# ---- 4. the wrap ---------------------------------------------------------------------------------------------------------
class Started(dict):
    """The wrap jobs of this module, started when its first test runs and waited for where a test reads one (the
    thin plate's level set takes MMG 6 s; the tests before it run meanwhile)."""

    def __getitem__(self, name: str) -> dict:
        return super().__getitem__(name).result()


@pytest.fixture(scope="module", autouse=True)
def wraps(tmp_path_factory):
    root = tmp_path_factory.mktemp("wd7")
    manual = lambda hi, lo: {**LINEAR, "wrap": True, "size_mode": "manual", "max_size": hi, "min_size": lo}  # noqa: E731
    plan = {"c01_coarse": (corpus("C01"), manual(25.0, 8.0)),          # an assembly, elements a quarter of the block
            "c01_outside": (corpus("C01"), manual(15.0, 5.0)),
            "b01": (corpus("B01"), manual(2.6, 0.8))}                  # a 1 mm plate, elements 2.6 times its thickness

    def one(name: str) -> dict:
        path, gs = plan[name]
        rc, events, out = worker(root / name, path, {"global_settings": gs})
        return {"rc": rc, "out": out, "events": events,
                "error": next((e.get("error") or e.get("message") for e in events if e["event"] == "error"), None),
                "stages": [(e.get("stage"), e.get("fallback")) for e in events if e["event"] == "stage"],
                "summary": next((e["summary"] for e in events if e["event"] == "result" and "summary" in e), None)}

    with ThreadPoolExecutor(3) as pool:
        yield Started({name: pool.submit(one, name) for name in plan})


def test_4_a_wrap_that_keeps_under_90_percent_of_an_assembly_is_refused_with_the_reason(wraps):
    r = wraps["c01_coarse"]
    assert r["rc"] != 0 and r["summary"] is None and not (r["out"] / "mesh.inp").exists() and not (r["out"] / "mesh.msh").exists()
    e = r["error"]
    assert e.startswith("Wrap and mesh refused: the wrap has ") and "under the 90 % a wrap has to keep" in e and "No mesh was written." in e
    kept = float(e.split("the wrap has ")[1].split(" %")[0])
    assert 50 < kept < 90
    assert "250000, the volume of the CAD bodies" in e                       # C01: two blocks of 100 x 50 x 25
    assert "The 2 bodies are wrapped as one body" in e and "(25 mm)" in e
    assert "Try an element size of about " in e and "(now 25;" in e and "elements." in e
    assert WS.MIN_KEPT_VOLUME == 0.90


def test_4_outside_one_percent_a_finer_size_is_proposed_and_the_distance_is_in_element_sizes(wraps):
    r = wraps["c01_outside"]
    assert r["rc"] == 0, r["error"]
    s = r["summary"]
    w = s["wrap"]
    assert 0.90 <= w["kept_volume"] < 0.99 and w["volume_delta_percent"] == pytest.approx((w["kept_volume"] - 1) * 100)
    p = w["proposal"]
    assert p["because"] == "volume" and p["now"] == w["element_size"] == 15.0 and not p["over_cap"]
    assert p["element_size"] == pytest.approx(15.0 * math.sqrt(WS.PROPOSAL_TARGET_PERCENT / abs(w["volume_delta_percent"])), rel=0.01)
    assert p["estimated_elements"] == pytest.approx(w["tetrahedra"] * (15.0 / p["element_size"]) ** 3, rel=0.01)
    d = w["distance"]
    assert d["max_in_element_sizes"] == pytest.approx(d["max"] / 15.0) and 0 < d["max_in_element_sizes"] < 2
    # stated where the numbers are stated: the banner (first warning) and the warning after it
    assert s["warnings"][0] == w["banner"] and f"({d['max_in_element_sizes']:.2g} element sizes; mean " in w["banner"]
    assert s["warnings"][1].startswith(f"Wrap: the volume is {w['volume_delta_percent']:+.2f} % off the source, outside 1 %. Try an element size of about {p['element_size']:.3g} mm")
    assert WS.proposal_text(p, "mm", w["part_cap"]) in s["warnings"][1]


def test_4_the_proposal_rule():
    thin = [{"label": 9, "thickness": 0.6}, {"label": 11, "thickness": 1.0}]
    assert WS.propose_size(10.0, -0.8, [], 1000, None) is None and WS.propose_size(10.0, 0.99, thin, 1000, None) is None      # inside 1 %
    p = WS.propose_size(10.0, -8.0, [], 1000, 500_000)
    assert p == {"element_size": 2.5, "now": 10.0, "because": "volume", "estimated_elements": 64_000, "over_cap": False}
    assert WS.propose_size(10.0, +8.0, [], 1000, 500_000)["element_size"] == 2.5
    # the finer of the two reasons that stays under the part's cap ...
    q = WS.propose_size(10.0, -8.0, [{"label": 9, "thickness": 6.0}], 1000, 500_000)
    assert q["because"] == "volume" and q["element_size"] == 2.5 and not q["over_cap"]
    q = WS.propose_size(10.0, -8.0, [{"label": 9, "thickness": 4.0}], 1000, 500_000)
    assert q["because"] == "thin_walls" and q["element_size"] == pytest.approx(4.0 / WS.W.THIN_ELEMENTS) and q["estimated_elements"] == 125_000
    q = WS.propose_size(10.0, -8.0, [{"label": 9, "thickness": 1.0}], 1000, 500_000)            # two across 1.0: 8 million elements
    assert q["because"] == "volume" and q["element_size"] == 2.5 and not q["over_cap"]
    # ... and when neither does, the coarser one, said to be over the cap (B01 at 2.6)
    q = WS.propose_size(2.6, 16.0, thin, 31_283, 500_000, refused=True)
    assert q["because"] == "volume" and q["over_cap"] and q["estimated_elements"] > 500_000
    assert "over the limit of 500,000 per part" in WS.proposal_text(q, "mm", 500_000) and WS.proposal_text(None, "mm") == ""
    assert "two elements across the thinnest wall" in WS.proposal_text(WS.propose_size(10.0, -8.0, [{"label": 9, "thickness": 4.0}], 1000, None), "mm")
    assert WS.propose_size(10.0, -0.2, [], 1000, None, refused=True) is None                 # nothing to aim at


def test_4_the_wrap_is_a_stage_of_the_containment_ladder(wraps, tmp_path, monkeypatch):
    # announced with its fallback, and closed again, by every wrapped job (also one that is refused)
    for name in ("c01_coarse", "c01_outside"):
        assert wraps[name]["stages"][0] == ("wrap", cg.DETERMINISTIC), name
    assert wraps["c01_outside"]["stages"][1] == (None, None)
    assert J.STAGE_LABELS["wrap"] == MW.STAGE_LABELS["wrap"] == "the watertight wrap"
    # a planted crash in the stage: relaunched once on one thread; planted twice: a failure that names the stage
    _fakes(tmp_path, monkeypatch, fake_stage=FAKE_STAGE)
    mgr = J.JobManager()
    running = {}
    for name, crashes in (("once", 1), ("twice", 2)):
        job = mgr.create(Job(project_id="p", kind="mesh"))
        payload = _payload(tmp_path / name, corpus("C01"), None, element_order=1, wrap=True, size_mode="manual", max_size=15.0, min_size=5.0)
        mgr.start(job, "fake_stage", tmp_path / name / "job", {**payload, "plant": {"stage": "wrap", "crashes": crashes}})
        running[name] = job
    once, twice = _wait(mgr, running["once"]), _wait(mgr, running["twice"])
    assert once.status == "succeeded", (once.error, [l.text for l in once.log][-10:])
    assert _attempts(tmp_path / "once" / "job") == [[], [cg.DETERMINISTIC]]
    s = once.result["summary"]
    assert s["wrap"]["asked"] is True and s["containment"]["attempts"] == 2 and s["containment"]["path"] == cg.DETERMINISTIC
    assert s["retries"] == [f"wrap_crash: remeshed deterministically (signal {SEGV})"]
    assert J.stage_retry_log("wrap", cg.DETERMINISTIC, -SEGV, None) in [l.text for l in once.log]
    assert any(w.startswith("The meshing engine crashed during the watertight wrap") for w in s["warnings"])
    assert twice.status == "failed" and _attempts(tmp_path / "twice" / "job") == [[], [cg.DETERMINISTIC]]
    assert twice.error == J.stage_failed_message("wrap", -SEGV, 1) and "during the watertight wrap" in twice.error


# ---- 5. the two duct imports ---------------------------------------------------------------------------------------------
def test_5_a_merge_that_returns_damaged_bodies_is_named():
    # fc_duct_square_round_transition: sheet body inside the insulation body, which also cuts both flanges
    file_bodies = [696_844.0, 11_210_000.0, 310_000.0, 310_000.0]
    assert "is inside out (volume -95413)" in GIO.merge_damage(file_bodies, [696_844.0, 10_513_000.0, -95_413.0, 310_000.0, 300_000.0])
    lost = GIO.merge_damage(file_bodies, [10_530_000.0])
    assert lost.startswith("the merged bodies have a volume of 1.053e+07 together, less than the largest body of the file alone")
    assert "more than the bodies of the file together" in GIO.merge_damage([1.0, 2.0], [1.0, 2.0, 0.5])
    # a sound merge: bodies that touch keep their volumes, bodies that overlap give pieces between the largest and the sum
    assert GIO.merge_damage([125_000.0, 125_000.0], [125_000.0, 125_000.0]) is None
    assert GIO.merge_damage([100.0, 100.0], [60.0, 40.0, 60.0]) is None and GIO.merge_damage([100.0, 30.0], [70.0, 30.0]) is None
    assert GIO.merge_damage([100.0, 100.0], [100.0, 100.0 * (1 - 1e-5)]) is None            # within the tolerance
    # nothing is judged when the file itself has a body without a positive volume, or nothing to compare
    assert GIO.merge_damage([100.0, -5.0], [100.0, -5.0]) is None and GIO.merge_damage([], [1.0]) is None and GIO.merge_damage([1.0], []) is None


def test_5_a_refused_merge_imports_the_bodies_as_the_file_has_them(monkeypatch):
    """C01 (two blocks that share a face) with the merge check made to refuse: the import goes on without the merge,
    says so first, and a job routed by that report does not try the merge again."""
    real, asked = GIO.merge_damage, []

    def refuse(before, after, tolerance=GIO.MERGE_VOLUME_TOLERANCE):
        asked.append((list(before), list(after)))
        assert real(before, after, tolerance) is None                    # C01 itself merges soundly
        return "1 of the 2 merged bodies is inside out (volume -1)"

    logs: list[tuple[str, str]] = []
    log = lambda text, level="info": logs.append((level, text))  # noqa: E731
    path = str(corpus("C01"))
    try:
        GIO.init_gmsh(1, 0)
        merged = GIO.load_geometry(path, HealingSettings(), log=log, detect_interfaces=True)
        faces_merged = len(gmsh.model.getEntities(2))
        assert merged["kernel"].get("conformal") != "refused" and len(gmsh.model.getEntities(3)) == 2 and faces_merged == 11
        gmsh.clear()
        monkeypatch.setattr(GIO, "merge_damage", refuse)
        notes = GIO.load_geometry(path, HealingSettings(), log=log, detect_interfaces=True)
        assert len(asked) == 1 and sorted(asked[0][0]) == pytest.approx([125_000.0, 125_000.0])
        assert len(gmsh.model.getEntities(3)) == 2 and len(gmsh.model.getEntities(2)) == 12        # no shared face
        k = notes["kernel"]
        assert k["conformal"] == "refused" and k["conformal_reason"] == "1 of the 2 merged bodies is inside out (volume -1)"
        assert notes["warnings"][0] == GIO.merge_refused_warning(k["conformal_reason"], 2)
        assert "imported as the file has them, not merged" in notes["warnings"][0] and "listed under Interfaces" in notes["warnings"][0]
        assert ("warning", f"Conformal merge refused ({k['conformal_reason']}); importing the bodies again as the file has them") in logs
        # the interface checks ran once (before the merge) and their result is kept: the two blocks touch
        assert [(i["kind"]) for i in notes["interference"]["pairs"]] == [i["kind"] for i in merged["interference"]["pairs"]]
        # a later job reads the geometry by the report's route: no merge is tried, the same bodies come back
        gmsh.clear()
        again = GIO.load_geometry(path, HealingSettings(), log=log, route=k)
        assert len(asked) == 1 and len(gmsh.model.getEntities(2)) == 12
        assert again["kernel"]["conformal"] == "refused" and again["warnings"][0] == notes["warnings"][0]
        # ... and says in its own log why the bodies share no faces (the job manager's hint reads that line)
        assert logs[-1] == ("warning", notes["warnings"][0]) and J.MERGE_REFUSED_MARK in notes["warnings"][0]
    finally:
        gmsh.finalize()


FAKE_OVERLAP = '''
import json, sys
from mesh0_mesher.worker import ipc
from mesh0_mesher.worker.geometry_io import merge_refused_warning
plan = json.load(open(sys.argv[1] + "/input.json"))["plant"]
if plan["refused"]:
    ipc.log(merge_refused_warning("1 of the 8 merged bodies is inside out (volume -95413.4)", 4), "warning")
ipc.log("Self-intersection: surface 1 and surface 17 at (230.054, -67.3754, 97.9358)", "warning")
ipc.error("Volume meshing failed: PLC Error:  A segment and a facet intersect at point")
sys.exit(2)
'''


def test_5_a_volume_mesh_that_fails_on_overlapping_bodies_says_so(tmp_path, monkeypatch):
    _fakes(tmp_path, monkeypatch, fake_overlap=FAKE_OVERLAP)
    mgr = J.JobManager()
    jobs = {}
    for name, refused in (("overlap", True), ("plain", False)):
        jobs[name] = mgr.create(Job(project_id="p", kind="mesh"))
        mgr.start(jobs[name], "fake_overlap", tmp_path / name, {"mode": "mesh", "settings": {}, "plant": {"refused": refused}})
    overlap, plain = (_wait(mgr, jobs[n], timeout=30).result["diagnostics"] for n in ("overlap", "plain"))
    assert overlap["category"] == plain["category"] == "intersection" and overlap["entities"] == plain["entities"] == [{"dim": 2, "tag": 1}, {"dim": 2, "tag": 17}]
    assert overlap["hint"] == J.OVERLAP_HINT and overlap["overlapping_bodies"] is True and overlap["wrap"]["offered"] is True
    assert "The bodies of this file overlap" in overlap["hint"] and "mesh the bodies one at a time, or use Wrap and mesh" in overlap["hint"]
    assert plain["hint"].startswith("Usually a thin region") and "overlapping_bodies" not in plain          # as before


def thin_tube() -> None:
    """A tube like the insulation of the pilot duct: 850 mm across, wall 0.4 mm (end rings 2,670 mm long, 0.4 wide)."""
    outer = gmsh.model.occ.addCylinder(0, 0, 0, 0, 0, 60, 425.4)
    inner = gmsh.model.occ.addCylinder(0, 0, 0, 0, 0, 60, 425.0)
    gmsh.model.occ.cut([(3, outer)], [(3, inner)])
    gmsh.model.occ.addBox(500, 0, 0, 40, 30, 20)                       # and a body without a narrow face
    gmsh.model.occ.synchronize()


def test_5_narrow_faces_are_meshed_before_the_parallel_pass(monkeypatch):
    assert GW.narrow_face_limit(40) == pytest.approx(GW.NARROW_MARGIN * math.pi / (32 * 40)) and GW.ONE_D_REPAIR_MARK == "intersections in the 1D mesh"
    logs: list[str] = []
    monkeypatch.setattr(GW.ipc, "log", lambda text, level="info": logs.append(text))
    try:
        GIO.init_gmsh(2, 0)
        thin_tube()
        faces = [t for _, t in gmsh.model.getEntities(2)]
        area = {t: gmsh.model.occ.getMass(2, t) for t in faces}
        rings = sorted(t for t in faces if area[t] == pytest.approx(math.pi * (425.4 ** 2 - 425.0 ** 2), rel=1e-6))
        assert len(rings) == 2 and len(faces) == 10
        assert GW.narrow_faces(faces, 40) == rings                       # the two end rings, not the cylinders or the box
        assert GW.narrow_faces(faces, 40_000) == []                      # a tessellation fine enough for the rings
        passes: list[tuple[int, int, int]] = []
        generate = gmsh.model.mesh.generate

        def spy(dim=3):
            shown = [t for t in faces if gmsh.model.getVisibility(2, t)]
            passes.append((int(gmsh.option.getNumber("General.NumThreads")), len(shown), int(gmsh.option.getNumber("Mesh.MeshOnlyEmpty"))))
            generate(dim)

        monkeypatch.setattr(gmsh.model.mesh, "generate", spy)
        warnings: list[str] = []
        arrays, stats = GW.tessellate(1000.0, warnings)
        # first the two rings on one thread, then the rest on two threads without touching what is meshed
        assert passes == [(1, 2, 0), (2, 10, 1)], passes
        assert logs[0] == "Display mesh: 2 narrow face(s) of 10 are meshed first, on one thread" and not any("again on one thread" in t for t in logs)
        assert warnings == [] and all(len(gmsh.model.mesh.getElements(2, t)[1][0]) > 0 for t in faces)
        # the options are as they were
        assert gmsh.option.getNumber("General.NumThreads") == 2 and gmsh.option.getNumber("Mesh.MeshOnlyEmpty") == 0
        assert gmsh.option.getNumber("Mesh.MeshOnlyVisible") == 0 and all(gmsh.model.getVisibility(2, t) for t in faces)
        # one thread asked: one pass, as before this PR
        gmsh.model.mesh.clear()
        gmsh.option.setNumber("General.NumThreads", 1)
        passes.clear()
        GW.tessellate(1000.0, [])
        assert passes == [(1, 10, 0)]
    finally:
        gmsh.finalize()


def test_5_a_face_crossed_by_an_internal_edge_is_drawn(monkeypatch):
    monkeypatch.setattr(GW.ipc, "log", lambda *a, **k: None)
    try:
        GIO.init_gmsh(1, 0)
        face = gmsh.model.occ.addRectangle(0, 0, 0, 10, 10)
        a, b = gmsh.model.occ.addPoint(2, 5, 0), gmsh.model.occ.addPoint(8, 5, 0)
        line = gmsh.model.occ.addLine(a, b)
        gmsh.model.occ.synchronize()
        gmsh.model.mesh.embed(1, [line], 2, face)
        warnings: list[str] = []
        arrays, stats = GW.tessellate(14.0, warnings)
        assert warnings == [], warnings                                  # was "Face 1 could not be tessellated"
        own_tags, own_xyz, own_uv = gmsh.model.mesh.getNodes(2, face, includeBoundary=True, returnParametricCoord=True)
        tags, xyz, uv = GW._with_embedded_nodes(face, own_tags, np.asarray(own_xyz).reshape(-1, 3), own_uv)
        own = len(gmsh.model.mesh.getNodes(2, face, includeBoundary=True)[0])
        on_line = len(gmsh.model.mesh.getNodes(1, line, includeBoundary=True)[0])
        assert len(tags) == own + on_line and xyz.shape == (len(tags), 3) and len(np.asarray(uv).reshape(-1, 2)) == len(tags)
        used = np.unique(np.concatenate([np.asarray(n, dtype=np.int64) for n in gmsh.model.mesh.getElements(2, face)[2]]))
        assert set(used.tolist()) <= set(np.asarray(tags, dtype=np.int64).tolist())
        assert len(arrays["indices"]) // 3 == len(gmsh.model.mesh.getElements(2, face)[1][0])
    finally:
        gmsh.finalize()


def test_5_the_display_stage_is_announced_for_any_cad_model_on_more_than_one_thread(tmp_path):
    rc, events, out = worker(tmp_path / "a06", corpus("A06"), {}, module="geometry_worker")
    assert rc == 0
    stages = [(e.get("stage"), e.get("fallback")) for e in events if e["event"] == "stage"]
    assert ("display_tessellation", "single_thread") in stages and stages[-1] == (None, None)
    topo = json.loads((out / "topology.json").read_text())
    assert (topo.get("kernel") or {}).get("conformal") != "refused" and not any("not merged" in w for w in topo["warnings"])


# ---- 4, the last job to end -------------------------------------------------------------------------------------------
def test_4_a_thin_plate_that_comes_out_thicker_is_refused_with_its_thin_walls(wraps):
    r = wraps["b01"]
    assert r["rc"] != 0 and r["summary"] is None and not (r["out"] / "mesh.inp").exists()
    e = r["error"]
    assert e.startswith("Wrap and mesh refused: the wrap has ") and "over the 110 % a wrap may have" in e and "No mesh was written." in e
    assert "Walls or gaps thinner than two elements" in e and "element size 2.6 mm" in e and "such a wall comes out thicker" in e
    assert "Try an element size of about " in e and "(now 2.6;" in e and "over the limit of 500,000 per part" in e
    assert r["stages"][0] == ("wrap", cg.DETERMINISTIC) and WS.MAX_KEPT_VOLUME == 1.10
