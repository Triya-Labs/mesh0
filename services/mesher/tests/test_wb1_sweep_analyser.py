"""Wave B, PR-B1: the sweep topology analyser (geometry_kernel/sweep.py) and its place in the topology report.

The eight tests of docs/qa-audit/WAVE_B_PLAN.md section 5 (PR-B1), each proving its claim against an oracle that does
not come from the analyser:
  1. Every corpus body gets the class the manifest declares (declared in the generator from how the part is built).
  2. A06: axis X, 2 caps, 4 walls, 4 linking edges; H01: stacked, 4 cap levels; A05: revolve about Z. The faces are
     found again by where the part's construction puts them.
  3. The class does not change under a rigid motion, under a change of scale, or between the unit variants D02 / D03.
  4. A prism with one blended (doubly curved) side face is "none" and the reason names that face; the same prism with
     a free-form but straight wall is one-to-one, judged from sampled normals.
  5. The thin rim face of B02 and the 100-hole faces of F03 are classified, with no face left unjudged.
  6. Time: every corpus file is analysed in under 1 s. The API process never imports OCP, and neither does the
     geometry worker itself on the default import: the analysis runs in its helper process.
  7. Recipe: `partition` and `hex_method` round trip and are validated; every Wave A recipe still parses unchanged.
  8. The report the UI reads (served by the API): the line and the reason the inspector shows on A06, H01 and H07.
     The page itself is checked by tests/agentic/suites/ui/sweep_classes.test.ts and apps/web/tests/wb1-sweep-analyser.test.ts.
OCP is imported only inside test functions, through the kernel package, as the product does.
"""
from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import gmsh
import numpy as np
import pytest

from mesh0_mesher.geometry_kernel import KERNEL_API, recipe as R
from mesh0_mesher.worker import sweep_report
from mesh0_mesher.worker.geometry_io import init_gmsh
from test_pipeline import run_worker

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]
CORPUS = REPO / "tests" / "corpus"
PACKAGE = ROOT / "mesh0_mesher"
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "recipes"
MANIFEST = json.loads((CORPUS / "manifest.json").read_text()) if (CORPUS / "manifest.json").exists() else {"geometries": []}
GEOMS = {g["id"]: g for g in MANIFEST["geometries"]}
# (id, file key, path, declared classes) of every corpus file with CAD bodies to classify
DECLARED = [(g["id"], key, CORPUS / g["files"][key]["path"], classes)
            for g in MANIFEST["geometries"] for key, classes in g["mesh_expect"].get("sweep_class", {}).items()]

pytestmark = pytest.mark.skipif(not DECLARED, reason="QA corpus not present")


def corpus(gid: str, key: str = "step") -> Path:
    return CORPUS / GEOMS[gid]["files"][key]["path"]


def kernel_reports(path: Path) -> list[dict]:
    from mesh0_mesher.geometry_kernel import shapes, sweep

    return sweep.analyse_shape(shapes.read_cad(str(path)))


def geometry_job(tmp_path: Path, path: Path, name: str = "g") -> dict:
    """The topology report of a real geometry job on this file (default settings)."""
    out = tmp_path / name / "out"
    run_worker("mesh0_mesher.worker.geometry_worker", tmp_path / name,
               {"source_path": str(path), "filename": path.name, "healing": {}, "out_dir": str(out)})
    return json.loads((out / "topology.json").read_text())


@pytest.fixture
def gm():
    init_gmsh(1, 0)
    try:
        yield gmsh
    finally:
        gmsh.finalize()


def parallel(a, b, tol: float = 1e-9) -> bool:
    return abs(abs(float(np.dot(a, b))) - 1.0) <= tol


# ---- 1. every corpus body gets the manifest class ----------------------------------------------------------------------
def test_1_manifest_declares_every_part():
    assert len(GEOMS) == 45 and all("sweep_class" in g["mesh_expect"] for g in GEOMS.values())
    for g in GEOMS.values():
        cad = {k for k in g["files"] if g["files"][k]["path"].lower().endswith((".step", ".stp", ".brep"))} - ({"step"} if g["id"] == "F05" else set())
        declared = g["mesh_expect"]["sweep_class"]
        assert set(declared) <= cad, g["id"]
        primary = next((declared[k] for k in ("step", "brep", "step_v1") if k in declared), [])
        assert g["mesh_expect"]["hex_sweepable"] == (bool(primary) and "none" not in primary), g["id"]
    # tier H: the parts Wave B is graded on
    assert {g: GEOMS[g]["mesh_expect"]["sweep_class"]["step"] for g in ("H01", "H02", "H03", "H04", "H05", "H06", "H07")} == {
        "H01": ["stacked"], "H02": ["stacked"], "H03": ["blocks"], "H04": ["blocks"], "H05": ["stacked"], "H06": ["revolve"], "H07": ["none"]}


