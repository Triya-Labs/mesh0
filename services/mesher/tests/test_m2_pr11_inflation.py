"""PR-11 (F-20, F-21, C-5): prism inflation decided before the surface pre-mesh, a local thickness cap, and the single
deterministic retry without layers. Twin: apps/web/tests/m2-pr11-inflation.test.ts."""
from __future__ import annotations

from pathlib import Path

import gmsh
import numpy as np
import pytest

from mesh0_mesher.models import MeshSettings
from mesh0_mesher.worker import mesh_worker as mw
from mesh0_mesher.worker.sizing import apply_global, find_proximity, smallest_local_size
from test_pipeline import result_of, run_worker

CORPUS = Path(__file__).resolve().parents[3] / "tests" / "corpus"
A06 = CORPUS / "A" / "A06_cantilever_200x20x20.step"  # 200 x 20 x 20 bar; face 2 = tip (x = 200)
B01 = CORPUS / "B" / "B01_thin_plate_1mm_slot.step"  # 1 mm plate with a 0.6 mm slot
B02 = CORPUS / "B" / "B02_shelled_box_1p5.step"  # open box, 1.5 mm walls
D01 = CORPUS / "D" / "D01_bar_format_parity.step"  # bar with a cross hole: body layers fold at the hole's rim


def body_layers(first=0.2, growth=1.2, layers=5, cid="inf_1") -> dict:
    return {"id": cid, "name": "layers", "scope": "body", "entities": [{"dim": 3, "tag": 1}], "first_layer_thickness": first,
            "growth_rate": growth, "num_layers": layers, "method": "prism_layers"}


def face_layers(face: int, first=0.5, method="prism_layers", cid="inf_1") -> dict:
    return {"id": cid, "name": "face", "scope": "faces", "entities": [{"dim": 2, "tag": face}], "first_layer_thickness": first,
            "growth_rate": 1.2, "num_layers": 3, "method": method}


def mesh(tmp: Path, src: Path, settings: dict) -> dict:
    ev = run_worker("mesh0_mesher.worker.mesh_worker", tmp, {"source_path": str(src), "filename": src.name, "settings": settings,
                                                             "out_dir": str(tmp / "out"), "mode": "mesh", "body_names": {"1": "Main"}})
    return result_of(ev)["summary"]


def prisms(summary: dict) -> int:
    return sum(n for t, n in summary["element_counts"].items() if t in ("C3D6", "C3D15"))


def face_edge(out: Path, face: int) -> float:
    from mesh0_mesher.worker.binary import unpack

    buffers, _ = unpack((out / "mesh.m0b").read_bytes())
    tris, nodes = buffers["skinTris"][buffers["skinFace"] == face], buffers["nodes"]
    return float(np.median(np.linalg.norm(nodes[tris[:, 0]] - nodes[tris[:, 1]], axis=1)))


@pytest.fixture
def occ():
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.add("t")
    yield gmsh.model.occ
    gmsh.finalize()


def _faces(v=1):
    return sorted({abs(t) for _, t in gmsh.model.getBoundary([(3, v)], combined=False, oriented=False)})


# ---- the local thickness cap (D7) ----------------------------------------------------------------------------------

def test_convex_radius_counts_only_faces_the_layers_converge_on(occ):
    # a tube: inward layers converge on the outer wall (r 5) and diverge from the bore (r 4)
    occ.cut([(3, occ.addCylinder(0, 0, 0, 0, 0, 20, 5))], [(3, occ.addCylinder(0, 0, -1, 0, 0, 22, 4))])
    occ.synchronize()
    assert mw.convex_radius(1, _faces()) == pytest.approx(5, rel=1e-6)


def test_convex_radius_of_an_outer_fillet_and_none_for_a_hole(occ):
    box = occ.addBox(0, 0, 0, 10, 10, 10)
    occ.fillet([box], [1], [0.5])  # one rounded outer edge
    occ.synchronize()
    v = gmsh.model.getEntities(3)[0][1]
    assert mw.convex_radius(v, _faces(v)) == pytest.approx(0.5, rel=1e-6)
    gmsh.clear()
    occ.cut([(3, occ.addBox(0, 0, 0, 10, 10, 10))], [(3, occ.addCylinder(5, 5, -1, 0, 0, 12, 2))])  # a through hole
    occ.synchronize()
    assert mw.convex_radius(1, _faces()) is None


def test_wall_gaps_count_material_walls_not_slots_or_steps():
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    try:
        gmsh.model.occ.importShapes(str(B01))
        gmsh.model.occ.synchronize()
        prox = find_proximity(3.0, 134.0)
        assert {round(g, 6) for _, _, g in prox} == {1.0, 0.6}  # the plate and the slot
        assert mw.wall_gaps(1, _faces(), prox) == [pytest.approx(1.0)]  # the slot is air
        assert mw.layer_limit(1, _faces(), prox) == (pytest.approx(0.5), "half the thinnest wall between its faces (1)")
    finally:
        gmsh.finalize()


