"""Wave A, PR-A5: virtual topology 2.0 (strip-face and short-edge suppression before surface meshing).

The eight tests of docs/qa-audit/WAVE_A_PLAN.md section 5 (PR-A5) on corpus part G03 (a block with a 2 micron step,
a 2 micron chamfer strip and a 4 micron tangent sliver, each 15 mm long), each proving its claim with a number:
  1. As imported, the default mesh of G03 has elements at or below the SICN fail threshold (verdict FAIL).
  2. With the two operations at the automatic limit: 0 failing elements, verdict PASS or WARN, volume change < 0.01 %.
  3. Every surface node of that mesh lies on a face of the ORIGINAL CAD (distance measured by the OCP kernel).
  4. No mesh edge is shorter than the limit any more (before: 2 micron mesh edges), and no CAD edge either.
  5. The tangent sliver: mid-side nodes of the merged nose faces stay on the cylinder (curved, not straightened).
  6. The quality gate constants are the ones on main (pinned here; this PR must not move them).
  7. The 30 degree limit for user compounds is unchanged: a 90 degree pair on the collapsed model is still refused.
  8. CalculiX: the collapsed G03 solves, and its tip deflection is within 1 % of the same block built without the
     three strips (same load, same mesh settings); reactions balance the applied load in both runs.
Then the kernel module, the operation plumbing (statuses, hash, old projects) and the "nothing to do" path.
OCP is imported only inside test functions, through the kernel package, as the product does.
"""
from __future__ import annotations

import json
import math
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import gmsh
import numpy as np
import pytest

from mesh0_mesher.models import CollapseEdgesOperation, MergeFacesOperation, MeshSettings, SplitOperation
from mesh0_mesher.remap import geometry_hash
from mesh0_mesher.worker import quality as Q
from mesh0_mesher.worker import virtual_topology as wvt
from mesh0_mesher.worker.geometry_io import init_gmsh
from mesh0_mesher.worker.mesh_worker import VT_MAX_ANGLE
from test_pipeline import result_of, run_worker

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]
CORPUS = REPO / "tests" / "corpus"
G03 = CORPUS / "G" / "G03_block_strip_faces.step"
A01 = CORPUS / "A" / "A01_cube_100.step"
B03 = CORPUS / "B" / "B03_block_tiny_fillet_chamfer.step"

pytestmark = pytest.mark.skipif(not G03.exists(), reason="QA corpus not present")

# G03 by construction (tests/corpus/generate_corpus.py): profile in xz, extruded 15 mm along y
L, STEP, CHAMFER, SLIVER = 15.0, 0.002, 0.002, 0.004
ZT = 10.0 + STEP
R = ZT / 2                      # nose cylinder: axis along y through (5, R)
DIAG = math.sqrt((35 + R) ** 2 + L ** 2 + ZT ** 2)
LIMIT = wvt.AUTO_FRACTION * DIAG   # the automatic limit, 4.4 micron here


def entry() -> dict:
    return next(g for g in json.loads((CORPUS / "manifest.json").read_text())["geometries"] if g["id"] == "G03")


def vt_ops(limit: float = LIMIT) -> list[dict]:
    return [{"id": "op_strips", "kind": "merge_faces", "max_width": limit},
            {"id": "op_edges", "kind": "collapse_edges", "max_length": limit}]


def mesh_job(job: Path, source: Path, operations: list[dict] | None = None, **settings) -> dict:
    payload = {"source_path": str(source), "filename": source.name, "out_dir": str(job / "out"), "mode": "mesh",
               "settings": {"global_settings": {}, "operations": operations or [], **settings},
               "body_names": {"1": "Main"}, "mesh_name": "t"}
    return result_of(run_worker("mesh0_mesher.worker.mesh_worker", job, payload))["summary"]


def geometry_job(job: Path, source: Path, operations: list[dict] | None = None) -> dict:
    payload = {"source_path": str(source), "filename": source.name, "healing": {}, "operations": operations or [],
               "out_dir": str(job / "out")}
    run_worker("mesh0_mesher.worker.geometry_worker", job, payload)
    return json.loads((job / "out" / "topology.json").read_text())


def rule(summary: dict, rule_id: str) -> int:
    return next(r["count"] for r in summary["gates"]["rules"] if r["id"] == rule_id)