@pytest.mark.parametrize("gid,key,path,declared", DECLARED, ids=[f"{g}-{k}" for g, k, _, _ in DECLARED])
def test_1_every_corpus_body_gets_the_manifest_class(gid, key, path, declared):
    from mesh0_mesher.geometry_kernel import sweep

    reports = kernel_reports(path)
    # "blocks" (PR-B4) is not a sweep: the analyser calls such a body none, and the cut search finds its blocks
    # (tests/test_wb4_multizone.py holds the cut search to the manifest)
    assert [r["class"] for r in reports] == ["none" if c == "blocks" else c for c in declared]
    for r in reports:
        assert r["analysed"] is True and r["class"] in sweep.SWEEP_CLASSES
        if r["class"] == "none":
            assert r["reason"]["code"] in sweep.REASONS and r["axis"] is None and not r["source_faces"] and not r["side_faces"]
        else:
            assert r["reason"] is None and abs(np.linalg.norm(r["axis"]) - 1) < 1e-12
            # every face of a sweepable body has exactly one role
            roles = r["source_faces"] + r["target_faces"] + r["side_faces"]
            assert sorted(roles) == list(range(1, r["faces"] + 1))
            assert r["max_deviation"] <= sweep.SAMPLED_ANGLE_TOL


def test_1_the_report_of_a_job_carries_the_classes(tmp_path):
    """Through the product: C04 (three bodies, made conformal by the import) and an STL, which has no CAD faces."""
    topo = geometry_job(tmp_path, corpus("C04"))
    assert [b["sweep"]["class"] for b in topo["bodies"]] == GEOMS["C04"]["mesh_expect"]["sweep_class"]["step"]
    s = topo["sweep"]
    assert s["status"] == "done" and s["classes"] == {"one_to_one": 3, "stacked": 0, "revolve": 0, "blocks": 0, "none": 0}
    assert s["analysed"] == s["sweepable"] == 3 and s["not_analysed"] == 0 and s["entities_not_listed"] == 0 and s["api"] == KERNEL_API == 4
    # times live in the stage table, so two imports of one file give the same report
    assert not {"seconds", "read_seconds", "export_seconds"} & set(s) and topo["stats"]["stage_seconds"]["sweep_analysis"] < 1.0
    again = geometry_job(tmp_path, corpus("C04"), "again")
    assert again["sweep"] == s and [b["sweep"] for b in again["bodies"]] == [b["sweep"] for b in topo["bodies"]]
    for b in topo["bodies"]:   # the faces are named in the report's own tags: all of them belong to the body
        w = b["sweep"]
        assert w["entities_listed"] and sorted(w["source_faces"] + w["target_faces"] + w["side_faces"]) == sorted(b["face_tags"])
        assert set(w["linking_edges"]) <= set(b["edge_tags"])

    stl = geometry_job(tmp_path, corpus("D01", "stl"), "stl")
    w = stl["bodies"][0]["sweep"]
    assert w["class"] == "none" and w["analysed"] is False and w["reason"]["code"] == "mesh_source" and w["summary"] == "not analysed"
    assert stl["sweep"]["status"] == "not_analysed" and stl["sweep"]["sweepable"] == 0 and stl["sweep"]["not_analysed"] == 1


def test_1_instanced_import_places_the_prototype_reports(tmp_path):
    """G01 through the instanced import (large-assembly mode): the 5 distinct shapes are analysed once and every body
    gets its prototype's report, placed. Truth: the manifest's classes, and its instancing truth: of the 12 bolts the
    file turns two over, so their sweep runs the other way while their ends stay the prototype's faces."""
    src = corpus("G01")
    out = tmp_path / "g" / "out"
    run_worker("mesh0_mesher.worker.geometry_worker", tmp_path / "g",
               {"source_path": str(src), "filename": src.name, "healing": {"large_assembly": "on"}, "out_dir": str(out)})
    topo = json.loads((out / "topology.json").read_text())
    assert topo["instancing"]["enabled"] and topo["sweep"]["status"] == "done" and topo["sweep"]["prototypes"] == GEOMS["G01"]["truth"]["instancing"]["prototypes"]
    assert [b["sweep"]["class"] for b in topo["bodies"]] == GEOMS["G01"]["mesh_expect"]["sweep_class"]["step"]
    assert topo["sweep"]["analysed"] == len(topo["bodies"]) == 19 and topo["sweep"]["entities_not_listed"] == 0
    for b in topo["bodies"]:
        w = b["sweep"]
        assert sorted(w["source_faces"] + w["target_faces"] + w["side_faces"]) == sorted(b["face_tags"]) and set(w["linking_edges"]) <= set(b["edge_tags"])
    by_tag = {b["tag"]: b for b in topo["bodies"]}
    bolts = [b for b in topo["bodies"] if b["sweep"]["class"] == "stacked" and len([x for x in topo["bodies"] if x.get("prototype") == b.get("prototype")]) == 12]
    assert len(bolts) == 12
    proto = by_tag[bolts[0]["prototype"]]
    offset = lambda b: [t - b["face_tags"][0] for t in b["sweep"]["source_faces"]]     # noqa: E731  (the same local faces on every copy)
    assert all(offset(b) == offset(proto) for b in bolts)
    assert sorted(b["sweep"]["axis"][2] for b in bolts) == [-1.0, -1.0] + [1.0] * 10
    assert all(b["sweep"]["summary"] == proto["sweep"]["summary"] for b in bolts)


