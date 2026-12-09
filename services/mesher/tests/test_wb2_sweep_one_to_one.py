"""Wave B, PR-B2: one-to-one swept hexahedra in the product (worker/quad_source.py, worker/hex_sweep.py).

The thirteen tests of docs/qa-audit/WAVE_B_PLAN.md section 5 (PR-B2). Each claim is checked against something the
sweeper did not compute: the deck read back by the audit oracles (tests/agentic/oracles), gmsh as a calculator on the
written .msh, the OCP kernel's distance to the CAD face, CalculiX, or the part's construction.
  1. A06, A01, D01 come out 100 % hexahedra through the job manager, linear and quadratic, inside the scaled-Jacobian
     gate (min >= 0.35, median >= 0.85), with no negative Jacobian.
  2. The polar rule on the tube A04 (min >= 0.9) and the disc rule on the cylinder A02 (min >= 0.6) give the same mesh
     in three runs.
  3. The element volumes sum to the CAD volume: 1e-9 relative on flat-sided parts, 0.05 % on the quadratic tube.
  4. Every boundary node, mid-side nodes included, lies on the CAD face it is classified on within 1e-9 of the
     diagonal (the kernel's distance), and every boundary node is classified.
  5. Every boundary quad is on exactly one CAD face; the named selections of A06 come out face for face as on the
     tet mesh.
  6. CalculiX: A06 C3D20R within 1.5 % of beam theory, A04 C3D20R within 1.5 % of the tube reference.
  7. Linear formulations on A06 as measured (C3D8I, C3D8R, C3D8); the default is C3D8I (decision D3).
  8. A curved source with coarse arcs: the invalid quadratic hexahedra are straightened, and counted.
  9. A body that cannot be swept gets tetrahedra with the reason (decision D2), never subdivision; IGES and mesh files
     keep tetrahedra; `hex_method: "subdivision"` is the legacy mesher (the same mesh twice, C3D8 / C3D20R).
 10. An edge-division control on a linking edge gives exactly that many layers; a refinement region and an inflation
     control on a swept body are reported as not applied.
 11. The estimate of a swept part is its meshed element and node count exactly; the part cap counts hexahedra.
 12. Algorithm 11 runs in a child process on one thread; a source over its time budget falls to the next rung and the
     report says so; the worker itself never loads the OCP kernel.
 13. The page: tests/agentic/suites/ui/swept_hex.test.ts and apps/web/tests/wb2-swept-hex.test.ts. Here: the summary
     model the page reads carries the fields.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import subprocess
import sys
from pathlib import Path

import gmsh
import numpy as np
import pytest

from mesh0_mesher.worker import hex_sweep, quad_source
from mesh0_mesher.worker.elements import SWEPT_LINEAR_HEX_FULL_WARNING, SWEPT_LINEAR_HEX_REDUCED_WARNING
from mesh0_mesher.worker.geometry_io import init_gmsh

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]
CORPUS = REPO / "tests" / "corpus"
MANIFEST = json.loads((CORPUS / "manifest.json").read_text()) if (CORPUS / "manifest.json").exists() else {"geometries": []}
GEOMS = {g["id"]: g for g in MANIFEST["geometries"]}
GATE_MIN, GATE_MEDIAN = 0.35, 0.85          # the Wave B scaled-Jacobian gate (plan section 6)

pytestmark = pytest.mark.skipif(not GEOMS, reason="QA corpus not present")


def corpus(gid: str, key: str = "step") -> Path:
    return CORPUS / GEOMS[gid]["files"][key]["path"]


def oracles():
    sys.path.insert(0, str(REPO))
    try:
        from tests.agentic.oracles import ccx_check, common, elements, inp_parse
    except Exception as e:  # pragma: no cover - the oracles live in the repository, outside the service package
        pytest.skip(f"oracles not importable: {e}")
    return ccx_check, common, elements, inp_parse


# ---- jobs --------------------------------------------------------------------------------------------------------------
def worker(job_dir: Path, path: Path, settings: dict, mode: str = "mesh", env: dict | None = None, module: str = "mesh_worker",
           **extra) -> tuple[int, list[dict], Path]:
    job_dir.mkdir(parents=True, exist_ok=True)
    out = job_dir / "out"
    payload = {"source_path": str(path), "filename": path.name, "settings": settings, "out_dir": str(out), "mode": mode, **extra}
    if module == "geometry_worker":
        payload = {"source_path": str(path), "filename": path.name, "healing": {}, "out_dir": str(out)}
    (job_dir / "input.json").write_text(json.dumps(payload))
    p = subprocess.run([sys.executable, "-m", f"mesh0_mesher.worker.{module}", str(job_dir)], cwd=ROOT, capture_output=True, text=True,
                       env={**os.environ, **(env or {})})
    events = [json.loads(line) for line in p.stdout.splitlines() if line.startswith("{")]
    return p.returncode, events, out


@pytest.fixture(scope="module")
def jobs(tmp_path_factory):
    """Mesh jobs of the raw worker, run once per (file, settings, mode): {"summary" | "estimate", "warnings", "out"}."""
    root = tmp_path_factory.mktemp("wb2")
    cache: dict[str, dict] = {}

    def run(path: Path, gs: dict | None = None, mode: str = "mesh", fresh: str = "", **settings) -> dict:
        full = {"global_settings": {"element_type": "hexahedral", **(gs or {})}, **settings}
        key = hashlib.sha1(json.dumps([str(path), full, mode, fresh], sort_keys=True).encode()).hexdigest()[:12]
        if key not in cache:
            rc, events, out = worker(root / key, Path(path), full, mode)
            err = [e for e in events if e["event"] == "error"]
            assert rc == 0, f"worker failed: {err}"
            res = next(e for e in events if e["event"] == "result")
            cache[key] = {**res, "out": out}
        return cache[key]

    return run


def hexa(order: int = 2, **gs) -> dict:
    return {"element_order": order, **gs}


def body(res: dict, tag: int = 1) -> dict:
    return next(b for b in res["summary"]["per_body"] if b["tag"] == tag)


def deck_hexes(out: Path) -> tuple[object, np.ndarray, np.ndarray]:
    """(deck, coordinates (N, 3) by deck row, hex connectivity as rows into them (E, 8 or 20)) of a deck of hexahedra."""
    _, _, _, inp_parse = oracles()
    d = inp_parse.parse(out / "mesh.inp")
    assert {b.type for b in d.blocks} <= {"C3D8", "C3D8I", "C3D8R", "C3D20", "C3D20R"}, {b.type for b in d.blocks}
    index = np.full(int(d.node_ids.max()) + 1, -1, dtype=np.int64)
    index[d.node_ids] = np.arange(len(d.node_ids))
    return d, np.asarray(d.coords, dtype=float), np.concatenate([index[b.conn] for b in d.blocks])


def corner_scaled_jacobian(xyz: np.ndarray, conn: np.ndarray) -> np.ndarray:
    """Smallest corner scaled Jacobian of each hexahedron, by the audit oracle (not the service's quality module)."""
    _, common, _, _ = oracles()
    return common.corner_jacobians("hex", xyz[conn[:, :8]]).min(axis=1)


class Msh:
    """The written .msh opened in gmsh, used as a calculator and as the record of what is classified on which entity."""

    def __init__(self, out: Path):
        self.path = str(out / "mesh.msh")

    def __enter__(self):
        init_gmsh(1, 0)
        gmsh.open(self.path)
        tags, xyz, _ = gmsh.model.mesh.getNodes()
        self.xyz = dict(zip((int(t) for t in tags), np.asarray(xyz, dtype=float).reshape(-1, 3)))
        return self

    def __exit__(self, *exc):
        gmsh.finalize()

    def volume(self) -> float:
        total = 0.0
        for et in gmsh.model.mesh.getElementTypes(3):
            uvw, w = gmsh.model.mesh.getIntegrationPoints(et, "Gauss6")
            _, det, _ = gmsh.model.mesh.getJacobians(et, uvw)
            total += float((np.asarray(det).reshape(-1, len(w)) @ np.asarray(w)).sum())
        return total

    def elements(self, dim: int, tag: int = -1) -> list[tuple[int, np.ndarray]]:
        """[(gmsh type, node tags (E, n))] of the entities of this dimension (or of one entity)."""
        types, _, nodes = gmsh.model.mesh.getElements(dim, tag)
        return [(int(t), np.asarray(n, dtype=np.int64).reshape(-1, gmsh.model.mesh.getElementProperties(int(t))[3])) for t, n in zip(types, nodes)]


TOPOLOGY: dict[str, dict] = {}


def topology(tmp: Path, path: Path) -> dict:
    """The topology report of a geometry job on this file (default settings), run once per file."""
    if str(path) not in TOPOLOGY:
        rc, events, out = worker(tmp, path, {}, module="geometry_worker")
        assert rc == 0, [e for e in events if e["event"] == "error"]
        TOPOLOGY[str(path)] = json.loads((out / "topology.json").read_text())
    return TOPOLOGY[str(path)]


def built(tmp: Path, name: str) -> Path:
    """Small parts no corpus file has, built with gmsh: "half_disc" (radius 10, 10 thick: no structured rule covers its
    source face) and "plate_hole_at_edge" (40 x 20 x 5 with a hole of radius 4.5 whose centre is 5.5 from one side)."""
    path = tmp / f"{name}.brep"
    if not path.exists():
        tmp.mkdir(parents=True, exist_ok=True)
        init_gmsh(1, 0)
        try:
            occ = gmsh.model.occ
            if name == "half_disc":
                face, _ = occ.cut([(2, occ.addDisk(0, 0, 0, 10, 10))], [(2, occ.addRectangle(-20, -20, 0, 40, 20))])
                occ.extrude(face, 0, 0, 10)
            else:
                occ.cut([(3, occ.addBox(0, 0, 0, 40, 20, 5))], [(3, occ.addCylinder(5.5, 10, 0, 0, 0, 5, 4.5))])
            occ.synchronize()
            gmsh.write(str(path))
        finally:
            gmsh.finalize()
    return path


# ---- 1. the named parts, through the job manager ----------------------------------------------------------------------
@pytest.fixture(scope="module")
def service():
    from fastapi.testclient import TestClient

    from mesh0_mesher.main import app

    with TestClient(app) as client:
        yield client


def wait(client, job_id: str, timeout: float = 120.0) -> dict:
    import time

    t0 = time.time()
    while time.time() - t0 < timeout:
        j = client.get(f"/api/jobs/{job_id}").json()
        if j["status"] in ("succeeded", "failed", "cancelled"):
            return j
        time.sleep(0.05)
    raise AssertionError("job timeout")


def gate(summary: dict, out: Path, order: int) -> None:
    """One swept part: all hexahedra of the type decision D3 names, inside the gate, by the deck read back."""
    ccx = {1: "C3D8I", 2: "C3D20R"}[order]
    assert summary["element_counts"] == {ccx: summary["num_elements"]}, summary["element_counts"]
    assert summary["hex"]["method"] == "auto" and summary["hex"]["hex_fraction"] == 1.0 and summary["hex"]["tet_bodies"] == 0
    row = summary["per_body"][0]
    assert row["method"] == "sweep" and row["hex_fraction"] == 1.0 and row["source_rung"] in quad_source.RUNGS
    assert row["elements"] == row["source_quads"] * row["layers"] == summary["num_elements"]
    assert summary["gates"]["verdict"] in ("pass", "warn") and summary["gates"]["failed_elements"] == 0
    _, xyz, conn = deck_hexes(out)
    assert conn.shape == (summary["num_elements"], 8 if order == 1 else 20)
    sj = corner_scaled_jacobian(xyz, conn)
    assert sj.min() > 0.0, "a negative Jacobian"
    assert sj.min() >= GATE_MIN and np.median(sj) >= GATE_MEDIAN, (order, sj.min(), np.median(sj))
    # and the report's own numbers are those
    assert row["scaled_jacobian"]["min"] == pytest.approx(sj.min(), abs=1e-6)
    assert row["scaled_jacobian"]["median"] == pytest.approx(float(np.median(sj)), abs=1e-6)


@pytest.mark.parametrize("gid,order", [("A06", 2), ("A01", 1), ("D01", 1)])
def test_1_named_parts_are_all_hexahedra_inside_the_gate_through_the_job_manager(service, gid, order, tmp_path):
    """Upload, import and mesh as a browser does: the job manager starts the workers."""
    from mesh0_mesher.models import MeshSummary

    path = corpus(gid)
    pid = service.post("/api/projects", json={"name": f"wb2 {gid}"}).json()["id"]
    try:
        with open(path, "rb") as f:
            job = service.post(f"/api/projects/{pid}/geometry", files={"file": (path.name, f, "application/octet-stream")}).json()
        assert wait(service, job["id"])["status"] == "succeeded"
        settings = {"global_settings": {"element_type": "hexahedral", "element_order": order}}
        j = wait(service, service.post(f"/api/projects/{pid}/meshes", json={"name": f"hex{order}", "settings": settings}).json()["id"])
        assert j["status"] == "succeeded", j
        mid = j["result"]["mesh_id"]
        s = service.get(f"/api/projects/{pid}/meshes/{mid}").json()
        MeshSummary.model_validate(s)
        (tmp_path / "mesh.inp").write_bytes(service.get(f"/api/projects/{pid}/meshes/{mid}/export/inp").content)
        gate(s, tmp_path, order)
        # the estimate the page shows before meshing is that count
        e = wait(service, service.post(f"/api/projects/{pid}/estimate", json={"settings": settings}).json()["id"])
        if s["per_body"][0]["source_rung"] in quad_source.STRUCTURED:
            assert e["result"]["estimate"]["elements"] == s["num_elements"] and e["result"]["estimate"]["hex"]["swept_bodies"] == 1
    finally:
        service.delete(f"/api/projects/{pid}")


@pytest.mark.parametrize("gid,order", [("A06", 1), ("A01", 2), ("D01", 2)])
def test_1_named_parts_in_the_other_element_order(jobs, gid, order):
    res = jobs(corpus(gid), hexa(order))
    gate(res["summary"], res["out"], order)


# ---- 2. structured sources --------------------------------------------------------------------------------------------
@pytest.mark.parametrize("gid,rung,floor", [("A04", "polar", 0.9), ("A02", "disc", 0.6)])
def test_2_structured_rules_clear_their_floor_and_repeat(jobs, gid, rung, floor):
    runs = [jobs(corpus(gid), hexa(1), fresh=str(k) if k else "") for k in range(3)]
    row = body(runs[0])
    assert row["source_rung"] == rung and row["method"] == "sweep"
    _, xyz, conn = deck_hexes(runs[0]["out"])
    assert corner_scaled_jacobian(xyz, conn).min() >= floor
    assert row["source_scaled_jacobian"]["min"] >= floor
    decks = {hashlib.sha256((r["out"] / "mesh.inp").read_bytes()).hexdigest() for r in runs}
    assert len(decks) == 1, "the structured source is not the same mesh in three runs"
    # a structured source needs no child process, and the job counts as repeatable
    assert all("child" not in r for r in row["rungs"]) and runs[0]["summary"]["deterministic"] is True


def test_2_round_holes_sit_in_square_blocks_of_the_grid(jobs, tmp_path):
    """D01, the bar with a hole across it: mapped strips either side of a square block around the hole. F03, a block
    with 100 holes: every hole in its block. The same mesh in deterministic mode, as the rule is array code."""
    for gid, quads in (("D01", 98), ("F03", 2291)):
        res = jobs(corpus(gid), hexa(2))
        row = body(res)
        assert row["method"] == "sweep" and row["source_rung"] == "grid" and row["source_quads"] == quads, row
        assert row["source_scaled_jacobian"]["min"] == pytest.approx(math.sqrt(0.5), abs=1e-4)      # the corners of a block: 45 degrees
        assert row["scaled_jacobian"]["median"] >= 0.85 and row["cad_deviation_relative"] <= 1e-9 and abs(row["volume_error"]) <= 5e-4
        assert res["summary"]["element_counts"] == {"C3D20R": quads * row["layers"]} and res["summary"]["gates"]["failed_elements"] == 0
        assert all("child" not in r for r in row["rungs"]) and res["summary"]["deterministic"] is True
    det = jobs(corpus("D01"), hexa(2, deterministic=True))
    assert (det["out"] / "mesh.inp").read_bytes() == (jobs(corpus("D01"), hexa(2))["out"] / "mesh.inp").read_bytes()
    # a hole too close to an edge for a block: the rule steps aside and says why, the next rungs take the face
    rc, events, _ = worker(tmp_path / "m", built(tmp_path, "plate_hole_at_edge"), {"global_settings": {"element_type": "hexahedral", **hexa(1)}})
    assert rc == 0, [e for e in events if e["event"] == "error"]
    row = next(e for e in events if e["event"] == "result")["summary"]["per_body"][0]
    rungs = {r["rung"]: r for r in row["rungs"]}
    assert rungs["grid"]["status"] == "not_applicable" and "too close to an edge" in rungs["grid"]["why"]
    assert row["method"] in ("sweep", "tet") and (row["method"] == "tet" or row["source_rung"] in quad_source.CHILD_RUNGS)


# ---- 3. volume ----------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("gid,order,volume,tol", [
    ("A06", 1, 200.0 * 20.0 * 20.0, 1e-9), ("A06", 2, 200.0 * 20.0 * 20.0, 1e-9), ("A01", 2, 100.0 ** 3, 1e-9),
    ("D02", 1, 101.6 ** 3, 1e-9),         # the cube drawn in inches: 4 in = 101.6 mm a side after the import's scale
    ("A04", 2, math.pi * (25.0 ** 2 - 20.0 ** 2) * 200.0, 5e-4),
])
def test_3_element_volumes_sum_to_the_cad_volume(jobs, gid, order, volume, tol):
    res = jobs(corpus(gid), hexa(order))
    with Msh(res["out"]) as m:
        got = m.volume()
    assert abs(got - volume) / volume <= tol, (gid, order, got, volume)
    assert abs(body(res)["volume_error"]) <= tol