def read_msh(path: Path) -> dict:
    """Nodes, 6-node surface triangles (as rows of node indices) and the summed element volume of a .msh file."""
    init_gmsh(1, 0)
    try:
        gmsh.open(str(path))
        tags, xyz, _ = gmsh.model.mesh.getNodes()
        index = np.full(int(tags.max()) + 1, -1, dtype=np.int64)
        index[tags.astype(np.int64)] = np.arange(len(tags))
        types, _, nodes = gmsh.model.mesh.getElements(2)
        tris = np.vstack([index[n.astype(np.int64)].reshape(-1, gmsh.model.mesh.getElementProperties(t)[3])
                          for t, n in zip(types, nodes)])
        _, vol_tags, _ = gmsh.model.mesh.getElements(3)
        volume = float(np.sum(gmsh.model.mesh.getElementQualities(np.concatenate(vol_tags).tolist(), "volume")))
        return {"xyz": xyz.reshape(-1, 3), "tris": tris, "volume": volume}
    finally:
        gmsh.finalize()


def corner_edge_lengths(m: dict) -> np.ndarray:
    t = m["tris"]
    e = np.vstack([t[:, [0, 1]], t[:, [1, 2]], t[:, [2, 0]]])
    return np.linalg.norm(m["xyz"][e[:, 0]] - m["xyz"][e[:, 1]], axis=1)


def clean_twin(path: Path) -> None:
    """G03 without its three strips: flat top at z = 10, sharp corner at (40, 10), nose of radius 5 in two faces."""
    init_gmsh(1, 0)
    try:
        gmsh.model.add("g03_clean")
        occ = gmsh.model.occ
        p = [occ.addPoint(x, 0, z) for x, z in ((5, 0), (40, 0), (40, 10), (5, 10))]
        lines = [occ.addLine(p[i], p[i + 1]) for i in range(3)]
        centre, mid = occ.addPoint(5, 0, 5), occ.addPoint(0, 0, 5)
        arcs = [occ.addCircleArc(p[3], centre, mid), occ.addCircleArc(mid, centre, p[0])]
        occ.extrude([(2, occ.addPlaneSurface([occ.addCurveLoop(lines + arcs)]))], 0, L, 0)
        occ.remove([(0, centre)])
        occ.synchronize()
        gmsh.write(str(path))
    finally:
        gmsh.finalize()


@pytest.fixture(scope="module")
def runs(tmp_path_factory) -> dict:
    """The worker runs every test below reads: G03 as imported, G03 with the two operations, and the clean twin."""
    base = tmp_path_factory.mktemp("wa5")
    twin = base / "g03_clean.step"
    clean_twin(twin)
    # "before" is G03 as gmsh meshes it: since Wave C PR-C2 the repair loop rescues that mesh, so the unrepaired
    # failure this file is about is pinned to repair "off"; "repaired" is the same job with the default settings
    out = {"dir": base, "before": mesh_job(base / "before", G03, global_settings={"repair": "off"}),
           "repaired": mesh_job(base / "repaired", G03),
           "after": mesh_job(base / "after", G03, vt_ops()), "clean": mesh_job(base / "clean", twin)}
    out["topo_before"] = geometry_job(base / "geo_before", G03)
    out["topo_after"] = geometry_job(base / "geo_after", G03, vt_ops())
    out["mesh_before"] = read_msh(base / "before" / "out" / "mesh.msh")
    out["mesh_after"] = read_msh(base / "after" / "out" / "mesh.msh")
    return out


# ---------------------------------------------------------------------------------------------------------------
# the eight plan tests
# ---------------------------------------------------------------------------------------------------------------
def test_1_g03_as_imported_fails_the_default_mesh(runs):
    s = runs["before"]
    assert s["gates"]["verdict"] == "fail"
    assert rule(s, "sicn_fail") + rule(s, "inverted") >= 1 and s["gates"]["failed_elements"] >= 1
    assert "virtual_topology" not in s          # no operation, no report
    # the corpus entry says the same, so the generic mesh sweeps do not grade this part
    assert entry()["mesh_expect"]["should_mesh"] is False and entry()["mesh_expect"]["repair"]["verdict_off"] == "fail"


