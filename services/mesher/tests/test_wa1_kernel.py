"""Wave A, PR-A1: the OCP geometry kernel foundation (mesh0_mesher/geometry_kernel).

The eight tests of docs/qa-audit/WAVE_A_PLAN.md section 5 (PR-A1), each proving its claim with an invariant:
  1. OCP and gmsh run in one process; versions are reported.
  2. The FastAPI process, and a gmsh-path import, never import OCP.
  3. BREP round trip kernel -> gmsh on every corpus STEP: counts equal, volume and area within 1e-9.
  4. Tag map: gmsh entity k is kernel entity k (size and centre within 1e-9), and a wrong map is refused.
  5. The kernel import path gives the topology of the gmsh import path on every corpus STEP.
  6. Signatures: unchanged by a rigid motion, changed by a mirror and by a 1e-3 scale.
  7. The geometry check flags F01 (self-intersecting) and an open solid, and passes A01 to A06.
  8. Prep Recipe v1: round trip, unknown step kinds rejected, schema version checked.
OCP is imported only inside test functions, through the kernel package, as the product does.
"""
from __future__ import annotations

import json
import math
import re
import subprocess
import sys
from pathlib import Path

import gmsh
import numpy as np
import pytest

from mesh0_mesher.geometry_kernel import KERNEL_API, OCP_DISTRIBUTION, OCP_VERSION, recipe as R
from mesh0_mesher.models import HealingSettings
from mesh0_mesher.remap import geometry_hash
from mesh0_mesher.worker.geometry_io import init_gmsh, kernel_path, load_geometry
from mesh0_mesher.worker.geometry_worker import analyze_topology
from test_pipeline import result_of, run_worker

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]
CORPUS = REPO / "tests" / "corpus"
PACKAGE = ROOT / "mesh0_mesher"
STEPS = sorted(CORPUS.glob("*/*.step"))
CORRUPT = [p for p in STEPS if p.name.startswith("F05_")]
GOOD = [p for p in STEPS if p not in CORRUPT]
A_PARTS = sorted((CORPUS / "A").glob("A0[1-6]_*.step"))
F01 = CORPUS / "F" / "F01_self_intersecting.step"
A06 = CORPUS / "A" / "A06_cantilever_200x20x20.step"
RTOL = 1e-9

pytestmark = pytest.mark.skipif(not F01.exists(), reason="QA corpus not present")


def quiet(*a, **k) -> None:
    pass


@pytest.fixture
def gm():
    """A gmsh session for one test (the kernel hands shapes to the current gmsh model)."""
    init_gmsh(1, 0)
    try:
        yield gmsh
    finally:
        gmsh.finalize()


def rel(a: float, b: float) -> float:
    return abs(a - b) / max(abs(a), abs(b), 1e-300)


def gmsh_shape(tmp_path: Path, name: str, build) -> Path:
    """A BREP file of whatever build(occ) creates in a fresh gmsh model (gmsh is the test's shape factory)."""
    gmsh.model.add(name)
    build(gmsh.model.occ)
    gmsh.model.occ.synchronize()
    path = tmp_path / f"{name}.brep"
    gmsh.write(str(path))
    gmsh.model.remove()
    return path


# ---- 1. one process, versions ---------------------------------------------------------------------------------------
def test_1_ocp_and_gmsh_in_one_process(gm, tmp_path):
    from mesh0_mesher.geometry_kernel import check, handoff, shapes

    v = handoff.versions()
    assert v["ocp"] == ".".join(OCP_VERSION.split(".")[:4]) == "8.0.1.1" and v["occt"] == "8.0.1"
    assert v["gmsh"] == gmsh.__version__ and re.fullmatch(r"\d+\.\d+\.\d+", v["gmsh_occt"])
    assert v["occt"] != v["gmsh_occt"], "two OpenCASCADE builds in one process is the case this test is about"
    assert KERNEL_API == 5 and OCP_DISTRIBUTION == "cadquery-ocp-novtk"

    # gmsh builds a plate with a hole, the kernel reads and checks it, gmsh receives it back and meshes it
    def plate(occ):
        box = occ.addBox(0, 0, 0, 40, 30, 10)
        hole = occ.addCylinder(12, 9, 0, 0, 0, 10, 4)
        occ.cut([(3, box)], [(3, hole)])

    shape = shapes.read_cad(str(gmsh_shape(tmp_path, "plate", plate)))
    exact = 40 * 30 * 10 - math.pi * 4 ** 2 * 10
    assert rel(shapes.mass_properties(shape, 3)["mass"], exact) < 1e-12
    assert check.check_shape(shape)["valid"]
    gmsh.model.add("mesh")
    h = handoff.to_gmsh(shape)
    gmsh.model.occ.synchronize()
    assert h["counts"] == {"bodies": 1, "faces": 7, "edges": 15, "vertices": 10}
    gmsh.option.setNumber("Mesh.MeshSizeMax", 4)
    gmsh.model.mesh.generate(3)
    assert len(gmsh.model.mesh.getElementsByType(4)[0]) > 100