# ---- 4. boundary nodes on their CAD faces ------------------------------------------------------------------------------
@pytest.mark.parametrize("gid,gs", [("A04", {}), ("A02", {"fineness": 0.2})])
def test_4_boundary_nodes_lie_on_their_cad_face(jobs, gid, gs, tmp_path):
    from mesh0_mesher.geometry_kernel import _ocp as K, shapes

    path = corpus(gid)
    topo = topology(tmp_path / "g", path)
    kernel = shapes.read_cad(str(path))
    kfaces = [(f, shapes.mass_properties(f, 2)) for f in shapes.subshapes(kernel, "face")]
    diag = topo["diagonal"]

    def kernel_face(face: dict):
        best = [f for f, mp in kfaces if abs(mp["mass"] - face["area"]) <= 1e-6 * face["area"]
                and math.dist(mp["centroid"], face["centroid"]) <= 1e-6 * diag]
        assert len(best) == 1, f"face {face['tag']} of the report is not one face of the kernel"
        return best[0]

    res = jobs(path, hexa(2, **gs))
    assert body(res)["straightened"] == 0
    worst, classified = 0.0, set()
    with Msh(res["out"]) as m:
        for face in topo["faces"]:
            kf = kernel_face(face)
            nodes = sorted({int(t) for _, conn in m.elements(2, face["tag"]) for t in conn.ravel()})
            assert nodes, f"no elements on face {face['tag']}"
            classified.update(nodes)
            for t in nodes:
                x = m.xyz[t]
                v = K.BRepBuilderAPI_MakeVertex(K.gp_Pnt(float(x[0]), float(x[1]), float(x[2]))).Vertex()
                worst = max(worst, K.BRepExtrema_DistShapeShape(v, kf).Value())
        # every node of a free face of the solid mesh is on some CAD face, mid-side nodes included
        _, common, _, _ = oracles()
        (et, conn), = m.elements(3)
        assert et == 17
        quads = np.concatenate([conn[:, list(loop) + [8 + k for k in mids]] for loop, mids in zip(common.FACES["hex"], HEX20_FACE_MIDS)])
        keys = np.sort(quads[:, :4], axis=1)
        _, first, count = np.unique(keys, axis=0, return_index=True, return_counts=True)
        free = set(int(t) for t in quads[first[count == 1]].ravel())
    assert free == classified
    assert worst <= 1e-9 * diag, (gid, worst, diag)
    assert body(res)["cad_deviation"] <= 1e-9 * diag