def test_1_g03_as_imported_with_the_default_repair_passes_the_gate(runs):
    """The row beside the pinned one (Wave C PR-C2, graded in full by test_wc2_sliver_repair.py): with the default
    settings the repair loop leaves no failing element, without any geometry operation."""
    s, off = runs["repaired"], runs["before"]
    assert s["gates"]["verdict"] in entry()["mesh_expect"]["repair"]["verdict_auto"] and s["gates"]["failed_elements"] == 0
    assert s["repair"]["status"] == "repaired" and s["repair"]["after"]["failing"] == 0
    assert s["repair"]["before"]["failing"] >= off["gates"]["failed_elements"] - 5 > 50      # normal runs differ by a few elements
    assert "virtual_topology" not in s and off["repair"]["status"] == "off"


def test_2_g03_after_the_automatic_operations_has_no_failing_element(runs):
    s = runs["after"]
    assert s["gates"]["verdict"] in ("pass", "warn") and s["gates"]["failed_elements"] == 0
    assert [rule(s, r) for r in ("sicn_fail", "inverted", "jacobian_fail", "non_finite")] == [0, 0, 0, 0]
    assert s["element_counts"].get("C3D10", 0) == s["num_elements"] > 5000 and not s["retries"]
    # what was done is in the summary: engine, counts, deviation, volume before and after (no silent simplification)
    vt = s["virtual_topology"]
    assert vt["engine"] == "ocp" and vt["applied"] and vt["strip_faces"] == 3 and vt["short_edges"] == 0 and not vt["skipped"]
    assert sorted(round(c["width"], 6) for c in vt["collapsed"]) == sorted([STEP, CHAMFER, SLIVER])
    assert vt["max_deviation"] <= SLIVER * (1 + 1e-6)
    assert abs(vt["volume_delta_percent"]) < 0.01
    assert abs(vt["volume_before"] - entry()["truth"]["volume"]) <= 1e-9 * vt["volume_before"]
    line = [w for w in s["warnings"] if w.startswith("Virtual topology: 3 strip faces suppressed by the OCP kernel")]
    assert len(line) == 1 and "largest deviation 0.004 mm" in line[0] and "%" in line[0]
    # and the meshed volume moved by less than 0.01 % against the mesh of the part as imported
    before, after = runs["mesh_before"]["volume"], runs["mesh_after"]["volume"]
    assert abs(after - before) / before * 100 < 0.01


def test_3_surface_nodes_lie_on_the_original_cad(runs):
    """Corner and mid-side nodes of every surface triangle of the collapsed model's mesh, measured against the
    faces of the file as written by the CAD system (not the collapsed shape)."""
    from mesh0_mesher.geometry_kernel import _ocp as O
    from mesh0_mesher.geometry_kernel import shapes

    original = shapes.read_cad(str(G03))
    m = runs["mesh_after"]
    ids = np.unique(m["tris"])
    assert len(ids) > 3000
    worst = 0.0
    for i in ids:
        vertex = O.BRepBuilderAPI_MakeVertex(O.gp_Pnt(*map(float, m["xyz"][i]))).Vertex()
        worst = max(worst, O.BRepExtrema_DistShapeShape(vertex, original).Value())
    assert worst <= 1e-6 * DIAG, f"a surface node is {worst:.3g} mm off the original CAD"
    # the reported deviation is the bound for the element faces between those nodes
    assert runs["after"]["virtual_topology"]["max_deviation"] <= LIMIT


def test_4_no_edge_shorter_than_the_limit_is_left(runs):
    before, after = corner_edge_lengths(runs["mesh_before"]), corner_edge_lengths(runs["mesh_after"])
    assert before.min() <= STEP * (1 + 1e-6) < LIMIT           # the 2 micron edges were meshed as they are
    assert after.min() > 100 * LIMIT                           # now the shortest mesh edge is a normal element edge
    assert after.min() > 0.25 * runs["after"]["sizes"]["hmax"]
    # the CAD model the mesher saw: counts of the corpus entry, no short edge, no small-feature finding
    expect = entry()["mesh_expect"]["virtual_topology"]["after"]
    tb, ta = runs["topo_before"], runs["topo_after"]
    assert {k: tb["stats"][k] for k in ("bodies", "faces", "edges", "vertices")} == entry()["truth"]["topology"]
    assert {k: ta["stats"][k] for k in ("bodies", "faces", "edges", "vertices")} == expect
    assert min(e["length"] for e in tb["edges"]) <= STEP * (1 + 1e-6)
    assert min(e["length"] for e in ta["edges"]) > 1000 * LIMIT
    assert tb["stats"]["small_features"] == 9 and ta["stats"]["small_features"] == 0