# ---- 2. axis, caps, walls, linking edges -----------------------------------------------------------------------------------
def test_2_a06_axis_caps_walls_linking_edges(tmp_path):
    r = kernel_reports(corpus("A06"))[0]
    assert r["class"] == "one_to_one" and r["axis"] == [1.0, 0.0, 0.0] and r["length"] == pytest.approx(200.0, abs=1e-9)
    assert len(r["source_faces"]) == len(r["target_faces"]) == 1 and len(r["side_faces"]) == 4 and len(r["linking_edges"]) == 4
    assert [lv["position"] for lv in r["cap_levels"]] == pytest.approx([0.0, 200.0], abs=1e-9)
    assert r["sampled_faces"] == [] and r["max_deviation"] == 0.0

    # in the report: the ends are the faces at x = 0 and x = 200 (the bar is 200 x 20 x 20 from the origin), the
    # linking edges are the four edges of length 200
    topo = geometry_job(tmp_path, corpus("A06"))
    w = topo["bodies"][0]["sweep"]
    at = {f["tag"]: f["centroid"][0] for f in topo["faces"]}
    assert [at[t] for t in w["source_faces"]] == pytest.approx([0.0], abs=1e-9) and [at[t] for t in w["target_faces"]] == pytest.approx([200.0], abs=1e-9)
    assert sorted(w["side_faces"]) == sorted(t for t, x in at.items() if abs(x - 100.0) < 1e-9) and len(w["side_faces"]) == 4
    assert sorted(w["linking_edges"]) == sorted(e["tag"] for e in topo["edges"] if abs(e["length"] - 200.0) < 1e-9)
    assert w["axis_label"] == "X" and w["summary"] == "one-to-one along X" and w["reason"] is None


def test_2_h01_stacked_four_cap_levels(tmp_path):
    r = kernel_reports(corpus("H01"))[0]
    # the shaft is three segments along x: 0-40, 40-100, 100-160, so cap planes at 0, 40, 100 and 160
    assert r["class"] == "stacked" and r["axis"] == [1.0, 0.0, 0.0] and r["length"] == pytest.approx(160.0, abs=1e-9)
    assert [lv["position"] for lv in r["cap_levels"]] == pytest.approx([0.0, 40.0, 100.0, 160.0], abs=1e-9)
    assert len(r["source_faces"]) + len(r["target_faces"]) == 4 and len(r["side_faces"]) == 3
    # the middle segment is the thickest: one shoulder faces down the axis, the other up
    assert [(len(lv["faces_down"]), len(lv["faces_up"])) for lv in r["cap_levels"]] == [(1, 0), (1, 0), (0, 1), (0, 1)]
    # a shaft is also a solid of revolution, but its section touches the axis: not offered as a revolve
    assert [(a["class"], a["touches_axis"]) for a in r["also"]] == [("revolve", True)]

    w = geometry_job(tmp_path, corpus("H01"))["bodies"][0]["sweep"]
    assert w["summary"] == "stacked along X, 4 cap levels" and w["axis_label"] == "X" and len(w["cap_levels"]) == 4


@pytest.mark.parametrize("gid,faces", [("A05", 1), ("H06", 4)])
def test_2_revolve_about_z(gid, faces, tmp_path):
    r = kernel_reports(corpus(gid))[0]
    assert r["class"] == "revolve" and r["axis"] == [0.0, 0.0, 1.0] and r["angle"] == pytest.approx(360.0) and r["touches_axis"] is False
    assert math.hypot(r["axis_point"][0], r["axis_point"][1]) < 1e-9          # the axis is the z axis itself
    assert len(r["side_faces"]) == faces and r["source_faces"] == [] and r["target_faces"] == [] and r["cap_levels"] == []
    if gid == "A05":
        w = geometry_job(tmp_path, corpus(gid))["bodies"][0]["sweep"]
        assert w["summary"] == "revolve about Z" and w["axis_label"] == "Z"


def test_2_solids_of_revolution_that_touch_their_axis():
    """A cylinder is a prism along its axis; as a revolve its section touches the axis, which a hex revolve cannot
    mesh. A sphere has nothing else to offer: not sweepable, with that reason."""
    cyl = kernel_reports(corpus("A02"))[0]
    assert cyl["class"] == "one_to_one" and cyl["axis"] == [0.0, 0.0, 1.0] and [(a["class"], a["touches_axis"]) for a in cyl["also"]] == [("revolve", True)]
    sphere = kernel_reports(corpus("A03"))[0]
    assert sphere["class"] == "none" and sphere["reason"]["code"] == "revolve_touches_axis"


# ---- 3. rigid motions, scale, units ------------------------------------------------------------------------------------------
AXIS, ANGLE, SHIFT = np.array([1.0, 2.0, -0.5]) / np.linalg.norm([1.0, 2.0, -0.5]), 0.83, np.array([15.0, -40.0, 7.0])


def rotation() -> np.ndarray:
    k = np.array([[0, -AXIS[2], AXIS[1]], [AXIS[2], 0, -AXIS[0]], [-AXIS[1], AXIS[0], 0]])
    return np.eye(3) + math.sin(ANGLE) * k + (1 - math.cos(ANGLE)) * (k @ k)


