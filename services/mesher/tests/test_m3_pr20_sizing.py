"""PR-20 (F-25, F-32, M2-N3): automatic curvature angle and minimum size that follow fineness and element order, and
deterministic 3D meshing while prism layers are active. Server only: the browser engine is frozen at a2251b8 and ignores
curvature_auto (accepted divergence, MILESTONE_3_PLAN.md)."""
from __future__ import annotations

import math
from pathlib import Path

import gmsh
import numpy as np
import pytest

from mesh0_mesher.models import GlobalMeshSettings, MeshSettings
from mesh0_mesher.worker.sizing import (PRISM_CURVATURE_LOG, PRISM_DETERMINISTIC_LOG, algorithm_3d_for, apply_global,
                                        curvature_angle, fineness_factor, for_prism_layers, prism_layers_requested,
                                        resolve_sizes, runs_deterministic, threads_for)
from test_pipeline import result_of, run_worker

CORPUS = Path(__file__).resolve().parents[3] / "tests" / "corpus"
A01 = CORPUS / "A" / "A01_cube_100.step"
A05 = CORPUS / "A" / "A05_torus_R60_r10.step"
A05_VOLUME = 2 * math.pi ** 2 * 60 * 10 ** 2  # 118 435.25


# ---- F-25 / F-32: curvature angle and minimum size --------------------------------------------------------------------

@pytest.mark.parametrize("order,fineness,angle", [
    (2, 0.5, 36.0), (1, 0.5, 18.0),  # defaults: quadratic unchanged, linear 18 deg (F-25)
    (2, 0.0, 72.0), (2, 1.0, 18.0), (1, 0.0, 36.0), (1, 1.0, 9.0),  # x2 coarse, x0.5 very fine (F-32)
    (2, 0.25, 36.0 * math.sqrt(2)), (1, 0.8, 18.0 * 2 ** -0.6),
])
def test_auto_curvature_angle_follows_order_and_fineness(order, fineness, angle):
    gs = GlobalMeshSettings(element_order=order, fineness=fineness)
    assert gs.curvature_auto is True
    assert curvature_angle(gs) == pytest.approx(angle)


def test_auto_curvature_angle_is_clamped(monkeypatch):
    from mesh0_mesher.worker import sizing
    monkeypatch.setitem(sizing.CURVATURE_BASE_ANGLE, 2, 80.0)
    assert curvature_angle(GlobalMeshSettings(fineness=0.0)) == 90.0
    monkeypatch.setitem(sizing.CURVATURE_BASE_ANGLE, 1, 2.0)
    assert curvature_angle(GlobalMeshSettings(element_order=1, fineness=1.0)) == 3.0


def test_auto_off_uses_the_set_angle_and_today_sizes():
    gs = GlobalMeshSettings(element_order=1, fineness=0.9, curvature_auto=False, curvature_normal_angle=48)
    assert curvature_angle(gs) == 48.0 and fineness_factor(gs) == 1.0
    hmax, hmin = resolve_sizes(gs, 100.0)
    assert hmin == pytest.approx(hmax / 20)


@pytest.mark.parametrize("fineness", [0.0, 0.2, 0.5, 0.8, 1.0])
def test_auto_minimum_size_gets_the_same_factor(fineness):
    on = GlobalMeshSettings(fineness=fineness)
    off = GlobalMeshSettings(fineness=fineness, curvature_auto=False)
    (hmax_on, hmin_on), (hmax_off, hmin_off) = resolve_sizes(on, 173.2), resolve_sizes(off, 173.2)
    assert hmax_on == hmax_off  # the maximum size is fineness alone, as before
    assert hmin_on == pytest.approx(hmin_off * 2 ** (1 - 2 * fineness))


def test_default_quadratic_mesh_settings_do_not_move():
    gs = GlobalMeshSettings()
    hmax, hmin = resolve_sizes(gs, 173.2)
    assert hmin == pytest.approx(hmax / 20) and curvature_angle(gs) == 36.0
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        sizes = apply_global(gs, 173.2, True)
        assert gmsh.option.getNumber("Mesh.MinimumElementsPerTwoPi") == 10
        assert sizes["curvature_angle"] == 36.0
        apply_global(GlobalMeshSettings(element_order=1), 173.2, True)
        assert gmsh.option.getNumber("Mesh.MinimumElementsPerTwoPi") == 20
        apply_global(GlobalMeshSettings(element_order=1), 173.2, True, mesh_source=True)
        assert gmsh.option.getNumber("Mesh.MeshSizeFromCurvature") == 0
    finally:
        gmsh.finalize()


def test_manual_sizes_keep_the_base_angle_and_minimum():
    gs = GlobalMeshSettings(size_mode="manual", max_size=5.0, fineness=1.0, element_order=1)
    assert resolve_sizes(gs, 100.0) == (5.0, 0.5)
    assert curvature_angle(gs) == 18.0


@pytest.mark.parametrize("data,auto", [
    ({}, True),
    ({"curvature_normal_angle": 36}, True),  # the old default: projects saved before the field get the automatic angle
    ({"curvature_normal_angle": 60}, False),  # a chosen angle stays in force (Nonlinear preset, API clients)
    ({"curvature_normal_angle": 60, "curvature_auto": True}, True),
    ({"curvature_auto": False}, False),
])
def test_settings_without_the_field_keep_a_chosen_angle(data, auto):
    assert GlobalMeshSettings.model_validate(data).curvature_auto is auto
    assert MeshSettings.model_validate({"global_settings": data}).global_settings.curvature_auto is auto


