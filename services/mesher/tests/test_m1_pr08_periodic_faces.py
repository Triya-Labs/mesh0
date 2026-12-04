"""PR-08 (F-4): a sphere (and any periodic face with degenerated pole edges) imports and meshes with default healing.
Healing that would remove the pole edges leaves those bodies unhealed (with a warning); the display tessellation skips
a face gmsh cannot mesh instead of failing the import."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

import gmsh
import numpy as np
import pytest

from mesh0_mesher.models import HealingSettings
from mesh0_mesher.worker.geometry_io import degenerate_curves, init_gmsh, load_geometry, lost_poles
from mesh0_mesher.worker.geometry_worker import tessellate, tessellation_warning

ROOT = Path(__file__).resolve().parents[3]
A03 = ROOT / "tests/corpus/A/A03_sphere_r50.step"
MESHER = Path(__file__).resolve().parents[1]
SPHERE_V = 4 / 3 * np.pi * 50 ** 3
SPHERE_I = 2 / 5 * SPHERE_V * 50 ** 2  # unit density, about the centre


def _events(stdout: str) -> list[dict]:
    out = []
    for line in stdout.splitlines():
        if line.startswith("{"):
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    return out


def _geometry(path: Path, healing: dict | None = None) -> tuple[subprocess.CompletedProcess, dict | None]:
    d = Path(tempfile.mkdtemp())
    (d / "input.json").write_text(json.dumps({"source_path": str(path), "filename": path.name, "out_dir": str(d),
                                              "healing": healing or {}}))
    r = subprocess.run([sys.executable, "-m", "mesh0_mesher.worker.geometry_worker", str(d)], cwd=MESHER,
                       capture_output=True, text=True, timeout=300)
    topo = json.loads((d / "topology.json").read_text()) if (d / "topology.json").exists() else None
    return r, topo


def _multi_body_step(path: Path) -> None:
    """Box, sphere, cone (apex = degenerated edge), box."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        o = gmsh.model.occ
        o.addBox(30, 0, 0, 10, 10, 10)
        o.addSphere(0, 0, 0, 10)
        o.addCone(60, 0, 0, 0, 0, 10, 5, 0)
        o.addBox(80, 0, 0, 10, 10, 10)
        o.synchronize()
        gmsh.write(str(path))
    finally:
        gmsh.finalize()


@pytest.fixture
def model():
    init_gmsh(threads=1)
    gmsh.model.add("t")
    yield
    gmsh.finalize()


@pytest.mark.skipif(not A03.exists(), reason="QA corpus not present")
def test_a03_imports_with_default_healing():
    r, topo = _geometry(A03)
    assert r.returncode == 0, r.stdout + r.stderr
    assert topo["stats"]["bodies"] == 1 and topo["stats"]["faces"] == 1
    assert topo["stats"]["edges"] == 3  # seam + both pole edges survive
    body = topo["bodies"][0]
    assert abs(body["volume"] - SPHERE_V) / SPHERE_V < 1e-6
    inertia = np.asarray(body["inertia"]).reshape(3, 3)
    assert np.allclose(np.diag(inertia), SPHERE_I, rtol=1e-6)
    assert np.allclose(inertia - np.diag(np.diag(inertia)), 0, atol=1e-6 * SPHERE_I)
    assert any(w.startswith("Healing left body 1 unhealed") for w in topo["warnings"]), topo["warnings"]
    assert not any("could not be tessellated" in w for w in topo["warnings"])
    done = [e for e in _events(r.stdout) if e.get("event") == "result"]
    assert done and done[0]["triangles"] > 0


@pytest.mark.skipif(not A03.exists(), reason="QA corpus not present")
def test_a03_healing_off_is_unchanged():
    r, topo = _geometry(A03, {"enabled": False})
    assert r.returncode == 0, r.stdout + r.stderr
    assert topo["stats"]["edges"] == 3
    assert not any("unhealed" in w for w in topo["warnings"])


