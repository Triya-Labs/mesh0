"""PR-10 (F-1, N-1, C-4, N-2, C-6, C-7, F-37 threshold): a trustworthy quality verdict.

* Near-degenerate elements FAIL (SICN <= 0.01), and so does any volume element with a NaN SICN or Jacobian.
* Inflation-layer wedges warn only above edge ratio 100 and never get the hard edge-ratio warning; tets keep 10 / 30.
* The verdict WARNs only when more than 0.05 % of the elements warn; FAIL stays absolute.
* Coincident nodes of tied surfaces are an info row (tie_nodes), not duplicate_nodes; duplicates are found with a
  spatial hash that also sees nodes on both sides of a cell boundary.
"""
import json
from pathlib import Path

import numpy as np

from mesh0_mesher.remap import fingerprint_of
from mesh0_mesher.worker.quality import (LAYER_ASPECT_WARN, SICN_FAIL, WARN_FRACTION, coincident_groups, evaluate_gates,
                                         gate_masks, gate_summary, node_checks)
from test_pipeline import result_of, run_worker

CORPUS = Path(__file__).resolve().parents[3] / "tests" / "corpus"
HOUSING = Path(__file__).resolve().parents[1] / "samples" / "housing.step"


def _arrays(n: int, **over) -> dict[str, np.ndarray]:
    base = {"sicn": 0.5, "jacobian": 0.9, "aspect": 2.0, "skewness": 0.1, "min_angle": 40.0, "max_angle": 100.0, "shape_factor": 0.5}
    out = {k: np.full(n, v) for k, v in base.items()}
    for k, v in over.items():
        out[k] = np.asarray(v, dtype=float)
    return out


def _rules(rows):
    return {r["id"]: r["count"] for r in rows}


def test_thresholds_are_the_approved_ones():
    assert SICN_FAIL == 0.01 and LAYER_ASPECT_WARN == 100.0 and WARN_FRACTION == 0.0005


def test_sicn_floor_fails_near_degenerate_elements():
    status, rows = evaluate_gates(_arrays(4, sicn=[0.5, 0.0137, 0.01, 3.3e-7]), np.ones(4, bool))
    assert status.tolist() == [0, 0, 2, 2]
    assert _rules(rows)["sicn_fail"] == 2 and _rules(rows)["inverted"] == 0
    assert gate_summary(status, rows)["verdict"] == "fail"


def test_non_finite_metrics_fail_volume_elements_only_where_defined():
    # 0: linear tet, NaN Jacobian (undefined for straight simplices) -> pass; 1: tet with NaN SICN -> fail;
    # 2: hex with NaN Jacobian -> fail; 3: surface triangle with NaN SICN -> not a volume element
    blocks = [{"gmsh_type": 4, "tags": np.arange(2)}, {"gmsh_type": 5, "tags": np.arange(1)}, {"gmsh_type": 2, "tags": np.arange(1)}]
    m = gate_masks(blocks, order=1)
    assert m["volume"].tolist() == [True, True, True, False] and m["jacobian"].tolist() == [False, False, True, False]
    arrays = _arrays(4, sicn=[0.5, np.nan, 0.5, np.nan], jacobian=[np.nan, np.nan, np.nan, np.nan])
    status, rows = evaluate_gates(arrays, **m)
    assert _rules(rows)["non_finite"] == 2
    assert status[1] == 2 and status[2] == 2 and status[0] == 0
    # quadratic tets have a Jacobian ratio: NaN there fails too
    m2 = gate_masks(blocks, order=2)
    _, rows2 = evaluate_gates(arrays, **m2)
    assert _rules(rows2)["non_finite"] == 3


def test_layer_wedges_use_the_layer_edge_ratio():
    blocks = [{"gmsh_type": 4, "tags": np.arange(2)}, {"gmsh_type": 6, "tags": np.arange(3)}]
    m = gate_masks(blocks, order=1)
    assert m["layer"].tolist() == [False, False, True, True, True]
    status, rows = evaluate_gates(_arrays(5, aspect=[12, 44.6, 44.6, 99, 150]), **m)
    r = _rules(rows)
    assert r["aspect_warn"] == 3  # tet 12, tet 44.6, wedge 150
    assert r["aspect_hard"] == 1  # only the tet at 44.6
    assert status.tolist() == [1, 1, 0, 0, 1]