# ---- 2. OCP stays out of the API process and out of the gmsh path --------------------------------------------------
def test_2_api_process_and_gmsh_path_never_import_ocp():
    code = (
        "import sys\n"
        "from fastapi.testclient import TestClient\n"
        "from mesh0_mesher.main import app\n"
        "import mesh0_mesher.geometry_kernel, mesh0_mesher.geometry_kernel.recipe\n"
        "from mesh0_mesher.models import HealingSettings\n"
        "with TestClient(app) as c:\n"
        "    assert c.get('/api/health').json()['status'] == 'ok'\n"
        "    assert c.post('/api/projects', json={'name': 'wa1'}).status_code in (200, 201)\n"
        "assert not [m for m in sys.modules if m == 'OCP' or m.startswith('OCP.')], 'the API process imported OCP'\n"
        # a default (gmsh-path) import in a worker-like process: still no OCP
        "from mesh0_mesher.worker.geometry_io import init_gmsh, load_geometry\n"
        "init_gmsh(1, 0)\n"
        "notes = load_geometry(sys.argv[1], HealingSettings(), log=lambda *a, **k: None, check_geometry=True)\n"
        "assert notes['kernel']['path'] == 'gmsh' and notes['kernel']['requested'] == 'auto', notes['kernel']\n"
        "assert 'ocp' not in notes['kernel'] and notes['kernel']['gmsh'], notes['kernel']\n"
        "assert not [m for m in sys.modules if m == 'OCP' or m.startswith('OCP.')], 'the gmsh path imported OCP'\n"
        "print('clean')\n"
    )
    p = subprocess.run([sys.executable, "-c", code, str(A06)], cwd=ROOT, capture_output=True, text=True,
                       env={**__import__("os").environ, "MESH0_DATA_DIR": str(ROOT / "data-test")})
    assert p.returncode == 0 and p.stdout.strip().endswith("clean"), p.stderr[-3000:]


def test_2_only_the_compat_module_imports_ocp():
    """Static rule: `import OCP` appears in geometry_kernel/_ocp.py and nowhere else in the service; the modules
    that pull _ocp in are imported lazily, never at module level outside the kernel package."""
    pat = re.compile(r"^\s*(import OCP\b|from OCP\b)", re.M)
    offenders = [str(p.relative_to(ROOT)) for p in PACKAGE.rglob("*.py")
                 if pat.search(p.read_text()) and p.name != "_ocp.py"]
    assert offenders == []
    heavy = re.compile(r"^(from \.\.?geometry_kernel(\.\w+)? import|from mesh0_mesher\.geometry_kernel(\.\w+)? import"
                       r"|import mesh0_mesher\.geometry_kernel\.)(.*)$", re.M)
    for p in PACKAGE.rglob("*.py"):
        if p.parent.name == "geometry_kernel":
            continue
        for m in heavy.finditer(p.read_text()):
            assert not re.search(r"\b(_ocp|shapes|signature|check|handoff)\b", m.group(0)), \
                f"{p.relative_to(ROOT)} imports an OCP-backed kernel module at module level: {m.group(0)}"


def test_2_kernel_requested_but_not_installed_is_an_error(monkeypatch):
    import mesh0_mesher.geometry_kernel as gk

    assert gk.ocp_available()
    assert kernel_path(HealingSettings(), ".step") == "gmsh" and kernel_path(HealingSettings(kernel="gmsh"), ".step") == "gmsh"
    assert kernel_path(HealingSettings(kernel="ocp"), ".step") == "ocp"
    assert kernel_path(HealingSettings(kernel="ocp"), ".stl") == "gmsh"   # the kernel reads CAD files only
    assert kernel_path(HealingSettings(kernel="ocp"), ".brep") == "ocp" and kernel_path(HealingSettings(kernel="ocp"), ".iges") == "gmsh"
    monkeypatch.setattr(gk, "ocp_available", lambda: False)
    with pytest.raises(ValueError, match="cadquery-ocp-novtk 8.0.1.1.0 is not installed"):
        kernel_path(HealingSettings(kernel="ocp"), ".step")
    with pytest.raises(Exception):
        HealingSettings(kernel="parasolid")


