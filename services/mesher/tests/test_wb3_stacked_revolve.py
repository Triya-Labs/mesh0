"""Wave B, PR-B3: stacked (many-to-one) and revolved swept hexahedra (geometry_kernel/arrangement.py,
worker/hex_stacked.py, the rings rule and the rounded corners of the grid rule in worker/quad_source.py).

The eight tests of docs/qa-audit/WAVE_B_PLAN.md section 5 (PR-B3). Each claim is checked against something the
sweeper did not compute: the deck read back by the audit oracles, gmsh as a calculator on the written .msh, the part's
construction (tests/corpus/generate_corpus.py), the manifest, or CalculiX.
  1. H01, H02, H05, B02, B05 come out 100 % hexahedra inside the scaled-Jacobian gate (min >= 0.35, median >= 0.85) as
     one conformal mesh: no face is used by three elements, two elements that share four corners share the mid-side
     nodes too, no two nodes lie in one place, and the faces used once are the skin of the part (their area is the CAD
     area). Each uses a structured source rule, so the same settings give the same deck.
  2. The element volumes sum to the CAD volume: 1e-9 relative on the flat-sided parts, 0.05 % on the curved ones.
  3. Pockets and bosses: the columns of the arrangement that are solid, times their heights, add up to the CAD volume
     (H02, G02); the column under G02's blind hole and under its engraved glyphs is void exactly in the pocket's
     interval; no element of H02 lies above the flange outside the hub, in the bore or in a bolt hole.
  4. A05 and H06 by revolve: the gate; every boundary node, mid-side nodes included, on the surface of revolution of
     the section the part was built from within 1e-9 of the diagonal; volume within 0.05 %. The audit row
     element_types/A05/hex2 (tests/agentic/suites/mesh_controls/element_types.test.ts) grades the same job.
  5. A 90 degree sector closes on its two plane ends: each carries the source mesh, in its plane; Pappus volume.
  6. CalculiX: the stepped shaft H01 with swept C3D20R within 2 % of a converged C3D10 mesh of the same part.
  7. B04 as imported and G02 after its Wave A recipe (the defeature steps of the manifest) pass the gate. G02 as
     imported (over the part cap) and G03 (its recipe is a virtual-topology step: PR-B5) are rows of
     tests/agentic/pilot/bench_wave_b.py hex, with five normal runs and the quadratic order of all of them.
  8. F03 (100 holes) is a one-to-one part: swept since PR-B2 (test 2 there pins its 2,291 quads; the grid rule this
     PR extends must keep them), re-run by the benchmark.
And what a sweep cannot do is said: a section with an elliptic edge keeps tetrahedra with the reason; edge divisions on
an edge along the sweep set the layers of its interval; inflation on a swept body is reported as not applied; the
estimate is the meshed count.

Every job of this file is started once, four at a time (the Wave B test budget, plan section 5).
"""
from __future__ import annotations

import hashlib
import json
import math
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import gmsh
import numpy as np
import pytest

from mesh0_mesher.worker import hex_stacked, hex_sweep, quad_source
from mesh0_mesher.worker.geometry_io import init_gmsh
from test_wb2_sweep_one_to_one import GATE_MEDIAN, GATE_MIN, GEOMS, Msh, body, corner_scaled_jacobian, corpus, deck_hexes, oracles, worker

pytestmark = pytest.mark.skipif(not GEOMS, reason="QA corpus not present")

STACKED = {"H01": "rings", "H02": "rings", "H05": "grid", "B02": "grid", "B05": "grid"}     # part: the source rule it gets
REVOLVED = {"A05": "disc", "H06": "mapped"}
FLAT = {"H05", "B02"}
# the 90 degree sector: this trapezoid in the (radius, z) half plane, turned from the x axis towards the y axis
SECTOR = [(10.0, 0.0), (20.0, 0.0), (18.0, 8.0), (12.0, 8.0)]
# H01 under 1 kN across its tip, C3D10 through the same oracle at three sizes (5,101 / 24,203 / 72,837 elements):
# 0.139445, 0.140419, 0.140774 mm. The finest is the reference (bench_wave_b.py oracle re-measures it)
H01_C3D10_TIP = 0.140774