# mid-side nodes of the six faces of a gmsh 20-node hexahedron (positions 8..19), face order of the oracle's FACES["hex"]
# = Abaqus S1..S6 on corners (0 1 2 3), (4 7 6 5), (0 4 5 1), (1 5 6 2), (2 6 7 3), (3 7 4 0)
GMSH_HEX20_EDGES = [(0, 1), (0, 3), (0, 4), (1, 2), (1, 5), (2, 3), (2, 6), (3, 7), (4, 5), (4, 7), (5, 6), (6, 7)]


def _face_mids() -> list[list[int]]:
    faces = [(0, 1, 2, 3), (4, 7, 6, 5), (0, 4, 5, 1), (1, 5, 6, 2), (2, 6, 7, 3), (3, 7, 4, 0)]
    lookup = {frozenset(e): k for k, e in enumerate(GMSH_HEX20_EDGES)}
    return [[lookup[frozenset((f[k], f[(k + 1) % 4]))] for k in range(4)] for f in faces]


HEX20_FACE_MIDS = _face_mids()


# ---- 5. boundary quads and named selections ------------------------------------------------------------------------------
def test_5_every_boundary_quad_is_on_exactly_one_cad_face(jobs):
    for gid, order in (("A04", 2), ("D01", 2), ("A02", 1)):
        res = jobs(corpus(gid), hexa(order))
        with Msh(res["out"]) as m:
            (et, conn), = m.elements(3)
            faces = [(0, 1, 2, 3), (4, 7, 6, 5), (0, 4, 5, 1), (1, 5, 6, 2), (2, 6, 7, 3), (3, 7, 4, 0)]
            keys = np.sort(np.concatenate([conn[:, list(f)] for f in faces]), axis=1)
            uniq, count = np.unique(keys, axis=0, return_counts=True)
            free = {tuple(k) for k in uniq[count == 1].tolist()}
            on_faces: list[tuple] = []
            for _, tag in gmsh.model.getEntities(2):
                for t, q in m.elements(2, tag):
                    assert t in (3, 16), f"a surface element that is not a quad on face {tag}"
                    on_faces += [tuple(k) for k in np.sort(q[:, :4], axis=1).tolist()]
        assert len(on_faces) == len(set(on_faces)), "a boundary quad is on two CAD faces"
        assert set(on_faces) == free, (gid, len(on_faces), len(free))