# ---- 3 + 4. BREP round trip and tag map on every corpus STEP -------------------------------------------------------
@pytest.mark.parametrize("path", GOOD, ids=lambda p: p.stem)
def test_3_4_brep_round_trip_and_tag_map(gm, path):
    from mesh0_mesher.geometry_kernel import handoff, shapes

    shape = shapes.read_cad(str(path))
    gmsh.model.add("h")
    h = handoff.to_gmsh(shape)
    gmsh.model.occ.synchronize()
    # 3: same counts on both sides, same total volume and area
    counts = shapes.counts(shape)
    assert h["counts"] == counts
    assert {"bodies": len(gmsh.model.getEntities(3)), "faces": len(gmsh.model.getEntities(2)),
            "edges": len(gmsh.model.getEntities(1)), "vertices": len(gmsh.model.getEntities(0))} == counts
    g_vol = sum(gmsh.model.occ.getMass(3, t) for _, t in gmsh.model.getEntities(3))
    g_area = sum(gmsh.model.occ.getMass(2, t) for _, t in gmsh.model.getEntities(2))
    assert rel(shapes.mass_properties(shape, 3)["mass"], g_vol) <= RTOL
    assert rel(shapes.mass_properties(shape, 2)["mass"], g_area) <= RTOL
    # 4: gmsh tag k is kernel index k for bodies, faces, edges and vertices, compared entity by entity
    assert h["verified"] == ["body", "face", "edge", "vertex"]
    for kind in ("body", "face", "edge", "vertex"):
        assert h["tags"][kind] == list(range(1, len(h["tags"][kind]) + 1)), kind
    assert h["max_error"]["size"] <= RTOL and h["max_error"]["centre"] <= RTOL
    # ... and independently of handoff's own loop, for the faces: area and centroid from each engine
    diag = math.dist(*np.array(shapes.bbox(shape)).reshape(2, 3))
    for k, face in enumerate(shapes.subshapes(shape, "face"), start=1):
        mp = shapes.mass_properties(face, 2)
        assert rel(mp["mass"], gmsh.model.occ.getMass(2, k)) <= RTOL
        assert math.dist(mp["centroid"], gmsh.model.occ.getCenterOfMass(2, k)) <= RTOL * diag


def test_4_a_wrong_tag_map_is_refused(gm, monkeypatch):
    from mesh0_mesher.geometry_kernel import handoff, shapes

    shape = shapes.read_cad(str(CORPUS / "B" / "B05_selection_fixture.step"))
    real = shapes.subshapes

    def shuffled(s, kind):
        out = real(s, kind)
        return out[::-1] if kind == "face" and len(out) > 6 else out

    monkeypatch.setattr(shapes, "subshapes", shuffled)
    gmsh.model.add("h")
    with pytest.raises(handoff.HandoffError, match="face 1 of the kernel is not gmsh face 1"):
        handoff.to_gmsh(shape)


@pytest.mark.parametrize("path", CORRUPT, ids=lambda p: p.stem)
def test_3_corrupt_step_is_a_clear_error(path):
    from mesh0_mesher.geometry_kernel import shapes

    with pytest.raises(shapes.KernelError, match="No geometry could be read"):
        shapes.read_cad(str(path))


# ---- 5. kernel path == gmsh path -----------------------------------------------------------------------------------
def import_topology(path: Path, **healing) -> tuple[dict, dict]:
    h = HealingSettings(**healing)
    init_gmsh(1, 0)
    try:
        gmsh.model.add("t")
        notes = load_geometry(str(path), h, log=quiet, detect_interfaces=True, check_geometry=True)
        return analyze_topology(path.name, notes["format"], h, notes, str(path)), notes
    finally:
        gmsh.finalize()