def test_5_tangent_sliver_keeps_mid_side_nodes_on_the_cylinder(runs):
    m = runs["mesh_after"]
    xyz, tris = m["xyz"], m["tris"]
    nose = tris[np.all(xyz[tris[:, :3], 0] < 5 - 1e-9, axis=1) & (np.ptp(xyz[tris, 1], axis=1) > 1e-9)]
    assert len(nose) > 200                                      # triangles of the two nose faces (not the end caps)
    radius = np.hypot(xyz[:, 0] - 5, xyz[:, 2] - R)
    assert np.abs(radius[nose] - R).max() <= 1e-9 * R           # corners and mid-side nodes on the cylinder
    chord_mid = (xyz[nose[:, 0]] + xyz[nose[:, 1]]) / 2
    sagitta = R - np.hypot(chord_mid[:, 0] - 5, chord_mid[:, 2] - R)
    assert sagitta.max() > 0.01                                 # so the edges are curved, not straight chords
    assert runs["after"]["high_order"]["mode"] == "curved" and runs["after"]["high_order"]["straightened"] == 0
    # the nose is two faces again (the sliver between them is gone), both still cylinders
    assert sorted(f["type"] for f in runs["topo_after"]["faces"]).count("Cylinder") == 2
    assert sorted(f["type"] for f in runs["topo_before"]["faces"]).count("Cylinder") == 3


def test_6_quality_gate_constants_are_unchanged():
    assert (Q.JACOBIAN_FAIL, Q.JACOBIAN_WARN, Q.SICN_FAIL) == (0.025, 0.1, 0.01)
    assert (Q.ASPECT_WARN, Q.ASPECT_HARD, Q.LAYER_ASPECT_WARN) == (10.0, 30.0, 100.0)
    assert (Q.SHAPE_FACTOR_WARN, Q.SKEWNESS_WARN, Q.WARN_FRACTION) == (1e-4, 0.9, 0.0005)
    assert Q.ANGLE_LIMITS == {True: (5.0, 170.0), False: (10.0, 160.0)}


def test_7_user_compounds_across_sharp_edges_are_still_refused(runs, tmp_path):
    assert VT_MAX_ANGLE == 30.0
    faces = runs["topo_after"]["faces"]
    end = next(f["tag"] for f in faces if abs(f["centroid"][0] - 40) < 1e-6)
    top = next(f["tag"] for f in faces if abs(f["centroid"][2] - 10) < 1e-6 and abs(f["centroid"][0] - 27.5) < 1e-3)
    s = mesh_job(tmp_path / "j", G03, vt_ops(), virtual_topology=[{"name": "top + end", "dim": 2, "tags": [top, end]}])
    w = [x for x in s["warnings"] if x.startswith("Virtual topology 'top + end' ignored")]
    assert len(w) == 1 and "90°" in w[0], s["warnings"]
    assert s["gates"]["failed_elements"] == 0 and s["virtual_topology"]["strip_faces"] == 3