def test_5_named_selections_of_a06_match_the_tet_mesh_face_for_face(jobs, tmp_path):
    _, _, _, inp_parse = oracles()
    topo = topology(tmp_path / "g", corpus("A06"))
    faces = sorted(topo["faces"], key=lambda f: f["tag"])
    selections = [{"name": f"F{f['tag']}", "entities": [{"dim": 2, "tag": f["tag"]}]} for f in faces]
    selections += [{"name": "E1", "entities": [{"dim": 1, "tag": topo["edges"][0]["tag"]}]}, {"name": "WHOLE", "entities": [{"dim": 3, "tag": 1}]}]
    hexd = inp_parse.parse(jobs(corpus("A06"), hexa(2), named_selections=selections)["out"] / "mesh.inp")
    tetd = inp_parse.parse(jobs(corpus("A06"), {"element_type": "tetrahedral", "element_order": 2}, named_selections=selections)["out"] / "mesh.inp")
    # the sets of the selections, bodies and types; QUALITY_WARN is not one of them (the tet mesh, which is not repeatable
    # with several threads, now and then has an element under a warning threshold and then carries that set)
    other = {"ALL_C3D20R", "ALL_C3D10", "QUALITY_WARN"}
    assert set(hexd.nsets) == set(tetd.nsets) and set(hexd.surfaces) == set(tetd.surfaces) and set(hexd.elsets) - other == set(tetd.elsets) - other
    assert {f"F{f['tag']}" for f in faces} <= set(hexd.surfaces) and "E1" in hexd.nsets
    index = {int(n): i for i, n in enumerate(hexd.node_ids)}
    tindex = {int(n): i for i, n in enumerate(tetd.node_ids)}
    for f in faces:
        name = f"F{f['tag']}"
        hx = hexd.coords[[index[int(n)] for n in hexd.nsets[name]]]
        tx = tetd.coords[[tindex[int(n)] for n in tetd.nsets[name]]]
        # the same face: the same plane and the same extent
        assert np.allclose(hx.min(axis=0), tx.min(axis=0), atol=1e-9) and np.allclose(hx.max(axis=0), tx.max(axis=0), atol=1e-9), name
        assert np.allclose(hx.min(axis=0), f["bbox"][:3], atol=1e-6) and np.allclose(hx.max(axis=0), f["bbox"][3:], atol=1e-6), name
        # the surface is the quads of that face: its area in facets of 4 corners
        assert len(hexd.surfaces[name]["faces"]) > 0
    hx = hexd.coords[[index[int(n)] for n in hexd.nsets["E1"]]]
    tx = tetd.coords[[tindex[int(n)] for n in tetd.nsets["E1"]]]
    assert np.allclose(hx.min(axis=0), tx.min(axis=0), atol=1e-9) and np.allclose(hx.max(axis=0), tx.max(axis=0), atol=1e-9)
    assert len(hexd.nsets["WHOLE"]) == len(hexd.node_ids) and len(hexd.elsets["WHOLE"]) == sum(len(b.ids) for b in hexd.blocks)