def placed(shape, rot: np.ndarray, shift: np.ndarray):
    from mesh0_mesher.geometry_kernel import _ocp as K

    t = K.gp_Trsf()
    t.SetValues(*[float(x) for row in np.hstack([rot, shift.reshape(3, 1)]) for x in row])
    return K.BRepBuilderAPI_Transform(shape, t, True).Shape()


@pytest.mark.parametrize("gid", ["A06", "A05", "B02", "H01", "H02", "H05", "H06", "H07", "F01"])
def test_3_class_does_not_change_under_a_rigid_motion(gid):
    from mesh0_mesher.geometry_kernel import shapes, sweep

    shape = shapes.read_cad(str(corpus(gid)))
    rot = rotation()
    a = sweep.analyse_shape(shape)[0]
    b = sweep.analyse_shape(placed(shape, rot, SHIFT))[0]
    assert b["class"] == a["class"] == GEOMS[gid]["mesh_expect"]["sweep_class"]["step"][0]
    # the same faces and edges play the same roles (a copy keeps its numbering); the two ends may swap, because the
    # axis is reported with its largest component positive
    assert sorted(b["side_faces"]) == sorted(a["side_faces"]) and sorted(b["linking_edges"]) == sorted(a["linking_edges"])
    assert {frozenset(b["source_faces"]), frozenset(b["target_faces"])} == {frozenset(a["source_faces"]), frozenset(a["target_faces"])}
    assert len(b["cap_levels"]) == len(a["cap_levels"])
    if a["class"] == "none":
        assert b["reason"]["code"] == a["reason"]["code"] and b["reason"]["count"] == a["reason"]["count"]
        if gid == "H07":
            assert b["reason"]["face"] == a["reason"]["face"]
    else:
        assert parallel(b["axis"], rot @ np.array(a["axis"]))
        assert b["max_deviation"] <= sweep.ANGLE_TOL
        if a["length"] is not None:
            assert b["length"] == pytest.approx(a["length"], rel=1e-9)
    # sweep.moved places a prototype's report on its copy without analysing the copy (the instanced import): it
    # gives the analysis of the moved shape, with the ends kept as they are on the prototype
    m = sweep.moved(a, [float(x) for row in np.hstack([rot, SHIFT.reshape(3, 1)]) for x in row])
    assert m["class"] == a["class"] and m["source_faces"] == a["source_faces"] and m["target_faces"] == a["target_faces"]
    if a["axis"] is not None:
        assert np.allclose(m["axis"], rot @ np.array(a["axis"]), atol=1e-12) and parallel(m["axis"], b["axis"])
        want = sorted(lv["position"] for lv in b["cap_levels"])
        got = sorted(lv["position"] * (1.0 if np.dot(m["axis"], b["axis"]) > 0 else -1.0) for lv in m["cap_levels"])
        assert got == pytest.approx(want, abs=1e-8)
        if a["axis_point"] is not None:   # the revolve axis is the same line
            d = np.array(m["axis_point"]) - np.array(b["axis_point"])
            assert np.linalg.norm(np.cross(d, b["axis"])) < 1e-8


@pytest.mark.parametrize("factor", [1e-3, 25.4, 1e3])
def test_3_class_does_not_change_with_the_scale(factor):
    """Tolerances are angles, or lengths relative to the body: a part in metres, inches or microns classifies alike."""
    from mesh0_mesher.geometry_kernel import shapes, sweep

    for gid in ("H01", "B02", "H06", "H07"):
        shape = shapes.read_cad(str(corpus(gid)))
        a, b = sweep.analyse_shape(shape)[0], sweep.analyse_shape(shapes.scaled(shape, factor))[0]
        assert b["class"] == a["class"] and b["axis"] == a["axis"]
        for k in ("source_faces", "target_faces", "side_faces", "linking_edges"):
            assert b[k] == a[k], (gid, k)
        assert [lv["position"] for lv in b["cap_levels"]] == pytest.approx([lv["position"] * factor for lv in a["cap_levels"]], rel=1e-9, abs=1e-12)
        assert (b["reason"] or {}).get("face") == (a["reason"] or {}).get("face")


def test_3_unit_variants_d02_d03_classify_like_the_mm_part(tmp_path):
    """D02 is a cube written in inches and D03 a cube written in metres; the import brings both to millimetres. Each
    is one-to-one with its 6 faces split 1 + 1 + 4, in the kernel and in the report of the import."""
    for gid in ("D02", "D03"):
        r = kernel_reports(corpus(gid))[0]
        assert r["class"] == "one_to_one" and (len(r["source_faces"]), len(r["target_faces"]), len(r["side_faces"]), len(r["linking_edges"])) == (1, 1, 4, 4)
    for gid in ("D02", "D03"):
        topo = geometry_job(tmp_path, corpus(gid), gid)
        w = topo["bodies"][0]["sweep"]
        assert w["class"] == "one_to_one" and w["entities_listed"] and len(w["side_faces"]) == 4
        # the sweep length is an edge length of the block as imported, in the model's unit
        box = topo["bodies"][0]["bbox"]
        assert any(w["length"] == pytest.approx(box[i + 3] - box[i], rel=1e-6) for i in range(3))


