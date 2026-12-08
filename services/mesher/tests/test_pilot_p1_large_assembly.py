"""Pilot hardening PR-P1: large-assembly import (krc_actuator, 1,607 bodies, 27,798 faces).

Large-assembly mode switches on after importShapes above LARGE_ASSEMBLY_BODIES bodies or LARGE_ASSEMBLY_FACES faces
(or with healing.large_assembly = "on"): one light whole-model heal without the small-feature fixes, interface checks
under a time budget (cheapest pairs first), and no conformal fragment of the whole model. Every import stage reports its
wall time (stage_seconds). Below the threshold the import is unchanged. The display tessellation is coarsened by face
count so large models stay near a 2 M triangle budget."""
import json
import math
from pathlib import Path

import pytest

from test_pipeline import SAMPLES, result_of, run_worker

CORPUS = Path(__file__).resolve().parents[3] / "tests" / "corpus"
C01 = CORPUS / "C" / "C01_stack_touching.step"


def _write_assembly(path: Path, nx: int = 13, ny: int = 10, stack: int = 2) -> int:
    """nx x ny columns of `stack` unit boxes touching on a face (contacts), every third column a cylinder instead of
    its top box, plus one sphere (pole edges); separate columns 0.5 apart. Returns the body count."""
    import gmsh

    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("asm")
        n = 0
        for i in range(nx):
            for j in range(ny):
                x, y = 1.5 * i, 1.5 * j
                gmsh.model.occ.addBox(x, y, 0, 1, 1, 1)
                n += 1
                for k in range(1, stack):
                    if (i + j) % 3 == 0:
                        gmsh.model.occ.addCylinder(x + 0.5, y + 0.5, k, 0, 0, 1, 0.4)
                    else:
                        gmsh.model.occ.addBox(x, y, k, 1, 1, 1)
                    n += 1
        gmsh.model.occ.addSphere(-2, -2, 0.5, 0.5)
        n += 1
        gmsh.model.occ.synchronize()
        gmsh.write(str(path))
    finally:
        gmsh.finalize()
    return n


@pytest.fixture(scope="module")
def assembly(tmp_path_factory) -> tuple[Path, int]:
    path = tmp_path_factory.mktemp("asm") / "many_bodies.step"
    n = _write_assembly(path)
    assert n > 250
    return path, n


def geometry(tmp_path: Path, path: Path, healing: dict, name: str) -> tuple[dict, list[dict]]:
    ev = run_worker("mesh0_mesher.worker.geometry_worker", tmp_path / name,
                    {"source_path": str(path), "filename": path.name, "healing": healing, "out_dir": str(tmp_path / name / "out")})
    return json.loads((tmp_path / name / "out" / "topology.json").read_text()), ev


def shared_faces(topo: dict) -> int:
    seen: dict[int, int] = {}
    for b in topo["bodies"]:
        for f in b["face_tags"]:
            seen[f] = seen.get(f, 0) + 1
    return sum(1 for n in seen.values() if n > 1)


# ---- unit level ---------------------------------------------------------------------------------------------------

def test_threshold_and_overrides():
    from mesh0_mesher.models import HealingSettings
    from mesh0_mesher.worker.geometry_io import LARGE_ASSEMBLY_BODIES, LARGE_ASSEMBLY_FACES, large_assembly_mode

    h = HealingSettings()
    assert h.large_assembly == "auto"
    assert not large_assembly_mode(h, LARGE_ASSEMBLY_BODIES, LARGE_ASSEMBLY_FACES)
    assert large_assembly_mode(h, LARGE_ASSEMBLY_BODIES + 1, 10)
    assert large_assembly_mode(h, 1, LARGE_ASSEMBLY_FACES + 1)
    assert large_assembly_mode(HealingSettings(large_assembly="on"), 2, 12)
    assert not large_assembly_mode(HealingSettings(large_assembly="off"), 2000, 30000)