def assert_same_topology(a: dict, b: dict) -> None:
    """b (kernel path) describes the geometry of a (gmsh path): same entities under the same tags, same numbers."""
    diag = a["diagonal"]
    for key in ("bodies", "faces", "edges", "vertices", "small_features", "interfaces", "overlaps", "gaps", "fragmented"):
        assert a["stats"][key] == b["stats"][key], key
    assert rel(a["stats"]["volume"], b["stats"]["volume"]) <= RTOL and rel(a["stats"]["area"], b["stats"]["area"]) <= RTOL
    assert rel(a["diagonal"], b["diagonal"]) <= RTOL and a["units"] == b["units"] and a["scale_applied"] == b["scale_applied"]
    for x, y in zip(a["bodies"], b["bodies"]):
        assert (x["tag"], x["face_tags"], x["edge_tags"]) == (y["tag"], y["face_tags"], y["edge_tags"])
        assert rel(x["volume"], y["volume"]) <= RTOL and rel(x["area"], y["area"]) <= RTOL
        assert math.dist(x["centroid"], y["centroid"]) <= RTOL * diag
        scale = max(abs(v) for v in x["inertia"]) or 1.0
        assert max(abs(p - q) for p, q in zip(x["inertia"], y["inertia"])) <= RTOL * scale
    for x, y in zip(a["faces"], b["faces"]):
        assert (x["tag"], x["type"], x["body_tags"], x["edge_tags"]) == (y["tag"], y["type"], y["body_tags"], y["edge_tags"])
        assert rel(x["area"], y["area"]) <= RTOL and math.dist(x["centroid"], y["centroid"]) <= RTOL * diag
    for x, y in zip(a["edges"], b["edges"]):
        assert (x["tag"], x["type"], x["face_tags"], x["vertex_tags"]) == (y["tag"], y["type"], y["face_tags"], y["vertex_tags"])
        assert abs(x["length"] - y["length"]) <= RTOL * diag
    for x, y in zip(a["vertices"], b["vertices"]):
        assert x["tag"] == y["tag"] and math.dist(x["xyz"], y["xyz"]) <= RTOL * diag
    assert [(i["id"], i["kind"], i["face_tags"]) for i in a["interfaces"]] == [(i["id"], i["kind"], i["face_tags"]) for i in b["interfaces"]]
    assert [(s["kind"], s["dim"], s["tag"]) for s in a["small_features"]] == [(s["kind"], s["dim"], s["tag"]) for s in b["small_features"]]


@pytest.mark.parametrize("path", GOOD, ids=lambda p: p.stem)
def test_5_kernel_path_topology_equals_gmsh_path(path):
    via_gmsh, n_gmsh = import_topology(path, kernel="gmsh")
    via_ocp, n_ocp = import_topology(path, kernel="ocp")
    assert via_gmsh["kernel"]["path"] == "gmsh" and "handoff" not in via_gmsh["kernel"]
    k = via_ocp["kernel"]
    assert k["path"] == "ocp" and k["requested"] == "ocp" and k["api"] == KERNEL_API
    assert (k["ocp"], k["occt"], k["gmsh"]) == ("8.0.1.1", "8.0.1", gmsh.__version__) and k["gmsh_occt"]
    assert k["handoff"]["verified"] == ["body", "face", "edge", "vertex"] and k["handoff"]["max_error"]["size"] <= RTOL
    assert "kernel" in n_ocp["stage_seconds"] and "kernel_check" in n_ocp["stage_seconds"]
    assert_same_topology(via_gmsh, via_ocp)
    # nothing differs in the warnings but what the kernel's own check finds
    extra = [w for w in via_ocp["warnings"] if w not in via_gmsh["warnings"]]
    assert all("OCP kernel" in w or "intersects itself" in w for w in extra), extra
    # PR-A2: the kernel path reads the STEP part names (and NS_ tags) that gmsh's importer reads
    assert not any("part names" in w for w in via_ocp["warnings"])
    assert [b["name"] for b in via_ocp["bodies"]] == [b["name"] for b in via_gmsh["bodies"]]
    # (face-level NS_ names are read by the kernel only: test_wa2_assembly_instancing.py)
    assert [s for s in via_ocp["cad_named_selections"] if s["dim"] == 3] == via_gmsh["cad_named_selections"]


@pytest.mark.parametrize("name,healing", [
    ("D/D02_cube_in_inches.step", {"target_unit": "m"}),                      # declared inches, model in metres
    ("D/D03_cube_in_metres.step", {"source_unit": "mm", "scale_factor": 2.5}),  # unit override + extra scale
    ("A/A05_torus_R60_r10.step", {"target_unit": "m"}),                      # scaled analytic surfaces stay analytic
    ("D/D04_open_shell_box.step", {}),                                       # surfaces only, no solid
    ("D/D01_bar_format_parity.brep", {"source_unit": "in"}),                  # unitless BREP read as inches
    ("C/C04_groups_tie_3body.step", {"conformal_assembly": False}),
])
def test_5_kernel_path_units_and_formats(name, healing):
    path = CORPUS / name
    via_gmsh, _ = import_topology(path, kernel="gmsh", **healing)
    via_ocp, _ = import_topology(path, kernel="ocp", **healing)
    assert via_ocp["kernel"]["path"] == "ocp" and via_gmsh["stats"]["faces"] > 0
    assert_same_topology(via_gmsh, via_ocp)


