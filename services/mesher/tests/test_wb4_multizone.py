"""Wave B, PR-B4: MultiZone-lite. A body with no sweep direction is cut into sweepable blocks and meshed as one conformal
all-hex mesh (geometry_kernel/decompose.py, worker/intervals.py, worker/hex_blocks.py); touching sweepable bodies of
one file go through the same block machinery.

The eight tests of docs/qa-audit/WAVE_B_PLAN.md section 5 (PR-B4). Each claim is checked against something the sweeper
did not compute: the deck read back by the audit oracles, gmsh as a calculator on the written .msh, the kernel on the
CAD file, the part's construction, or CalculiX.
  1. H03: one cut, two blocks, one four-sided interface that carries a mapped (tensor) grid; H04 the same; a bracket
     with a gusset: three blocks.
  2. H03 and H04 come out 100 % hexahedra inside the scaled-Jacobian gate as one conformal mesh: no free face lies
     inside an interface, every face on it is used by one element of each block, and no surface element lies on a cut.
  3. The partition keeps the volume within 1e-9 relative and every face of the body is the sum of its pieces on the
     blocks (by area); a named selection on a face the cut divides selects all its pieces: its node set is every node
     of the mesh on that face, across the interface.
  4. CalculiX: H03 with the block mesh (C3D20R) within 2 % of a converged C3D10 mesh; no *TIE in the deck.
  5. H07 (a boss on a wall): no partition, tetrahedra (decision D2), the reason names the round imprint.
  6. C04-style groups: touching sweepable boxes are one conformal hex mesh with no tie. Next to a body that cannot be
     swept, the sweepable bodies are still one conformal mesh, the other keeps tetrahedra and is joined by a tie.
  7. A recorded cut (the Prep Recipe step "partition") is found again by the signature of its edge on a changed
     bracket (hole moved); when the leg it starts from is changed the entry is marked outdated and the job searches.
  8. What the block preview reads (the UI lane itself is tests/agentic/suites/ui/hex_blocks.test.ts): block boxes,
     interface outlines and cut planes in the topology report; the estimate is the meshed count.

Every job of this file is started once, four at a time (the Wave B test budget, plan section 5).
"""
from __future__ import annotations

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import gmsh
import numpy as np
import pytest

from mesh0_mesher.models import MeshSettings
from mesh0_mesher.remap import remap_settings, with_fingerprints
from mesh0_mesher.worker import hex_blocks
from mesh0_mesher.worker.geometry_io import init_gmsh
from test_wb2_sweep_one_to_one import GATE_MEDIAN, GATE_MIN, GEOMS, Msh, body, corner_scaled_jacobian, corpus, deck_hexes, oracles, wait, worker
from test_wb3_stacked_revolve import skin
from test_wb5_hex_assemblies import TIE_WARNING, deck_of, validated

HEX = {"element_type": "hexahedral", "element_order": 2, "deterministic": True}
# H03 clamped on its plane x = 0 with 500 N along -z on its plane x = 80: mean deflection of the loaded face in C3D10 at
# sizes 3, 2 and 1.5 mm (16,480, 44,517 and 89,029 elements): the finest is the reference (bench_wave_b.py oracle
# re-measures it)
H03_C3D10_TIP = 0.136122

pytestmark = pytest.mark.skipif(not GEOMS, reason="QA corpus not present")


def built(tmp: Path, name: str) -> Path:
    """Parts no corpus file has. "gusset": the bracket H03 with a triangular gusset (legs of 24, 6 thick) in its
    corner; "moved" / "thick": H03 with its two base holes at x = 58 instead of 50 / with a vertical leg 10 thick
    instead of 8; "mixed": a plate 60 x 30 x 5 that carries a box 20 x 20 x 10 and a 20 mm block drilled along x and y."""
    path = tmp / f"{name}.{'brep' if name == 'mixed' else 'step'}"
    tmp.mkdir(parents=True, exist_ok=True)
    init_gmsh(1, 0)
    try:
        occ = gmsh.model.occ
        if name == "mixed":
            plate, box, block = occ.addBox(0, 0, 0, 60, 30, 5), occ.addBox(5, 5, 5, 20, 20, 10), occ.addBox(35, 5, 5, 20, 20, 20)
            drilled, _ = occ.cut([(3, block)], [(3, occ.addCylinder(34, 15, 15, 22, 0, 0, 3)), (3, occ.addCylinder(45, 4, 15, 0, 22, 0, 3))])
            occ.fragment([(3, plate)], [(3, box)] + drilled)
        else:
            lx, ly, lz, t = 80.0, 60.0, 70.0, 8.0
            leg, hole_x = (10.0 if name == "thick" else t), (58.0 if name == "moved" else 50.0)
            out, _ = occ.fuse([(3, occ.addBox(0, 0, 0, lx, ly, t))], [(3, occ.addBox(0, 0, 0, leg, ly, lz))])
            out, _ = occ.cut(out, [(3, occ.addCylinder(hole_x, y, -1, 0, 0, t + 2, 5.0)) for y in (15.0, 45.0)]
                             + [(3, occ.addCylinder(-1, 30.0, 45.0, leg + 2, 0, 0, 6.0))])
            if name == "gusset":
                p = [occ.addPoint(t, 27, t), occ.addPoint(t + 24, 27, t), occ.addPoint(t, 27, t + 24)]
                loop = occ.addCurveLoop([occ.addLine(p[i], p[(i + 1) % 3]) for i in range(3)])
                prism = occ.extrude([(2, occ.addPlaneSurface([loop]))], 0, 6, 0)
                occ.fuse(out, [x for x in prism if x[0] == 3])
        occ.synchronize()
        assert len(gmsh.model.getEntities(3)) == (3 if name == "mixed" else 1)
        gmsh.write(str(path))
    finally:
        gmsh.finalize()
    return path