# ---- 6, 7. CalculiX --------------------------------------------------------------------------------------------------
def bar_oracle(out: Path, tip_rel: float):
    ccx_check, _, _, _ = oracles()
    if not ccx_check.find_ccx():
        pytest.skip("CalculiX (ccx) is not installed")
    rep = ccx_check.run({"inp": str(out / "mesh.inp"), "fixed": {"plane": {"point": [0, 0, 0], "normal": [1, 0, 0], "tol": 1e-6}},
                         "load": {"on": {"plane": {"point": [200, 0, 0], "normal": [1, 0, 0], "tol": 1e-6}}, "force": [0, 0, -1000]},
                         "analytic": {"kind": "cantilever", "length": 200, "width": 20, "height": 20, "axis": 2},
                         "expect": {"tip_rel": tip_rel}, "timeout_s": 120})
    return rep, rep.extra["cantilever"]


def test_6_a06_swept_c3d20r_matches_beam_theory(jobs):
    res = jobs(corpus("A06"), hexa(2))
    assert res["summary"]["element_counts"] == {"C3D20R": res["summary"]["num_elements"]}
    rep, c = bar_oracle(res["out"], 0.015)
    assert c["total"] == pytest.approx(0.95967, abs=1e-5)          # Timoshenko, 1 kN
    assert rep.status == "pass", rep.to_json()
    assert abs(c["ratio"] - 1.0) <= 0.015, c


def test_6_a04_swept_c3d20r_matches_the_tube_reference(jobs):
    ccx_check, _, _, _ = oracles()
    if not ccx_check.find_ccx():
        pytest.skip("CalculiX (ccx) is not installed")
    res = jobs(corpus("A04"), hexa(2))
    assert res["summary"]["element_counts"] == {"C3D20R": res["summary"]["num_elements"]}
    rep = ccx_check.run({"inp": str(res["out"] / "mesh.inp"), "fixed": {"plane": {"point": [0, 0, 0], "normal": [0, 0, 1], "tol": 1e-6}},
                         "load": {"on": {"plane": {"point": [0, 0, 200], "normal": [0, 0, 1], "tol": 1e-6}}, "force": [1000, 0, 0]}, "timeout_s": 120})
    assert rep.status == "pass", rep.to_json()
    # bending PL^3 / 3EI plus shear PL / kGA with k = 0.541 for this thin-walled tube (plan section 3.1)
    inertia, area, shear = math.pi * (25.0 ** 4 - 20.0 ** 4) / 4.0, math.pi * (25.0 ** 2 - 20.0 ** 2), 210000.0 / 2.6
    reference = 1000.0 * 200.0 ** 3 / (3.0 * 210000.0 * inertia) + 1000.0 * 200.0 / (0.541 * shear * area)
    assert reference == pytest.approx(0.07658, abs=1e-5)
    disp = ccx_check.parse_dat(Path(rep.extra["workdir"]) / "job.dat")["displacements"]["ORACLE_LOAD"]
    tip = float(np.mean([v[0] for v in disp.values()]))
    assert abs(tip / reference - 1.0) <= 0.015, (tip, reference)


# what each linear formulation gives on the swept A06 bar at the default size (288 hexahedra, three through the
# thickness): tip deflection over Timoshenko as measured on 2026-12-07 with CalculiX 2.21. C3D8I 0.990, C3D8R 1.112
# (hourglass-soft), C3D8 0.937 (shear-locked). The bands are that measurement, 2 % either side
LINEAR = {"default": ("C3D8I", 0.9896, None), "reduced": ("C3D8R", 1.1116, SWEPT_LINEAR_HEX_REDUCED_WARNING), "full": ("C3D8", 0.9374, SWEPT_LINEAR_HEX_FULL_WARNING)}