def test_5_iges_stays_with_gmsh_and_says_so(gm):
    """IGES is not routed to the kernel path in Wave A (geometry_io.KERNEL_FORMATS says why). Asking for it is
    answered with a reason and a warning, and the import is today's gmsh import. The kernel itself reads the file and
    the hand-off of the unhealed surfaces is still exact."""
    from mesh0_mesher.geometry_kernel import handoff, shapes

    path = CORPUS / "D" / "D01_bar_format_parity.iges"
    shape = shapes.read_cad(str(path))
    assert shapes.counts(shape)["faces"] == 7 and shapes.counts(shape)["bodies"] == 0
    gmsh.model.add("iges")
    assert handoff.to_gmsh(shape)["max_error"]["size"] <= RTOL
    gmsh.finalize()
    try:
        via_gmsh, _ = import_topology(path, kernel="gmsh")
        asked, _ = import_topology(path, kernel="ocp")
    finally:
        init_gmsh(1, 0)   # the fixture finalizes
    assert asked["kernel"]["path"] == "gmsh" and "IGES" in asked["kernel"]["reason"]
    assert [w for w in asked["warnings"] if w not in via_gmsh["warnings"]] == [
        "The OCP kernel was requested, but IGES files are read by gmsh's importer; the OCP kernel path takes STEP and BREP files."]
    assert asked["stats"]["bodies"] == via_gmsh["stats"]["bodies"] == 1
    assert_same_topology(via_gmsh, asked)


def test_5_mesh_file_with_kernel_ocp_is_read_by_gmsh_and_says_so():
    topo, _ = import_topology(CORPUS / "D" / "D01_bar_format_parity.stl", kernel="ocp")
    assert topo["kernel"]["path"] == "gmsh" and topo["kernel"]["requested"] == "ocp"
    assert "mesh file" in topo["kernel"]["reason"] and topo["stats"]["bodies"] == 1


def test_5_geometry_and_mesh_jobs_on_the_kernel_path(tmp_path):
    """The real workers with healing.kernel = "ocp": the geometry job reports the kernel, its stdout stays JSON lines
    (OpenCASCADE's own messages are silenced), and the mesh job fills the body exactly (planar part, linear tets:
    the tet volumes add up to 200 x 20 x 20)."""
    job = tmp_path / "g"
    ev = run_worker("mesh0_mesher.worker.geometry_worker", job, {"source_path": str(F01), "filename": F01.name,
                                                               "healing": {"kernel": "ocp"}, "out_dir": str(job / "out")})
    topo = json.loads((job / "out" / "topology.json").read_text())
    assert topo["kernel"]["path"] == "ocp" and topo["kernel"]["check"]["valid"] is False
    assert any("Body 1 of the file intersects itself" in w for w in topo["warnings"])
    assert {"kernel", "kernel_check", "import"} <= set(result_of(ev)["stage_seconds"])
    raw = subprocess.run([sys.executable, "-m", "mesh0_mesher.worker.geometry_worker", str(job)], cwd=ROOT,
                         capture_output=True, text=True)
    assert raw.returncode == 0 and all(line.startswith("{") for line in raw.stdout.splitlines() if line.strip()), raw.stdout[-800:]

    mjob = tmp_path / "m"
    settings = {"global_settings": {"element_order": 1, "fineness": 0.3}, "healing": {"kernel": "ocp"}}
    ev = run_worker("mesh0_mesher.worker.mesh_worker", mjob, {"source_path": str(A06), "filename": A06.name, "settings": settings,
                                                             "out_dir": str(mjob / "out"), "mode": "mesh", "mesh_name": "t"})
    assert set(result_of(ev)["summary"]["element_counts"]) == {"C3D4"}
    nodes, volume, section = {}, 0.0, None
    for line in (mjob / "out" / "mesh.inp").read_text().splitlines():
        if line.startswith("*"):
            section = "node" if line.upper().startswith("*NODE") else ("tet" if "TYPE=C3D4" in line.upper() else None)
            continue
        vals = [v for v in line.split(",") if v.strip()]
        if section == "node":
            nodes[int(vals[0])] = np.array([float(v) for v in vals[1:4]])
        elif section == "tet":
            a, b, c, d = (nodes[int(v)] for v in vals[1:5])
            volume += abs(np.dot(b - a, np.cross(c - a, d - a))) / 6.0
    assert rel(volume, 200 * 20 * 20) < 1e-9