def built(tmp: Path, name: str) -> Path:
    """Parts no corpus file has: "sector" (SECTOR turned through 90 degrees about z) and "ellipse_steps" (two elliptic
    cylinders, one on the other: a stacked body whose section edges are ellipses)."""
    path = tmp / f"{name}.brep"
    tmp.mkdir(parents=True, exist_ok=True)
    init_gmsh(1, 0)
    try:
        occ = gmsh.model.occ
        if name == "sector":
            pts = [occ.addPoint(r, 0, z) for r, z in SECTOR]
            loop = occ.addCurveLoop([occ.addLine(pts[i], pts[(i + 1) % 4]) for i in range(4)])
            occ.revolve([(2, occ.addPlaneSurface([loop]))], 0, 0, 0, 0, 0, 1, math.pi / 2)
        else:
            low = occ.extrude([(2, occ.addDisk(0, 0, 0, 12, 8))], 0, 0, 10)
            high = occ.extrude([(2, occ.addDisk(0, 0, 10, 8, 5))], 0, 0, 10)
            occ.fuse([x for x in low if x[0] == 3], [x for x in high if x[0] == 3])
        occ.synchronize()
        gmsh.write(str(path))
    finally:
        gmsh.finalize()
    return path


def recipe_g02() -> list[dict]:
    """G02's Wave A recipe: the four defeature steps at the limits of the manifest (test_wa4_defeature.py)."""
    limits = GEOMS["G02"]["truth"]["defeature"]["limits"]
    return [{"id": f"df_{k}", "name": k, "kind": "defeature", "enabled": True, "feature": k, "max_size": limits.get(k), "faces": []}
            for k in ("holes", "fillets", "chamfers", "text")]


# name: (part, global settings, mode, other settings). Hexahedral, quadratic unless element_order says otherwise
def _plan() -> dict[str, tuple]:
    plan: dict[str, tuple] = {gid: (gid, {}, "mesh", {}) for gid in (*STACKED, *REVOLVED)}
    plan.update({
        "H01_linear": ("H01", {"element_order": 1}, "mesh", {}), "A05_linear": ("A05", {"element_order": 1}, "mesh", {}),
        "H02_again": ("H02", {}, "mesh", {}), "H02_estimate": ("H02", {}, "estimate", {}),
        "H01_coarse": ("H01", {"fineness": 0.2, "deterministic": True}, "mesh", {}),
        "sector": ("sector", {}, "mesh", {}), "ellipse_steps": ("ellipse_steps", {}, "mesh", {}),
        "B04_linear": ("B04", {"element_order": 1, "deterministic": True}, "mesh", {}),
        "G02_recipe": ("G02", {"element_order": 1, "deterministic": True}, "mesh", {"defeature_steps": recipe_g02()}),
        "B02_topology": ("B02", {}, "geometry", {}),
    })
    return plan


@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    """Every job of this file, by name: {"summary" | "estimate" | "topology", "out"}. Started together on first use."""
    root = tmp_path_factory.mktemp("wb3")
    paths = {name: built(root / "parts", name) for name in ("sector", "ellipse_steps")}

    def one(item: tuple[str, tuple]) -> dict:
        name, (part, gs, mode, settings) = item
        path = paths.get(part) or corpus(part)
        if mode == "geometry":
            rc, events, out = worker(root / name, path, {}, module="geometry_worker")
            assert rc == 0, (name, [e for e in events if e["event"] == "error"])
            return {"topology": json.loads((out / "topology.json").read_text()), "out": out}
        full = {"global_settings": {"element_type": "hexahedral", "element_order": 2, **gs}, **settings}
        rc, events, out = worker(root / name, path, full, mode, mesh_name="wb3")
        assert rc == 0, (name, [e for e in events if e["event"] == "error"])
        return {**next(e for e in events if e["event"] == "result"), "out": out, "path": path}

    plan = _plan()
    with ThreadPoolExecutor(max_workers=4) as pool:
        done = dict(zip(plan, pool.map(one, plan.items())))
    done["_one"] = one
    return done