@pytest.mark.parametrize("formulation", ["default", "reduced", "full"])
def test_7_linear_formulations_on_a06_as_measured(jobs, formulation, record_property):
    ccx, measured, warning = LINEAR[formulation]
    res = jobs(corpus("A06"), hexa(1, hex_formulation=formulation))
    assert res["summary"]["element_counts"] == {ccx: res["summary"]["num_elements"]}      # default follows decision D3
    said = [w for w in res["summary"]["warnings"] if w.startswith("Linear hexes are written as")]
    assert said == ([warning] if warning else [])
    _, c = bar_oracle(res["out"], 0.2)
    record_property("tip_over_theory", round(c["ratio"], 4))
    assert abs(c["ratio"] - measured) <= 0.02, (formulation, c)
    if formulation == "default":
        assert abs(c["ratio"] - 1.0) <= 0.015         # the default is inside the oracle's band on its own


# ---- 8. the quadratic Jacobian guard ------------------------------------------------------------------------------------
def test_8_invalid_quadratic_hexahedra_are_straightened_and_counted(tmp_path):
    """A half disc swept along its axis, its arc held to four divisions and its chord to two: the only full-quad mesh
    of that source is three quads, and the one at the top of the arc has a single corner on the arc. With mid-side
    nodes on the arc that corner opens to 180 degrees: an invalid quadratic hexahedron in every layer."""
    path = built(tmp_path, "half_disc")
    topo = topology(tmp_path / "g", path)
    assert topo["bodies"][0]["sweep"]["class"] == "one_to_one"
    arcs = [e["tag"] for e in topo["edges"] if e["type"] != "Line"]
    chords = [e["tag"] for e in topo["edges"] if e["type"] == "Line" and e["length"] == pytest.approx(20.0)]
    assert len(arcs) == 2 and len(chords) == 2
    controls = [{"kind": "edge", "entities": [{"dim": 1, "tag": t} for t in arcs], "num_divisions": 4},
                {"kind": "edge", "entities": [{"dim": 1, "tag": t} for t in chords], "num_divisions": 2}]
    rc, events, o = worker(tmp_path / "m", path, {"global_settings": {"element_type": "hexahedral", "element_order": 2}, "sizing_controls": controls})
    assert rc == 0, [e for e in events if e["event"] == "error"]
    s = next(e for e in events if e["event"] == "result")["summary"]
    row = s["per_body"][0]
    assert row["method"] == "sweep" and row["source_rung"] == "full_quad" and row["source_quads"] == 3
    skipped = next(r for r in row["rungs"] if r["rung"] == "quasi_structured")
    assert skipped["status"] == "skipped" and "prescribed edge divisions" in skipped["why"]
    # one invalid hexahedron per layer, straightened, counted on the body, in the warning and in the high-order block
    assert row["straightened"] == row["layers"] > 0 and row["invalid_left"] == 0
    assert any(w.startswith(f"{row['straightened']:,} swept quadratic hexahedr") and "straight edges" in w for w in s["warnings"]), s["warnings"]
    assert s["high_order"]["straightened"] == row["straightened"]
    # what gmsh says of the written mesh: no element is invalid any more
    with Msh(o) as m:
        (et, conn), = m.elements(3)
        _, tags, _ = gmsh.model.mesh.getElements(3)
        assert min(gmsh.model.mesh.getElementQualities(list(tags[0]), "minSJ")) > 0.0
    assert s["gates"]["failed_elements"] == 0


# ---- 9. bodies that are not swept, and the legacy mesher -----------------------------------------------------------------
def test_9_a_body_that_cannot_be_swept_gets_tetrahedra_with_the_reason(jobs):
    res = jobs(corpus("A03"), hexa(2))
    s = res["summary"]
    assert s["element_counts"] == {"C3D10": s["num_elements"]}, "decision D2: tetrahedra, never subdivision"
    row = body(res)
    assert row["method"] == "tet" and row["hex_fraction"] == 0.0 and row["reason"]["code"] == "class_none"
    assert "touches the axis" in row["reason"]["text"]
    assert s["hex"] == {**s["hex"], "method": "auto", "swept_bodies": 0, "tet_bodies": 1, "hex_fraction": 0.0}
    assert any(w.startswith("Body 1 is meshed with tetrahedra, not swept hexahedra.") and "touches the axis" in w for w in s["warnings"])


@pytest.mark.parametrize("key,code", [("iges", "format_iges"), ("stl", "format_mesh")])
def test_9_iges_and_mesh_files_keep_tetrahedra(jobs, key, code):
    """The analyser gives an IGES body a sweep class too (it is a gmsh model): the rule that IGES keeps tetrahedra is
    the mesher's own."""
    res = jobs(corpus("D01", key), hexa(1))
    row = body(res)
    assert set(res["summary"]["element_counts"]) == {"C3D4"}
    assert row["method"] == "tet" and row["reason"]["code"] == code
    assert any("tetrahedra, not swept hexahedra" in w for w in res["summary"]["warnings"])


def test_9_separate_bodies_of_one_file_are_swept(jobs):
    """Bodies that touch (C01) kept tetrahedra in PR-B2; since PR-B5 they are swept and tied: tests/test_wb5_hex_assemblies.py."""
    apart = jobs(corpus("C05"), hexa(2))["summary"]
    assert [b["method"] for b in apart["per_body"]] == ["sweep"] * 3 and set(apart["element_counts"]) == {"C3D20R"}
    assert apart["hex"]["swept_bodies"] == 3 and apart["gates"]["failed_elements"] == 0