def test_5_geometry_hash_is_unchanged_for_the_default_kernel():
    """Projects imported before the setting existed keep their geometry hash (kernel "auto" is not hashed); choosing a
    kernel explicitly is a different import."""
    old = HealingSettings().model_dump()
    del old["kernel"]
    assert geometry_hash(b"step", HealingSettings().model_dump()) == geometry_hash(b"step", old)
    assert geometry_hash(b"step", HealingSettings(kernel="ocp").model_dump()) != geometry_hash(b"step", old)
    assert geometry_hash(b"step", HealingSettings(kernel="gmsh").model_dump()) != geometry_hash(b"step", old)


# ---- 6. signatures -------------------------------------------------------------------------------------------------
def handed_part(occ, sx: float = 1.0, scale: float = 1.0) -> int:
    """An L bracket with an off-centre boss and hole: no mirror plane, so it differs from its mirror image.
    sx = -1 builds the mirror image (x -> -x) and scale a scaled copy, both by construction, so every surface stays
    analytic and volumes stay exact (gmsh's occ.mirror and occ.dilate turn the faces into B-splines)."""
    k = scale
    base = occ.addBox(0, 0, 0, sx * 60 * k, 40 * k, 8 * k)
    wall = occ.addBox(0, 0, 8 * k, sx * 10 * k, 40 * k, 30 * k)
    boss = occ.addCylinder(sx * 42 * k, 11 * k, 8 * k, 0, 0, 14 * k, 6 * k)
    hole = occ.addCylinder(sx * 25 * k, 30 * k, 0, 0, 0, 8 * k, 4 * k)
    out, _ = occ.fuse([(3, base)], [(3, wall), (3, boss)])
    out, _ = occ.cut(out, [(3, hole)])
    return out[0][1]


def test_6_signatures_rigid_motion_mirror_scale(gm, tmp_path):
    from mesh0_mesher.geometry_kernel import shapes, signature

    axis, angle, shift = np.array([1.0, 2.0, -0.5]), 0.83, np.array([15.0, -40.0, 7.0])
    axis /= np.linalg.norm(axis)

    def moved(occ):
        t = handed_part(occ)
        occ.rotate([(3, t)], 0, 0, 0, *axis, angle)
        occ.translate([(3, t)], *shift)

    def mirrored(occ):
        handed_part(occ, sx=-1.0)

    def scaled(occ):
        handed_part(occ, scale=1.001)

    s0, s1, s2, s3 = (shapes.read_cad(str(gmsh_shape(tmp_path, n, b)))
                      for n, b in (("part", handed_part), ("moved", moved), ("mirrored", mirrored), ("scaled", scaled)))
    b0, b1, b2, b3 = (signature.body_signatures(s)[0] for s in (s0, s1, s2, s3))

    # rigid motion: same key, same invariants; the position-dependent part moves with the body
    assert b1["shape_key"] == b0["shape_key"] and signature.same_shape(b0, b1)
    assert abs(b0["chirality"]) > 0.01 and abs(b1["chirality"] - b0["chirality"]) < 1e-6
    k = np.array([[0, -axis[2], axis[1]], [axis[2], 0, -axis[0]], [-axis[1], axis[0], 0]])
    rot = np.eye(3) + math.sin(angle) * k + (1 - math.cos(angle)) * (k @ k)
    assert np.allclose(rot @ np.array(b0["centroid"]) + shift, b1["centroid"], atol=1e-9)
    f0, f1 = signature.face_signatures(s0), signature.face_signatures(s1)
    assert len(f0) == len(f1) == b0["faces"]
    for a in f0:
        c, n = rot @ np.array(a["centroid"]) + shift, rot @ np.array(a["normal"])
        twin = [b for b in f1 if np.allclose(b["centroid"], c, atol=1e-8)]
        assert len(twin) == 1, a
        b = twin[0]
        assert b["type"] == a["type"] and rel(a["size"], b["size"]) < 1e-9 and b["adjacency"] == a["adjacency"]
        assert np.allclose(b["normal"], n, atol=1e-8) and b["edges"] == a["edges"]
    e0, e1 = signature.edge_signatures(s0), signature.edge_signatures(s1)
    assert sorted((e["type"], round(e["size"], 7), e["adjacency"]) for e in e0) == sorted((e["type"], round(e["size"], 7), e["adjacency"]) for e in e1)

    # mirror: volume, area, moments and counts are the same, and still the signature changes (chirality flips)
    assert rel(b0["size"], b2["size"]) < 1e-9 and rel(b0["area"], b2["area"]) < 1e-9 and (b0["faces"], b0["edges"]) == (b2["faces"], b2["edges"])
    assert np.allclose(b0["moments"], b2["moments"], rtol=1e-9)
    assert abs(b2["chirality"] + b0["chirality"]) < 1e-6
    assert b2["shape_key"] != b0["shape_key"] and not signature.same_shape(b0, b2)

    # 1e-3 scale: a different part
    assert b3["shape_key"] != b0["shape_key"] and not signature.same_shape(b0, b3)
    assert rel(b3["size"], b0["size"] * 1.001 ** 3) < 1e-9

    # a part with a mirror plane has no handedness: its mirror image is the same shape
    def sym(occ):
        occ.cut([(3, occ.addBox(0, 0, 0, 30, 20, 10))], [(3, occ.addCylinder(15, 10, 0, 0, 0, 10, 3))])

    def sym_mirrored(occ):   # the same plate built towards -z
        occ.cut([(3, occ.addBox(0, 0, 0, 30, 20, -10))], [(3, occ.addCylinder(15, 10, 0, 0, 0, -10, 3))])

    a, b = (signature.body_signatures(shapes.read_cad(str(gmsh_shape(tmp_path, n, f))))[0] for n, f in (("sym", sym), ("symm", sym_mirrored)))
    assert a["chirality"] == b["chirality"] == 0.0 and a["shape_key"] == b["shape_key"]


