"""Pilot hardening PR-P3: per-part element cap, bounded inflation fallback, prism settings only when layers extrude."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import gmsh
import pytest

from mesh0_mesher.jobs import part_cap as jobs_part_cap
from mesh0_mesher.models import MeshSettings
from mesh0_mesher.worker import mesh_worker as mw
from mesh0_mesher.worker import part_cap
from test_m2_pr11_inflation import A06, B02, body_layers
from test_pipeline import result_of, run_worker

ROOT = Path(__file__).resolve().parents[1]
A01 = A06.parents[1] / "A" / "A01_cube_100.step"  # 100 mm cube: 127 k hexes at default sizing


@pytest.fixture
def occ():
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.add("t")
    yield gmsh.model.occ
    gmsh.finalize()


def worker_events(job_dir: Path, payload: dict) -> tuple[int, list[dict], str]:
    job_dir.mkdir(parents=True, exist_ok=True)
    (job_dir / "input.json").write_text(json.dumps(payload))
    p = subprocess.run([sys.executable, "-m", "mesh0_mesher.worker.mesh_worker", str(job_dir)], cwd=ROOT, capture_output=True, text=True)
    events = [json.loads(l) for l in p.stdout.splitlines() if l.startswith("{")]
    return p.returncode, events, p.stdout


def payload(tmp: Path, src: Path, settings: dict, **extra) -> dict:
    return {"source_path": str(src), "filename": src.name, "settings": settings, "out_dir": str(tmp / "out"), "mode": "mesh",
            "body_names": {"1": "Main"}, **extra}


# ---- cap value ----------------------------------------------------------------------------------------------------

def test_cap_defaults_to_500k_and_never_passes_1m(monkeypatch):
    monkeypatch.delenv(part_cap.ENV, raising=False)
    assert part_cap.tet_cap() == 500_000
    assert part_cap.tet_cap(2_000_000) == 1_000_000  # hard ceiling, whatever the setting says
    assert part_cap.tet_cap(120_000) == 120_000
    assert part_cap.tet_cap("junk") == 500_000
    monkeypatch.setenv(part_cap.ENV, "5000000")
    assert part_cap.tet_cap() == 1_000_000
    monkeypatch.setenv(part_cap.ENV, "250000")
    assert part_cap.tet_cap() == 250_000
    # derived node caps: the ratios _estimate uses
    assert part_cap.node_cap(500_000, 2) == 725_000
    assert part_cap.node_cap(500_000, 1) == 135_000
    assert part_cap.element_cap(500_000, "hexahedral") == 2_000_000
    # a hex job's node cap follows its own element cap (4 hexes per tet), not the tets'
    assert part_cap.node_cap(500_000, 1, "hexahedral") == 2_400_000
    assert part_cap.node_cap(500_000, 2, "hexahedral") == 9_200_000


def test_service_setting_is_clamped(monkeypatch):
    from mesh0_mesher import config

    monkeypatch.setattr(config.settings, "max_tets_per_part", 3_000_000)
    assert config.max_tets_per_part() == 1_000_000
    assert config.max_nodes_per_part(2) == 1_450_000
    assert config.max_nodes_per_part(1, "hexahedral") == 4_800_000
    monkeypatch.setattr(config.settings, "max_tets_per_part", 500_000)
    assert config.max_tets_per_part() == 500_000


def test_message_names_body_cap_and_sizes_and_feeds_the_diagnostics_card():
    rows = part_cap.over_cap({1: 50_000, 2: 2_000_000}, 500_000, 2, "tetrahedral", 1.0, 0.1, {2: "Pulley"})
    assert [r["body"] for r in rows] == [2]
    r = rows[0]
    assert r["factor"] == pytest.approx((2_000_000 * part_cap.FIT_MARGIN / 500_000) ** (1 / 3))
    msg = part_cap.message(rows, "estimate")
    assert "Body 'Pulley' (volume 2) estimated at 2,000,000 tetrahedra" in msg
    assert "per-part element cap of 500,000 tetrahedra (725,000 nodes)" in msg
    assert "maximum element size of about 1.73" in msg and msg.endswith("No mesh was written.")
    assert jobs_part_cap.is_cap_error(msg) and not part_cap.is_cap_error("HXT 3D mesh failed")
    d = part_cap.diagnostics(msg)
    assert d["category"] == "part_cap" and d["entities"] == [{"dim": 3, "tag": 2}]
    assert d["fit_sizes"]["max_size"] == pytest.approx(r["max_size"], rel=0.01)
    # nodes alone can trip the cap (real linear node counts)
    assert part_cap.over_cap({1: 100_000}, 500_000, 1, "tetrahedral", 1, 0.1, nodes={1: 200_000})[0]["nodes"] == 200_000


def test_hex_node_cap_is_derived_from_the_hex_cap():
    # audit row element_types/A01/hex1: 127,548 linear hexes with 145,559 nodes were refused by the tets' node cap
    # (135,000) although the element cap of the same message was 2,000,000 hexahedra
    assert part_cap.over_cap({1: 127_548}, 500_000, 1, "hexahedral", 5.0, 0.5, nodes={1: 145_559}) == []
    # both caps still hold for a hex job, and the message states them in hexes
    over = part_cap.over_cap({1: 2_400_000}, 500_000, 1, "hexahedral", 5.0, 0.5, nodes={1: 2_700_000})
    msg = part_cap.message(over, "mesh")
    assert "meshed with 2,400,000 hexahedra (2,700,000 nodes)" in msg
    assert "per-part element cap of 2,000,000 hexahedra (2,400,000 nodes)" in msg
    nodes_only = part_cap.over_cap({1: 1_900_000}, 500_000, 1, "hexahedral", 5.0, 0.5, nodes={1: 2_500_000})
    assert [r["nodes"] for r in nodes_only] == [2_500_000] and nodes_only[0]["factor"] > 1
    # quadratic hexes: the node count is derived from the hex count (C3D20), so the two caps trip together
    assert part_cap.over_cap({1: 2_000_000}, 500_000, 2, "hexahedral", 5.0, 0.5) == []
    row = part_cap.over_cap({1: 2_000_004}, 500_000, 2, "hexahedral", 5.0, 0.5)[0]
    assert row["nodes"] == int(2_000_004 * part_cap.NODES_PER_HEX[2]) and row["node_cap"] == 9_200_000
    # tet jobs are unchanged
    assert part_cap.over_cap({1: 127_548}, 500_000, 1, "tetrahedral", 5.0, 0.5, nodes={1: 145_559})[0]["node_cap"] == 135_000


@pytest.mark.parametrize("order,ccx", [(1, "C3D8"), (2, "C3D20R")])
def test_default_hex_mesh_of_the_corpus_cube_fits_the_default_cap(tmp_path, monkeypatch, order, ccx):
    monkeypatch.delenv(part_cap.ENV, raising=False)
    s = {"global_settings": {"element_type": "hexahedral", "hex_method": "subdivision", "element_order": order}}
    r = result_of(run_worker("mesh0_mesher.worker.mesh_worker", tmp_path, payload(tmp_path, A01, s)))["summary"]
    assert set(r["element_counts"]) == {ccx} and r["num_elements"] > 100_000
    # the measured ratio the node cap is calibrated on (NODES_PER_HEX) keeps a margin on this bulky part
    assert r["num_nodes"] / r["num_elements"] < part_cap.NODES_PER_HEX[order]


def test_hex_job_over_the_cap_is_still_refused(tmp_path):
    s = {"global_settings": {"element_type": "hexahedral", "hex_method": "subdivision", "element_order": 1}}
    rc, events, _ = worker_events(tmp_path, payload(tmp_path, A01, s, max_tets_per_part=20_000))
    assert rc == 2
    err = next(e for e in events if e["event"] == "error")["error"]
    assert "per-part element cap of 80,000 hexahedra (96,000 nodes)" in err and "hexahedra (" in err.split("exceeds")[0]


def test_check_linear_counts_the_real_elements_per_body(occ):
    occ.addBox(0, 0, 0, 10, 10, 10)
    occ.addBox(20, 0, 0, 10, 10, 10)
    occ.synchronize()
    gmsh.option.setNumber("Mesh.MeshSizeMax", 1.0)
    gmsh.model.mesh.generate(3)
    counts = part_cap.check_linear(10**6, 1, "tetrahedral", 1.0, 0.1)
    assert set(counts) == {1, 2} and all(n > 1000 for n in counts.values())
    with pytest.raises(part_cap.PartCapError) as e:
        part_cap.check_linear(min(counts.values()) - 1, 2, "tetrahedral", 1.0, 0.1, {1: "A", 2: "B"})
    assert "meshed with" in str(e.value) and len(e.value.rows) == 2
    # inflation layers: replacement volumes count for their original body
    assert part_cap.volume_counts({1: [1, 2]})[0] == {1: sum(counts.values())}


def test_surface_estimate_matches_the_global_estimate(occ):
    occ.addBox(0, 0, 0, 10, 10, 10)
    occ.synchronize()
    gmsh.option.setNumber("Mesh.MeshSizeMax", 1.0)
    gmsh.model.mesh.generate(2)
    est = part_cap.surface_estimates()
    glob = mw._estimate(17.3, 1.0, MeshSettings())
    assert est[1] == pytest.approx(glob["elements"], rel=0.01)


# ---- full jobs ----------------------------------------------------------------------------------------------------

def test_cap_trips_before_the_volume_mesh(tmp_path):
    rc, events, out = worker_events(tmp_path, payload(tmp_path, A06, {"global_settings": {"size_mode": "manual", "max_size": 1.0}},
                                                      max_tets_per_part=20_000))
    assert rc == 2
    err = next(e for e in events if e["event"] == "error")
    assert "Body 'Main' (volume 1) estimated at" in err["error"] and "per-part element cap of 20,000 tetrahedra" in err["error"]
    assert err["part_cap"][0]["body"] == 1 and err["part_cap"][0]["max_size"] > 1.0
    assert "Meshing 3D" not in out  # stopped before the expensive step
    assert not (tmp_path / "out" / "mesh.inp").exists()
    # no retry: the same settings give the same count
    assert not any("Retrying" in (e.get("message") or "") for e in events)


def test_suggested_size_fits_the_cap(tmp_path):
    rc, events, _ = worker_events(tmp_path / "a", payload(tmp_path / "a", A06, {"global_settings": {"size_mode": "manual", "max_size": 1.0}},
                                                          max_tets_per_part=20_000))
    row = next(e for e in events if e["event"] == "error")["part_cap"][0]
    ev = run_worker("mesh0_mesher.worker.mesh_worker", tmp_path / "b", payload(
        tmp_path / "b", A06, {"global_settings": {"size_mode": "manual", "max_size": row["max_size"], "min_size": row["min_size"]}},
        max_tets_per_part=20_000))
    assert result_of(ev)["summary"]["num_elements"] <= 20_000


def test_estimate_job_warns_about_a_part_over_the_cap(tmp_path):
    ev = run_worker("mesh0_mesher.worker.mesh_worker", tmp_path, {**payload(tmp_path, A06, {"global_settings": {"size_mode": "manual", "max_size": 1.0}},
                                                                            max_tets_per_part=20_000), "mode": "estimate"})
    warnings = result_of(ev)["warnings"]
    assert any("per-part element cap" in w and "will stop before the volume mesh" in w for w in warnings), warnings


@pytest.mark.parametrize("order", [1, 2])
def test_stepwise_volume_mesh_is_the_same_mesh(tmp_path, order):
    # surface -> cap check -> linear volume -> cap check -> setOrder gives what one generate(3) gave (deterministic run)
    s = {"global_settings": {"element_order": order, "deterministic": True}}
    r = result_of(run_worker("mesh0_mesher.worker.mesh_worker", tmp_path, payload(tmp_path, A06, s)))["summary"]
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    try:
        from mesh0_mesher.worker.geometry_io import load_geometry
        from mesh0_mesher.worker.sizing import apply_global

        gmsh.model.add("ref")
        load_geometry(str(A06), MeshSettings().healing)
        ms = MeshSettings.model_validate(s)
        apply_global(ms.global_settings, 203.0, True, ms)
        gmsh.model.mesh.generate(3)
        ref = sum(len(t) for t in gmsh.model.mesh.getElements(3)[1])
    finally:
        gmsh.finalize()
    assert r["num_elements"] == pytest.approx(ref, rel=0.02)


# ---- inflation fallback -------------------------------------------------------------------------------------------

def test_fallback_wall_fits_the_cap_budget(occ):
    # a 200 x 20 x 20 bar whose 6.0 stack is over the extent limit (falls back to graded refinement of the whole body)
    occ.addBox(0, 0, 0, 200, 20, 20)
    occ.synchronize()
    s = MeshSettings.model_validate({"inflation_controls": [{**body_layers(first=6.0, layers=1), "name": "wall"}]})
    warnings: list[str] = []
    _, fb = mw._plan_inflation(s, 203.0, 0.05, warnings)
    assert fb == {"inf_1": pytest.approx(6.0)}  # no cap: the stack height (unchanged behaviour)
    warnings = []
    _, fb = mw._plan_inflation(s, 203.0, 0.05, warnings, hmax=10.0, cap_tets=500_000)
    assert fb == {"inf_1": pytest.approx(6.0)}  # 30 * 17,600 / 36 = 15 k: fits, nothing raised
    assert not any("raised" in w for w in warnings)
    warnings = []
    _, fb = mw._plan_inflation(s, 203.0, 0.05, warnings, hmax=10.0, cap_tets=10_000)
    A, V = 2 * 20 * 20 + 4 * 200 * 20, 200 * 20 * 20
    assert fb["inf_1"] > 6.0
    assert mw.fallback_tets(A, V, fb["inf_1"], 10.0) == pytest.approx(mw.FALLBACK_CAP_SHARE * 10_000, rel=1e-6)
    assert any("Inflation 'wall': graded near-wall size raised from 6 to" in w and "per-part cap of 10,000" in w for w in warnings), warnings


def test_graded_fallback_stays_non_deterministic_when_nothing_extrudes(tmp_path):
    # B02: the stack is thicker than half the wall, so nothing extrudes: threads, HXT and automatic curvature stay
    ev = run_worker("mesh0_mesher.worker.mesh_worker", tmp_path, payload(
        tmp_path, B02, {"global_settings": {"element_order": 1, "threads": 2}, "inflation_controls": [body_layers()]}))
    r = result_of(ev)["summary"]
    assert r["deterministic"] is False and r["threads_used"] == 2 and r["algorithm_3d_used"] == "hxt"
    logs = [e["text"] for e in ev if e["event"] == "log"]
    assert not any("single-threaded" in t or "automatic curvature angle off" in t for t in logs)


def test_extruding_body_still_meshes_deterministically(tmp_path):
    ev = run_worker("mesh0_mesher.worker.mesh_worker", tmp_path, payload(
        tmp_path, A06, {"global_settings": {"element_order": 1}, "inflation_controls": [body_layers(layers=3)]}))
    r = result_of(ev)["summary"]
    assert r["deterministic"] is True and r["threads_used"] == 1
    assert any(t in ("C3D6", "C3D15") for t in r["element_counts"])


def test_body_scoped_graded_field_is_restricted_to_the_volume(occ):
    from mesh0_mesher.worker.sizing import build_fields

    occ.addBox(0, 0, 0, 10, 10, 10)
    occ.synchronize()
    s = MeshSettings.model_validate({"inflation_controls": [{**body_layers(first=0.3, layers=1), "method": "graded_refinement"}]})
    build_fields(s, 2.0, 0.2, set(range(1, 7)), set(range(1, 13)), {1}, set(range(1, 9)))
    kinds = sorted(gmsh.model.mesh.field.getType(f) for f in gmsh.model.mesh.field.list())
    assert kinds == ["Constant", "Distance", "Min", "Restrict", "Threshold"]
    gmsh.model.mesh.generate(2)
    # every surface triangle is at the wall size (Constant on the faces), no Distance lookups needed for it
    _, _, nodes = gmsh.model.mesh.getElements(2)
    import numpy as np

    tags, xyz, _ = gmsh.model.mesh.getNodes()
    p = dict(zip(tags.tolist(), np.asarray(xyz).reshape(-1, 3)))
    tri = np.asarray(nodes[0]).reshape(-1, 3)
    edge = np.median([np.linalg.norm(p[a] - p[b]) for a, b, _ in tri[:500]])
    assert 0.2 <= edge <= 0.45
