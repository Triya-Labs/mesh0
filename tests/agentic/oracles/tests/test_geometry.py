"""geometry: topology vs analytical truth (counts, volume, area, centroid, inertia, mass), interfaces, gaps,
measurements and remap reports."""
from __future__ import annotations

import copy

import pytest

from conftest import checks, needs_service, run_oracle
import service


def box_truth(L=200.0, b=20.0, h=20.0):
    V = L * b * h
    return {"bodies": 1, "faces": 6, "edges": 12, "vertices": 8, "volume": V, "area": 2 * (L * b + L * h + b * h),
            "centroid": [L / 2, b / 2, h / 2], "bbox": [0, 0, 0, L, b, h],
            "inertia_unit_density": [[V * (b * b + h * h) / 12, 0, 0], [0, V * (L * L + h * h) / 12, 0], [0, 0, V * (L * L + b * b) / 12]],
            "mass_kg": {"steel": V * 1e-9 * 7850, "aluminium": V * 1e-9 * 2700},
            "interfaces": [], "gaps": [], "small_features": {"max": {"short_edge": 0, "small_face": 0}},
            "measurements": [{"distance": 200.0, "angle_deg": 0.0}]}


@pytest.fixture(scope="module")
def bar_topology(tmp_path_factory):
    if not service.available():
        pytest.skip("service workers unavailable")
    d = tmp_path_factory.mktemp("bar")
    topo, _ = service.topology(d / "g", service.box_step(d / "bar.step", 200, 20, 20))
    return topo


@needs_service
def test_box_matches_closed_form_truth(bar_topology):
    out, code = run_oracle("geometry", {"topology": bar_topology, "truth": box_truth(), "measured": [{"distance": 200.0, "angle_deg": 0.0}]})
    assert out["status"] == "pass" and code == 0, [c for c in out["checks"] if c["status"] != "pass"]
    names = set(checks(out))
    assert {"volume", "area", "centroid", "inertia", "mass[steel]", "mass[aluminium]", "topology.faces", "measurement[0].distance"} <= names


@needs_service
def test_wrong_truth_fails(bar_topology):
    t = box_truth()
    t["volume"] *= 1.01
    t["inertia_unit_density"][0][0] *= 1.01
    t["faces"] = 7
    t["gaps"] = [{"distance": 0.05}]
    out, code = run_oracle("geometry", {"topology": bar_topology, "truth": t, "measured": [{"distance": 199.0, "angle_deg": 5.0}]})
    ck = checks(out)
    assert code == 1
    for name in ("volume", "inertia", "topology.faces", "gaps.count", "measurement[0].distance", "measurement[0].angle_deg"):
        assert ck[name]["status"] == "fail", name
    assert ck["mass[steel]"]["status"] == "pass"  # mass follows the reported volume, not the tampered truth volume


def test_multibody_parallel_axis_and_interfaces():
    # two unit cubes side by side along x: combined inertia about the joint centroid
    topo = {"diagonal": 2.45, "bbox": [0, 0, 0, 2, 1, 1], "units": "mm", "source_units": "mm", "scale_applied": 1.0,
            "bodies": [{"tag": 1, "volume": 1.0, "area": 6.0, "centroid": [0.5, 0.5, 0.5], "inertia": [1 / 6, 0, 0, 0, 1 / 6, 0, 0, 0, 1 / 6]},
                       {"tag": 2, "volume": 1.0, "area": 6.0, "centroid": [1.5, 0.5, 0.5], "inertia": [1 / 6, 0, 0, 0, 1 / 6, 0, 0, 0, 1 / 6]}],
            "faces": [], "edges": [], "vertices": [],
            "interfaces": [{"kind": "contact", "area": 1.0, "volume": 0.0, "tied": False}], "gaps": [], "small_features": []}
    # a 2 x 1 x 1 box of volume 2: Ixx = m(1+1)/12, Iyy = Izz = m(4+1)/12
    truth = {"bodies": 2, "volume": 2.0, "area": 12.0, "centroid": [1.0, 0.5, 0.5],
             "inertia_unit_density": [[2 * 2 / 12, 0, 0], [0, 2 * 5 / 12, 0], [0, 0, 2 * 5 / 12]],
             "interfaces": [{"kind": "contact", "area": 1.0}]}
    out, _ = run_oracle("geometry", {"topology": topo, "truth": truth, "source_unit": "mm", "scale_applied": 1.0})
    assert out["status"] == "pass", [c for c in out["checks"] if c["status"] != "pass"]
    bad = copy.deepcopy(truth)
    bad["interfaces"] = [{"kind": "contact", "area": 1.0}, {"kind": "overlap", "volume": 0.1}]
    ck = checks(run_oracle("geometry", {"topology": topo, "truth": bad})[0])
    assert ck["interfaces[overlap].count"]["status"] == "fail"


def test_remap_report_grading():
    topo = {"diagonal": 1.0, "bbox": [0, 0, 0, 1, 1, 1], "bodies": [], "faces": [], "edges": [], "vertices": []}
    mapping = {"items": [{"owner_kind": "sizing", "owner_id": "s1", "owner_name": "Hole size", "dim": 2, "old_tag": 7, "new_tag": None, "status": "unmatched"},
                         {"owner_kind": "sizing", "owner_id": "s2", "owner_name": "Top size", "dim": 2, "old_tag": 1, "new_tag": 1, "status": "kept"}]}
    truth = {"remap": {"counts": {"kept": 1, "unmatched": 1}, "items": [{"owner_name": "Hole size", "status": "unmatched"},
                                                                         {"owner_name": "Top size", "dim": 2, "status": ["kept", "remapped"]}]}}
    out, _ = run_oracle("geometry", {"topology": topo, "truth": truth, "mapping": mapping})
    assert out["status"] == "pass", out["checks"]
    truth["remap"]["items"][0]["status"] = "kept"
    out, _ = run_oracle("geometry", {"topology": topo, "truth": truth, "mapping": mapping})
    assert checks(out)["remap[Hole size]"]["status"] == "fail"