@pytest.mark.parametrize("path", A_PARTS + [CORPUS / "B" / "B05_selection_fixture.step", CORPUS / "F" / "F03_perforated_block_100.step"],
                         ids=lambda p: p.stem)
def test_6_mean_normals_of_a_closed_body_cancel(path):
    """Divergence theorem: the outward normals of a closed surface integrate to zero, so sum(area * mean normal)
    over the faces of a solid vanishes. It only does when every face's orientation and boundary are handled right."""
    from mesh0_mesher.geometry_kernel import shapes, signature

    shape = shapes.read_cad(str(path))
    sigs = signature.face_signatures(shape)
    total = sum(s["size"] for s in sigs)
    assert np.linalg.norm(sum(s["size"] * np.array(s["normal"]) for s in sigs)) <= 1e-9 * total
    assert all(np.linalg.norm(s["normal"]) <= 1 + 1e-9 for s in sigs)
    centre = np.array(shapes.mass_properties(shape, 3)["centroid"])
    for s in sigs:
        if s["type"] == "Plane":   # a plane's mean normal is its unit normal, pointing out of the body
            assert abs(np.linalg.norm(s["normal"]) - 1) < 1e-9
            if path.stem.startswith("A0"):
                assert np.dot(s["normal"], np.array(s["centroid"]) - centre) > 0


# ---- 7. geometry check ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize("path", A_PARTS, ids=lambda p: p.stem)
def test_7_check_passes_clean_parts(path):
    from mesh0_mesher.geometry_kernel import check, shapes

    report = check.check_shape(shapes.read_cad(str(path)))
    assert report["valid"] and report["invalid"] == [] and report["bodies"] == report["checked"] == 1
    assert report["self_intersection_checked"] == 1 and report["self_intersection_skipped"] == 0
    assert check.check_warnings(report) == []


def test_7_check_flags_f01_and_an_open_solid(gm, tmp_path):
    from mesh0_mesher.geometry_kernel import check, shapes

    # F01: two side faces pass through the bottom face. Well-formed B-Rep, so BRepCheck alone passes it; the
    # self-interference check is what flags it.
    report = check.check_shape(shapes.read_cad(str(F01)))
    assert report["valid"] is False and len(report["invalid"]) == 1
    bad = report["invalid"][0]
    assert bad["index"] == 1 and bad["brepcheck"] is True and bad["self_intersecting"] is True
    assert bad["self_intersecting_faces"] and all(1 <= f <= 19 for f in bad["self_intersecting_faces"])
    assert check.check_warnings(report) == ["Body 1 of the file intersects itself. Meshing it may fail or give a wrong volume."]
    # without the self-interference pass the report says "not checked", not "clean"
    quick = check.check_shape(shapes.read_cad(str(F01)), self_intersection=False)
    assert quick["valid"] and quick["self_intersection_checked"] == 0
    # out of budget: counted as skipped and named in a warning
    skipped = check.check_shape(shapes.read_cad(str(F01)), budget_s=-1.0)
    assert skipped["self_intersection_skipped"] == 1 and "not known to be clean" in check.check_warnings(skipped)[0]

    # a "solid" whose shell misses a face: BRepCheck proper
    def open_box(occ):
        box = occ.addBox(0, 0, 0, 10, 10, 10)
        occ.synchronize()
        faces = [t for _, t in gmsh.model.getEntities(2)]
        occ.remove([(3, box)])
        occ.remove([(2, faces[-1])])
        occ.addVolume([occ.addSurfaceLoop(faces[:-1])])

    report = check.check_shape(shapes.read_cad(str(gmsh_shape(tmp_path, "open", open_box))))
    assert report["valid"] is False and report["invalid"][0]["brepcheck"] is False
    assert "BRepCheck_NotClosed" in report["invalid"][0]["problems"]["shells"]
    assert "fails OpenCASCADE's validity check" in check.check_warnings(report)[0]

    # two valid bodies that touch are not a defect of either body
    assert check.check_shape(shapes.read_cad(str(CORPUS / "C" / "C01_stack_touching.step")))["valid"]