# ---- 4. one blended side face ------------------------------------------------------------------------------------------------
def lofted_block(occ, bulges: list[float]) -> int:
    """A 10 x 10 x 10 block lofted smoothly through three sections; the wall at x = 10 bows out by `bulges[i]` at
    section i. Equal bulges: a straight prism with a free-form wall. Unequal: that wall is doubly curved (a blend)."""
    wires = []
    for z, bulge in zip((0.0, 5.0, 10.0), bulges):
        p = [occ.addPoint(0, 0, z), occ.addPoint(10, 0, z), occ.addPoint(10, 10, z), occ.addPoint(0, 10, z)]
        wall = occ.addSpline([p[1], occ.addPoint(10 + bulge, 5, z), p[2]]) if bulge else occ.addLine(p[1], p[2])
        wires.append(occ.addWire([occ.addLine(p[0], p[1]), wall, occ.addLine(p[2], p[3]), occ.addLine(p[3], p[0])]))
    return occ.addThruSections(wires, makeSolid=True, makeRuled=False)[0][1]


def brep_of(tmp_path: Path, name: str, build) -> Path:
    gmsh.model.add(name)
    build(gmsh.model.occ)
    gmsh.model.occ.synchronize()
    path = tmp_path / f"{name}.brep"
    gmsh.write(str(path))
    gmsh.model.remove()
    return path


def test_4_one_blended_side_face_is_none_and_named(gm, tmp_path):
    from mesh0_mesher.geometry_kernel import shapes, signature, sweep

    blended = brep_of(tmp_path, "blended", lambda occ: lofted_block(occ, [0.0, 2.0, 0.0]))
    shape = shapes.read_cad(str(blended))
    sigs = signature.face_signatures(shape)
    bowed = [s["index"] for s in sigs if s["centroid"][0] > 10.0]       # the only face that reaches beyond x = 10
    assert len(sigs) == 6 and len(bowed) == 1
    r = sweep.analyse_shape(shape)[0]
    assert r["class"] == "none" and r["reason"]["code"] == "freeform_face"
    assert r["reason"]["face"] == bowed[0] and r["reason"]["faces"] == bowed and r["reason"]["count"] == 1
    assert r["reason"]["axis"] == [0.0, 0.0, 1.0] and r["reason"]["face_type"] == "BSplineSurface"

    # the same block with the same bow at every section is a prism: its free-form walls are judged from sampled normals
    straight = shapes.read_cad(str(brep_of(tmp_path, "straight", lambda occ: lofted_block(occ, [2.0, 2.0, 2.0]))))
    s = sweep.analyse_shape(straight)[0]
    assert s["class"] == "one_to_one" and s["axis"] == [0.0, 0.0, 1.0] and len(s["side_faces"]) == 4
    assert len(s["sampled_faces"]) >= 1 and set(s["sampled_faces"]) <= set(s["side_faces"]) and s["max_deviation"] <= sweep.SAMPLED_ANGLE_TOL

    # in the report of a job the face is named by its tag there, and the words say so
    gmsh.finalize()
    try:
        topo = geometry_job(tmp_path, blended)
    finally:
        init_gmsh(1, 0)
    w = topo["bodies"][0]["sweep"]
    tag = [f["tag"] for f in topo["faces"] if f["centroid"][0] > 10.0]
    assert w["class"] == "none" and w["reason"]["code"] == "freeform_face" and [w["reason"]["face"]] == tag == w["reason"]["faces"]
    assert f"face {tag[0]}" in w["reason"]["text"] and "free-form" in w["reason"]["text"].lower() and w["summary"] == "not sweepable"


# ---- 5. thin rim, 100 holes ----------------------------------------------------------------------------------------------------
def test_5_thin_rim_and_hundred_hole_faces_are_classified():
    from mesh0_mesher.geometry_kernel import _ocp as K, shapes, signature, sweep

    # B02: an open box, 80 x 60 x 40, wall 1.5. Its rim is a 1.5 wide ring at z = 40 whose centre of mass lies in the
    # opening, not on the face: the plane's normal must come from the surface, not from a point "inside" the face
    shape = shapes.read_cad(str(corpus("B02")))
    rim = [s["index"] for s in signature.face_signatures(shape) if s["type"] == "Plane" and abs(s["bbox"][2] - 40.0) < 1e-6 and abs(s["bbox"][5] - 40.0) < 1e-6]
    assert len(rim) == 1
    r = sweep.analyse_shape(shape)[0]
    assert r["class"] == "stacked" and r["axis"] == [0.0, 0.0, 1.0] and r["sampled_faces"] == [] and r["max_deviation"] == 0.0
    assert [lv["position"] for lv in r["cap_levels"]] == pytest.approx([0.0, 1.5, 40.0], abs=1e-9)   # floor, cavity floor, rim
    assert r["cap_levels"][2]["faces_up"] == rim and rim[0] in r["target_faces"]
    assert len(r["side_faces"]) == 8                                                                 # 4 outer and 4 inner walls

    # F03: a block with 100 through holes: two faces with 100 holes each, and 100 hole walls
    shape = shapes.read_cad(str(corpus("F03")))
    sigs = {s["index"]: s for s in signature.face_signatures(shape)}
    r = sweep.analyse_shape(shape)[0]
    assert r["class"] == "one_to_one" and len(r["source_faces"]) == len(r["target_faces"]) == 1 and r["sampled_faces"] == []
    holes = [i for i in r["side_faces"] if sigs[i]["type"] == "Cylinder"]
    assert len(holes) == 100 and len(r["side_faces"]) == 104 and len(r["linking_edges"]) == 104
    # the sampler, which free-form faces rely on, finds points on these faces too: on the thin ring and between the holes
    for part, index in (("B02", rim[0]), ("F03", r["source_faces"][0])):
        face = K.as_face(shapes.subshapes(shapes.read_cad(str(corpus(part))), "face")[index - 1])
        flip = -1.0 if face.Orientation() == K.TopAbs_REVERSED else 1.0
        pts, normals = sweep._sample(face, K.BRepAdaptor_Surface(face), flip)
        assert len(pts) >= 1 and np.allclose(np.abs(normals @ np.array([0.0, 0.0, 1.0])), 1.0, atol=1e-12), part


