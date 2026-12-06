"""Pilot follow-up: a large assembly that is not fragmented leaves out the bodies whose own surface mesh crosses itself
(krc_actuator: a 0.35 mm via under the 0.75 minimum size stopped gmsh's whole volume mesh), and names them."""
from __future__ import annotations

import gmsh
import pytest

from mesh0_mesher.worker import intersect
from mesh0_mesher.worker import mesh_worker as mw


@pytest.fixture
def model():
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.add("t")
    yield
    gmsh.finalize()


def _tri_face(tag: int, pts: list[tuple[float, float, float]], n0: int) -> None:
    gmsh.model.addDiscreteEntity(2, tag)
    gmsh.model.mesh.addNodes(2, tag, [n0, n0 + 1, n0 + 2], [c for p in pts for c in p])
    gmsh.model.mesh.addElementsByType(tag, 2, [], [n0, n0 + 1, n0 + 2])


def _two_bodies() -> None:
    """Body 1: faces 1 and 2 cross each other. Body 2: face 3 crosses face 1 of body 1 (an overlap between bodies)."""
    _tri_face(1, [(0, 0, 0), (1, 0, 0), (0, 1, 0)], 1)
    _tri_face(2, [(0.2, 0.2, -0.5), (0.2, 0.2, 0.5), (0.8, -0.2, 0)], 4)
    _tri_face(3, [(0.3, 0.1, -0.5), (0.3, 0.1, 0.5), (0.1, 0.4, 0)], 7)
    gmsh.model.addDiscreteEntity(3, 1, [1, 2])
    gmsh.model.addDiscreteEntity(3, 2, [3])


def test_only_crossings_inside_one_body_count(model):
    _two_bodies()
    bad = intersect.crossing_bodies()
    assert list(bad) == [1] and bad[1]["faces"] == [1, 2] and bad[1]["pairs"] == 1


def test_crossing_body_is_left_out_and_named(model):
    _two_bodies()
    warnings: list[str] = []
    logs: list[str] = []
    skipped = mw._skip_crossing_bodies({1: "via", 2: "screw"}, warnings, lambda t, level="info": logs.append(t))
    assert skipped == [1]
    assert [v for _, v in gmsh.model.getEntities(3)] == [2]
    assert len(warnings) == 1 and "'via' (volume 1)" in warnings[0] and "left out of the volume mesh" in warnings[0]
    assert any("Left out of the volume mesh: volume 1" in t for t in logs)


def test_too_many_crossing_bodies_stop_the_job_with_their_names(model, monkeypatch):
    _two_bodies()
    monkeypatch.setattr(intersect, "crossing_bodies", lambda: {1: {"pairs": 1, "faces": [1, 2]}, 2: {"pairs": 1, "faces": [3]}})
    warnings: list[str] = []
    with pytest.raises(mw.CrossingBodiesError) as e:
        mw._skip_crossing_bodies({2: "via"}, warnings, lambda t, level="info": None, 0.75)
    msg = str(e.value)
    assert msg.startswith("2 of 2 bodies") and "minimum size 0.75" in msg and "'via' (volume 2)" in msg
    assert "Bodies to mesh" in msg
    assert warnings == [] and len(gmsh.model.getEntities(3)) == 2


def test_body_names_default(model):
    _two_bodies()
    warnings: list[str] = []
    mw._skip_crossing_bodies({}, warnings, lambda t, level="info": None)
    assert "'Body 1' (volume 1)" in warnings[0]