def gate(res: dict, order: int = 2) -> tuple[np.ndarray, np.ndarray]:
    """One swept part: all hexahedra of the type decision D3 names, inside the gate, by the deck read back.
    -> (coordinates, connectivity) of the deck."""
    s = res["summary"]
    assert s["element_counts"] == {{1: "C3D8I", 2: "C3D20R"}[order]: s["num_elements"]}, s["element_counts"]
    assert s["hex"]["method"] == "auto" and s["hex"]["hex_fraction"] == 1.0 and s["hex"]["tet_bodies"] == 0
    row = body(res)
    assert row["method"] == "sweep" and row["hex_fraction"] == 1.0 and row["elements"] == s["num_elements"]
    assert row["layers"] == sum(row.get("layers_per_interval", [row["layers"]])) and row["elements"] <= row["source_quads"] * row["layers"]
    assert s["gates"]["verdict"] in ("pass", "warn") and s["gates"]["failed_elements"] == 0
    _, xyz, conn = deck_hexes(res["out"])
    assert conn.shape == (s["num_elements"], 8 if order == 1 else 20)
    sj = corner_scaled_jacobian(xyz, conn)
    assert sj.min() >= GATE_MIN and np.median(sj) >= GATE_MEDIAN, (sj.min(), np.median(sj))
    assert row["scaled_jacobian"]["min"] == pytest.approx(sj.min(), abs=1e-6)
    assert row["scaled_jacobian"]["median"] == pytest.approx(float(np.median(sj)), abs=1e-6)
    return xyz, conn


def skin(xyz: np.ndarray, conn: np.ndarray) -> tuple[np.ndarray, float]:
    """The mesh is one conformal piece (see the module text). -> (its free faces as rows of node indices, corners
    first; their area from the corner nodes)."""
    _, common, _, _ = oracles()
    mids = common.FACE_MIDS[("hex", 20)] if conn.shape[1] == 20 else [()] * 6
    faces = np.concatenate([conn[:, list(loop) + list(m)] for loop, m in zip(common.FACES["hex"], mids)])
    _, inverse, count = np.unique(np.sort(faces[:, :4], axis=1), axis=0, return_inverse=True, return_counts=True)
    assert count.max() == 2, "a face is used by three elements"
    assert len(np.unique(np.sort(faces, axis=1), axis=0)) == len(count), "two elements share the corners of a face but not its mid-side nodes"
    used = np.unique(conn)
    assert len(np.unique(np.round(xyz[used], 7), axis=0)) == len(used), "two nodes in one place"
    free = faces[count[inverse.ravel()] == 1]
    p = xyz[free[:, :4]]
    area = 0.5 * (np.linalg.norm(np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]), axis=1)
                  + np.linalg.norm(np.cross(p[:, 2] - p[:, 0], p[:, 3] - p[:, 0]), axis=1)).sum()
    return free, float(area)


def outline_distance(r: np.ndarray, z: np.ndarray, polygon: list[tuple[float, float]]) -> np.ndarray:
    """Distance of the points (r, z) of the half plane to a closed polygon."""
    p = np.stack([r, z], axis=1)
    best = np.full(len(p), np.inf)
    for a, b in zip(polygon, polygon[1:] + polygon[:1]):
        a, b = np.asarray(a), np.asarray(b)
        t = np.clip(((p - a) @ (b - a)) / ((b - a) @ (b - a)), 0.0, 1.0)
        best = np.minimum(best, np.linalg.norm(p - (a + t[:, None] * (b - a)), axis=1))
    return best


# ---- 1. the stacked parts: all hexahedra, inside the gate, one conformal mesh ------------------------------------------------
@pytest.mark.parametrize("gid", sorted(STACKED))
def test_1_stacked_parts_are_one_conformal_hex_mesh_inside_the_gate(runs, gid):
    res = runs[gid]
    xyz, conn = gate(res)
    row = body(res)
    assert row["class"] == "stacked" and row["cap_levels"] == len(row["layers_per_interval"]) + 1 >= 3
    assert row["source_rung"] == STACKED[gid] and row["source_rung"] in quad_source.STRUCTURED
    assert row["straightened"] == 0 and row["controls_not_applied"] == []
    _, area = skin(xyz, conn)
    truth = GEOMS[gid]["truth"]["area"]
    assert abs(area / truth - 1.0) <= (1e-9 if gid in FLAT else 0.02), (gid, area, truth)
    if gid in FLAT:
        # a flat-sided part: every mid-side node is the middle of its edge (and the face table above is the deck's)
        _, common, _, _ = oracles()
        for k, (a, b) in enumerate(common.EDGES["hex"]):
            assert np.allclose(xyz[conn[:, 8 + k]], 0.5 * (xyz[conn[:, a]] + xyz[conn[:, b]]), atol=1e-9)


def test_1_linear_order_and_the_same_deck_twice(runs):
    xyz, conn = gate(runs["H01_linear"], order=1)
    skin(xyz, conn)
    assert body(runs["H01_linear"])["source_rung"] == "rings"
    decks = [hashlib.sha256((runs[k]["out"] / "mesh.inp").read_bytes()).hexdigest() for k in ("H02", "H02_again")]
    assert decks[0] == decks[1], "the rings rule with bolt holes is a structured rule: one deck"