def test_verdict_warns_only_above_the_relative_threshold():
    n = 10_000  # 0.05 % = 5 elements
    for warned, verdict in ((0, "pass"), (5, "pass"), (6, "warn")):
        sk = np.full(n, 0.1)
        sk[:warned] = 0.95
        status, rows = evaluate_gates(_arrays(n, skewness=sk), np.ones(n, bool))
        g = gate_summary(status, rows)
        assert g["verdict"] == verdict and g["warned_elements"] == warned, (warned, g["verdict"])
        assert g["warnings_below_threshold"] == (verdict == "pass" and warned > 0)
        assert _rules(rows)["skewness_warn"] == warned  # every rule's count is kept
    # small meshes: one warned element is above the threshold
    status, rows = evaluate_gates(_arrays(1000, skewness=[0.95] + [0.1] * 999), np.ones(1000, bool))
    assert gate_summary(status, rows)["verdict"] == "warn"
    # FAIL stays absolute: one failing element in 10,000
    status, rows = evaluate_gates(_arrays(n, sicn=[-0.1] + [0.5] * (n - 1)), np.ones(n, bool))
    assert gate_summary(status, rows)["verdict"] == "fail"


def test_coincident_groups_cross_cell_boundaries_and_chain():
    tol = 1e-6
    c = np.array([[0.5 - 1e-9, 0, 0], [0.5 + 1e-9, 0, 0], [3, 3, 3], [3, 3, 3 + 0.9e-6], [3, 3, 3 + 1.8e-6], [9, 9, 9]])
    g = coincident_groups(c, tol)
    assert g.tolist() == [0, 0, 2, 2, 2, 5]
    assert coincident_groups(np.zeros((0, 3)), tol).tolist() == []


def test_node_checks_split_tie_nodes_from_duplicates():
    coords = np.array([[0, 0, 0], [0, 0, 0], [1, 0, 0], [1, 0, 0], [2, 0, 0], [2, 0, 0], [5, 5, 5]], float)
    conn = [np.arange(7)]
    # nodes 0,1 both on the tie (info); 2 on the tie but 3 not (a real duplicate); 4,5 off the tie
    rows = _rules(node_checks(coords, conn, 10.0, np.array([0, 1, 2])))
    assert rows == {"free_nodes": 0, "duplicate_nodes": 2, "tie_nodes": 1}
    assert _rules(node_checks(coords, conn, 10.0)) == {"free_nodes": 0, "duplicate_nodes": 3, "tie_nodes": 0}
    level = {r["id"]: r["level"] for r in node_checks(coords, conn, 10.0)}
    assert level["tie_nodes"] == "info"
    # an info row never changes the verdict
    status = np.zeros(3, dtype=np.uint8)
    assert gate_summary(status, [{"id": "tie_nodes", "level": "info", "count": 40, "label": "", "unit": "nodes"}])["verdict"] == "pass"


def test_housing_with_lid_group_reports_tie_nodes_not_duplicates(tmp_path):
    """F-1: the housing sample with the lid in its own group gave duplicate_nodes 1,282-1,400 and a FAIL verdict."""
    def topology(healing, name):
        run_worker("mesh0_mesher.worker.geometry_worker", tmp_path / name,
                   {"source_path": str(HOUSING), "filename": HOUSING.name, "healing": healing, "out_dir": str(tmp_path / name / "out")})
        return json.loads((tmp_path / name / "out" / "topology.json").read_text())

    plain = topology({}, "plain")
    lid = max((b for b in plain["bodies"] if b["volume"] > 10000), key=lambda b: b["centroid"][2])["tag"]
    ref = lambda t: {"dim": 3, "tag": t, "fingerprint": fingerprint_of(plain, 3, t)}  # noqa: E731
    groups = [{"id": "grp_lid", "name": "Lid", "bodies": [ref(lid)], "scale": plain["scale_applied"]},
              {"id": "grp_base", "name": "Base", "bodies": [ref(b["tag"]) for b in plain["bodies"] if b["tag"] != lid], "scale": plain["scale_applied"]}]
    ev = run_worker("mesh0_mesher.worker.mesh_worker", tmp_path / "m",
                    {"source_path": str(HOUSING), "filename": HOUSING.name,
                     "settings": {"healing": {"body_groups": groups}, "global_settings": {"threads": 1}},
                     "out_dir": str(tmp_path / "m" / "out"), "mode": "mesh", "body_names": {}, "mesh_name": "housing"})
    gates = result_of(ev)["summary"]["gates"]
    rules = _rules(gates["rules"])
    assert (tmp_path / "m" / "out" / "mesh.inp").read_text().count("*TIE,") >= 1
    assert rules["duplicate_nodes"] == 0, gates
    assert rules["tie_nodes"] > 0, gates
    assert rules["free_nodes"] == 0
    assert gates["verdict"] != "fail", gates