# ---- 6. time, and where OCP is loaded ------------------------------------------------------------------------------------------
def test_6_every_corpus_file_is_analysed_in_under_a_second():
    from mesh0_mesher.geometry_kernel import shapes, sweep

    slow = []
    for gid, key, path, declared in DECLARED:
        shape = shapes.read_cad(str(path))
        t0 = time.perf_counter()
        sweep.analyse_shape(shape)
        dt = time.perf_counter() - t0
        if dt >= 1.0:
            slow.append((gid, key, round(dt, 3)))
    assert slow == []


def test_6_api_process_and_worker_never_import_ocp(tmp_path):
    """The API process serves the classes without loading the kernel, and the geometry worker of a default import
    leaves the kernel to its helper process: the report says where the analysis ran."""
    code = (
        "import sys, time\n"
        "from fastapi.testclient import TestClient\n"
        "from mesh0_mesher.main import app\n"
        "import mesh0_mesher.worker.sweep_report, mesh0_mesher.geometry_kernel.recipe\n"
        "with TestClient(app) as c:\n"
        "    pid = c.post('/api/projects', json={'name': 'wb1'}).json()['id']\n"
        "    job = c.post(f'/api/projects/{pid}/geometry', files={'file': ('A06.step', open(sys.argv[1], 'rb'), 'application/octet-stream')}).json()\n"
        "    t0 = time.time()\n"
        "    while time.time() - t0 < 60 and c.get(f\"/api/jobs/{job['id']}\").json()['status'] not in ('succeeded', 'failed', 'cancelled'):\n"
        "        time.sleep(0.1)\n"
        "    topo = c.get(f'/api/projects/{pid}/geometry/topology').json()\n"
        "    assert topo['bodies'][0]['sweep']['class'] == 'one_to_one', topo['bodies'][0].get('sweep')\n"
        "    assert topo['sweep']['in_child_process'] is True and topo['kernel']['path'] == 'gmsh', topo['sweep']\n"
        "    c.delete(f'/api/projects/{pid}')\n"
        "assert not [m for m in sys.modules if m == 'OCP' or m.startswith('OCP.')], 'the API process imported OCP'\n"
        "print('clean')\n"
    )
    p = subprocess.run([sys.executable, "-c", code, str(corpus("A06"))], cwd=ROOT, capture_output=True, text=True,
                       env={**os.environ, "MESH0_DATA_DIR": str(tmp_path / "data")})
    assert p.returncode == 0 and p.stdout.strip().endswith("clean"), p.stderr[-3000:]


def test_6_worker_process_stays_free_of_ocp_on_the_default_import(tmp_path):
    """The geometry worker's own process after a default import of A06: gmsh loaded, OCP not (the helper had it)."""
    code = (
        "import json, sys\n"
        "from pathlib import Path\n"
        "job = Path(sys.argv[2]); (job / 'out').mkdir(parents=True)\n"
        "(job / 'input.json').write_text(json.dumps({'source_path': sys.argv[1], 'filename': 'A06.step', 'healing': {}, 'out_dir': str(job / 'out')}))\n"
        "from mesh0_mesher.worker import geometry_worker\n"
        "geometry_worker.main(str(job))\n"
        "topo = json.loads((job / 'out' / 'topology.json').read_text())\n"
        "assert topo['sweep']['status'] == 'done' and topo['sweep']['in_child_process'] is True, topo['sweep']\n"
        "assert 'gmsh' in sys.modules and not [m for m in sys.modules if m == 'OCP' or m.startswith('OCP.')], 'the worker imported OCP'\n"
        "print('clean')\n"
    )
    p = subprocess.run([sys.executable, "-c", code, str(corpus("A06")), str(tmp_path / "job")], cwd=ROOT, capture_output=True, text=True)
    assert p.returncode == 0 and p.stdout.strip().endswith("clean"), (p.stdout[-500:], p.stderr[-3000:])