def test_warning_names_only_what_is_still_changed():
    from mesh0_mesher.models import HealingSettings
    from mesh0_mesher.worker.geometry_io import large_assembly_warning

    w = large_assembly_warning(1607, 27798, HealingSettings())
    assert "1,607 bodies" in w and "small-feature fixes" in w and "60 s budget" in w and "share-topology group" in w
    w = large_assembly_warning(1607, 27798, HealingSettings(large_assembly_small_feature_fixes=True,
                                                             large_assembly_conformal=True))
    assert "small-feature" not in w and "share-topology" not in w and "budget" in w


def test_stages_accumulate_and_report():
    from mesh0_mesher.worker.geometry_io import Stages

    logs, started = [], []
    st = Stages(lambda text, level="info": logs.append(text), lambda n, l: started.append(n))
    with st("heal", "Healing"):
        pass
    with st("heal", "Healing"):
        pass
    with pytest.raises(RuntimeError):
        with st("boom", "Failing stage"):
            raise RuntimeError
    assert started == ["heal", "heal", "boom"]
    assert set(st.seconds) == {"heal", "boom"} and st.seconds["heal"] >= 0
    assert len(logs) == 3 and logs[0].startswith("Stage heal: Healing took")


def test_interface_budget_checks_cheapest_pairs_first_and_warns():
    import gmsh

    from mesh0_mesher.models import HealingSettings
    from mesh0_mesher.worker.geometry_io import detect_interference

    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("pairs")
        a = gmsh.model.occ.addBox(0, 0, 0, 1, 1, 1)
        b = gmsh.model.occ.addBox(1, 0, 0, 1, 1, 1)       # touches a
        c = gmsh.model.occ.addCylinder(0.5, 0.5, 1, 0, 0, 1, 0.3)  # touches a (3 faces)
        gmsh.model.occ.synchronize()
        tags = [a, b, c]
        full = detect_interference(tags, HealingSettings(), w_full := [])
        assert {(p["a"], p["b"]) for p in full["pairs"] if p["kind"] == "contact"} == {(a, b), (a, c)}
        assert not w_full
        # unlimited budget: same pairs, no warning
        same = detect_interference(tags, HealingSettings(), w_same := [], budget=1e9)
        assert sorted((p["a"], p["b"], p["kind"]) for p in same["pairs"]) == sorted((p["a"], p["b"], p["kind"]) for p in full["pairs"])
        assert not w_same
        # an overlapping pair under a budget: the boolean results are removed in one pass at the end, nothing else
        d = gmsh.model.occ.addBox(1.5, 0.5, 0.5, 1, 1, 1)  # overlaps b
        gmsh.model.occ.synchronize()
        counts = [len(gmsh.model.occ.getEntities(k)) for k in range(4)]
        ov = detect_interference(tags + [d], HealingSettings(), [], budget=1e9, pieces=False)
        assert [(p["a"], p["b"]) for p in ov["pairs"] if p["kind"] == "overlap"] == [(b, d)]
        assert next(p["volume"] for p in ov["pairs"] if p["kind"] == "overlap") == pytest.approx(0.125)
        assert all(not v["pieces"] for v in ov["bodies"].values())
        assert [len(gmsh.model.occ.getEntities(k)) for k in range(4)] == counts
        assert [len(gmsh.model.getEntities(k)) for k in range(4)] == counts
        gmsh.model.occ.remove([(3, d)], recursive=True)
        gmsh.model.occ.synchronize()
        # spent budget: nothing checked, one warning with the counts
        none = detect_interference(tags, HealingSettings(), w_none := [], budget=-1.0)
        assert none["pairs"] == []
        assert len(w_none) == 1 and "checked 0 of 2 candidate body pairs" in w_none[0]
    finally:
        gmsh.finalize()


def test_tessellation_sizes_follow_the_face_budget():
    from mesh0_mesher.worker.geometry_worker import DISPLAY_FULL_DETAIL_FACES, display_tessellation_sizes

    small = display_tessellation_sizes(100.0, 50)
    assert small == display_tessellation_sizes(100.0, DISPLAY_FULL_DETAIL_FACES)
    assert small == {"curvature": 40, "max_size": 100.0 / 30, "min_size": 100.0 / 1500}  # unchanged below the budget
    big = display_tessellation_sizes(100.0, 27798)
    assert big["curvature"] < small["curvature"] and big["min_size"] > small["min_size"]
    assert big["max_size"] >= small["max_size"]
    huge = display_tessellation_sizes(100.0, 10**6)
    assert huge["curvature"] >= 6 and huge["min_size"] <= huge["max_size"]