def face_at(topo: dict, axis: int, value: float) -> int:
    """The plane face of the report that lies in the plane (coordinate axis) = value."""
    (f,) = [f["tag"] for f in topo["faces"] if f["type"] == "Plane" and abs(f["bbox"][axis] - value) < 1e-6 and abs(f["bbox"][axis + 3] - value) < 1e-6]
    return f


# ---- jobs --------------------------------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def runs(tmp_path_factory) -> dict:
    """Every worker job of this file by name: {"summary" | "estimate", "out"} or {"topology"}, and what the service did
    in test 7."""
    base = tmp_path_factory.mktemp("wb4")
    parts = {name: built(base / "parts", name) for name in ("gusset", "mixed", "moved", "thick")}   # gmsh here: before the threads

    def geo(name: str) -> dict:
        rc, events, out = worker(base / f"{name}_geometry", parts.get(name) or corpus(name), {}, module="geometry_worker")
        assert rc == 0, (name, [e for e in events if e["event"] == "error"])
        return {"topology": json.loads((out / "topology.json").read_text())}

    def raw(name: str, part: str, gs: dict | None = None, mode: str = "mesh", **settings) -> dict:
        rc, events, out = worker(base / name, parts.get(part) or corpus(part), {"global_settings": {**HEX, **(gs or {})}, **settings}, mode, mesh_name="wb4")
        assert rc == 0, (name, [e for e in events if e["event"] == "error"])
        return {**next(e for e in events if e["event"] == "result"), "out": out}

    with ThreadPoolExecutor(4) as pool:
        topo = {name: pool.submit(geo, name) for name in ("H03", "H04", "gusset", "thick")}
        jobs = {
            "H04": pool.submit(raw, "H04", "H04"), "gusset": pool.submit(raw, "gusset", "gusset"), "H07": pool.submit(raw, "H07", "H07"),
            "C04": pool.submit(raw, "C04", "C04", {"size_mode": "manual", "max_size": 5.0}),
            "mixed": pool.submit(raw, "mixed", "mixed"),
            "H03_linear": pool.submit(raw, "H03_linear", "H03", {"element_order": 1}),
            "H03_estimate": pool.submit(raw, "H03_estimate", "H03", mode="estimate"),
            "service": pool.submit(service_flow, parts),
        }
        t = topo["H03"].result()["topology"]
        concave = t["bodies"][0]["sweep"]["partition"]["cuts"][0]["edges"][0]
        selections = [{"name": "BOTTOM", "entities": [{"dim": 2, "tag": face_at(t, 2, 0.0)}]},     # z = 0: under both legs
                      {"name": "SIDE", "entities": [{"dim": 2, "tag": face_at(t, 1, 0.0)}]},       # y = 0: the L itself
                      {"name": "CORNER", "entities": [{"dim": 1, "tag": concave}]}]                # the edge the cut starts from
        for name in ("H03", "H03_again"):
            jobs[name] = pool.submit(raw, name, "H03", named_selections=selections)
        # the cut of H03 as the settings keep it, carried to the bracket with the thicker leg, and a hex job with it
        cut = t["bodies"][0]["sweep"]["partition"]["cuts"][0]
        kept = with_fingerprints(MeshSettings.model_validate({"partitions": [{"id": "cut_h03", "body": {"dim": 3, "tag": 1}, "point": cut["point"], "normal": cut["normal"],
                                                                                "edges": [{"dim": 1, "tag": e} for e in cut["edges"]]}]}).model_dump(), t)
        carried, _ = remap_settings(kept, t, topo["thick"].result()["topology"])
        jobs["thick"] = pool.submit(raw, "thick", "thick", partitions=carried["partitions"])
        done = {k: f.result() for k, f in jobs.items()}
        done.update({f"{k}_geometry": f.result() for k, f in topo.items()})
    return {**done, "parts": parts, "thick_partitions": carried["partitions"]}