def _cantilever(job: Path, work: Path) -> dict:
    """Clamp the x = 40 end, load the whole body with a body force along -z (the same for any face layout), solve
    with CalculiX. Returns the mean deflection of the nodes at the nose (x < 0.25) and the volume the solver
    integrated: (reaction + the load lumped at the clamped nodes, which CalculiX leaves out of RF) / force density."""
    from tests.agentic.oracles import ccx_check, inp_parse

    inp = job / "out" / "mesh.inp"
    deck = inp_parse.parse(inp)
    clamped = deck.coords[:, 0] >= 40 - 0.003
    fixed = deck.node_ids[clamped]
    rows = "\n".join(", ".join(str(int(v)) for v in fixed[i:i + 16]) for i in range(0, len(fixed), 16))
    density, accel = 7.85e-9, 1.0e9
    text = inp.read_text().rstrip() + (
        f"\n*NSET, NSET=WA5_FIX\n{rows}\n*MATERIAL, NAME=STEEL\n*ELASTIC\n210000., 0.3\n*DENSITY\n{density:.6g}\n"
        "*SOLID SECTION, ELSET=EALL, MATERIAL=STEEL\n*BOUNDARY\nWA5_FIX, 1, 3, 0.\n*STEP\n*STATIC\n"
        f"*DLOAD\nEALL, GRAV, {accel:.6g}, 0., 0., -1.\n*NODE PRINT, NSET=WA5_FIX, TOTALS=ONLY\nRF\n*NODE FILE\nU\n*END STEP\n")
    work.mkdir(parents=True, exist_ok=True)
    (work / "job.inp").write_text(text)
    p = subprocess.run([ccx_check.find_ccx(), "-i", "job"], cwd=work, capture_output=True, text=True, timeout=180)
    log = p.stdout + p.stderr
    assert p.returncode == 0 and "*ERROR" not in log, log[-1500:]
    reaction = ccx_check.parse_dat(work / "job.dat")["total force"]["WA5_FIX"]
    disp = ccx_check.parse_frd_disp(work / "job.frd")
    index = {int(v): i for i, v in enumerate(deck.node_ids)}
    tip = [u[2] for node, u in disp.items() if deck.coords[index[node], 0] < 0.25]
    assert len(tip) > 50 and all(np.isfinite(u).all() for u in disp.values())
    # consistent nodal loads of a uniform body force on a 10-node tetrahedron: -V/20 per corner, V/5 per mid-side node
    (block,) = deck.blocks
    assert block.type == "C3D10"
    conn = np.vectorize(index.__getitem__)(block.conn)
    x = deck.coords[conn[:, :4]]
    vol = np.abs(np.einsum("ij,ij->i", np.cross(x[:, 1] - x[:, 0], x[:, 2] - x[:, 0]), x[:, 3] - x[:, 0])) / 6
    weights = np.array([-1 / 20] * 4 + [1 / 5] * 6)
    at_clamp = float((vol[:, None] * weights[None, :] * clamped[conn]).sum())
    return {"reaction": reaction, "tip": float(np.mean(tip)), "volume": reaction[2] / (density * accel) + at_clamp}


def test_8_calculix_tip_deflection_matches_the_block_without_strips(runs):
    sys.path.insert(0, str(REPO))
    try:
        from tests.agentic.oracles import ccx_check, inp_validate
    except Exception as e:  # pragma: no cover - the oracles live in the repository, outside the service package
        pytest.skip(f"oracles not importable: {e}")
    if not ccx_check.find_ccx():
        pytest.skip("CalculiX (ccx) is not installed")
    base = runs["dir"]
    rep = inp_validate.validate({"inp": str(base / "after" / "out" / "mesh.inp"), "quality": False})
    assert [c["name"] for c in rep.checks if c["status"] == "fail"] == []
    with ThreadPoolExecutor(2) as pool:
        fa = pool.submit(_cantilever, base / "after", base / "ccx_after")
        fc = pool.submit(_cantilever, base / "clean", base / "ccx_clean")
        after, clean = fa.result(), fc.result()
    # invariant: the clamp carries the body force of the analytic CAD volume, G03 as designed and the twin alike
    # (so the solver integrated the volume of the original part, to 0.01 %, on the collapsed model's mesh)
    for run, volume in ((after, entry()["truth"]["volume"]), (clean, (350 + math.pi * 25 / 2) * L)):
        assert abs(run["volume"] - volume) <= 1e-4 * volume, (run["volume"], volume)
        assert max(abs(run["reaction"][0]), abs(run["reaction"][1])) <= 1e-6 * run["reaction"][2]
    assert after["tip"] < 0 and clean["tip"] < 0
    assert abs(after["tip"] - clean["tip"]) <= 0.01 * abs(clean["tip"]), (after["tip"], clean["tip"])


# ---------------------------------------------------------------------------------------------------------------
# the kernel module
# ---------------------------------------------------------------------------------------------------------------
def test_kernel_finds_and_collapses_the_three_strips():
    from mesh0_mesher.geometry_kernel import check, shapes
    from mesh0_mesher.geometry_kernel import virtual_topology as kvt

    shape = shapes.read_cad(str(G03))
    found = kvt.find_candidates(shape, LIMIT, LIMIT)
    assert sorted(round(s["width"], 6) for s in found["strips"]) == sorted([STEP, CHAMFER, SLIVER])
    assert all(s["length"] == pytest.approx(L, abs=0.01) and s["shape"] == "strip" for s in found["strips"])
    assert found["short_edges"] == []          # the six short edges are the strips' ends: they go with their strip

    result, report = kvt.collapse(shape, LIMIT, LIMIT)
    assert report["engine"] == "ocp" and len(report["collapsed"]) == 3 and report["skipped"] == [] and report["passes"] == 1
    assert report["counts_before"] == {"bodies": 1, "faces": 11, "edges": 27, "vertices": 18}
    assert report["counts_after"] == {"bodies": 1, "faces": 8, "edges": 18, "vertices": 12} == shapes.counts(result)
    assert 0 < report["max_deviation"] <= SLIVER * (1 + 1e-6)
    assert abs(report["volume_delta_percent"]) < 0.01 and report["area_after"] < report["area_before"]
    assert check.check_shape(result)["valid"] is True
    # the input shape is not modified
    assert shapes.counts(shape) == report["counts_before"]