def test_1_the_estimate_is_the_meshed_count(runs):
    est, s = runs["H02_estimate"]["estimate"], runs["H02"]["summary"]
    assert (est["elements"], est["nodes"]) == (s["num_elements"], s["num_nodes"])
    assert est["hex"]["per_body"][0]["layers_per_interval"] == body(runs["H02"])["layers_per_interval"]


# ---- 2. volume --------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("gid", sorted([*STACKED, *REVOLVED]))
def test_2_element_volumes_sum_to_the_cad_volume(runs, gid):
    tol = 1e-9 if gid in FLAT else 5e-4
    truth = GEOMS[gid]["truth"]["volume"]
    with Msh(runs[gid]["out"]) as m:
        got = m.volume()
    assert abs(got / truth - 1.0) <= tol, (gid, got, truth)
    assert abs(body(runs[gid])["volume_error"]) <= tol


# ---- 3. pockets and bosses ----------------------------------------------------------------------------------------------------
def section_of(gid: str) -> dict:
    from mesh0_mesher.geometry_kernel import arrangement, shapes, sweep

    solid = shapes.subshapes(shapes.read_cad(str(corpus(gid))), "body")[0]
    report = sweep.analyse_body(solid)
    assert report["class"] == "stacked"
    return arrangement.stacked(solid, report)


def solid_intervals(sec: dict, face: int) -> list[bool]:
    return [sec["face_class"][face][s] == [3, 0] for s in range(1, sec["stations"], 2)]


@pytest.mark.parametrize("gid", ["H02", "G02"])
def test_3_solid_columns_of_the_arrangement_add_up_to_the_body(gid):
    sec = section_of(gid)
    heights = np.diff(sec["levels"])
    assert len(heights) == (sec["stations"] - 1) // 2
    volume = sum(f["area"] * float(heights[solid_intervals(sec, i)].sum()) for i, f in enumerate(sec["faces"]))
    assert volume == pytest.approx(GEOMS[gid]["truth"]["volume"], rel=1e-7)
    # no column is solid at one end only of an interval it is void in: a face of the section is inside or outside
    for i in range(len(sec["faces"])):
        assert all(c in ([3, 0], [-1, 0]) for c in sec["face_class"][i][1::2])


def test_3_the_column_under_a_pocket_is_void_exactly_in_its_interval():
    sec = section_of("G02")
    assert np.allclose(sec["levels"], [0.0, 15.0, 19.9, 20.0])       # bottom, the blind hole's floor, the glyphs' floor, top
    origin, eu, ev = (np.asarray(sec[k], dtype=float) for k in ("origin", "eu", "ev"))

    def faces_at(x: float, y: float) -> list[int]:
        """The section faces whose inside point lies within 0.3 of (x, y) (every pocket here is narrower than that)."""
        uv = np.array([(np.array([x, y, 0.0]) - origin) @ eu, (np.array([x, y, 0.0]) - origin) @ ev])
        return [i for i, f in enumerate(sec["faces"]) if np.linalg.norm(np.asarray(f["point"]) - uv) <= 0.3]

    def face_at(x: float, y: float) -> int:
        near = faces_at(x, y)
        assert len(near) == 1, (x, y, near)
        return near[0]

    blind = face_at(10.0, 30.0)                                        # radius 0.5, from z = 15 up
    assert sec["faces"][blind]["area"] == pytest.approx(math.pi * 0.25, rel=1e-9)
    assert solid_intervals(sec, blind) == [True, False, False]
    assert faces_at(10.0, 10.0) == []            # the through hole has no cap at any level: no face of the section
    feats = [f for f in GEOMS["G02"]["truth"]["defeature"]["features"] if f["kind"] == "text"]
    block = max(range(len(sec["faces"])), key=lambda i: sec["faces"][i]["area"])
    glyphs = set(range(len(sec["faces"]))) - {blind, block}            # the strokes of "LIT", engraved 0.1 deep
    assert {face_at(*f["at"][:2]) for f in feats} <= glyphs
    assert sum(sec["faces"][g]["area"] for g in glyphs) * 0.1 == pytest.approx(sum(f["volume"] for f in feats), rel=1e-9)
    for g in glyphs:
        assert solid_intervals(sec, g) == [True, True, False]
    assert solid_intervals(sec, block) == [True, True, True]