def service_flow(parts: dict[str, Path]) -> dict:
    """H03 through the service: its cut recorded, the recipe, the bracket replaced by one with its holes moved, a hex
    job. Returns what test 7 reads."""
    from fastapi.testclient import TestClient

    from mesh0_mesher.main import app

    client = TestClient(app)
    pid = client.post("/api/projects", json={"name": "wb4"}).json()["id"]
    f: dict = {}

    def upload(path: Path) -> dict:
        with path.open("rb") as fh:
            j = client.post(f"/api/projects/{pid}/geometry", files={"file": (path.name, fh, "application/step")}).json()
        assert wait(client, j["id"])["status"] == "succeeded"
        return client.get(f"/api/projects/{pid}/geometry/topology").json()

    def mesh() -> dict:
        proj = client.get(f"/api/projects/{pid}").json()
        j = wait(client, client.post(f"/api/projects/{pid}/meshes", json={"name": "wb4", "settings": proj["mesh_settings"]}).json()["id"])
        assert j["status"] == "succeeded", j.get("error")
        return client.get(f"/api/projects/{pid}/meshes/{j['result']['mesh_id']}").json()

    try:
        topo = upload(corpus("H03"))
        f["cuts"] = topo["bodies"][0]["sweep"]["partition"]["cuts"]
        s = client.get(f"/api/projects/{pid}/mesh-settings").json()
        f["empty"] = s["partitions"]
        s["global_settings"].update(HEX)
        s["partitions"] = [{"id": f"cut_{k}", "body": {"dim": 3, "tag": 1}, "point": c["point"], "normal": c["normal"],
                            "edges": [{"dim": 1, "tag": e} for e in c["edges"]]} for k, c in enumerate(f["cuts"])]
        assert client.put(f"/api/projects/{pid}/mesh-settings", json=s).status_code == 200
        f["saved"] = client.get(f"/api/projects/{pid}/mesh-settings").json()["partitions"]
        f["steps"] = client.get(f"/api/projects/{pid}/geometry/recipe").json()["steps"]
        f["moved_topology"] = upload(parts["moved"])
        f["moved"] = client.get(f"/api/projects/{pid}").json()["mesh_settings"]["partitions"]
        f["moved_mesh"] = mesh()
    finally:
        client.delete(f"/api/projects/{pid}")
    return f


def partition(run: dict) -> dict:
    return run["topology"]["bodies"][0]["sweep"]["partition"]


def on_interface(points: np.ndarray, interface: dict, tol: float = 1e-6) -> np.ndarray:
    """Which points (N, 3) lie on an interface of the report: in its plane, inside its outline (a rectangle along the axes)."""
    loop = np.asarray(interface["loop"])
    lo, hi = loop.min(axis=0), loop.max(axis=0)
    return ((points >= lo - tol) & (points <= hi + tol)).all(axis=1)


