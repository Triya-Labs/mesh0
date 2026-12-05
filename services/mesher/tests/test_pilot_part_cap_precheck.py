"""Pilot follow-up to PR-P3: the per-part cap fails fast on a large assembly (krc_actuator: 13 min before the cap error).

The riskiest bodies are surface-meshed and checked alone first; the mesh is then cleared so that the full run is
unchanged."""
from __future__ import annotations

from pathlib import Path

import gmsh
import pytest

from mesh0_mesher.worker import part_cap
from test_pilot_p3_part_cap import payload, worker_events
from test_pipeline import result_of, run_worker

N_SMALL = part_cap.PRECHECK_MIN_BODIES  # with the big box: above the pre-check threshold


def _assembly(occ, n_small: int = N_SMALL) -> int:
    """n_small 1 mm cubes in a row and one 20 x 20 x 4 plate with 12 holes (most area, most faces): the plate's tag."""
    for i in range(n_small):
        occ.addBox(2.0 * i, 0, 0, 1, 1, 1)
    plate = occ.addBox(0, 10, 0, 20, 20, 4)
    holes = [(3, occ.addCylinder(3 + 4.5 * (k % 4), 14 + 5 * (k // 4), -1, 0, 0, 6, 0.8)) for k in range(12)]
    occ.cut([(3, plate)], holes)
    occ.synchronize()
    return max(v for _, v in gmsh.model.getEntities(3))


@pytest.fixture
def occ():
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.add("t")
    yield gmsh.model.occ
    gmsh.finalize()


def _triangles() -> int:
    _, etags, _ = gmsh.model.mesh.getElements(2)
    return int(sum(len(t) for t in etags))


def test_candidates_are_the_biggest_bodies_and_none_on_small_models(occ):
    plate = _assembly(occ)
    cands = part_cap.precheck_candidates()
    assert plate in cands
    assert len(cands) <= 2 * part_cap.PRECHECK_TOP + part_cap.PRECHECK_TOP_VOLUME
    gmsh.model.remove()
    gmsh.model.add("small")
    _assembly(occ, n_small=3)
    assert part_cap.precheck_candidates() == []
    assert part_cap.precheck(10, 2, "tetrahedral", 1.0, 0.1) == {}


def test_precheck_trips_on_the_plate_and_leaves_no_mesh(occ):
    plate = _assembly(occ)
    gmsh.option.setNumber("Mesh.MeshSizeMax", 0.4)
    with pytest.raises(part_cap.PartCapError) as e:
        part_cap.precheck(2_000, 2, "tetrahedral", 0.4, 0.04)
    assert e.value.rows[0]["body"] == plate
    assert _triangles() == 0
    # every entity visible again, MeshOnlyVisible off
    assert gmsh.option.getNumber("Mesh.MeshOnlyVisible") == 0
    assert all(gmsh.model.getVisibility(3, v) == 1 for _, v in gmsh.model.getEntities(3))


def test_precheck_that_passes_changes_nothing(occ):
    _assembly(occ)
    gmsh.option.setNumber("Mesh.MeshSizeMax", 0.8)
    counts = part_cap.precheck(10_000_000, 2, "tetrahedral", 0.8, 0.08)
    assert counts and _triangles() == 0
    gmsh.model.mesh.generate(2)
    with_pre = _triangles()
    gmsh.model.mesh.clear()
    gmsh.model.mesh.generate(2)
    assert _triangles() == with_pre


@pytest.fixture(scope="module")
def assembly_step(tmp_path_factory) -> Path:
    path = tmp_path_factory.mktemp("asm") / "assembly.step"
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.add("asm")
    _assembly(gmsh.model.occ)
    gmsh.write(str(path))
    gmsh.finalize()
    return path


def test_mesh_job_fails_fast_in_the_precheck(tmp_path, assembly_step):
    rc, events, out = worker_events(tmp_path, payload(tmp_path, assembly_step, {"global_settings": {"size_mode": "manual", "max_size": 0.4}},
                                                      max_tets_per_part=2_000))
    assert rc == 2
    err = next(e for e in events if e["event"] == "error")
    assert "per-part element cap of 2,000 tetrahedra" in err["error"]
    # only the candidates were surface-meshed, then the plate alone to check the suggestion (option off, coarser
    # sizes): the whole-model 2D pass never ran
    assert "Meshing 3D" not in out
    assert out.count("Done meshing 2D") <= 3
    assert any("Per-part cap: body" in (e.get("text") or "") for e in events)


def test_estimate_job_warns_from_the_precheck(tmp_path, assembly_step):
    ev = run_worker("mesh0_mesher.worker.mesh_worker", tmp_path, {**payload(tmp_path, assembly_step, {"global_settings": {"size_mode": "manual", "max_size": 0.4}},
                                                                            max_tets_per_part=2_000), "mode": "estimate"})
    res = result_of(ev)
    assert any("per-part element cap" in w and "will stop before the volume mesh" in w for w in res["warnings"])
    assert res["estimate"]["partial"] is True and res["estimate"]["elements"] > 2_000


def test_mesh_job_under_the_cap_runs_as_before(tmp_path, assembly_step):
    ev = run_worker("mesh0_mesher.worker.mesh_worker", tmp_path, payload(tmp_path, assembly_step, {"global_settings": {"size_mode": "manual", "max_size": 1.0}}))
    res = result_of(ev)
    assert res["summary"]["num_elements"] > 0
    assert any("Per-part cap pre-check" in (e.get("text") or "") for e in ev)


# ---- the suggestion is checked before it is offered ----------------------------------------------------------------

def _perforated_plate(occ) -> None:
    """A 20 x 20 x 1.5 plate with 100 holes of radius 0.15 (krc_actuator's board in small): its hole edges set tiny
    sizes across the plate faces through 'Extend sizes from boundary'."""
    plate = occ.addBox(0, 0, 0, 20, 20, 1.5)
    holes = [(3, occ.addCylinder(1 + 1.8 * (k % 10), 1 + 1.8 * (k // 10), -1, 0, 0, 4, 0.15)) for k in range(100)]
    occ.cut([(3, plate)], holes)
    occ.synchronize()


def _trip(cap: int, extend: int) -> part_cap.PartCapError:
    gmsh.option.setNumber("Mesh.MeshSizeMax", 4.0)
    gmsh.option.setNumber("Mesh.MeshSizeMin", 0.5)
    gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", extend)
    gmsh.model.mesh.generate(2)
    with pytest.raises(part_cap.PartCapError) as e:
        part_cap.check_surface(cap, 2, "tetrahedral", 4.0, 0.5, {1: "Board"})
    return e.value


def test_many_small_edges_suggest_extend_from_boundary_off(occ):
    _perforated_plate(occ)
    err = part_cap.verify_suggestion(_trip(30_000, 1), 30_000, 2, "tetrahedral", 4.0, 0.5, {1: "Board"})
    row = err.rows[0]
    assert row["extend_off"] and row["extend_off_elements"] < 30_000 and row["max_size"] == 4.0
    assert "with 'Extend sizes from boundary' off it is about" in str(err)
    d = part_cap.diagnostics(str(err))
    assert d["fit_sizes"] == {"max_size": 4.0, "min_size": 0.5, "extend_size_from_boundary": False}
    # options restored, no mesh left
    assert gmsh.option.getNumber("Mesh.MeshSizeExtendFromBoundary") == 1 and _triangles() == 0


def test_sizes_that_do_not_fit_are_not_offered(occ):
    _perforated_plate(occ)
    err = part_cap.verify_suggestion(_trip(3_000, 0), 3_000, 2, "tetrahedral", 4.0, 0.5, {1: "Board"})
    assert err.rows[0].get("no_fit") and "Coarser global sizes do not bring it under the cap" in str(err)
    assert "fit_sizes" not in part_cap.diagnostics(str(err))
    assert gmsh.option.getNumber("Mesh.MeshSizeMax") == 4.0


def test_sizes_that_fit_are_kept(occ):
    occ.addBox(0, 0, 0, 10, 10, 10)
    occ.synchronize()
    gmsh.option.setNumber("Mesh.MeshSizeMax", 0.5)
    gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 0)
    gmsh.model.mesh.generate(2)
    with pytest.raises(part_cap.PartCapError) as e:
        part_cap.check_surface(5_000, 2, "tetrahedral", 0.5, 0.05)
    err = part_cap.verify_suggestion(e.value, 5_000, 2, "tetrahedral", 0.5, 0.05)
    assert err.rows[0]["max_size"] > 0.5 and not err.rows[0].get("no_fit")
    assert "would fit" in str(err)