def test_3_no_element_of_the_flange_lies_in_a_void(runs):
    xyz, conn = deck_hexes(runs["H02"]["out"])[1:]
    c = xyz[conn[:, :8]].mean(axis=1)
    r = np.hypot(c[:, 0], c[:, 1])
    hub = c[:, 2] > 12.0
    assert hub.any() and (~hub).any() and r.min() > 12.0 * math.cos(math.pi / 8)
    assert r[hub].max() < 22.0 and r[~hub].max() < 50.0
    for k in range(6):                                                 # the bolt holes: radius 4 on a circle of 37
        centre = 37.0 * np.array([math.cos(k * math.pi / 3), math.sin(k * math.pi / 3)])
        assert np.linalg.norm(c[~hub, :2] - centre, axis=1).min() > 4.0
    row = body(runs["H02"])
    assert len(row["layers_per_interval"]) == 2 and row["elements"] < row["source_quads"] * row["layers"]


# ---- 4. revolve ---------------------------------------------------------------------------------------------------------------
# the sections the parts were built from (generate_corpus.py): (radius, z)
H06_SECTION = [(18.0, 0.0), (40.0, 0.0), (30.0, 30.0), (18.0, 30.0)]


@pytest.mark.parametrize("gid", sorted(REVOLVED))
def test_4_revolved_parts_pass_the_gate_with_their_boundary_on_the_cad(runs, gid):
    res = runs[gid]
    xyz, conn = gate(res)
    row = body(res)
    assert row["class"] == "revolve" and row["angle"] == pytest.approx(360.0) and row["source_rung"] == REVOLVED[gid]
    assert np.allclose(np.abs(row["axis"]), [0, 0, 1]) and row["layers"] >= 12 and row["straightened"] == 0
    assert row["elements"] == row["source_quads"] * row["layers"]
    free, area = skin(xyz, conn)                                       # the turn closes on itself: the skin is the CAD's
    assert abs(area / GEOMS[gid]["truth"]["area"] - 1.0) <= 0.02
    p = xyz[np.unique(free)]
    r, z = np.hypot(p[:, 0], p[:, 1]), p[:, 2]
    away = np.abs(np.hypot(r - 60.0, z) - 10.0) if gid == "A05" else outline_distance(r, z, H06_SECTION)
    box = GEOMS[gid]["truth"]["bbox"]
    diag = math.dist(box[:3], box[3:])
    assert away.max() <= 1e-9 * diag, (gid, away.max())
    assert row["cad_deviation"] <= 1e-9 * diag
    assert abs(row["volume_error"]) <= 5e-4


def test_4_the_torus_in_linear_hexahedra(runs):
    xyz, conn = gate(runs["A05_linear"], order=1)
    skin(xyz, conn)
    assert body(runs["A05_linear"])["class"] == "revolve"


# ---- 5. a sector closes on its plane ends -------------------------------------------------------------------------------------
def test_5_a_90_degree_sector_closes_on_its_two_plane_ends(runs):
    res = runs["sector"]
    xyz, conn = gate(res)
    row = body(res)
    assert row["class"] == "revolve" and row["angle"] == pytest.approx(90.0) and row["source_rung"] == "mapped"
    assert row["elements"] == row["source_quads"] * row["layers"]
    free, _ = skin(xyz, conn)
    tol = 1e-9 * 30.0
    p = xyz[free]                                                      # (faces, 8, 3)
    start, end = (np.abs(p[:, :, 1]) <= tol).all(axis=1), (np.abs(p[:, :, 0]) <= tol).all(axis=1)
    assert start.sum() == end.sum() == row["source_quads"]
    # the rest of the skin is the turned outline, and nothing lies outside the quarter turn
    rest = p[~start & ~end].reshape(-1, 3)
    assert outline_distance(np.hypot(rest[:, 0], rest[:, 1]), rest[:, 2], SECTOR).max() <= tol
    assert xyz[np.unique(conn)][:, :2].min() >= -tol
    # each end carries the whole section: its area, and Pappus for the volume (area x path of the centroid)
    for flat in (start, end):
        q = p[flat][:, :4]
        area = 0.5 * (np.linalg.norm(np.cross(q[:, 1] - q[:, 0], q[:, 2] - q[:, 0]), axis=1)
                      + np.linalg.norm(np.cross(q[:, 2] - q[:, 0], q[:, 3] - q[:, 0]), axis=1)).sum()
        assert area == pytest.approx(64.0, rel=1e-9)
    with Msh(res["out"]) as m:
        assert m.volume() == pytest.approx(64.0 * 15.0 * math.pi / 2.0, rel=5e-4)