def all_faces(conn: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(the four corners of every element face (6 E, 4), its element, how many elements use that face)."""
    _, common, _, _ = oracles()
    faces = np.concatenate([conn[:, list(loop)] for loop in common.FACES["hex"]])
    owner = np.tile(np.arange(len(conn)), 6)
    _, inverse, count = np.unique(np.sort(faces, axis=1), axis=0, return_inverse=True, return_counts=True)
    return faces, owner, count[inverse.ravel()]


def quad_area(p: np.ndarray) -> np.ndarray:
    return 0.5 * (np.linalg.norm(np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]), axis=1) + np.linalg.norm(np.cross(p[:, 2] - p[:, 0], p[:, 3] - p[:, 0]), axis=1))


# ---- 1. cuts, blocks and interfaces ---------------------------------------------------------------------------------------
@pytest.mark.parametrize("gid,normal,at,axes,edges", [("H03", [1.0, 0.0, 0.0], 8.0, ["X", "Z"], 1), ("H04", [0.0, 0.0, 1.0], 8.0, ["Z", "X"], 2)])
def test_1_one_cut_two_blocks_one_four_sided_interface(runs, gid, normal, at, axes, edges):
    topo = runs[f"{gid}_geometry"]["topology"]
    sweep = topo["bodies"][0]["sweep"]
    assert sweep["class"] == "blocks" and sweep["summary"] == "2 blocks, 1 cut" and sweep["reason"] is None
    assert sweep["single_sweep"]["code"] == "round_imprint_on_wall"        # why it is not one sweep stays in the report
    assert topo["sweep"]["classes"] == {"one_to_one": 0, "stacked": 0, "revolve": 0, "blocks": 1, "none": 0} and topo["sweep"]["sweepable"] == 1
    part = sweep["partition"]
    (cut,), (face,) = part["cuts"], part["interfaces"]
    assert cut["normal"] == normal and cut["point"][normal.index(1.0)] == pytest.approx(at, abs=1e-9)
    # the cut starts from the body's own concave edges: straight lines of the report that lie in the cut plane
    by_tag = {e["tag"]: e for e in topo["edges"]}
    assert len(cut["edges"]) == edges and set(cut["edges"]) <= set(topo["bodies"][0]["edge_tags"])
    for e in cut["edges"]:
        k = normal.index(1.0)
        assert by_tag[e]["type"] == "Line" and by_tag[e]["bbox"][k] == pytest.approx(at, abs=1e-6) and by_tag[e]["bbox"][k + 3] == pytest.approx(at, abs=1e-6)
    assert [b["class"] for b in part["blocks"]] == ["one_to_one"] * 2 and [b["axis_label"] for b in part["blocks"]] == axes
    # one interface with four corners in the cut plane, its area the cut's: a face a mapped grid fits
    loop = np.asarray(face["loop"])
    assert face["blocks"] == [0, 1] and loop.shape == (4, 3) and np.allclose(loop @ np.asarray(normal), at, atol=1e-9)
    assert face["area"] == pytest.approx(480.0, rel=1e-12) == cut["area"]
    assert quad_area(loop[None])[0] == pytest.approx(480.0, rel=1e-12)
    # and the mesh has a tensor grid on it: (m + 1) x (n + 1) corner nodes for its m x n element faces
    res = runs[gid]
    conf = body(res)["conformal"]
    _, xyz, conn = deck_hexes(res["out"])
    corners = np.unique(conn[:, :8])
    here = xyz[corners][on_interface(xyz[corners], face)]
    free = [k for k in range(3) if k != normal.index(1.0)]
    m, n = (len(np.unique(np.round(here[:, k], 7))) - 1 for k in free)
    assert (m + 1) * (n + 1) == len(here) and m * n == conf["faces_between_blocks"] == 32


def test_1_a_gusset_bracket_is_cut_into_three_blocks(runs):
    topo = runs["gusset_geometry"]["topology"]
    sweep = topo["bodies"][0]["sweep"]
    part = sweep["partition"]
    assert sweep["class"] == "blocks" and len(part["blocks"]) == 3 and sweep["summary"] == f"3 blocks, {len(part['cuts'])} cuts"
    assert sum(b["volume"] for b in part["blocks"]) == pytest.approx(topo["bodies"][0]["volume"], rel=1e-9)
    # the gusset is a block of its own: a triangle (legs of 24) swept through its 6 mm
    gusset = min(part["blocks"], key=lambda b: b["volume"])
    assert gusset["volume"] == pytest.approx(0.5 * 24 * 24 * 6, rel=1e-9) and gusset["axis_label"] == "Y" and gusset["length"] == pytest.approx(6.0)
    # it meets each leg in one face; the legs meet in one
    assert sorted(tuple(i["blocks"]) for i in part["interfaces"]) == [(0, 1), (0, 2), (1, 2)]
    res = runs["gusset"]
    row = body(res)
    s = res["summary"]
    assert s["element_counts"] == {"C3D20R": s["num_elements"]} and row["class"] == "blocks" and len(row["blocks"]) == 3
    assert sorted(b["source_rule"] for b in row["blocks"]) == ["grid", "grid", "triangle"]
    assert row["conformal"]["free_faces_inside"] == 0 and s["gates"]["failed_elements"] == 0
    _, xyz, conn = deck_hexes(res["out"])
    skin(xyz, conn)
    sj = corner_scaled_jacobian(xyz, conn)
    assert sj.min() >= GATE_MIN and np.median(sj) >= GATE_MEDIAN, (sj.min(), np.median(sj))
    assert row["volume_error"] == pytest.approx(0.0, abs=1e-5)


# ---- 2. one conformal all-hex mesh ---------------------------------------------------------------------------------------
@pytest.mark.parametrize("gid,order", [("H03", 2), ("H04", 2), ("H03_linear", 1)])
def test_2_the_blocks_are_one_conformal_hex_mesh_inside_the_gate(runs, gid, order):
    res = runs[gid]
    s, row = res["summary"], body(res)
    assert s["element_counts"] == {{1: "C3D8I", 2: "C3D20R"}[order]: s["num_elements"]}, s["element_counts"]
    assert s["hex"]["method"] == "auto" and s["hex"]["hex_fraction"] == 1.0 and s["hex"]["tet_bodies"] == 0 and "ties" not in s["hex"]
    assert row["method"] == "sweep" and row["class"] == "blocks" and row["hex_fraction"] == 1.0 and "reason" not in row
    assert row["elements"] == s["num_elements"] == sum(b["elements"] for b in row["blocks"])
    assert all(b["elements"] == b["source_quads"] * b["layers"] and b["source_rule"] == "grid" for b in row["blocks"])
    assert s["gates"]["verdict"] in ("pass", "warn") and s["gates"]["failed_elements"] == 0
    _, xyz, conn = deck_hexes(res["out"])
    assert conn.shape == (s["num_elements"], 8 if order == 1 else 20) and len(xyz) == s["num_nodes"] == row["nodes"]
    sj = corner_scaled_jacobian(xyz, conn)
    assert sj.min() >= GATE_MIN and np.median(sj) >= GATE_MEDIAN, (sj.min(), np.median(sj))
    assert row["scaled_jacobian"]["min"] == pytest.approx(sj.min(), abs=1e-6) and row["scaled_jacobian"]["median"] == pytest.approx(float(np.median(sj)), abs=1e-6)
    # one piece: no face used three times, shared corners mean shared mid-side nodes, no two nodes in one place
    skin(xyz, conn)
    # the interface: no free face on it; every face on it is used twice, by one element of each block
    face = partition(runs[f"{gid.split('_')[0]}_geometry"])["interfaces"][0]
    k = int(np.argmax(np.ptp(np.asarray(face["loop"]), axis=0) < 1e-9))        # the axis the cut plane is normal to
    at = face["loop"][0][k]
    faces, owner, count = all_faces(conn[:, :8])
    centre = xyz[faces].mean(axis=1)
    inside = on_interface(centre, face) & (np.abs(xyz[faces][:, :, k] - at) < 1e-6).all(axis=1)
    assert inside.sum() == 2 * row["conformal"]["faces_between_blocks"] == 64 and (count[inside] == 2).all()
    side = np.sign(xyz[conn[owner[inside], :8]].mean(axis=1)[:, k] - at)
    assert (side != 0).all() and side.sum() == 0                         # as many elements on one side as on the other
    assert row["conformal"]["free_faces_inside"] == 0
    # volume: the hexahedra fill the body (the quadratic ones follow the holes; the linear ones cut their corners)
    assert abs(row["volume_error"]) <= (1e-5 if order == 2 else 1e-3)
    assert row["partition"]["blocks"] == 2 and row["partition"]["interfaces"] == 1 and row["partition"]["recorded"] is False
    assert abs(row["partition"]["volume_change"]) <= 1e-9


def test_2_no_surface_element_lies_on_a_cut(runs):
    """The model keeps the body's own faces: the quads classified on them are exactly the free faces of the hexahedra."""
    with Msh(runs["H03"]["out"]) as m:
        assert len(gmsh.model.getEntities(3)) == 1 and len(gmsh.model.getEntities(2)) == 11      # the body as imported
        (et, conn), = m.elements(3)
        hexes = [(0, 1, 2, 3), (4, 7, 6, 5), (0, 4, 5, 1), (1, 5, 6, 2), (2, 6, 7, 3), (3, 7, 4, 0)]
        uniq, count = np.unique(np.sort(np.concatenate([conn[:, list(f)] for f in hexes]), axis=1), axis=0, return_counts=True)
        free = {tuple(k) for k in uniq[count == 1].tolist()}
        on_faces: list[tuple] = []
        for _, tag in gmsh.model.getEntities(2):
            for t, q in m.elements(2, tag):
                assert t == 16, f"a surface element that is not a quadratic quad on face {tag}"
                on_faces += [tuple(k) for k in np.sort(q[:, :4], axis=1).tolist()]
    assert len(on_faces) == len(set(on_faces)) and set(on_faces) == free


def test_2_the_same_settings_give_the_same_deck(runs):
    decks = [hashlib.sha256((runs[k]["out"] / "mesh.inp").read_bytes()).hexdigest() for k in ("H03", "H03_again")]
    assert decks[0] == decks[1], "every block has a structured source: one deck"


# ---- 3. the partition keeps the body ---------------------------------------------------------------------------------------
@pytest.mark.parametrize("gid,divided", [("H03", 3), ("H04", 2), ("gusset", None)])
def test_3_the_partition_keeps_the_volume_and_every_face(runs, gid, divided):
    from mesh0_mesher.geometry_kernel import decompose, shapes

    solid = shapes.subshapes(shapes.read_cad(str(runs["parts"].get(gid) or corpus(gid))), "body")[0]
    d = decompose.decompose(solid, sections=False)
    assert d["status"] == "blocks" and d["reason"] is None
    volume = shapes.mass_properties(solid, 3)["mass"]
    assert d["volume_before"] == pytest.approx(volume, rel=1e-12) and abs(d["volume_after"] - volume) <= 1e-9 * volume
    assert sum(b["volume"] for b in d["blocks"]) == pytest.approx(volume, rel=1e-9)
    if gid in GEOMS:
        assert volume == pytest.approx(GEOMS[gid]["truth"]["volume"], rel=1e-9)
    # every face of a block lies on one face of the body or inside it, on a cut
    pieces: dict[tuple[int, int], list[float]] = {}
    for b in d["blocks"]:
        assert len(b["face_areas"]) == len(b["on"]["faces"])
        for (dim, num), area in zip(b["on"]["faces"], b["face_areas"]):
            assert dim in (2, 3), "a face of a block lies on an edge or a vertex of the body"
            pieces.setdefault((dim, num), []).append(area)
    # every face of the body is covered by its pieces, exactly
    faces = shapes.subshapes(solid, "face")
    for k, f in enumerate(faces, 1):
        assert sum(pieces[(2, k)]) == pytest.approx(shapes.mass_properties(f, 2)["mass"], rel=1e-9), f"face {k}"
    if divided is not None:
        assert sum(len(v) > 1 for key, v in pieces.items() if key[0] == 2) == divided     # the faces the cut runs across
    # what is inside is the interfaces, once from each side
    assert sorted(pieces[(3, 0)]) == pytest.approx(sorted(2 * [i["area"] for i in d["interfaces"]]), rel=1e-9)


def test_3_a_selection_on_a_divided_face_selects_all_its_pieces(runs):
    res = runs["H03"]
    d, index, elements = deck_of(res["out"])
    xyz = np.asarray(d.coords, dtype=float)
    used = np.unique(np.concatenate([c for _, c in elements.values()]))
    rows = lambda name: index[d.nsets[name]]   # noqa: E731
    # BOTTOM (z = 0) lies under both blocks: its node set is every node of the mesh in that plane
    bottom = rows("BOTTOM")
    assert set(bottom.tolist()) == set(used[np.abs(xyz[used, 2]) < 1e-9].tolist())
    assert (xyz[bottom, 0] < 8 - 1e-6).any() and (xyz[bottom, 0] > 8 + 1e-6).any() and (np.abs(xyz[bottom, 0] - 8) < 1e-9).sum() == 33
    # SIDE (y = 0) is the L itself: its facets tile the L exactly, with elements of both blocks
    side = rows("SIDE")
    assert set(side.tolist()) == set(used[np.abs(xyz[used, 1]) < 1e-9].tolist())
    _, common, _, _ = oracles()
    area, blocks = 0.0, set()
    for eid, k in d.surfaces["SIDE"]["faces"]:
        nodes = elements[int(eid)][1]
        quad = xyz[nodes[list(common.FACES["hex"][k - 1])]]
        assert np.abs(quad[:, 1]).max() < 1e-9
        area += float(quad_area(quad[None])[0])
        blocks.add(bool(xyz[nodes[:8], 0].mean() < 8))
    assert area == pytest.approx(80 * 8 + 8 * 62, rel=1e-9) and blocks == {True, False}
    # CORNER, the edge the cut starts from, is on the interface: an unbroken row of nodes along the whole edge
    y = np.sort(xyz[rows("CORNER"), 1])
    assert np.allclose(xyz[rows("CORNER")][:, [0, 2]], 8.0, atol=1e-9) and len(y) == 33
    assert y[0] == pytest.approx(0.0, abs=1e-9) and y[-1] == pytest.approx(60.0, abs=1e-9) and 0.5 < np.diff(y).min() and np.diff(y).max() < 2.5


# ---- 4. CalculiX ---------------------------------------------------------------------------------------------------------------
def test_4_h03_block_mesh_matches_a_converged_c3d10_mesh_without_a_tie(runs):
    ccx_check, _, _, inp_parse = oracles()
    if not ccx_check.find_ccx():
        pytest.skip("CalculiX (ccx) is not installed")
    res = runs["H03"]
    deck = (res["out"] / "mesh.inp").read_text()
    assert "*TIE" not in deck.upper() and inp_parse.parse(res["out"] / "mesh.inp").ties == []
    plane = lambda x: {"plane": {"point": [x, 0, 0], "normal": [1, 0, 0], "tol": 1e-6}}   # noqa: E731
    rep = ccx_check.run({"inp": str(res["out"] / "mesh.inp"), "fixed": plane(0), "load": {"on": plane(80), "force": [0, 0, -500]}, "timeout_s": 120})
    assert rep.status == "pass", rep.to_json()
    disp = ccx_check.parse_dat(Path(rep.extra["workdir"]) / "job.dat")["displacements"]["ORACLE_LOAD"]
    tip = -float(np.mean([v[2] for v in disp.values()]))
    assert abs(tip / H03_C3D10_TIP - 1.0) <= 0.02, (tip, H03_C3D10_TIP)


# ---- 5. no cut: tetrahedra, with the reason ---------------------------------------------------------------------------------
def test_5_a_boss_on_a_wall_is_not_cut_and_keeps_tetrahedra(runs):
    s = runs["H07"]["summary"]
    row = body(runs["H07"])
    assert s["element_counts"] == {"C3D10": s["num_elements"]}            # decision D2: tetrahedra, never subdivision
    assert s["hex"]["swept_bodies"] == 0 and s["hex"]["tet_bodies"] == 1 and s["hex"]["hex_fraction"] == 0.0
    assert row["method"] == "tet" and row["class"] == "none" and "partition" not in row and "blocks" not in row
    assert row["reason"]["code"] == "class_none" and row["no_partition"]["code"] == "no_cut"
    text = row["reason"]["text"]
    assert "a round imprint on a wall (face 7, Cylinder" in text and text.endswith("it has no straight concave edge between flat faces to cut at.")
    assert any(w.startswith("Body 1 is meshed with tetrahedra, not swept hexahedra.") and "round imprint on a wall" in w for w in s["warnings"])
    assert s["gates"]["verdict"] in ("pass", "warn")


def test_5_the_search_is_skipped_where_no_prism_block_can_be(runs):
    """A body with a face that is neither a plane, a cylinder nor an extrusion is answered at once (a large free-form
    body, or hundreds of such bodies in an assembly, must not pay for cuts that cannot help); concave edges are read
    from the topology, with no point classified against the solid."""
    import math

    from mesh0_mesher.geometry_kernel import decompose, shapes

    sphere = shapes.subshapes(shapes.read_cad(str(corpus("A03"))), "body")[0]
    d = decompose.decompose(sphere, sections=False)
    assert d["status"] == "none" and d["reason"]["code"] == "face_type" and "Sphere" in d["reason"]["text"] and d["cuts"] == []
    for gid, mids in (("H03", [[8.0, 30.0, 8.0]]), ("H04", [[46.0, 30.0, 8.0], [54.0, 30.0, 8.0]]), ("H07", []), ("A06", [])):
        solid = shapes.subshapes(shapes.read_cad(str(corpus(gid))), "body")[0]
        box = shapes.bbox(solid)
        found = decompose.concave_edges(solid, math.dist(box[:3], box[3:]))
        assert sorted([round(float(x), 9) for x in e["mid"]] for e in found) == mids, gid
        assert all(e["length"] == pytest.approx(60.0) for e in found)


# ---- 6. groups of bodies -------------------------------------------------------------------------------------------------------
def test_6_touching_boxes_are_one_conformal_hex_mesh(runs):
    res = runs["C04"]
    s = res["summary"]
    rows = {r["tag"]: r for r in s["per_body"]}
    assert s["element_counts"] == {"C3D20R": s["num_elements"]} and s["hex"]["swept_bodies"] == 3 and "ties" not in s["hex"]
    assert [rows[b]["conformal_with"] for b in (1, 2, 3)] == [[2, 3], [1, 3], [1, 2]]
    assert all(r["method"] == "sweep" and r["source_rung"] == "grid" and r["conformal"]["free_faces_inside"] == 0 for r in rows.values())
    assert sum(r["nodes"] for r in rows.values()) == s["num_nodes"]       # a node on a contact is counted with one body
    assert any(w == hex_blocks.CONFORMAL_NOTE.format(n=3, names="Body 1, Body 2, Body 3") for w in s["warnings"])
    assert not any(TIE_WARNING in w for w in s["warnings"])
    d, _, elements = deck_of(res["out"])
    assert d.ties == [] and "*TIE" not in (res["out"] / "mesh.inp").read_text().upper()
    # the bodies share the nodes on their contacts: 20 x 20 under each block
    sets = [k for k in d.elsets if k.startswith("BODY_")]
    nodes = [{int(n) for e in d.elsets[k] for n in elements[int(e)][1]} for k in sets]
    assert len(sets) == 3 and len(nodes[0] & nodes[1]) == len(nodes[0] & nodes[2]) == rows[1]["conformal"]["joined_nodes"] // 2 and not nodes[1] & nodes[2]
    # one piece whose skin is the skin of the union: the plate and two blocks less their two contacts, both sides
    _, xyz, conn = deck_hexes(res["out"])
    _, area = skin(xyz, conn)
    assert area == pytest.approx(2 * (100 * 60 + 100 * 10 + 60 * 10) + 2 * 6 * 20 * 20 - 4 * 20 * 20, rel=1e-9)
    assert sum(r["volume"] for r in rows.values()) == pytest.approx(GEOMS["C04"]["truth"]["volume"], rel=1e-9)
    status = validated(res, {"order": 2, "volume": GEOMS["C04"]["truth"]["volume"]})
    for name in ("winding_positive_jacobian", "mesh_volume_vs_truth", "body_elsets_disjoint", "body_elsets_cover_solids", "coincident_nodes"):
        assert status[name] == "pass", name


def test_6_a_body_that_cannot_be_swept_keeps_tetrahedra_beside_the_group(runs):
    res = runs["mixed"]
    s = res["summary"]
    rows = {r["tag"]: r for r in s["per_body"]}
    # the plate and the box on it: blocks of one mesh. The drilled block: no sweep direction and no cut
    assert rows[1]["conformal_with"] == [2] and rows[2]["conformal_with"] == [1] and rows[1]["method"] == rows[2]["method"] == "sweep"
    assert rows[3]["method"] == "tet" and rows[3]["reason"]["code"] == "class_none" and rows[3]["no_partition"]["code"] == "no_cut"
    assert s["hex"]["swept_bodies"] == 2 and s["hex"]["tet_bodies"] == 1 and s["hex"]["ties"] == 1
    assert s["hex"]["hex_fraction"] == pytest.approx((rows[1]["elements"] + rows[2]["elements"]) / s["num_elements"])
    assert set(s["element_counts"]) == {"C3D10", "C3D20R"} and s["element_counts"]["C3D10"] == rows[3]["elements"]
    d, _, elements = deck_of(res["out"])
    sets = [k for k in d.elsets if k.startswith("BODY_")]
    types = [{elements[int(e)][0] for e in d.elsets[k]} for k in sets]
    assert types == [{"C3D20R"}, {"C3D20R"}, {"C3D10"}]                     # a body is all hexahedra or none
    nodes = [{int(n) for e in d.elsets[k] for n in elements[int(e)][1]} for k in sets]
    assert nodes[0] & nodes[1] and not nodes[0] & nodes[2] and not nodes[1] & nodes[2]
    # one tie: the plate to the tetrahedra standing on it; none between the plate and the box
    assert [t["name"] for t in d.ties] == ["TIE1"]
    assert any(TIE_WARNING in w and "Body 1 to Body 3" in w for w in s["warnings"])
    assert any(w == hex_blocks.CONFORMAL_NOTE.format(n=2, names="Body 1, Body 2") for w in s["warnings"])
    status = validated(res, {"order": 2})
    for name in ("tie[TIE1].coincident", "tie[TIE1].no_shared_nodes", "body_elsets_disjoint", "winding_positive_jacobian"):
        assert status[name] == "pass", name


# ---- 7. a recorded cut on changed geometry --------------------------------------------------------------------------------------
def test_7_a_recorded_cut_is_found_again_on_a_changed_bracket(runs):
    f = runs["service"]
    assert f["empty"] == [] and len(f["cuts"]) == 1
    (saved,) = f["saved"]
    assert saved["outdated"] is False and saved["body"]["tag"] == 1 and [e["tag"] for e in saved["edges"]] == f["cuts"][0]["edges"]
    # the recipe: one partition step that names the body and the corner edge by their signatures
    (step,) = [s for s in f["steps"] if s["kind"] == "partition"]
    assert step["normal"] == [1.0, 0.0, 0.0] and step["point"] == f["cuts"][0]["point"] and step["enabled"] is True
    assert step["body"]["kind"] == "body" and step["body"]["size"] == pytest.approx(GEOMS["H03"]["truth"]["volume"], rel=1e-9)
    (edge,) = step["edges"]
    assert (edge["kind"], edge["type"], edge["size"]) == ("edge", "Line", pytest.approx(60.0)) and edge["centroid"] == pytest.approx([8.0, 30.0, 8.0])
    # the holes moved from x = 50 to 58: another body by its fingerprint, the same corner edge: the cut is kept
    (moved,) = f["moved"]
    assert moved["outdated"] is False and moved["unresolved"] == [] and moved["id"] == saved["id"]
    assert moved["body"]["fingerprint"]["size"] == pytest.approx(f["moved_topology"]["bodies"][0]["volume"]) and moved["edges"][0]["fingerprint"]["size"] == pytest.approx(60.0)
    new_cut = f["moved_topology"]["bodies"][0]["sweep"]["partition"]["cuts"][0]
    assert [e["tag"] for e in moved["edges"]] == new_cut["edges"]
    holes = sorted(fc["bbox"][0] for fc in f["moved_topology"]["faces"] if fc["type"] == "Cylinder" and fc["bbox"][2] < 1.0)
    assert holes == pytest.approx([53.0, 53.0], abs=1e-6)                    # it is the changed part
    row = f["moved_mesh"]["per_body"][0]
    assert row["class"] == "blocks" and row["partition"]["recorded"] is True and row["partition"]["blocks"] == 2
    assert row["partition"]["cuts"][0]["point"][0] == pytest.approx(8.0) and row["partition"]["cuts"][0]["normal"] == [1.0, 0.0, 0.0]
    assert f["moved_mesh"]["element_counts"] == {"C3D20R": row["elements"]} and row["conformal"]["free_faces_inside"] == 0


def test_7_a_cut_whose_edge_is_gone_is_marked_and_the_job_searches(runs):
    """A leg 10 thick instead of 8: the corner is another edge. The entry is kept, marked outdated and not applied: the
    job searches and cuts where the corner is now."""
    (thick,) = runs["thick_partitions"]
    assert thick["outdated"] is True and thick["id"] == "cut_h03" and thick["edges"] == []
    assert {(r["dim"], r["tag"]) for r in thick["unresolved"]} >= {(1, partition(runs["H03_geometry"])["cuts"][0]["edges"][0])}
    assert MeshSettings.model_validate({"partitions": [thick]}).recorded_cuts() == {}
    res = runs["thick"]
    row = body(res)
    assert row["class"] == "blocks" and row["partition"]["recorded"] is False and row["partition"]["cuts"][0]["point"][0] == pytest.approx(10.0)
    assert res["summary"]["element_counts"] == {"C3D20R": row["elements"]} and partition(runs["thick_geometry"])["cuts"][0]["point"][0] == pytest.approx(10.0)


def test_7_recorded_cuts_in_the_settings():
    cut = {"id": "cut_a", "body": {"dim": 3, "tag": 4}, "point": [8, 30, 8], "normal": [1, 0, 0], "edges": [{"dim": 1, "tag": 22}]}
    s = MeshSettings.model_validate({"partitions": [cut, {**cut, "id": "cut_b", "point": [8, 30, 20], "normal": [0, 0, 1], "edges": []},
                                                    {**cut, "id": "cut_off", "enabled": False}, {**cut, "id": "cut_old", "outdated": True},
                                                    {**cut, "id": "cut_other", "body": {"dim": 3, "tag": 7}}]})
    # per body, in list order; entries switched off or outdated are left to the search
    assert s.recorded_cuts() == {4: [{"point": [8.0, 30.0, 8.0], "normal": [1.0, 0.0, 0.0], "edges": [22]},
                                     {"point": [8.0, 30.0, 20.0], "normal": [0.0, 0.0, 1.0], "edges": []}],
                                 7: [{"point": [8.0, 30.0, 8.0], "normal": [1.0, 0.0, 0.0], "edges": [22]}]}
    assert MeshSettings().partitions == [] and MeshSettings().recorded_cuts() == {}


# ---- 8. what the page reads ---------------------------------------------------------------------------------------------------
def test_8_the_block_preview_reads_the_topology_report(runs):
    topo = runs["H03_geometry"]["topology"]
    part = partition(runs["H03_geometry"])
    box = np.asarray(topo["bodies"][0]["bbox"])
    for b in part["blocks"]:
        bb = np.asarray(b["bbox"])
        assert (bb[:3] >= box[:3] - 1e-6).all() and (bb[3:] <= box[3:] + 1e-6).all() and len(b["centroid"]) == 3 and b["volume"] > 0
    assert part["volume_after"] == pytest.approx(part["volume_before"], rel=1e-9)
    assert "section" not in part["blocks"][0] and "body_vertices" not in part      # the sections travel in hex mesh jobs only
    assert json.loads(json.dumps(part)) == part


def test_8_the_estimate_is_the_meshed_count(runs):
    est, s = runs["H03_estimate"]["estimate"], runs["H03"]["summary"]
    assert (est["elements"], est["nodes"]) == (s["num_elements"], s["num_nodes"])
    row = est["hex"]["per_body"][0]
    assert row["class"] == "blocks" and [b["elements"] for b in row["blocks"]] == [b["elements"] for b in body(runs["H03"])["blocks"]]