def test_kernel_does_nothing_below_the_smallest_feature_and_refuses_a_volume_change():
    from mesh0_mesher.geometry_kernel import shapes
    from mesh0_mesher.geometry_kernel import virtual_topology as kvt

    shape = shapes.read_cad(str(G03))
    same, report = kvt.collapse(shape, 1e-4, 1e-4)             # 0.1 micron: nothing is that small
    assert same is shape and report["collapsed"] == [] and report["skipped"] == [] and report["volume_delta_percent"] == 0.0
    # only the 2 micron features with a 3 micron limit: the 4 micron sliver stays
    _, report = kvt.collapse(shape, 0.003, 0.003)
    assert sorted(round(c["width"], 6) for c in report["collapsed"]) == [STEP, CHAMFER]
    assert report["counts_after"]["faces"] == 9
    # a volume guard of zero cannot be met by a tolerant collapse: every candidate is reported as skipped, with the reason
    same, report = kvt.collapse(shape, LIMIT, LIMIT, max_volume_change_percent=0.0)
    assert same is shape and report["collapsed"] == [] and len(report["skipped"]) == 3
    assert all(c["reason"] for c in report["skipped"])


def test_kernel_leaves_parts_without_strips_alone():
    from mesh0_mesher.geometry_kernel import shapes
    from mesh0_mesher.geometry_kernel import virtual_topology as kvt

    for path in (A01, B03):                                    # B03's 0.05 mm step is 5 times the automatic limit
        shape = shapes.read_cad(str(path))
        b = shapes.bbox(shape)
        limit = wvt.auto_limit(math.dist(b[:3], b[3:]))
        same, report = kvt.collapse(shape, limit, limit)
        assert same is shape and report["collapsed"] == [] and report["skipped"] == [], path.name


# ---------------------------------------------------------------------------------------------------------------
# operations: suggestion, statuses, settings model, hash
# ---------------------------------------------------------------------------------------------------------------
def test_topology_report_suggests_the_operations_and_reports_what_they_did(runs):
    tb, ta = runs["topo_before"], runs["topo_after"]
    sug = tb["suggested"]["virtual_topology"]
    assert sug["limit"] == pytest.approx(LIMIT, rel=1e-6) and len(sug["strip_faces"]) == 3 and sug["short_edges"] == []
    assert sorted(round(s["width"], 5) for s in sug["strip_faces"]) == sorted([STEP, CHAMFER, SLIVER])
    assert all(len(s["into"]) == 2 for s in sug["strip_faces"])
    assert tb["virtual_topology"] is None and tb["operations"] == []
    assert tb["kernel"]["path"] == "gmsh"                       # the default import path is untouched by the suggestion
    # after: nothing left to suggest, one status per operation, the kernel report in the topology
    assert "virtual_topology" not in ta["suggested"]
    by_id = {o["id"]: o for o in ta["operations"]}
    assert by_id["op_strips"]["status"] == "applied" and by_id["op_strips"]["message"] == "3 strip faces suppressed."
    assert by_id["op_strips"]["engine"] == "ocp" and by_id["op_strips"]["numbers"]["collapsed"] == 3
    assert by_id["op_edges"]["status"] == "not_found" and "No short edge under" in by_id["op_edges"]["message"]
    vt = ta["virtual_topology"]
    assert vt["applied"] and vt["engine"] == "ocp" and vt["handoff"]["max_error"]["size"] <= 1e-9
    assert abs(ta["stats"]["volume"] - tb["stats"]["volume"]) / tb["stats"]["volume"] * 100 < 0.01
    assert any(w.startswith("Virtual topology: 3 strip faces suppressed") for w in ta["warnings"])