def _volume(order: int) -> float:
    """Volume of the current gmsh model's tetrahedra (linear: corner nodes; the A05 rows check linear decks)."""
    types, _, conn = gmsh.model.mesh.getElements(3)
    tags, coords, _ = gmsh.model.mesh.getNodes()
    xyz = np.zeros((int(tags.max()) + 1, 3))
    xyz[tags.astype(int)] = coords.reshape(-1, 3)
    total = 0.0
    for t, c in zip(types, conn):
        assert t == 4, f"unexpected element type {t}"
        q = xyz[c.astype(int).reshape(-1, 4)]
        total += float(np.abs(np.einsum("ij,ij->i", q[:, 1] - q[:, 0], np.cross(q[:, 2] - q[:, 0], q[:, 3] - q[:, 0]))).sum() / 6)
    return total


def test_a05_linear_tets_within_3_percent_of_the_torus_volume():
    """F-25: the default linear tet mesh of the torus lost 4.9 % of its volume at 36 deg; 18 deg keeps it within 3 %."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.occ.importShapes(str(A05))
        gmsh.model.occ.synchronize()
        x0, y0, z0, x1, y1, z1 = gmsh.model.getBoundingBox(-1, -1)
        diag = math.dist((x0, y0, z0), (x1, y1, z1))
        apply_global(GlobalMeshSettings(element_order=1, threads=1, algorithm_3d="delaunay"), diag, True)
        gmsh.model.mesh.generate(3)
        err = abs(_volume(1) - A05_VOLUME) / A05_VOLUME
    finally:
        gmsh.finalize()
    assert err < 0.03, f"volume error {err:.2%}"


# ---- M2-N3: prism layers mesh deterministically ---------------------------------------------------------------------

def _layers(enabled=True, method="prism_layers") -> dict:
    return {"id": "inf_1", "name": "layers", "enabled": enabled, "scope": "body", "entities": [{"dim": 3, "tag": 1}],
            "first_layer_thickness": 0.2, "growth_rate": 1.2, "num_layers": 5, "method": method}


@pytest.mark.parametrize("gs,controls,forced", [
    ({}, [_layers()], True),
    ({"threads": 8, "algorithm_3d": "frontal"}, [_layers()], True),
    ({}, [_layers(enabled=False)], False),
    ({}, [_layers(method="graded_refinement")], False),
    ({}, [], False),
    ({"element_type": "hexahedral"}, [_layers()], False),  # layers are skipped for hex subdivision
    ({"element_type": "surface_tri"}, [_layers()], False),
    # face-scoped prism controls fall back to graded refinement (whole-body coverage is caught in mesh_worker._run)
    ({}, [{**_layers(), "scope": "faces", "entities": [{"dim": 2, "tag": 2}]}], False),
])
def test_prism_layers_force_one_thread_and_delaunay(gs, controls, forced):
    s = MeshSettings.model_validate({"global_settings": gs, "inflation_controls": controls})
    out = for_prism_layers(s)
    assert prism_layers_requested(s) is forced
    assert (out is not s) is forced
    if forced:
        g = out.global_settings
        assert (threads_for(g), algorithm_3d_for(g), runs_deterministic(g)) == (1, "delaunay", True)
        assert s.global_settings.deterministic is False  # the request itself is not changed


@pytest.mark.parametrize("gs,angle", [({"element_order": 1}, 36.0), ({"element_order": 1, "fineness": 0.3}, 36.0),
                                      ({"curvature_auto": False, "curvature_normal_angle": 50}, 50.0)])
def test_prism_layers_keep_the_set_curvature_angle(gs, angle):
    """Layer stacks fold on finer (or differently placed) facets, so layered jobs keep the set angle and /20 minimum."""
    s = MeshSettings.model_validate({"global_settings": gs, "inflation_controls": [_layers()]})
    g = for_prism_layers(s).global_settings
    assert g.curvature_auto is False and curvature_angle(g) == angle
    hmax, hmin = resolve_sizes(g, 100.0)
    assert hmin == pytest.approx(hmax / 20)


def _mesh_a01_prism(tmp: Path) -> tuple[dict, list[str]]:
    settings = {"global_settings": {"element_order": 1}, "inflation_controls": [_layers()]}
    ev = run_worker("mesh0_mesher.worker.mesh_worker", tmp, {"source_path": str(A01), "filename": A01.name, "settings": settings,
                                                             "out_dir": str(tmp / "out"), "mode": "mesh", "body_names": {"1": "Main"}})
    return result_of(ev)["summary"], [e["text"] for e in ev if e["event"] == "log"]


def test_a01_prism_body_is_reproducible(tmp_path):
    """M2-N3: A01 prism_body on the 4-thread HXT default failed winding_positive_jacobian intermittently. With prism layers
    the job meshes on one thread with Delaunay, says so, and two runs give the same mesh."""
    a, log_a = _mesh_a01_prism(tmp_path / "a")
    b, _ = _mesh_a01_prism(tmp_path / "b")
    assert PRISM_DETERMINISTIC_LOG in log_a and PRISM_CURVATURE_LOG.format(angle=36) in log_a
    assert (a["threads_used"], a["algorithm_3d_used"], a["deterministic"]) == (1, "delaunay", True)
    assert a["retries"] == []
    assert a["element_counts"].get("C3D6", 0) > 0
    assert (a["num_nodes"], a["num_elements"], a["element_counts"]) == (b["num_nodes"], b["num_elements"], b["element_counts"])
    assert a["gates"] == b["gates"]