def test_9_subdivision_is_the_legacy_mesher(jobs):
    """The old mesher behind the switch. That its decks are those of main before this change, byte for byte, was checked
    by hand against a checkout of 7d0eed1 (bracket, A06, A02, linear and quadratic); here: it runs, it repeats, it says
    what it is, and tests/test_m1_pr09_hex_default.py and tests/test_m2_pr15_hex_volume.py grade its meshes."""
    gs = hexa(2, hex_method="subdivision", deterministic=True, fineness=0.2)
    a, b = jobs(corpus("A06"), gs, fresh="a"), jobs(corpus("A06"), gs, fresh="b")
    s = a["summary"]
    assert s["element_counts"] == {"C3D20R": s["num_elements"]} and s["hex"] == {"method": "subdivision"}
    assert "method" not in s["per_body"][0]
    # four hexahedra per tetrahedron
    assert s["num_elements"] % 4 == 0 and s["num_elements"] > 1000
    assert (a["out"] / "mesh.inp").read_bytes() == (b["out"] / "mesh.inp").read_bytes()
    # linear subdivision hexahedra keep their own default, C3D8: C3D8I is the default of swept hexahedra only
    linear = jobs(corpus("A06"), hexa(1, hex_method="subdivision", deterministic=True, fineness=0.2))["summary"]
    assert linear["element_counts"] == {"C3D8": linear["num_elements"]}


# ---- 10. controls -----------------------------------------------------------------------------------------------------------
def test_10_divisions_on_a_linking_edge_set_the_layer_count(jobs, tmp_path):
    topo = topology(tmp_path / "g", corpus("A06"))
    link = topo["bodies"][0]["sweep"]["linking_edges"][0]
    control = {"kind": "edge", "entities": [{"dim": 1, "tag": link}], "num_divisions": 7}
    res = jobs(corpus("A06"), hexa(1), sizing_controls=[control])
    assert body(res)["layers"] == 7
    _, xyz, conn = deck_hexes(res["out"])
    assert np.allclose(np.unique(np.round(xyz[:, 0], 9)), np.linspace(0.0, 200.0, 8))      # the bar is swept along X
    assert len(conn) == 7 * body(res)["source_quads"]
    # a size on the same edge instead: the layer height follows it
    sized = jobs(corpus("A06"), hexa(1), sizing_controls=[{"kind": "edge", "entities": [{"dim": 1, "tag": link}], "element_size": 4.0}])
    assert body(sized)["layers"] == 50


def test_10_face_sizing_on_the_source_is_honoured(jobs, tmp_path):
    topo = topology(tmp_path / "g", corpus("A06"))
    source = topo["bodies"][0]["sweep"]["source_faces"][0]
    res = jobs(corpus("A06"), hexa(1), sizing_controls=[{"kind": "face", "entities": [{"dim": 2, "tag": source}], "element_size": 2.0}])
    assert body(res)["source_quads"] == 100 and body(res)["source_rung"] == "mapped"


def test_10_region_and_inflation_on_a_swept_body_are_reported_as_not_applied(jobs):
    region = {"name": "Ball", "shape": "sphere", "center": [0, 0, 100], "radius": 20, "element_size": 1.0}
    inflation = {"name": "Wall layers", "scope": "body", "entities": [{"dim": 3, "tag": 1}]}
    plain = jobs(corpus("A04"), hexa(2))
    res = jobs(corpus("A04"), hexa(2), refinement_regions=[region], inflation_controls=[inflation])
    w = res["summary"]["warnings"]
    assert any("Refinement region 'Ball' is not applied to swept body 1" in x for x in w), w
    assert any("Inflation 'Wall layers' is not applied to swept body 1" in x for x in w), w
    assert len(body(res)["controls_not_applied"]) == 2
    # and they did not act: the mesh is the one without them
    assert res["summary"]["num_elements"] == plain["summary"]["num_elements"] and res["summary"]["num_nodes"] == plain["summary"]["num_nodes"]
    # a region that does not reach the body is not a warning
    far = jobs(corpus("A04"), hexa(2), refinement_regions=[{**region, "center": [500, 500, 500]}])
    assert not any("not applied to swept body" in x for x in far["summary"]["warnings"])


# ---- 11. estimate and part cap ------------------------------------------------------------------------------------------
@pytest.mark.parametrize("gid,order", [("A04", 2), ("A02", 1)])
def test_11_the_estimate_is_the_meshed_count_exactly(jobs, gid, order):
    est = jobs(corpus(gid), hexa(order), mode="estimate")["estimate"]
    s = jobs(corpus(gid), hexa(order))["summary"]
    assert (est["elements"], est["nodes"]) == (s["num_elements"], s["num_nodes"])
    assert est["hex"]["swept_elements"] == s["num_elements"] and est["hex"]["per_body"][0]["layers"] == body({"summary": s})["layers"]


def test_11_the_part_cap_counts_hexahedra(tmp_path):
    settings = {"global_settings": {"element_type": "hexahedral", "element_order": 2}}
    rc, events, out = worker(tmp_path / "m", corpus("A01"), settings, max_tets_per_part=2000)
    assert rc == 2 and not (out / "mesh.inp").exists()
    err = next(e for e in events if e["event"] == "error")
    assert "swept into 6,859 hexahedra (30,800 nodes) exceeds the per-part element cap of 2,000 hexahedra (2,900 nodes)" in err["error"]
    assert err["part_cap"][0]["hex"] is True and err["part_cap"][0]["elements"] == 6859
    # the size the message proposes fits
    rc, events, _ = worker(tmp_path / "fit", corpus("A01"), {"global_settings": {**settings["global_settings"], "size_mode": "manual",
                           "max_size": err["part_cap"][0]["max_size"], "min_size": err["part_cap"][0]["min_size"]}}, max_tets_per_part=2000)
    assert rc == 0, [e for e in events if e["event"] == "error"]
    assert next(e for e in events if e["event"] == "result")["summary"]["num_elements"] <= 2000
    # the estimate of the job over the cap says so, without failing
    rc, events, _ = worker(tmp_path / "e", corpus("A01"), settings, mode="estimate", max_tets_per_part=2000)
    res = next(e for e in events if e["event"] == "result")
    assert rc == 0 and res["estimate"]["elements"] == 6859
    assert any("per-part element cap" in w and "will stop before the mesh is built" in w for w in res["warnings"])