@pytest.mark.skipif(not A03.exists(), reason="QA corpus not present")
@pytest.mark.parametrize("order", [1, 2])
def test_a03_meshes(tmp_path, order):
    payload = {"source_path": str(A03), "filename": A03.name, "out_dir": str(tmp_path / "out"), "mode": "mesh",
               "settings": {"global_settings": {"element_order": order, "threads": 1}}}
    (tmp_path / "input.json").write_text(json.dumps(payload))
    p = subprocess.run([sys.executable, "-m", "mesh0_mesher.worker.mesh_worker", str(tmp_path)], cwd=MESHER,
                       capture_output=True, text=True, timeout=600)
    assert p.returncode == 0, p.stdout[-3000:] + p.stderr[-3000:]
    deck = (tmp_path / "out" / "mesh.inp").read_text()
    assert ("C3D10" if order == 2 else "C3D4") in deck


def test_poles_kept_only_for_their_bodies(tmp_path):
    src = tmp_path / "multi.step"
    _multi_body_step(src)
    init_gmsh(threads=1)
    try:
        _check_multi_body(src)
    finally:
        gmsh.finalize()


def _check_multi_body(src: Path) -> None:
    gmsh.model.add("t")
    logs: list[str] = []
    notes = load_geometry(str(src), HealingSettings(), log=lambda t, *a: logs.append(t))
    assert [t for _, t in gmsh.model.getEntities(3)] == [1, 2, 3, 4]
    # the sphere (2) and the cone (3) keep their degenerated edges; nothing is left free by the partial heal
    assert degenerate_curves(3) == {2: 2, 3: 1}
    for dim in (0, 1, 2):
        assert all(len(gmsh.model.getAdjacencies(dim, t)[0]) for _, t in gmsh.model.getEntities(dim))
    assert [len(gmsh.model.getEntities(d)) for d in range(4)] == [20, 30, 15, 4]
    assert any(w.startswith("Healing left bodies 2, 3 unhealed") for w in notes["warnings"])
    assert any("bodies 2, 3; kept them unhealed" in t for t in logs)
    assert abs(gmsh.model.occ.getMass(3, 2) - 4 / 3 * np.pi * 1000) < 1e-6
    gmsh.model.mesh.generate(3)
    for _, v in gmsh.model.getEntities(3):
        assert len(gmsh.model.mesh.getElements(3, v)[1]) > 0


def test_lost_poles(model):
    o = gmsh.model.occ
    o.addSphere(0, 0, 0, 10)
    o.addBox(30, 0, 0, 10, 10, 10)
    o.synchronize()
    before = degenerate_curves(3)
    assert before == {1: 2}
    assert lost_poles(3, before) == []
    o.healShapes([], 1e-8, True, True, True, False, False)
    o.synchronize()
    assert lost_poles(3, before) == [1]
    assert lost_poles(3, {}) == []


def test_tessellation_skips_a_face_it_cannot_mesh(model):
    o = gmsh.model.occ
    o.addSphere(0, 0, 0, 10)
    o.addBox(30, 0, 0, 10, 10, 10)
    o.addSphere(60, 0, 0, 5)
    o.synchronize()
    o.healShapes([], 1e-8, True, True, True, False, False)  # removes both spheres' pole edges
    o.synchronize()
    warnings: list[str] = []
    buffers, meta = tessellate(80.0, warnings)
    assert [f["tag"] for f in meta["faces"]] == [2, 3, 4, 5, 6, 7]
    assert meta["triangles"] > 0 and buffers["indices"].size == meta["triangles"] * 3
    assert warnings == [tessellation_warning([1, 8], ["Impossible to mesh periodic surface 1"])]
    assert gmsh.option.getNumber("Mesh.MeshOnlyVisible") == 0
    assert all(gmsh.model.getVisibility(2, t) for _, t in gmsh.model.getEntities(2))


def test_tessellation_warning_text():
    assert tessellation_warning([4], []) == ("Face 4 could not be tessellated for display and is not drawn. "
                                             "Meshing it will probably fail too.")
    assert tessellation_warning([1, 8], ["boom"]) == ("Faces 1, 8 could not be tessellated for display and are not "
                                                      "drawn (gmsh: boom). Meshing them will probably fail too.")