def test_tessellation_bbox_clips_to_the_occ_box():
    import numpy as np

    from mesh0_mesher.worker.geometry_worker import tessellation_bbox

    pts = np.array([[0, 0, 0], [1, 2, 3]], dtype=np.float32)
    assert tessellation_bbox(pts, [-1, -1, -1, 5, 5, 5]) == [0, 0, 0, 1, 2, 3]
    assert tessellation_bbox(pts, [0.5, 0, 0, 0.8, 1, 1]) == [0.5, 0, 0, 0.8, 1, 1]
    assert tessellation_bbox(np.zeros((0, 3), dtype=np.float32), [0, 0, 0, 1, 1, 1]) == [0, 0, 0, 1, 1, 1]


# ---- worker level -------------------------------------------------------------------------------------------------

def test_many_body_assembly_imports_in_large_assembly_mode(tmp_path, assembly):
    path, n = assembly
    # Wave A PR-A2: by default a large assembly is now read by the OCP kernel and instanced (test_wa2_*). This test
    # keeps proving gmsh's own large-assembly import, which healing.kernel = "gmsh" still selects.
    topo, ev = geometry(tmp_path, path, {"kernel": "gmsh"}, "auto")
    s = topo["stats"]
    assert s["large_assembly"] and s["bodies"] == n
    assert not s["fragmented"] and shared_faces(topo) == 0  # bodies mesh independently
    assert any(w.startswith(f"Large assembly ({n:,} bodies") for w in topo["warnings"])
    # touching columns are listed as contacts with their coincident faces (or without, past the budget)
    contacts = [i for i in topo["interfaces"] if i["kind"] == "contact"]
    assert len(contacts) >= 100
    # no keep path: the sphere's pole edges were never removed, so no "left ... unhealed" warning
    assert not any("unhealed" in w for w in topo["warnings"])
    # stage timings: in the topology stats and the result, with a progress event per import stage
    stages = s["stage_seconds"]
    for k in ("units", "import", "heal", "interfaces", "cleanup", "topology", "tessellate"):
        assert k in stages, k
    assert "fragment" not in stages and "duplicates" not in stages and "pole_scan" not in stages
    r = result_of(ev)
    assert r["large_assembly"] and set(r["stage_seconds"]) == set(stages)
    msgs = [e["message"] for e in ev if e["event"] == "progress" and e.get("phase") == "import"]
    assert any(m.startswith("Healing (large assembly") for m in msgs)
    assert any(e["event"] == "log" and e["text"].startswith("Stage import:") for e in ev)
    # the reported box comes from the display tessellation and is tight
    bb = topo["bbox"]
    assert bb[0] == pytest.approx(-2.5, abs=0.02) and bb[3] == pytest.approx(1.5 * 12 + 1, abs=1e-3)
    assert bb[5] == pytest.approx(2.0, abs=1e-3)


def test_large_assembly_off_restores_the_conformal_import(tmp_path, assembly):
    path, n = assembly
    topo, _ = geometry(tmp_path, path, {"large_assembly": "off"}, "off")
    s = topo["stats"]
    assert not s["large_assembly"] and s["fragmented"] and shared_faces(topo) > 0
    assert "fragment" in s["stage_seconds"] and "pole_scan" in s["stage_seconds"]


def test_per_item_override_keeps_the_conformal_fragment(tmp_path):
    topo, _ = geometry(tmp_path, C01, {"large_assembly": "on", "large_assembly_conformal": True}, "c")
    assert topo["stats"]["large_assembly"] and topo["stats"]["fragmented"] and shared_faces(topo) == 1