def test_6_sweep_modules_are_imported_lazily():
    """Static rule (as PR-A1's): outside the kernel package nothing imports geometry_kernel.sweep at module level, and
    worker/sweep_report.py itself imports neither gmsh nor the kernel at module level."""
    top = re.compile(r"^(from \.\.?geometry_kernel(\.\w+)? import|from mesh0_mesher\.geometry_kernel(\.\w+)? import|import mesh0_mesher\.geometry_kernel\.)(.*)$", re.M)
    for p in PACKAGE.rglob("*.py"):
        if p.parent.name == "geometry_kernel":
            continue
        for m in top.finditer(p.read_text()):
            assert not re.search(r"\bsweep\b", m.group(0)), f"{p.relative_to(ROOT)} imports the sweep analyser at module level: {m.group(0)}"
    text = (PACKAGE / "worker" / "sweep_report.py").read_text()
    assert not re.search(r"^(import gmsh|from gmsh|import OCP|from OCP)", text, re.M)
    assert not re.search(r"^from \.\.geometry_kernel", text, re.M)


# ---- 7. recipe: partition and hex_method ---------------------------------------------------------------------------------------
WAVE_A_KINDS = ("split", "defeature", "merge_faces", "collapse_edges", "instancing")


def test_7_partition_and_hex_method_round_trip():
    from mesh0_mesher.geometry_kernel import shapes, signature

    shape = shapes.read_cad(str(corpus("H03")))
    body = R.Signature.from_kernel(signature.body_signatures(shape)[0], tag=1)
    faces = [R.Signature.from_kernel(s, tag=s["index"]) for s in signature.face_signatures(shape, [1, 2])]
    edge = R.Signature.from_kernel(signature.edge_signatures(shape, [3])[0])
    recipe = R.PrepRecipe(steps=[
        R.DefeatureStep(id="df_1", feature="fillets", max_size=0.5, bodies=[body]),          # a Wave A step beside the new ones
        R.PartitionStep(id="pt_1", body=body, point=[8, 0, 8], normal=[1, 0, 0], edges=[edge]),
        R.HexMethodStep(id="hx_1", bodies=[body], method="blocks"),
        R.HexMethodStep(id="hx_2", method="sweep", source_faces=faces[:1], axis=[0, 0, 2], layers=6,
                        outcome=R.StepOutcome(status="applied", engine="ocp", message="swept", numbers={"layers": 6})),
        R.HexMethodStep(id="hx_3", method="subdivision"),
    ])
    data = R.dump_recipe(recipe)
    assert data["schema"] == "mesh0.prep-recipe" and data["version"] == 1          # new step kinds, same version
    assert [s["kind"] for s in data["steps"]] == ["defeature", "partition", "hex_method", "hex_method", "hex_method"]
    text = json.dumps(data)
    assert R.parse_recipe(data) == recipe and R.parse_recipe(text) == recipe and R.dump_recipe(R.parse_recipe(text)) == data
    assert R.STEP_KINDS[:7] == WAVE_A_KINDS + ("partition", "hex_method")      # Wave C appends "repair" (test_wc1)
    assert set(R.STEP_KINDS) == {s["properties"]["kind"]["const"] for s in R.recipe_json_schema()["$defs"].values()
                                 if "kind" in s.get("properties", {}) and "const" in s["properties"]["kind"]}
    # defaults: a hex_method step with nothing set means "auto on every body"
    d = R.parse_recipe({"schema": "mesh0.prep-recipe", "version": 1, "steps": [{"kind": "hex_method", "id": "h"}]}).steps[0]
    assert (d.method, d.bodies, d.source_faces, d.axis, d.layers) == ("auto", [], [], None, None)
    assert set(R.HEX_METHODS) == {"auto", "sweep", "stacked", "revolve", "blocks", "subdivision", "tet"}

    steps = data["steps"]

    def rejected(step: dict, match: str) -> None:
        with pytest.raises(R.RecipeError, match=match):
            R.parse_recipe({**data, "steps": [step]})

    rejected({**steps[1], "normal": [0, 0, 0]}, "zero vector")
    rejected({**steps[1], "normal": [0, 1]}, "needs 3 numbers")
    rejected({**steps[1], "edges": [steps[2]["bodies"][0]]}, "signature of an edge")
    rejected({k: v for k, v in steps[1].items() if k != "body"}, "partition.body")
    rejected({**steps[1], "max_volume_change_percent": -1}, "max_volume_change_percent")
    rejected({**steps[2], "method": "paving"}, "hex_method.method")
    rejected({**steps[2], "bodies": [steps[3]["source_faces"][0]]}, "signature of a body")
    rejected({**steps[3], "source_faces": [steps[2]["bodies"][0]]}, "signature of a face")
    rejected({**steps[3], "layers": 0}, "hex_method.layers")
    rejected({**steps[3], "axis": [0, 0, 0]}, "zero vector")
    rejected({**steps[3], "quality": 0.5}, "hex_method.quality")
    rejected({"kind": "multizone", "id": "m"}, "unknown kind 'multizone'")


