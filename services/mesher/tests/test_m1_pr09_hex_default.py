"""PR-09 (F-3, C-2, C-1): safe linear-hex default and a real hex Jacobian metric.

Linear subdivision hexes default to C3D8 (C3D8I only when asked for, with a warning); hex quality is the minimum corner
scaled Jacobian instead of gmsh's minSJ, which is a constant 0.2327 on subdivision hexes."""
import numpy as np
import pytest

from mesh0_mesher.worker.elements import (LINEAR_HEX_DEFAULT_WARNING, LINEAR_HEX_INCOMPATIBLE_WARNING, hex_formulation_warning,
                                          solver_type)
from mesh0_mesher.worker.quality import hex_corner_scaled_jacobian
from test_pipeline import _mesh

CUBE = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]], dtype=float)


def sj(points: np.ndarray) -> float:
    return float(hex_corner_scaled_jacobian(np.arange(8)[None, :], points)[0])


def test_default_linear_hex_is_c3d8_and_incompatible_is_explicit():
    assert solver_type("C3D8") == "C3D8" and solver_type("C3D8", "default") == "C3D8"
    assert solver_type("C3D8", "incompatible") == "C3D8I"
    assert solver_type("C3D20") == "C3D20R"  # quadratic default unchanged


@pytest.mark.parametrize("form,warning", [("default", LINEAR_HEX_DEFAULT_WARNING), ("incompatible", LINEAR_HEX_INCOMPATIBLE_WARNING),
                                          ("full", None), ("reduced", None)])
def test_linear_hex_warnings(form, warning):
    assert hex_formulation_warning(["C3D8", "C3D6"], form) == warning
    assert hex_formulation_warning(["C3D20", "C3D15"], form) is None
    assert hex_formulation_warning(["C3D10"], form) is None


def test_corner_scaled_jacobian_of_simple_shapes():
    assert sj(CUBE) == pytest.approx(1.0)
    assert sj(CUBE * [3.0, 0.5, 7.0]) == pytest.approx(1.0)  # a box has right angles everywhere
    sheared = CUBE.copy()
    sheared[4:, 0] += 1.0  # top face shifted by one edge length: 45 degrees
    assert sj(sheared) == pytest.approx(np.sqrt(0.5))
    flat = CUBE.copy()
    flat[6] = flat[2]  # zero-length edge
    assert sj(flat) == 0.0
    folded = CUBE.copy()
    folded[6, 2] = -0.5  # corner pushed through the bottom face
    assert sj(folded) < 0.0
    inverted = CUBE[[4, 5, 6, 7, 0, 1, 2, 3]]
    assert sj(inverted) == pytest.approx(-1.0)


def _jacobian(r):
    return next(q for q in r["summary"]["quality"] if q["name"] == "jacobian")


def test_bracket_default_linear_hex(tmp_path):
    r, out = _mesh(tmp_path / "d", "bracket", {"global_settings": {"element_type": "hexahedral", "hex_method": "subdivision", "element_order": 1, "fineness": 0.2}})
    s = r["summary"]
    assert set(s["element_counts"]) == {"C3D8"}
    assert LINEAR_HEX_DEFAULT_WARNING in s["warnings"]
    j = _jacobian(r)
    assert j["std"] > 0.01 and j["max"] > j["min"]  # varies per element, not gmsh's constant 0.2327
    assert 0.0 < j["min"] < 0.2327 < j["max"] <= 1.0


def test_bracket_explicit_incompatible_and_quadratic(tmp_path):
    r, out = _mesh(tmp_path / "i", "bracket", {"global_settings": {"element_type": "hexahedral", "hex_method": "subdivision", "element_order": 1, "fineness": 0.2,
                                                                     "hex_formulation": "incompatible"}})
    assert set(r["summary"]["element_counts"]) == {"C3D8I"}
    assert LINEAR_HEX_INCOMPATIBLE_WARNING in r["summary"]["warnings"]
    r, _ = _mesh(tmp_path / "q", "bracket", {"global_settings": {"element_type": "hexahedral", "hex_method": "subdivision", "element_order": 2, "fineness": 0.2}})
    assert set(r["summary"]["element_counts"]) == {"C3D20R"}
    assert not {LINEAR_HEX_DEFAULT_WARNING, LINEAR_HEX_INCOMPATIBLE_WARNING} & set(r["summary"]["warnings"])
    assert _jacobian(r)["std"] > 0.01