def test_forced_large_assembly_on_a_small_model_lists_the_contact(tmp_path):
    topo, _ = geometry(tmp_path, C01, {"large_assembly": "on"}, "on")
    s = topo["stats"]
    assert s["large_assembly"] and not s["fragmented"] and shared_faces(topo) == 0
    (c,) = [i for i in topo["interfaces"] if i["kind"] == "contact"]
    assert c["area"] == pytest.approx(2500.0, rel=1e-6) and c["faces_a"] and c["faces_b"]


def _comparable(topo: dict) -> dict:
    t = dict(topo)
    t["stats"] = {k: v for k, v in t["stats"].items() if k != "stage_seconds"}
    t.pop("healing_applied")
    return t


@pytest.mark.parametrize("sample", ["housing", "interference", "tiny_features"])
def test_below_threshold_import_is_unchanged(tmp_path, sample):
    """Auto below the threshold gives exactly the topology of the import with large-assembly mode off."""
    path = SAMPLES / f"{sample}.step"
    auto, _ = geometry(tmp_path, path, {}, "auto")
    off, _ = geometry(tmp_path, path, {"large_assembly": "off"}, "off")
    assert not auto["stats"]["large_assembly"]
    assert not any(w.startswith("Large assembly") for w in auto["warnings"])
    assert _comparable(auto) == _comparable(off)
    assert math.isfinite(sum(auto["stats"]["stage_seconds"].values()))


def test_c01_default_still_fragments(tmp_path):
    topo, _ = geometry(tmp_path, C01, {}, "d")
    assert not topo["stats"]["large_assembly"] and topo["stats"]["fragmented"] and shared_faces(topo) == 1


def test_display_tessellation_single_thread_fallback(tmp_path):
    """A relaunch after a crash in the display tessellation (jobs.py stage_fallback) tessellates on one thread and
    says so."""
    path = SAMPLES / "housing.step"
    ev = run_worker("mesh0_mesher.worker.geometry_worker", tmp_path / "fb",
                    {"source_path": str(path), "filename": path.name, "healing": {}, "out_dir": str(tmp_path / "fb" / "out"),
                     "threads": 4, "stage_fallback": {"stage": "display_tessellation", "fallback": "single_thread", "reason": "signal 11"}})
    topo = json.loads((tmp_path / "fb" / "out" / "topology.json").read_text())
    assert any("redone on one thread" in w for w in topo["warnings"])
    assert result_of(ev)["triangles"] > 0
    # small models announce no risky stage
    assert not any(e["event"] == "stage" for e in ev)


def test_jobs_labels_the_display_tessellation_retry():
    from mesh0_mesher.jobs import stage_retry_log

    msg = stage_retry_log("display_tessellation", "single_thread", -11, None)
    assert msg == "The meshing engine crashed (signal 11) during the display tessellation; retrying once with surface meshing on one thread."


def test_estimate_announces_its_surface_mesh_for_the_crash_guard(tmp_path):
    """krc_actuator's estimate job died in a parallel 2D mesh (signal 11): the estimate now announces mesh_2d with the
    deterministic fallback, as the mesh job does, so jobs.py relaunches it once."""
    path = SAMPLES / "bracket.step"
    base = {"source_path": str(path), "filename": path.name, "out_dir": str(tmp_path / "out"), "mode": "estimate",
            "body_names": {"1": "Main"}}
    ev = run_worker("mesh0_mesher.worker.mesh_worker", tmp_path / "e", {**base, "settings": {}})
    stages = [e for e in ev if e["event"] == "stage"]
    assert {"stage": "mesh_2d", "fallback": "deterministic"}.items() <= stages[0].items()
    assert stages[-1]["stage"] is None
    assert "estimate" in result_of(ev)
    # the relaunch: deterministic, and the retry is named. Since PR-C7 a deterministic run has a second attempt too
    # (another surface algorithm), where it had none
    ev = run_worker("mesh0_mesher.worker.mesh_worker", tmp_path / "r",
                    {**base, "settings": {}, "stage_fallback": {"stage": "mesh_2d", "fallback": "deterministic", "reason": "signal 11"}})
    assert {e.get("fallback") for e in ev if e["event"] == "stage" and e["stage"]} == {"other_surface_algorithm"}
    assert any("remeshed once deterministically" in w for w in result_of(ev)["warnings"])