@pytest.mark.parametrize("name", sorted(p.name for p in FIXTURES.glob("wave_a_*.json")) or ["missing"])
def test_7_every_wave_a_recipe_still_parses(name):
    """The fixtures were written by the recipe module as it was on main before PR-B1 (commit b01ba34). They parse, and
    writing them again gives the same document: old recipes are not changed by the new step kinds."""
    assert name != "missing", "no Wave A recipe fixtures found"
    doc = json.loads((FIXTURES / name).read_text())
    recipe = R.parse_recipe(doc)
    assert R.dump_recipe(recipe) == doc
    assert doc["version"] == 1 and {s["kind"] for s in doc["steps"]} <= set(WAVE_A_KINDS)


def test_7_wave_a_fixtures_cover_every_wave_a_step_kind():
    kinds = {s["kind"] for p in FIXTURES.glob("wave_a_*.json") for s in json.loads(p.read_text())["steps"]}
    assert kinds == set(WAVE_A_KINDS)


# ---- 8. what the inspector shows ---------------------------------------------------------------------------------------------
def test_8_report_served_to_the_ui_for_a06_h01_h07():
    from fastapi.testclient import TestClient

    from mesh0_mesher.main import app
    from mesh0_mesher.models import GeometryTopology

    shown = {}
    with TestClient(app) as client:
        for gid in ("A06", "H01", "H07"):
            pid = client.post("/api/projects", json={"name": f"wb1 {gid}"}).json()["id"]
            with open(corpus(gid), "rb") as f:
                job = client.post(f"/api/projects/{pid}/geometry", files={"file": (corpus(gid).name, f, "application/octet-stream")}).json()
            t0 = time.time()
            while time.time() - t0 < 60 and client.get(f"/api/jobs/{job['id']}").json()["status"] not in ("succeeded", "failed", "cancelled"):
                time.sleep(0.1)
            assert client.get(f"/api/jobs/{job['id']}").json()["status"] == "succeeded"
            topo = client.get(f"/api/projects/{pid}/geometry/topology").json()
            GeometryTopology.model_validate(topo)          # the report model carries the new fields
            shown[gid] = (topo, topo["bodies"][0]["sweep"])
            client.delete(f"/api/projects/{pid}")

    topo, w = shown["A06"]
    assert (w["class"], w["analysed"], w["summary"], w["axis_label"], w["reason"]) == ("one_to_one", True, "one-to-one along X", "X", None)
    assert topo["sweep"]["sweepable"] == 1 and topo["sweep"]["classes"]["one_to_one"] == 1
    topo, w = shown["H01"]
    assert (w["class"], w["summary"], w["axis_label"], len(w["cap_levels"])) == ("stacked", "stacked along X, 4 cap levels", "X", 4)
    topo, w = shown["H07"]
    assert (w["class"], w["analysed"], w["summary"], w["axis_label"]) == ("none", True, "not sweepable", None)
    reason = w["reason"]
    # the face in the way is a round face of the part: named by its tag, selectable, and described in words
    face = next(f for f in topo["faces"] if f["tag"] == reason["face"])
    assert reason["code"] == "round_imprint_on_wall" and face["type"] == "Cylinder" and reason["faces"] == [face["tag"]] and reason["count"] == 1
    assert f"face {face['tag']}" in reason["text"] and "round" in reason["text"] and reason["text"].endswith(".")
    assert topo["sweep"]["sweepable"] == 0 and topo["sweep"]["classes"]["none"] == 1


def test_8_words_of_the_report():
    """The sentences are fixed in one place (worker/sweep_report.py): every reason code of the analyser has words."""
    from mesh0_mesher.geometry_kernel import sweep

    assert sweep_report.summary_words({"class": "one_to_one", "analysed": True, "axis": [0.0, 0.0, 1.0], "cap_levels": [{}, {}], "angle": None}) == "one-to-one along Z"
    assert sweep_report.summary_words({"class": "stacked", "analysed": True, "axis": [0.0, 1.0, 0.0], "cap_levels": [{}] * 3, "angle": None}) == "stacked along Y, 3 cap levels"
    assert sweep_report.summary_words({"class": "revolve", "analysed": True, "axis": [1.0, 0.0, 0.0], "cap_levels": [], "angle": 360.0}) == "revolve about X"
    assert sweep_report.summary_words({"class": "revolve", "analysed": True, "axis": [1.0, 0.0, 0.0], "cap_levels": [], "angle": 90.0}) == "revolve about X, 90 degree turn"
    assert sweep_report.summary_words({"class": "none", "analysed": True, "axis": None, "cap_levels": [], "angle": None}) == "not sweepable"
    assert sweep_report.summary_words(sweep_report.not_analysed("no_kernel")) == "not analysed"
    for code in sweep.REASONS:
        text = sweep_report.reason_words({"code": code, "axis": [0.0, 0.0, 1.0], "axis_point": None, "face": 7, "faces": [7], "count": 3, "face_type": "Cylinder"}, sweep.REASONS)
        assert text != code + " (face 7, Cylinder, and 2 more; " and text[0].isupper() and text.endswith(".") and "  " not in text, code
        assert "face 7, Cylinder, and 2 more" in text and code not in text, code
    for code in sweep_report.NOT_ANALYSED:
        entry = sweep_report.not_analysed(code)
        assert entry["class"] == "none" and entry["analysed"] is False and entry["reason"]["code"] == code and entry["reason"]["text"]
