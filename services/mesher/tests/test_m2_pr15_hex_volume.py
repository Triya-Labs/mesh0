"""PR-15 / M1-N4 (D8): hex volume from the 8 corners (Grandy 1997 closed form) equals gmsh's "volume" on straight-sided
linear and quadratic hexes, including skewed hexes with non-planar faces. Twin: apps/web/tests/m2-pr15-*.test.ts."""
import gmsh
import numpy as np
import pytest

from mesh0_mesher.worker.quality import ansys_element_quality, compute_metrics, hex_volume

CUBE = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]], float)
# gmsh hex20 edge nodes 8..19 and hex27 face nodes 20..25 (+ centre 26), by the corners they sit between
HEX20_EDGES = [(0, 1), (0, 3), (0, 4), (1, 2), (1, 5), (2, 3), (2, 6), (3, 7), (4, 5), (4, 7), (5, 6), (6, 7)]
HEX27_FACES = [(0, 3, 2, 1), (0, 1, 5, 4), (0, 4, 7, 3), (1, 2, 6, 5), (2, 3, 7, 6), (4, 5, 6, 7)]


def shapes() -> list[np.ndarray]:
    rng = np.random.default_rng(15)
    out = [CUBE, CUBE * [3.0, 0.5, 7.0], CUBE + CUBE[:, 2:3] * [1.0, 0.4, 0.0]]  # cube, box, sheared parallelepiped
    trap = CUBE.copy()
    trap[4:, :2] = trap[4:, :2] * 0.5 + 0.25  # frustum: planar faces, not a parallelepiped
    out.append(trap)
    warped = CUBE.copy()
    warped[6] += [0.3, -0.2, 0.25]  # one corner pulled: three non-planar faces
    out.append(warped)
    for _ in range(4):  # skewed, all faces non-planar, still valid
        out.append(CUBE * [2.0, 1.0, 1.5] + rng.normal(0.0, 0.12, (8, 3)) + [10.0, -4.0, 3.0])
    return out


def straight_nodes(c: np.ndarray, gmsh_type: int) -> np.ndarray:
    """Corner coordinates plus straight-sided (trilinear-position) higher-order nodes."""
    if gmsh_type == 5:
        return c
    pts = [c, np.array([(c[a] + c[b]) / 2 for a, b in HEX20_EDGES])]
    if gmsh_type == 12:
        pts += [np.array([c[list(f)].mean(axis=0) for f in HEX27_FACES]), c.mean(axis=0)[None]]
    return np.vstack(pts)


@pytest.fixture
def gm():
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.add("hex")
    yield gmsh
    gmsh.finalize()


@pytest.mark.parametrize("gmsh_type", [5, 17, 12])
def test_hex_volume_matches_gmsh(gm, gmsh_type):
    hexes = shapes()
    tag = gm.model.addDiscreteEntity(3)
    nodes = np.vstack([straight_nodes(c, gmsh_type) for c in hexes])
    npe = len(nodes) // len(hexes)
    gm.model.mesh.addNodes(3, tag, list(range(1, len(nodes) + 1)), nodes.ravel().tolist())
    conn = np.arange(1, len(nodes) + 1).reshape(len(hexes), npe)
    etags = list(range(1, len(hexes) + 1))
    gm.model.mesh.addElementsByType(tag, gmsh_type, etags, conn.ravel().tolist())
    theirs = np.asarray(gm.model.mesh.getElementQualities(etags, "volume"))
    ours = hex_volume(conn[:, :8] - 1, nodes)
    assert np.all(ours > 0)
    np.testing.assert_allclose(ours, theirs, rtol=1e-9, atol=0)


def test_hex_volume_signed_and_exact():
    assert hex_volume(np.arange(8)[None], CUBE)[0] == pytest.approx(1.0, rel=1e-15)
    inverted = CUBE[[4, 5, 6, 7, 0, 1, 2, 3]]  # top and bottom swapped
    assert hex_volume(np.arange(8)[None], inverted)[0] == pytest.approx(-1.0, rel=1e-15)
    assert hex_volume(np.zeros((0, 8), int), CUBE).shape == (0,)


def test_compute_metrics_uses_corner_volume_for_hexes(gm, monkeypatch):
    """No gmsh "volume" call on a hex block (the costly one on hex20), and element quality is unchanged."""
    hexes = shapes()
    tag = gm.model.addDiscreteEntity(3)
    nodes = np.vstack([straight_nodes(c, 17) for c in hexes])
    gm.model.mesh.addNodes(3, tag, list(range(1, len(nodes) + 1)), nodes.ravel().tolist())
    conn = np.arange(len(nodes)).reshape(len(hexes), 20)
    tags = np.arange(1, len(hexes) + 1)
    gm.model.mesh.addElementsByType(tag, 17, tags.tolist(), (conn + 1).ravel().tolist())
    expected = ansys_element_quality(17, conn[:, :8], nodes, np.asarray(gm.model.mesh.getElementQualities(tags.tolist(), "volume")))
    asked = []
    real = gmsh.model.mesh.getElementQualities
    monkeypatch.setattr(gmsh.model.mesh, "getElementQualities", lambda t, name="minSICN", *a: asked.append(name) or real(t, name, *a))
    after, _ = compute_metrics([{"gmsh_type": 17, "tags": tags, "dim": 3, "corners": conn[:, :8]}], 2, nodes)
    assert "volume" not in asked
    np.testing.assert_allclose(after["element_quality"], expected, rtol=1e-9)