def test_plan_caps_a_stack_thicker_than_half_the_wall_and_converts_before_sizing():
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    try:
        gmsh.model.occ.importShapes(str(B02))
        gmsh.model.occ.synchronize()
        s = MeshSettings.model_validate({"inflation_controls": [body_layers()]})
        warnings: list[str] = []
        plan, fallbacks = mw._plan_inflation(s, 108.0, 0.3, warnings)
        assert plan == {}
        stack = sum(0.2 * 1.2 ** i for i in range(5))
        assert fallbacks == {"inf_1": pytest.approx(stack)}  # body scope: one graded layer of the stack's height
        assert any("exceeds half the thinnest wall between its faces (1.5)" in w and "graded near-wall refinement was used instead" in w
                   for w in warnings), warnings
        g = mw.with_graded(s, fallbacks).inflation_controls[0]
        assert (g.method, g.first_layer_thickness, g.num_layers) == ("graded_refinement", pytest.approx(stack), 1)
        # a body-scoped wall size never goes below the global minimum
        _, fb = mw._plan_inflation(s, 108.0, 2.0, [])
        assert fb == {"inf_1": 2.0}
    finally:
        gmsh.finalize()


def test_face_scoped_fallback_is_counted_by_the_global_minimum(occ):
    # F-20: the converted control exists before apply_global, so Mesh.MeshSizeMin is lowered to its first layer
    occ.addBox(0, 0, 0, 200, 20, 20)
    occ.synchronize()
    s = MeshSettings.model_validate({"inflation_controls": [face_layers(2, first=0.05)]})
    warnings: list[str] = []
    plan, fallbacks = mw._plan_inflation(s, 203.0, 0.5, warnings)
    assert plan == {} and fallbacks == {"inf_1": None}
    assert any("subset of faces" in w for w in warnings)
    assert smallest_local_size(s) is None
    conv = mw.with_graded(s, fallbacks)
    assert conv.inflation_controls[0].first_layer_thickness == 0.05
    assert smallest_local_size(conv) == 0.05
    assert apply_global(conv.global_settings, 203.0, True, conv)["effective_min"] == pytest.approx(0.05)
    off = mw.without_layers(MeshSettings.model_validate({"inflation_controls": [body_layers()]}))
    assert off.inflation_controls[0].enabled is False


# ---- full jobs ----------------------------------------------------------------------------------------------------

def test_face_scoped_prism_control_refines_like_graded_refinement(tmp_path):
    # A06: F-20 used to give the same 2,243 elements with or without the control
    base = {"global_settings": {"element_order": 1}}
    none = mesh(tmp_path / "n", A06, base)
    fb = mesh(tmp_path / "p", A06, {**base, "inflation_controls": [face_layers(2)]})
    graded = mesh(tmp_path / "g", A06, {**base, "inflation_controls": [face_layers(2, method="graded_refinement")]})
    assert any("subset of faces uses graded near-wall refinement" in w for w in fb["warnings"])
    assert fb["num_elements"] > 3 * none["num_elements"]
    assert abs(fb["num_elements"] - graded["num_elements"]) <= 0.05 * graded["num_elements"]
    assert face_edge(tmp_path / "p" / "out", 2) == pytest.approx(face_edge(tmp_path / "g" / "out", 2), rel=0.1)


def test_body_layers_and_face_sizing_mesh_together(tmp_path):
    # F-21: the surface pre-mesh now honours the face sizing, and the layers keep their count
    s = {"global_settings": {"element_order": 1}, "inflation_controls": [body_layers(layers=3)],
         "sizing_controls": [{"kind": "face", "entities": [{"dim": 2, "tag": 2}], "element_size": 2.0}]}
    r = mesh(tmp_path / "a", A06, s)
    assert prisms(r) > 0 and prisms(r) % 3 == 0 and r["retries"] == []
    assert 1.2 <= face_edge(tmp_path / "a" / "out", 2) <= 2.8
    # a 1 mm face size under a 0.728 mm stack: gmsh's extrusion folds the stack at the tip's edges (it offsets edge
    # nodes by the stack height along the bisector); the job still meshes, without layers, and keeps the sizing
    s["sizing_controls"][0]["element_size"] = 1.0
    r = mesh(tmp_path / "b", A06, s)
    assert r["retries"] == [] or r["retries"][0].startswith("inflation_layers_removed: body 1")
    assert 0.6 <= face_edge(tmp_path / "b" / "out", 2) <= 1.4


def test_thin_wall_body_meshes_with_graded_fallback(tmp_path):
    r = mesh(tmp_path, B02, {"global_settings": {"element_order": 1}, "inflation_controls": [body_layers()]})
    assert prisms(r) == 0 and r["retries"] == []
    assert any("half the thinnest wall" in w for w in r["warnings"]), r["warnings"]


@pytest.mark.parametrize("deterministic", [False, True])
def test_folded_layers_are_retried_once_without_layers(tmp_path, deterministic):
    # D01: the extruded stack inverts 4 prisms at the hole's rim; the single retry drops the layers on every body, also
    # in deterministic mode (a run without layers is a different run)
    r = mesh(tmp_path, D01, {"global_settings": {"element_order": 1, "deterministic": deterministic}, "inflation_controls": [body_layers()]})
    assert prisms(r) == 0
    assert len(r["retries"]) == 1 and r["retries"][0].startswith("inflation_layers_removed: body 1: 4 inflation layer elements are inverted")
    assert any(w.startswith("Inflation layers removed: they intersect on body 1") for w in r["warnings"])
    assert r["deterministic"] is True and r["algorithm_3d_used"] == "delaunay"
    assert not any("inverted element" in w for w in r["warnings"])


def test_volume_mesh_error_carries_the_layered_bodies():
    assert mw.VolumeMeshError("x").layered == []
    e = mw.InflationError("boom", layered=[3])
    assert isinstance(e, mw.VolumeMeshError) and e.layered == [3] and str(e) == "boom"