def test_operations_that_find_nothing_leave_the_model_as_it_was(tmp_path):
    """Zero regression: on a part with no strip face under the limit the gmsh model is not replaced."""
    plain = geometry_job(tmp_path / "a", B03)
    limit = wvt.auto_limit(plain["diagonal"])
    assert "virtual_topology" not in plain["suggested"]
    with_ops = geometry_job(tmp_path / "b", B03, vt_ops(limit))
    assert [o["status"] for o in with_ops["operations"]] == ["not_found", "not_found"]
    assert with_ops["virtual_topology"]["applied"] is False and "handoff" not in with_ops["virtual_topology"]
    for key in ("bodies", "faces", "edges", "vertices", "bbox", "small_features", "interfaces"):
        assert with_ops[key] == plain[key], key
    assert {k: v for k, v in with_ops["stats"].items() if k != "stage_seconds"} == \
           {k: v for k, v in plain["stats"].items() if k != "stage_seconds"}
    assert with_ops["warnings"] == plain["warnings"]
    # a disabled operation does not even start the kernel
    off = geometry_job(tmp_path / "c", G03, [{**o, "enabled": False} for o in vt_ops()])
    assert [o["status"] for o in off["operations"]] == ["disabled", "disabled"] and off["stats"]["faces"] == 11
    assert off["virtual_topology"] is None and "virtual_topology" not in off["stats"]["stage_seconds"]


def test_suggest_uses_only_the_topology_numbers():
    faces = [{"tag": 1, "area": 0.03, "edge_tags": [1, 2, 3, 4]}, {"tag": 2, "area": 150.0, "edge_tags": [1, 5, 6, 7]},
             {"tag": 3, "area": 1e-5, "edge_tags": [8, 9, 10, 11]}]
    edges = ([{"tag": 1, "length": 15.0, "face_tags": [1, 2]}, {"tag": 2, "length": 0.002, "face_tags": [1, 9]},
              {"tag": 3, "length": 15.0, "face_tags": [1, 4]}, {"tag": 4, "length": 0.002, "face_tags": [1, 8]}]
             + [{"tag": t, "length": 10.0, "face_tags": [2]} for t in (5, 6, 7)]
             + [{"tag": t, "length": 0.003, "face_tags": [3]} for t in (8, 9, 10)] + [{"tag": 11, "length": 0.0035, "face_tags": [3]}]
             + [{"tag": 12, "length": 0.001, "face_tags": [2, 5]}])
    s = wvt.suggest(faces, edges, 40.0)
    assert s["limit"] == pytest.approx(0.004)
    assert [(f["tag"], f["into"]) for f in s["strip_faces"]] == [(1, [2, 4])]   # face 3 is small but square: not a strip
    assert [e["tag"] for e in s["short_edges"]] == [8, 9, 10, 11, 12]           # the strip's own end edges are not listed
    assert wvt.suggest(faces[1:2], edges[4:7], 40.0) is None


def test_settings_model_reads_old_and_new_operations():
    split = {"id": "op1", "body": {"dim": 3, "tag": 1}, "point": [0, 0, 5], "normal": [0, 0, 1]}   # stored before Wave A: no kind
    s = MeshSettings.model_validate({"operations": [split, *vt_ops(0.004)]})
    assert [type(o) for o in s.operations] == [SplitOperation, MergeFacesOperation, CollapseEdgesOperation]
    assert s.operations[1].max_width == 0.004 and s.operations[2].max_length == 0.004 and s.operations[1].scale == 1.0
    assert [o["kind"] for o in json.loads(s.model_dump_json())["operations"]] == ["split", "merge_faces", "collapse_edges"]
    with pytest.raises(ValueError):
        MeshSettings.model_validate({"operations": [{"kind": "merge_faces", "max_width": 0}]})
    with pytest.raises(ValueError):
        MeshSettings.model_validate({"operations": [{"kind": "collapse_edges"}]})


def test_geometry_hash_follows_the_operations():
    src = G03.read_bytes()
    plain = geometry_hash(src, {})
    a = geometry_hash(src, {}, vt_ops(0.004))
    assert a != plain and a == geometry_hash(src, {}, [{**o, "id": "other", "name": "renamed"} for o in vt_ops(0.004)])
    assert a != geometry_hash(src, {}, vt_ops(0.005))
    assert a != geometry_hash(src, {}, [{**o, "enabled": False} for o in vt_ops(0.004)])
    assert a != geometry_hash(src, {}, vt_ops(0.004)[:1])