# ---- 8. Prep Recipe v1 ---------------------------------------------------------------------------------------------
def test_8_recipe_round_trip_and_rejections(gm):
    from mesh0_mesher.geometry_kernel import shapes, signature

    shape = shapes.read_cad(str(CORPUS / "B" / "B03_block_tiny_fillet_chamfer.step"))
    faces = [R.Signature.from_kernel(s, tag=s["index"]) for s in signature.face_signatures(shape, [1, 2, 3])]
    edge = R.Signature.from_kernel(signature.edge_signatures(shape, [4])[0])
    body = R.Signature.from_kernel(signature.body_signatures(shape)[0], tag=1)
    assert body.shape_key and faces[0].adjacency and faces[0].normal is not None and edge.tag is None
    recipe = R.PrepRecipe(steps=[
        R.SplitStep(id="op_1", body=body, point=[1, 2, 3], normal=[0, 0, 1]),
        R.DefeatureStep(id="df_1", feature="fillets", max_size=0.5, bodies=[body]),
        R.DefeatureStep(id="df_2", feature="faces", faces=faces[:2], engine="ocp",
                        outcome=R.StepOutcome(status="partly_applied", engine="ocp", message="1 of 2 faces removed",
                                              numbers={"faces_removed": 1, "volume_delta_percent": 0.004}, unresolved=[faces[1]])),
        R.MergeFacesStep(id="vt_1", groups=[faces[1:3]], max_width=0.01),
        R.CollapseEdgesStep(id="ce_1", edges=[edge], max_length=0.002),
        R.InstancingStep(id="in_1", unique=[body]),
    ])
    data = R.dump_recipe(recipe)
    assert data["schema"] == "mesh0.prep-recipe" and data["version"] == 1
    assert [s["kind"] for s in data["steps"]] == ["split", "defeature", "defeature", "merge_faces", "collapse_edges", "instancing"]
    text = json.dumps(data)
    assert R.parse_recipe(data) == recipe and R.parse_recipe(text) == recipe and R.parse_recipe(text.encode()) == recipe
    assert R.dump_recipe(R.parse_recipe(text)) == data
    assert R.parse_recipe({"schema": "mesh0.prep-recipe", "version": 1}).steps == []
    assert set(R.STEP_KINDS) == {s["properties"]["kind"]["const"] for s in R.recipe_json_schema()["$defs"].values() if "kind" in s.get("properties", {}) and "const" in s["properties"]["kind"]}

    def rejected(change: dict, match: str) -> None:
        with pytest.raises(R.RecipeError, match=match):
            R.parse_recipe({**data, **change})

    rejected({"version": 2}, "version 2 cannot be read.*newer mesh0")
    rejected({"version": 0}, "version 0 cannot be read")
    rejected({"version": "1"}, "version '1' cannot be read")
    rejected({"schema": "something.else"}, "Not a Prep Recipe")
    rejected({"steps": [{"kind": "rewrap", "id": "w_1"}]}, "unknown kind 'rewrap'")
    rejected({"steps": [{"id": "x"}]}, "unknown kind None")
    rejected({"steps": [{"kind": "defeature", "id": "d", "radius": 1.0}]}, "steps.0.defeature.radius")
    rejected({"steps": [data["steps"][1], data["steps"][1]]}, "used twice")
    rejected({"steps": [{**data["steps"][0], "body": {**data["steps"][0]["body"], "centroid": [0, 0]}}]}, "needs 3 numbers")
    rejected({"steps": [{**data["steps"][0], "body": {**data["steps"][0]["body"], "tag": 0}}]}, "body.tag")
    rejected({"comment": "free text"}, "Invalid Prep Recipe at comment")
    with pytest.raises(R.RecipeError, match="not valid JSON"):
        R.parse_recipe("{not json")
    with pytest.raises(R.RecipeError, match="JSON object"):
        R.parse_recipe([1, 2, 3])
