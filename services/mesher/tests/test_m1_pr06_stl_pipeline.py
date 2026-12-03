"""PR-06 (F-16, F-40, F-8, F-38, F-39, F-17): the STL pipeline.

Closure is checked on the input triangles before a volume is made (a leaky STL gets a "not closed" warning and no
hang); mass properties come from the closed triangle shell; the display shows the input triangles; curvature sizing is
off for mesh sources; faces are classified in our own code (mesh_shell), so the topology does not depend on gmsh."""
from __future__ import annotations

import json
import math
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import gmsh
import pytest

from mesh0_mesher.models import GlobalMeshSettings, HealingSettings
from mesh0_mesher.worker.geometry_io import init_gmsh, load_geometry
from mesh0_mesher.worker.mesh_shell import build_shell, closure_warning, mass_properties
from mesh0_mesher.worker.sizing import apply_global

ROOT = Path(__file__).resolve().parents[3]
MESHER = Path(__file__).resolve().parents[1]
D = ROOT / "tests/corpus/D"
D01 = D / "D01_bar_format_parity.stl"
D05_CLOSED = D / "D05_stl_sphere_and_leaky.closed.stl"
D05_LEAKY = D / "D05_stl_sphere_and_leaky.leaky.stl"
MANIFEST = json.loads((ROOT / "tests/corpus/manifest.json").read_text())


def _truth(gid: str) -> dict:
    return next(e for e in MANIFEST["geometries"] if e["id"] == gid)["truth"]


CUBE_NODES = [0, 0, 0, 1, 0, 0, 1, 1, 0, 0, 1, 0, 0, 0, 1, 1, 0, 1, 1, 1, 1, 0, 1, 1]
# 12 outward triangles of the unit cube
CUBE_TRIS = [0, 2, 1, 0, 3, 2, 4, 5, 6, 4, 6, 7, 0, 1, 5, 0, 5, 4, 1, 2, 6, 1, 6, 5, 2, 3, 7, 2, 7, 6, 3, 0, 4, 3, 4, 7]


def _scaled_cube(s: float, off: float) -> list[float]:
    return [off + s * c for c in CUBE_NODES]


def test_cube_is_closed_with_cad_topology_and_exact_mass():
    sh = build_shell([float(c) for c in CUBE_NODES], CUBE_TRIS)
    assert sh["closed"] and closure_warning(sh["stats"]) is None
    assert (len(sh["faces"]), len(sh["curves"]), len(sh["points"])) == (6, 12, 8)
    b = sh["bodies"][0]
    assert b["volume"] == pytest.approx(1.0) and b["area"] == pytest.approx(6.0)
    assert b["centroid"] == pytest.approx([0.5, 0.5, 0.5])
    assert b["inertia"] == pytest.approx([1 / 6, 0, 0, 0, 1 / 6, 0, 0, 0, 1 / 6], abs=1e-12)
    assert sorted(sh["curve_length"].values()) == pytest.approx([1.0] * 12)


def test_reversed_and_mixed_orientation_still_gives_positive_volume():
    flipped = [v for k in range(0, len(CUBE_TRIS), 3) for v in (CUBE_TRIS[k], CUBE_TRIS[k + 2], CUBE_TRIS[k + 1])]
    mixed = CUBE_TRIS[:18] + flipped[18:]
    for tris in (flipped, mixed):
        sh = build_shell([float(c) for c in CUBE_NODES], tris)
        assert sh["closed"] and sh["bodies"][0]["volume"] == pytest.approx(1.0)


def test_cube_with_a_missing_triangle_is_not_closed():
    sh = build_shell([float(c) for c in CUBE_NODES], CUBE_TRIS[3:])
    assert not sh["closed"] and sh["bodies"] == []
    assert sh["stats"]["free_edges"] == 3
    w = closure_warning(sh["stats"])
    assert w is not None and "not closed" in w and "3 free edges" in w


def test_cavity_is_subtracted():
    outer = _scaled_cube(10.0, 0.0)
    inner = _scaled_cube(2.0, 4.0)
    tris = CUBE_TRIS + [v + 8 for v in CUBE_TRIS]
    sh = build_shell([float(c) for c in outer + inner], tris)
    assert len(sh["bodies"]) == 1
    b = sh["bodies"][0]
    assert b["volume"] == pytest.approx(1000 - 8)
    assert b["area"] == pytest.approx(600 + 24)
    assert len(b["shells"]) == 2
    i_solid = 1000 * (100 + 100) / 12 - 8 * (4 + 4) / 12
    assert b["inertia"][0] == pytest.approx(i_solid)


def test_two_separate_cubes_are_two_bodies():
    tris = CUBE_TRIS + [v + 8 for v in CUBE_TRIS]
    sh = build_shell([float(c) for c in _scaled_cube(1.0, 0.0) + _scaled_cube(1.0, 5.0)], tris)
    assert [b["volume"] for b in sh["bodies"]] == pytest.approx([1.0, 1.0])