# ---- 12. where Algorithm 11 runs ----------------------------------------------------------------------------------------
def test_12_algorithm_11_runs_in_a_child_process_on_one_thread(jobs, tmp_path):
    part = built(tmp_path, "half_disc")
    res = jobs(part, hexa(2))
    assert res["summary"]["threads_used"] > 1          # the job itself runs on several threads
    used = next(r for r in body(res)["rungs"] if r["status"] == "used")
    assert used["rung"] == "quasi_structured" and used["child"]["separate_process"] is True and used["child"]["threads"] == 1
    assert res["summary"]["deterministic"] is False         # Algorithm 11 is not promised to repeat
    # deterministic mode does not use it
    det = jobs(part, hexa(2, deterministic=True))
    q = next(r for r in body(det)["rungs"] if r["rung"] == "quasi_structured")
    assert q["status"] == "skipped" and "deterministic" in q["why"]
    assert body(det)["source_rung"] == "full_quad" and det["summary"]["deterministic"] is True


def test_12_algorithm_11_is_only_asked_for_in_the_child():
    package = ROOT / "mesh0_mesher" / "worker"
    asks = [p.name for p in package.glob("*.py") if '"Mesh.Algorithm", 11' in p.read_text()]
    assert sorted(asks) == ["quad_source.py", "shell_mesh.py"]
    text = (package / "quad_source.py").read_text()
    child = text[text.index("def _child_main"):text.index("# the ladder")]
    assert '"Mesh.Algorithm", 11' in child and '"Mesh.Algorithm", 11' not in text.replace(child, "")
    assert "init_gmsh(threads=1" in child and all(f'"{k}"' in child for k in ("General.NumThreads", "Mesh.MaxNumThreads2D"))
    # the shell mesher (Wave D PR-D3) asks for it on request only, and by the same rule: in the function a forked child
    # runs, on one thread, under a time budget
    text = (package / "shell_mesh.py").read_text()
    child = text[text.index("        def child() -> dict[str, Any]:"):text.index("        out = crash_guard.in_child(child, budget, scratch)")]
    assert '"Mesh.Algorithm", 11' in child and '"Mesh.Algorithm", 11' not in text.replace(child, "")
    assert "crash_guard._one_thread()" in child and child.index("crash_guard._one_thread()") < child.index('"Mesh.Algorithm", 11')


def test_12_a_source_over_its_budget_falls_to_the_next_rung_and_says_so(tmp_path):
    settings = {"global_settings": {"element_type": "hexahedral", "element_order": 1}}
    rc, events, _ = worker(tmp_path / "m", built(tmp_path, "half_disc"), settings, env={quad_source.ALG11_BUDGET_ENV: "0.01"})   # meshing time only: this face takes 0.15 s and more
    assert rc == 0, [e for e in events if e["event"] == "error"]
    s = next(e for e in events if e["event"] == "result")["summary"]
    rungs = {r["rung"]: r for r in s["per_body"][0]["rungs"]}
    assert rungs["quasi_structured"]["status"] == "failed" and rungs["quasi_structured"]["timeout"] is True
    assert "0.01 s budget" in rungs["quasi_structured"]["why"]
    assert rungs["full_quad"]["status"] == "used" and s["per_body"][0]["source_rung"] == "full_quad"
    assert any("gave no source mesh within its time budget" in w and "next method" in w for w in s["warnings"]), s["warnings"]
    assert s["element_counts"] == {"C3D8I": s["num_elements"]}


def test_12_the_mesh_worker_never_loads_the_kernel(tmp_path):
    """A swept hex job of A04 in a worker process: gmsh is loaded, OCP is not (the analysis ran in the helper child)."""
    job = tmp_path / "j"
    job.mkdir()
    (job / "input.json").write_text(json.dumps({"source_path": str(corpus("A04")), "filename": "a04.step", "out_dir": str(job / "out"), "mode": "mesh",
                                                "settings": {"global_settings": {"element_type": "hexahedral", "element_order": 1}}}))
    code = ("import sys, json\n"
            "from mesh0_mesher.worker import mesh_worker\n"
            f"try:\n    mesh_worker.main({str(job)!r})\nexcept SystemExit as e:\n    assert not e.code, e.code\n"
            "assert 'gmsh' in sys.modules and not [m for m in sys.modules if m == 'OCP' or m.startswith('OCP.')], 'the mesh worker imported OCP'\n")
    p = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
    assert p.returncode == 0, p.stderr[-2000:]
    result = next(json.loads(line) for line in p.stdout.splitlines() if line.startswith("{") and '"result"' in line)
    assert result["summary"]["per_body"][0]["method"] == "sweep"


# ---- 13. what the page reads ------------------------------------------------------------------------------------------------
def test_13_the_summary_the_page_reads():
    from mesh0_mesher.models import GlobalMeshSettings, MeshSummary

    assert GlobalMeshSettings().hex_method == "auto"
    assert GlobalMeshSettings(hex_method="subdivision").hex_method == "subdivision"
    with pytest.raises(ValueError):
        GlobalMeshSettings(hex_method="sweep")
    assert "hex" in MeshSummary.model_fields and MeshSummary.model_fields["hex"].default is None
    # settings saved before PR-B2 have no hex_method: they load as the swept mesher
    assert GlobalMeshSettings.model_validate({"element_type": "hexahedral"}).hex_method == "auto"
    # every reason a body can be refused for has its sentence, and every rung its words
    assert set(hex_sweep.REASON_TEXT) >= {"class_none", "format_iges", "format_mesh",
                                           "virtual_topology", "ends_differ", "wall_split", "wall_imprint", "no_source", "off_cad", "invalid"}
    assert set(quad_source.RUNG_WORDS) == set(quad_source.RUNGS) == {"mapped", "grid", "polar", "disc", "rings", "quasi_structured", "full_quad", "graded_quad"}