# ---- 6. CalculiX ----------------------------------------------------------------------------------------------------------------
def test_6_h01_swept_c3d20r_matches_a_converged_c3d10_mesh(runs):
    ccx_check, _, _, _ = oracles()
    if not ccx_check.find_ccx():
        pytest.skip("CalculiX (ccx) is not installed")
    res = runs["H01_coarse"]
    gate(res)
    rep = ccx_check.run({"inp": str(res["out"] / "mesh.inp"), "fixed": {"plane": {"point": [0, 0, 0], "normal": [1, 0, 0], "tol": 1e-6}},
                         "load": {"on": {"plane": {"point": [160, 0, 0], "normal": [1, 0, 0], "tol": 1e-6}}, "force": [0, 0, -1000]}, "timeout_s": 120})
    assert rep.status == "pass", rep.to_json()
    disp = ccx_check.parse_dat(Path(rep.extra["workdir"]) / "job.dat")["displacements"]["ORACLE_LOAD"]
    tip = -float(np.mean([v[2] for v in disp.values()]))
    assert abs(tip / H01_C3D10_TIP - 1.0) <= 0.02, (tip, H01_C3D10_TIP)


# ---- 7. the parts that carry small features -------------------------------------------------------------------------------------
def test_7_b04_as_imported_and_g02_after_its_recipe_pass_the_gate(runs):
    xyz, conn = gate(runs["B04_linear"], order=1)
    skin(xyz, conn)
    row = body(runs["B04_linear"])
    assert row["class"] == "stacked" and row["source_rung"] == "grid" and row["scaled_jacobian"]["min"] >= 0.7
    assert any("aspect ratio" in x for x in row["size_limits"])        # the sliver step sets a thin layer, and the report says so
    # G02 with its small features removed is a prism with one hole: a one-to-one sweep
    res = runs["G02_recipe"]
    gate(res, order=1)
    assert body(res)["class"] == "one_to_one" and any("Defeaturing removed 8 features" in w for w in res["summary"]["warnings"])


# ---- what a sweep does not take, and the controls it does -------------------------------------------------------------------------
def test_a_section_with_an_elliptic_edge_keeps_tetrahedra_with_the_reason(runs):
    s = runs["ellipse_steps"]["summary"]
    row = body(runs["ellipse_steps"])
    assert s["element_counts"] == {"C3D10": s["num_elements"]} and row["method"] == "tet" and row["class"] == "stacked"
    assert row["reason"]["code"] == "section_curve" and "Ellipse" in row["reason"]["text"]
    assert any(w.startswith("Body 1 is meshed with tetrahedra, not swept hexahedra.") for w in s["warnings"])
    assert {"section", "section_curve", "section_class", "not_covered"} <= set(hex_sweep.REASON_TEXT)
    assert hex_sweep.SWEPT_CLASSES == ("one_to_one", "stacked", "revolve", "blocks") and hex_stacked.MAX_TURN_PER_LAYER == pytest.approx(math.radians(30.0))


def test_controls_on_a_stacked_body(runs):
    topo = runs["B02_topology"]["topology"]
    sweep = topo["bodies"][0]["sweep"]
    edges = {e["tag"]: e for e in topo["edges"]}
    # an edge of the cavity: along the sweep, in the upper interval only (1.5 to 40)
    link = next(t for t in sweep["linking_edges"] if edges[t]["length"] == pytest.approx(38.5))
    control = {"name": "Seven", "kind": "edge", "entities": [{"dim": 1, "tag": link}], "num_divisions": 7}
    inflation = {"name": "Wall layers", "scope": "body", "entities": [{"dim": 3, "tag": 1}]}
    res = runs["_one"](("B02_controls", ("B02", {}, "mesh", {"sizing_controls": [control], "inflation_controls": [inflation]})))
    gate(res)
    row, plain = body(res), body(runs["B02"])
    assert row["layers_per_interval"] == [plain["layers_per_interval"][0], 7]
    assert len(row["controls_not_applied"]) == 1 and "Inflation 'Wall layers' is not applied to swept body 1" in row["controls_not_applied"][0]
    z = np.unique(np.round(deck_hexes(res["out"])[1][:, 2], 9))
    assert np.allclose(z[z >= 1.5 - 1e-9][::2], np.linspace(1.5, 40.0, 8))      # quadratic: every second level is a layer boundary
