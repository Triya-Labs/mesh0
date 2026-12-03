"""Quality gates (spec 4.3) and element angles."""
import numpy as np

from mesh0_mesher.worker.quality import element_angles, evaluate_gates, gate_summary, node_checks

TET = np.array([[1, 1, 1], [1, -1, -1], [-1, 1, -1], [-1, -1, 1]], float)
CUBE = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]], float)


def test_regular_tet_and_cube_angles():
    mn, mx = element_angles(4, np.arange(4)[None], TET)
    assert np.allclose(mn, 70.5288, atol=1e-3) and np.allclose(mx, 70.5288, atol=1e-3)
    mn, mx = element_angles(5, np.arange(8)[None], CUBE)
    assert np.allclose(mn, 90) and np.allclose(mx, 90)


def _arrays(**over):
    n = 3
    base = {"sicn": np.full(n, 0.8), "aspect": np.full(n, 2.0), "skewness": np.full(n, 0.2), "jacobian": np.full(n, 0.9),
            "min_angle": np.full(n, 40.0), "max_angle": np.full(n, 100.0), "shape_factor": np.full(n, 0.5)}
    base.update({k: np.asarray(v, float) for k, v in over.items()})
    return base


def test_gate_levels():
    status, rows = evaluate_gates(_arrays(), np.ones(3, bool))
    assert status.tolist() == [0, 0, 0] and gate_summary(status, rows)["verdict"] == "pass"
    # jacobian 0.05 warns, 0.01 fails; a 3 degree dihedral warns on a tet
    status, rows = evaluate_gates(_arrays(jacobian=[0.9, 0.05, 0.01], min_angle=[3, 40, 40]), np.ones(3, bool))
    g = gate_summary(status, rows)
    assert status.tolist() == [1, 1, 2] and g["verdict"] == "fail"
    assert g["failed_elements"] == 1 and g["warned_elements"] == 2


def test_node_checks_find_free_and_duplicate_nodes():
    coords = np.vstack([TET, TET[:1], [[9, 9, 9]]])  # node 4 duplicates node 0, node 5 is free
    rows = node_checks(coords, [np.array([[0, 1, 2, 3]])], 2.0)
    counts = {r["id"]: r["count"] for r in rows}
    assert counts.get("free_nodes") == 2 and counts.get("duplicate_nodes") == 1