def test_missing_kernel_is_reported_not_skipped(monkeypatch):
    """Without the OCP wheel the operations fail with a message naming it; the gmsh model is left alone."""
    from mesh0_mesher import geometry_kernel as gk

    monkeypatch.setattr(gk, "ocp_available", lambda: False)
    notes = {"warnings": []}
    init_gmsh(1, 0)
    try:
        gmsh.model.add("m")
        gmsh.model.occ.importShapes(str(G03))
        gmsh.model.occ.synchronize()
        out = wvt.collapse_small_features(vt_ops(), 1.0, notes, log=lambda *a, **k: None)
        assert len(gmsh.model.getEntities(2)) == 11
    finally:
        gmsh.finalize()
    assert [o["status"] for o in out.values()] == ["failed", "failed"]
    assert "cadquery-ocp-novtk" in notes["warnings"][0] and "geometry is unchanged" in notes["warnings"][0]


def test_limit_follows_a_unit_change(tmp_path):
    """The limit is stored with the scale it was defined at (like a split's point): 4.4 micron stays 4.4 micron when
    the same file is imported in metres."""
    job = tmp_path / "m"
    run_worker("mesh0_mesher.worker.geometry_worker", job,
               {"source_path": str(G03), "filename": G03.name, "healing": {"target_unit": "m"},
                "operations": [{**o, "scale": 1.0} for o in vt_ops()], "out_dir": str(job / "out")})
    topo = json.loads((job / "out" / "topology.json").read_text())
    assert topo["units"] == "m" and topo["stats"]["faces"] == 8
    assert [o["status"] for o in topo["operations"]] == ["applied", "not_found"]
    assert topo["operations"][0]["numbers"]["limit"] == pytest.approx(LIMIT * 1e-3, rel=1e-9)
    assert topo["virtual_topology"]["max_deviation"] == pytest.approx(SLIVER * 1e-3, rel=1e-3)


def test_api_operations_are_saved_replayed_and_reported_on_the_mesh():
    """Through the service: the operations are stored with the project, replayed by the geometry and the mesh job,
    change the geometry hash, and the mesh summary carries the kernel's report."""
    from fastapi.testclient import TestClient

    from mesh0_mesher.main import app
    from test_api import wait_job

    client = TestClient(app)
    pid = client.post("/api/projects", json={"name": "wa5"}).json()["id"]
    try:
        with G03.open("rb") as f:
            j = client.post(f"/api/projects/{pid}/geometry", files={"file": (G03.name, f, "application/step")}).json()
        assert wait_job(j["id"])["status"] == "succeeded"
        proj = client.get(f"/api/projects/{pid}").json()
        hash_plain = proj["geometry"]["hash"]
        topo = client.get(f"/api/projects/{pid}/geometry/topology").json()
        limit = topo["suggested"]["virtual_topology"]["limit"]
        s = client.get(f"/api/projects/{pid}/mesh-settings").json()
        s["operations"] = vt_ops(limit)
        assert client.put(f"/api/projects/{pid}/mesh-settings", json=s).status_code == 200
        j = client.post(f"/api/projects/{pid}/geometry/reprocess", json=s["healing"]).json()
        assert wait_job(j["id"])["status"] == "succeeded"
        proj = client.get(f"/api/projects/{pid}").json()
        assert proj["geometry"]["stats"]["faces"] == 8 and proj["geometry"]["hash"] != hash_plain
        ops = proj["mesh_settings"]["operations"]
        assert [o["kind"] for o in ops] == ["merge_faces", "collapse_edges"] and not any(o["outdated"] for o in ops)
        topo = client.get(f"/api/projects/{pid}/geometry/topology").json()
        assert topo["virtual_topology"]["strip_faces"] == 3 and "virtual_topology" not in topo["suggested"]
        m = client.post(f"/api/projects/{pid}/meshes", json={"name": "t", "settings": proj["mesh_settings"]}).json()
        j = wait_job(m["id"])
        assert j["status"] == "succeeded", j
        mesh = next(x for x in client.get(f"/api/projects/{pid}/meshes").json() if x["name"] == "t")
        assert mesh["gates"]["failed_elements"] == 0 and mesh["gates"]["verdict"] in ("pass", "warn")
        assert mesh["virtual_topology"]["engine"] == "ocp" and mesh["virtual_topology"]["strip_faces"] == 3
        assert mesh["geometry_hash"] == proj["geometry"]["hash"]
    finally:
        client.delete(f"/api/projects/{pid}")