def test_mass_properties_match_occ_on_a_rotated_box(tmp_path):
    """Sign convention of the inertia tensor (off-diagonals) agrees with OCC's getMatrixOfInertia."""
    init_gmsh(1, 0)
    try:
        gmsh.model.add("box")
        b = gmsh.model.occ.addBox(3, -2, 1, 4, 2, 7)
        gmsh.model.occ.rotate([(3, b)], 0, 0, 0, 1, 1, 0.3, 0.7)
        gmsh.model.occ.synchronize()
        occ_v = gmsh.model.occ.getMass(3, b)
        occ_c = gmsh.model.occ.getCenterOfMass(3, b)
        occ_i = gmsh.model.occ.getMatrixOfInertia(3, b)
        gmsh.option.setNumber("Mesh.MeshSizeMax", 1.0)
        gmsh.model.mesh.generate(2)
        tags, xyz, _ = gmsh.model.mesh.getNodes()
        pos = {int(t): i for i, t in enumerate(tags)}
        _, _, en = gmsh.model.mesh.getElements(2)
        tris = [pos[int(x)] for x in en[0]]
    finally:
        gmsh.finalize()
    sh = build_shell([float(v) for v in xyz], tris)
    p = sh["bodies"][0]
    assert p["volume"] == pytest.approx(occ_v, rel=1e-9)
    assert p["centroid"] == pytest.approx(list(occ_c), rel=1e-9, abs=1e-9)
    assert p["inertia"] == pytest.approx(list(occ_i), rel=1e-7, abs=1e-6 * max(abs(v) for v in occ_i))
    assert mass_properties([])["volume"] == 0.0


def _load(path: Path) -> tuple[dict, list[int]]:
    init_gmsh(1, 0)
    try:
        gmsh.model.add("stl")
        notes = load_geometry(str(path), HealingSettings(), log=lambda *a, **k: None)
        counts = [len(gmsh.model.getEntities(d)) for d in range(4)]
    finally:
        gmsh.finalize()
    return notes, counts


def test_d05_leaky_gets_not_closed_warning_and_no_volume():
    t0 = time.time()
    notes, counts = _load(D05_LEAKY)
    assert time.time() - t0 < 20
    assert counts[3] == 0
    assert any("not closed" in w and "3 free edges" in w for w in notes["warnings"]), notes["warnings"]
    assert notes["mesh_shell"]["closed"] is False


def test_d05_closed_volume_within_one_percent():
    notes, counts = _load(D05_CLOSED)
    assert counts[3] == 1
    truth = _truth("D05")
    b = notes["mesh_shell"]["bodies"][1]
    assert abs(b["volume"] - truth["volume"]) / truth["volume"] < 0.01
    # exact volume of the written triangles
    assert b["volume"] == pytest.approx(truth["stl"]["closed"]["triangle_volume"], rel=1e-9)
    assert b["area"] == pytest.approx(truth["stl"]["closed"]["triangle_area"], rel=1e-9)
    assert not any("not closed" in w for w in notes["warnings"])


def test_d01_topology_is_our_classification():
    notes, counts = _load(D01)
    assert counts == [35, 59, 24, 1]
    assert notes["classified_faces"] == 24


def _worker(module: str, payload: dict, timeout: float) -> tuple[list[dict], Path]:
    d = Path(tempfile.mkdtemp())
    (d / "input.json").write_text(json.dumps({**payload, "out_dir": str(d / "out")}))
    r = subprocess.run([sys.executable, "-m", f"mesh0_mesher.worker.{module}", str(d)], cwd=MESHER, capture_output=True,
                       text=True, timeout=timeout)
    events = [json.loads(line) for line in r.stdout.splitlines() if line.startswith("{")]
    assert r.returncode == 0, [e for e in events if e.get("event") == "error"]
    return events, d / "out"


def test_display_uses_the_input_triangles():
    events, out = _worker("geometry_worker", {"source_path": str(D01), "filename": D01.name, "healing": {}}, 60)
    res = next(e for e in events if e.get("event") == "result")
    assert res["triangles"] == 24022  # the STL's facets, not a re-mesh (320 k before, F-38)
    topo = json.loads((out / "topology.json").read_text())
    b = topo["bodies"][0]
    assert b["volume"] == pytest.approx(_truth("D01")["stl"]["triangle_volume"], rel=1e-9)
    assert b["centroid"] == pytest.approx([100, 10, 10], abs=1e-4)
    assert sum(f["area"] for f in topo["faces"]) == pytest.approx(b["area"])
    assert all(e["length"] > 0 for e in topo["edges"])


def test_curvature_sizing_is_off_for_mesh_sources():
    init_gmsh(1, 0)
    try:
        gs = GlobalMeshSettings()
        assert gs.capture_curvature
        apply_global(gs, 100.0, True)
        assert gmsh.option.getNumber("Mesh.MeshSizeFromCurvature") > 0
        apply_global(gs, 100.0, True, mesh_source=True)
        assert gmsh.option.getNumber("Mesh.MeshSizeFromCurvature") == 0
    finally:
        gmsh.finalize()


@pytest.mark.parametrize("path", [D01, D05_CLOSED], ids=["D01", "D05"])
def test_stl_meshes_within_budget(path):
    t0 = time.time()
    events, out = _worker("mesh_worker", {"source_path": str(path), "filename": path.name, "mode": "mesh",
                                          "settings": {"global_settings": {"threads": 1}}}, 120)
    summary = next(e for e in events if e.get("event") == "result")["summary"]
    assert time.time() - t0 < 60
    assert summary["num_elements"] > 1000
    assert (out / "mesh.inp").exists()


def test_leaky_stl_mesh_job_ends_cleanly():
    """No volume: the mesh job makes a surface mesh (or fails with a message), never hangs."""
    d = Path(tempfile.mkdtemp())
    (d / "input.json").write_text(json.dumps({"source_path": str(D05_LEAKY), "filename": D05_LEAKY.name, "mode": "mesh",
                                              "out_dir": str(d / "out"), "settings": {"global_settings": {"threads": 1}}}))
    r = subprocess.run([sys.executable, "-m", "mesh0_mesher.worker.mesh_worker", str(d)], cwd=MESHER, capture_output=True,
                       text=True, timeout=120)
    events = [json.loads(line) for line in r.stdout.splitlines() if line.startswith("{")]
    assert any(e.get("event") in ("result", "error") for e in events)
    assert math.isfinite(len(events))
