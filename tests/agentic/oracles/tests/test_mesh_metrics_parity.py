"""mesh_metrics on the service's .msh / .m0b, parity diffs, and the shared CLI contract."""
from __future__ import annotations

import json
import subprocess
import sys

from conftest import ROOT, checks, needs_service, run_oracle


@needs_service
def test_msh_volume_rays_and_floor(bracket_tet10, bracket_topology):
    summary, out = bracket_tet10
    topo, _ = bracket_topology
    V = topo["bodies"][0]["volume"]
    res, code = run_oracle("mesh_metrics", {"msh": str(out / "mesh.msh"), "expect": {"volume": V, "volume_rel": 0.001, "min_edge_floor": 0.1,
                                                                                       "max_elements": 10 * summary["num_elements"]},
                                            "rays": [{"name": "plate", "origin": [5, 35, 0], "direction": [0, 0, 1], "length": 10, "min_cells": 2}]})
    assert res["status"] == "pass" and code == 0, [c for c in res["checks"] if c["status"] != "pass"]
    m = res["metrics"]
    assert m["elements"] == summary["num_elements"] and m["nodes"] == summary["num_nodes"]
    assert m["sicn"]["min"] > 0
    res, _ = run_oracle("mesh_metrics", {"msh": str(out / "mesh.msh"), "expect": {"min_edge_floor": 50.0},
                                         "rays": [{"name": "plate", "origin": [5, 35, 0], "direction": [0, 0, 1], "length": 10, "min_cells": 50}]})
    ck = checks(res)
    assert ck["min_edge_vs_floor"]["status"] == "fail" and ck["ray[plate]"]["status"] == "fail"


@needs_service
def test_m0b_reader(bracket_tet10):
    summary, out = bracket_tet10
    res, _ = run_oracle("mesh_metrics", {"m0b": str(out / "mesh.m0b"), "rays": [{"name": "r", "origin": [0, 0, 0], "direction": [0, 0, 1], "length": 1}]})
    assert res["metrics"]["elements"] == summary["num_elements"]
    assert checks(res)["ray[r]"]["status"] == "skip"


@needs_service
def test_parity_same_and_different(bracket_tet10, bracket_hex8, bracket_topology):
    (_, o2), (_, o1) = bracket_tet10, bracket_hex8
    _, gout = bracket_topology
    same = {"topology": str(gout / "topology.json"), "mesh": str(o2 / "summary.json"), "inp": str(o2 / "mesh.inp"), "seconds": {"mesh": 2.0}}
    res, code = run_oracle("parity", {"a": {**same, "mode": "server"}, "b": {**same, "mode": "pwa", "seconds": {"mesh": 4.0}}})
    assert res["status"] == "pass" and code == 0
    assert res["timings"]["ratio_b_over_a"]["mesh"] == 2.0
    other = {"topology": str(gout / "topology.json"), "mesh": str(o1 / "summary.json"), "inp": str(o1 / "mesh.inp")}
    ck = checks(run_oracle("parity", {"a": same, "b": other})[0])
    assert ck["mesh.element_types"]["status"] == "fail" and ck["deck.element_types"]["status"] == "fail"
    assert ck["topology.faces"]["status"] == "pass"


def test_parity_mapping_and_tolerances():
    a = {"mesh": {"num_elements": 1000, "dof": 3000, "element_counts": {"C3D10": 1000}, "gates": {"verdict": "warn"}},
         "mapping": {"items": [{"owner_kind": "sizing", "owner_name": "s", "dim": 2, "status": "kept"}]}}
    b = {"mesh": {"num_elements": 1080, "dof": 3200, "element_counts": {"C3D10": 1080}, "gates": {"verdict": "warn"}},
         "mapping": {"items": [{"owner_kind": "sizing", "owner_name": "s", "dim": 2, "status": "remapped"}]}}
    ck = checks(run_oracle("parity", {"a": a, "b": b})[0])
    assert ck["mesh.elements"]["status"] == "pass" and ck["mesh.gate_verdict"]["status"] == "pass"
    assert ck["mapping.items"]["status"] == "fail" and ck["mapping.counts"]["status"] == "fail"
    b["mesh"]["num_elements"] = 1200
    assert checks(run_oracle("parity", {"a": a, "b": b})[0])["mesh.elements"]["status"] == "fail"


def test_cli_contract_errors_are_json():
    for name in ("locate", "geometry", "inp_validate", "ccx_check", "mesh_metrics", "parity"):
        p = subprocess.run([sys.executable, "-m", f"tests.agentic.oracles.{name}"], input="{}", capture_output=True, text=True, cwd=ROOT)
        out = json.loads(p.stdout)
        assert out["oracle"] == name
        if out["status"] == "error":
            assert p.returncode == 2 and out["error"]
        else:  # ccx_check without ccx is a skip; everything else needs input
            assert name == "ccx_check" and out["status"] == "skip"
