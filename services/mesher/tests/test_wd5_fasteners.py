"""Wave D, PR-D5: fastener recognition (geometry_kernel/fasteners.py, worker/fastener_report.py).

The tests of the PR-D5 brief (docs/qa-audit/WAVE_D_PLAN.md, gate D-CONN, recognition rows), each against the
closed-form truth of the corpus manifest or an invariant:
  1. J07 (bolted flange pair): 9 of 9 joints with every part, the axis, the shank radius and the grip length of
     `truth.fasteners`, no other group; the same without any name in the file (shape and context alone); the same
     through the service's default import, in the report's tags, with the bearing faces being exactly the footprints
     of the washers; the same when the shapes are judged once per prototype (the instanced path).
  2. G01: 12 of 12 bolts are candidates by name and by shape, on the instanced import, and none is pre-selected: their
     heads stand 1 mm above the plate, so no joint is claimed. Seated on the plate they are screws that hold nothing.
  3. Not fasteners: a shaft in two bearings, a shouldered shaft, a dowel pin, the via of a circuit board.
  4. Turned-over and mirrored bolts are found: J07 under a rigid motion and under a point reflection.
  5. Names: the committed name list of the three pilot assemblies (tests/agentic/pilot/fastener_names.json) is read
     as the benchmark reads it and agrees with the name rules; part names that only look like fasteners are not.
  6. Nothing changes by default: only the geometry job asks for the analysis; no mesh, export or measure module knows
     the report; the API process serves it without loading the kernel; two analyses give the same report, which
     carries no time.
OCP is imported only inside test functions, through the kernel package, as the product does.
"""
from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
from pathlib import Path

import gmsh
import numpy as np
import pytest

from mesh0_mesher.worker import fastener_report
from mesh0_mesher.worker.geometry_io import init_gmsh
from test_pipeline import run_worker

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]
CORPUS = REPO / "tests" / "corpus"
PACKAGE = ROOT / "mesh0_mesher"
MANIFEST = json.loads((CORPUS / "manifest.json").read_text()) if (CORPUS / "manifest.json").exists() else {"geometries": []}
GEOMS = {g["id"]: g for g in MANIFEST["geometries"]}
NAME_LIST = REPO / "tests" / "agentic" / "pilot" / "fastener_names.json"

pytestmark = pytest.mark.skipif("J07" not in GEOMS, reason="QA corpus not present")


def corpus(gid: str) -> Path:
    return CORPUS / GEOMS[gid]["files"]["step"]["path"]


def read(gid: str) -> tuple[list, list[str]]:
    """The bodies of a corpus assembly as the kernel reads them, in file order, with their product names."""
    from mesh0_mesher.geometry_kernel import assembly

    asm = assembly.read_step_assembly(str(corpus(gid)))
    return [b["shape"] for b in asm.bodies], [b["name"] for b in asm.bodies]


@pytest.fixture(scope="module")
def j07():
    return read("J07")


@pytest.fixture(scope="module")
def truth():
    return GEOMS["J07"]["truth"]["fasteners"]


@pytest.fixture
def gm():
    init_gmsh(1, 0)
    try:
        yield gmsh
    finally:
        gmsh.finalize()


def check_j07(groups: list[dict], truth: dict, index, place=lambda p: np.array(p, dtype=float),
              turn=lambda d: np.array(d, dtype=float)) -> None:
    """The groups are the nine joints of the manifest, part for part. index(key) -> the body as the groups name it."""
    assert len(groups) == truth["counts"]["groups"] == 9
    by_bolt = {g["bolt"]: g for g in groups}
    assert len(by_bolt) == 9
    for t in truth["groups"]:
        g = by_bolt[index(t["bolt"])]
        assert g["kind"] == t["kind"] and g["joint"] is True and g["preselected"] is True
        assert g["nut"] == index(t["nut"]) and sorted(g["washers"]) == sorted(index(k) for k in t["washers"])
        assert sorted(g["clamped"]) == sorted(index(k) for k in t["clamped"])
        assert g["threaded"] == (None if t["threaded"] is None else index(t["threaded"]))
        assert sorted(g["bodies"]) == sorted(index(k) for k in [t["bolt"], t["nut"], *t["washers"]])
        assert np.allclose(g["axis"]["point"], place(t["axis"]["point"]), atol=1e-7)
        assert np.allclose(g["axis"]["direction"], turn(t["axis"]["direction"]), atol=1e-9)
        assert g["shank_radius"] == pytest.approx(t["shank_radius"], rel=1e-9)
        assert g["grip_length"] == pytest.approx(t["grip_length"], rel=1e-9)
        first, last = g["bearing"][0], g["bearing"][-1]
        assert first["kind"] == "ring" and first["body"] == index(t["head_side"])
        assert first["outer_radius"] == pytest.approx(t["bearing_outer_radius"], rel=1e-9) and first["inner_radius"] == pytest.approx(6.0)
        if t["kind"] == "stud_nut":   # the stud ends in the blind hole drawn at its own diameter: the wall carries the thread
            assert (last["side"], last["kind"], last["body"]) == ("thread", "wall", index(t["threaded"]))
            assert last["length"] == pytest.approx(t["thread_length"], rel=1e-9) and len(g["washers_head"]) == 0
        else:
            assert (last["side"], last["kind"]) == ("nut", "ring") and last["outer_radius"] == pytest.approx(10.0)
            assert len(g["washers_head"]) == 1 and g["drive"] is True
    taken = sorted(b for g in groups for b in g["bodies"])
    assert len(taken) == len(set(taken)) == truth["counts"]["fastener_bodies"] == 34
    assert not {index(k) for k in truth["not_fasteners"]} & set(taken)


# ---- 1. J07 --------------------------------------------------------------------------------------------------------
def test_1_j07_nine_joints_with_parts_axis_and_grip(j07, truth):
    from mesh0_mesher.geometry_kernel import fasteners

    solids, names = j07
    order = truth["order"]
    assert len(solids) == len(order) == 36
    res = fasteners.analyse(solids, names)
    check_j07(res["groups"], truth, order.index)
    s = res["summary"]
    assert (s["candidates"], s["groups"], s["preselected_bodies"], s["not_preselected"]) == (34, 9, 34, 0)
    assert s["by_class"] == {"bolt": 9, "nut": 9, "washer": 16}
    rows = {c["body"]: c for c in res["candidates"]}
    assert not {order.index(k) for k in truth["not_fasteners"]} & set(rows)   # the flanges are not candidates
    assert all(c["by_name"] and c["by_shape"] and c["preselected"] for c in rows.values())
    assert {c["context"] for c in rows.values()} == {"passed", "member"}
    # the stud is a headless pin by its shape; what makes it a stud is the nut at its end and the joint under it
    assert (rows[order.index("stud")]["shape_class"], rows[order.index("stud")]["class"]) == ("pin", "bolt")


def test_1_j07_without_names_shape_and_context_alone(j07, truth):
    from mesh0_mesher.geometry_kernel import fasteners

    solids, _ = j07
    res = fasteners.analyse(solids, [""] * len(solids))
    check_j07(res["groups"], truth, truth["order"].index)
    assert res["summary"]["named"] == 0 and not any(c["by_name"] for c in res["candidates"])
    assert {c["class"] for c in res["candidates"]} == {"bolt", "pin", "nut", "washer"}


def test_1_j07_judged_once_per_prototype_gives_the_same_groups(j07, truth):
    """The instanced path: 6 shapes are judged, the context is tested per instance."""
    from mesh0_mesher.geometry_kernel import fasteners, instancing, shapes

    solids, names = j07
    box = shapes.bbox(solids[0])
    found = instancing.find_instances(solids, 2.0 * math.dist(box[:3], box[3:]), 1)
    assert len(set(found["prototype"])) == GEOMS["J07"]["truth"]["instancing"]["prototypes"] == 6
    res = fasteners.analyse(found["shapes"], names, found["prototype"], found["matrix"])
    assert res["summary"]["prototypes"] == 6
    check_j07(res["groups"], truth, truth["order"].index)
    plain = fasteners.analyse(solids, names)
    key = lambda g: (g["bolt"], g["kind"], sorted(g["bodies"]), sorted(g["clamped"]), g["threaded"])   # noqa: E731
    assert [key(g) for g in res["groups"]] == [key(g) for g in plain["groups"]]


def test_1_j07_through_the_service_report_tags_and_bearing_faces(tmp_path, truth):
    """The default import (bodies made conformal) through the API: the report, in the report's own tags; the faces a
    joint bears on are the footprints the import cut into the flange faces; the API process never loads the kernel."""
    code = (
        "import json, sys, time\n"
        "from fastapi.testclient import TestClient\n"
        "from mesh0_mesher.main import app\n"
        "from mesh0_mesher.models import GeometryTopology\n"
        "with TestClient(app) as c:\n"
        "    pid = c.post('/api/projects', json={'name': 'wd5'}).json()['id']\n"
        "    job = c.post(f'/api/projects/{pid}/geometry', files={'file': ('J07.step', open(sys.argv[1], 'rb'), 'application/octet-stream')}).json()\n"
        "    t0 = time.time()\n"
        "    while time.time() - t0 < 120 and c.get(f\"/api/jobs/{job['id']}\").json()['status'] not in ('succeeded', 'failed', 'cancelled'):\n"
        "        time.sleep(0.1)\n"
        "    topo = c.get(f'/api/projects/{pid}/geometry/topology').json()\n"
        "    GeometryTopology.model_validate(topo)\n"
        "    c.delete(f'/api/projects/{pid}')\n"
        "assert not [m for m in sys.modules if m == 'OCP' or m.startswith('OCP.')], 'the API process imported OCP'\n"
        "open(sys.argv[2], 'w').write(json.dumps(topo))\n"
        "print('clean')\n"
    )
    p = subprocess.run([sys.executable, "-c", code, str(corpus("J07")), str(tmp_path / "topo.json")], cwd=ROOT, capture_output=True, text=True,
                       env={**os.environ, "MESH0_DATA_DIR": str(tmp_path / "data")})
    assert p.returncode == 0 and p.stdout.strip().endswith("clean"), p.stderr[-3000:]
    topo = json.loads((tmp_path / "topo.json").read_text())
    f = topo["fasteners"]
    assert f["status"] == "done" and f["engine"].startswith("ocp ") and topo["kernel"]["path"] == "gmsh"
    assert topo["stats"]["bodies"] == 36 and topo["stats"]["fragmented"] is True
    s = f["summary"]
    assert (s["groups"], s["joints"], s["seated"], s["candidates"], s["not_preselected"]) == (9, 9, 0, 34, 0)
    assert s["by_kind"] == {"bolt_nut": 8, "stud_nut": 1}
    # no time in the report (two imports give the same report); the time is in the stage table
    assert not {"seconds", "budget_s"} & set(s) and 0.0 < topo["stats"]["stage_seconds"]["fasteners"] < 5.0
    tags = [b["tag"] for b in topo["bodies"]]                      # the import keeps the file's body order
    assert [re.sub(r" \(\d+\)$", "", b["name"]) for b in topo["bodies"]][:3] == ["Flange_A", "Flange_B", "Hex_bolt_M10x40"]
    check_j07(f["groups"], truth, lambda k: tags[truth["order"].index(k)])
    assert [g["id"] for g in f["groups"]] == list(range(1, 10))
    faces = {x["tag"]: x for x in topo["faces"]}
    own = {b["tag"]: set(b["face_tags"]) for b in topo["bodies"]}   # a footprint is shared with the washer that made it
    ring = math.pi * (10.0 ** 2 - 6.0 ** 2)
    hexagon = 1.5 * math.sqrt(3.0) * (16.0 / math.sqrt(3.0)) ** 2 - math.pi * 6.0 ** 2
    for g in f["groups"]:
        assert g["evidence"]["name"] and g["evidence"]["shape"] and g["evidence"]["context"] and g["label"]
        for b in g["bearing"]:
            assert b["faces"] and set(b["faces"]) <= own[b["body"]]
            if b["kind"] == "ring":   # the footprint of the washer (of the nut on the stud's side), nothing more
                want = hexagon if g["kind"] == "stud_nut" else ring
                assert sum(faces[t]["area"] for t in b["faces"]) == pytest.approx(want, rel=1e-6)
            else:                     # the wall of the threaded hole: radius 5, 10 deep
                assert sum(faces[t]["area"] for t in b["faces"]) == pytest.approx(2 * math.pi * 5.0 * 10.0, rel=1e-6)
    by_body = {c["body"]: c for c in f["candidates"]}
    assert len(by_body) == 34 and all(c["group"] in range(1, 10) and c["reason"] is None for c in by_body.values())


# ---- 2. G01 --------------------------------------------------------------------------------------------------------
def test_2_g01_twelve_candidates_on_the_instanced_import_none_preselected(tmp_path):
    out = tmp_path / "g" / "out"
    ev = run_worker("mesh0_mesher.worker.geometry_worker", tmp_path / "g",
                    {"source_path": str(corpus("G01")), "filename": "G01.step", "healing": {"large_assembly": "on"}, "out_dir": str(out)})
    topo = json.loads((out / "topology.json").read_text())
    assert topo["kernel"]["path"] == "ocp" and topo["stats"]["large_assembly"] is True and topo["instancing"]["prototypes"] == 5
    f = topo["fasteners"]
    assert f["status"] == "done" and f["summary"]["prototypes"] == 5
    bolts = [b["tag"] for b in topo["bodies"] if b["name"].startswith("M5_bolt")]
    assert len(bolts) == 12 and sorted(c["body"] for c in f["candidates"]) == bolts
    for c in f["candidates"]:
        assert c["by_name"] and c["by_shape"] and (c["class"], c["name_class"], c["shape_class"]) == ("bolt", "bolt", "bolt")
        # the heads stand 1 mm above the plate: nothing bears, so no joint is claimed and the body is listed with why
        assert c["context"] == "failed" and c["preselected"] is False and c["group"] is None
        assert c["reason"]["code"] == "head_gap" and "gap 1" in c["reason"]["text"]
        assert c["shank_radius"] == pytest.approx(2.5) and c["length"] == pytest.approx(12.0)
    assert f["groups"] == [] and (f["summary"]["groups"], f["summary"]["not_preselected"]) == (0, 12)
    # the analysis runs after "geometry ready", beside the interface checks: the geometry does not wait for it
    ready = next(e for e in ev if e["event"] == "ready")
    assert "fasteners" not in ready["stage_seconds"] and topo["stats"]["stage_seconds"]["fasteners"] >= 0.0


def test_2_g01_seated_on_the_plate_the_bolts_are_screws_that_hold_nothing():
    """Each bolt pushed 1 mm along its shank, onto the plate (two of the twelve come from below): a screw by its name
    (or, with no names, by the slot in its head), seated in one body with nothing to clamp. It is pre-selected to be
    left out and is never called a joint."""
    from mesh0_mesher.geometry_kernel import _ocp as K, fasteners

    solids, names = read("G01")
    bolts = [i for i, n in enumerate(names) if n.startswith("M5_bolt")]
    assert len(bolts) == 12
    probe = fasteners.analyse(solids, names)
    axis = {c["body"]: np.array(c["axis"]["direction"]) for c in probe["candidates"]}
    assert sorted(float(axis[i][2]) for i in bolts) == [-1.0] * 10 + [1.0] * 2
    moved = list(solids)
    for i in bolts:
        t = K.gp_Trsf()
        t.SetTranslation(K.gp_Vec(*[float(v) for v in axis[i]]))
        moved[i] = K.BRepBuilderAPI_Transform(solids[i], t, True).Shape()
    for given in (names, [""] * len(names)):
        res = fasteners.analyse(moved, given)
        assert [g["bolt"] for g in res["groups"]] == bolts
        for g in res["groups"]:
            assert (g["kind"], g["joint"], g["clamped"], g["nut"], g["washers"]) == ("seated_screw", False, [], None, [])
            assert g["threaded"] == 0 and g["bodies"] == [g["bolt"]] and g["grip_length"] == 0.0 and g["drive"] is True
    # the report says so in words, and counts them apart from the joints
    rep = fastener_report.in_report_tags({**res, "candidates_by_body": {c["body"]: c for c in res["candidates"]}},
                                         lambda i: i + 1, lambda i, j: None, names)
    assert (rep["summary"]["joints"], rep["summary"]["seated"], rep["summary"]["by_kind"]) == (0, 12, {"seated_screw": 12})
    assert "holds nothing" in rep["groups"][0]["label"] and "not to become a connection" in rep["groups"][0]["evidence"]["context"]


# ---- 3. not fasteners ----------------------------------------------------------------------------------------------
def solid(tmp_path: Path, name: str, build):
    from mesh0_mesher.geometry_kernel import shapes

    gmsh.model.add(name)
    build(gmsh.model.occ)
    gmsh.model.occ.synchronize()
    assert len(gmsh.model.getEntities(3)) == 1, name
    path = tmp_path / f"{name}.brep"
    gmsh.write(str(path))
    gmsh.model.remove()
    return shapes.subshapes(shapes.read_brep(str(path)), "body")[0]


def cut(occ, body: int, tools: list[int]) -> None:
    occ.cut([(3, body)], [(3, t) for t in tools])


def test_3_shafts_in_bearings_are_not_fasteners(gm, tmp_path):
    from mesh0_mesher.geometry_kernel import fasteners

    def housing(occ):   # two walls with a bore each, joined at the sides
        body = occ.addBox(-20, -20, 0, 40, 40, 60)
        cut(occ, body, [occ.addBox(-21, -15, 8, 42, 30, 44), occ.addCylinder(0, 0, -1, 0, 0, 62, 11)])

    def bearing(z: float):
        return lambda occ: cut(occ, occ.addCylinder(0, 0, z, 0, 0, 8, 11), [occ.addCylinder(0, 0, z - 1, 0, 0, 10, 5)])

    parts = [solid(tmp_path, "housing", housing), None, solid(tmp_path, "bearing1", bearing(0)), solid(tmp_path, "bearing2", bearing(52))]
    plain = solid(tmp_path, "shaft", lambda occ: occ.addCylinder(0, 0, -10, 0, 0, 80, 5))
    # a collar that sits on the inner ring of the first bearing: a round "head" on a round "shank"
    collar = solid(tmp_path, "shaft_collar", lambda occ: occ.fuse([(3, occ.addCylinder(0, 0, -10, 0, 0, 10, 8))], [(3, occ.addCylinder(0, 0, 0, 0, 0, 70, 5))]))
    for shaft, shape_class in ((plain, "pin"), (collar, "bolt")):
        parts[1] = shaft
        assert fasteners.body_features(shaft)["shape"]["class"] == shape_class
        for names in ([""] * 4, ["Housing", "Shaft", "Bearing 6000", "Bearing 6000"]):
            res = fasteners.analyse(parts, names)
            assert res["groups"] == [] and res["summary"]["preselected_bodies"] == 0
            # the rings sit in the bores of the housing: bearings, not nuts; they are not even listed
            assert [c["body"] for c in res["candidates"]] == ([1] if shape_class == "bolt" else [])


def test_3_a_dowel_pin_is_not_a_fastener_group(gm, tmp_path):
    from mesh0_mesher.geometry_kernel import fasteners

    def plate(z: float):
        return lambda occ: cut(occ, occ.addBox(-15, -15, z, 30, 30, 10), [occ.addCylinder(0, 0, z - 1, 0, 0, 12, 3)])

    parts = [solid(tmp_path, "plate1", plate(0)), solid(tmp_path, "plate2", plate(10)),
             solid(tmp_path, "pin", lambda occ: occ.addCylinder(0, 0, 1, 0, 0, 18, 3))]
    res = fasteners.analyse(parts, ["", "", ""])
    assert res["groups"] == [] and res["candidates"] == []
    res = fasteners.analyse(parts, ["Plate", "Plate", "Dowel pin ISO 2338 6x18"])
    assert res["groups"] == []
    (c,) = res["candidates"]   # named: listed with the reason, never pre-selected
    assert (c["body"], c["class"], c["context"], c["reason"], c["preselected"]) == (2, "pin", "failed", "no_nut", False)


def test_3_the_via_of_a_circuit_board_is_not_a_fastener(gm, tmp_path):
    from mesh0_mesher.geometry_kernel import fasteners

    board = solid(tmp_path, "board", lambda occ: cut(occ, occ.addBox(-10, -10, 0, 20, 20, 1.6), [occ.addCylinder(0, 0, -1, 0, 0, 4, 0.3)]))

    def via(pads: tuple[float, ...], bore: float = 0.0):
        def build(occ) -> None:
            body = occ.addCylinder(0, 0, 0, 0, 0, 1.6, 0.3)
            occ.fuse([(3, body)], [(3, occ.addCylinder(0, 0, z, 0, 0, 0.035, 0.6)) for z in pads])
            if bore:
                cut(occ, body, [occ.addCylinder(0, 0, -1, 0, 0, 4, bore)])
        return build

    for name, build in (("via2", via((1.6, -0.035))), ("via1", via((1.6,))), ("via_hollow", via((1.6,), 0.15))):
        res = fasteners.analyse([board, solid(tmp_path, name, build)], ["", ""])
        # copper with a pad is a rivet by its shape; it sits in one body and clamps nothing, and nothing names it
        assert res["groups"] == [] and res["summary"]["preselected_bodies"] == 0, name
        assert all(c["context"] == "failed" and c["reason"] == "one_body" for c in res["candidates"]), name


# ---- 4. turned over, mirrored --------------------------------------------------------------------------------------
def test_4_turned_over_and_mirrored_bolts_are_found(j07, truth):
    """Every second bolt of J07 is already put in from the other side. Here the whole assembly is turned about an
    oblique axis and shifted, and then reflected through a point (every part becomes its mirror image)."""
    from mesh0_mesher.geometry_kernel import _ocp as K, fasteners

    solids, names = j07
    order = truth["order"]
    axis = np.array([1.0, 2.0, 3.0]) / math.sqrt(14.0)
    k = np.array([[0, -axis[2], axis[1]], [axis[2], 0, -axis[0]], [-axis[1], axis[0], 0]])
    rot = np.eye(3) + math.sin(2.2) * k + (1 - math.cos(2.2)) * (k @ k)
    shift = np.array([123.0, -45.0, 67.0])
    t = K.gp_Trsf()
    t.SetValues(*[float(x) for row in np.hstack([rot, shift.reshape(3, 1)]) for x in row])
    turned = [K.BRepBuilderAPI_Transform(s, t, True).Shape() for s in solids]
    res = fasteners.analyse(turned, names)
    check_j07(res["groups"], truth, order.index, place=lambda p: rot @ np.array(p) + shift, turn=lambda d: rot @ np.array(d))
    centre = np.array([10.0, 20.0, 30.0])
    m = K.gp_Trsf()
    m.SetMirror(K.gp_Pnt(*[float(v) for v in centre]))
    mirrored = [K.BRepBuilderAPI_Transform(s, m, True).Shape() for s in solids]
    res = fasteners.analyse(mirrored, [""] * len(names))
    check_j07(res["groups"], truth, order.index, place=lambda p: 2.0 * centre - np.array(p), turn=lambda d: -np.array(d))


# ---- 5. names ------------------------------------------------------------------------------------------------------
def test_5_name_rules_agree_with_the_committed_name_list():
    from mesh0_mesher.geometry_kernel.fasteners import name_class

    listed = json.loads(NAME_LIST.read_text())
    assert set(listed["models"]) == {"so101_assembly", "odri_biped_6dof", "krc_actuator"}
    to_rule = {"screw": "bolt", "nut": "nut", "washer": "washer", "insert": "insert", "standoff": "standoff", "pin": "pin"}
    for model, m in listed["models"].items():
        for cls, names in m["fasteners"].items():
            for name in names:
                assert name_class(name) == to_rule[cls], (model, name)
                assert name_class(name + " (7)") == to_rule[cls]      # the import's suffix for bodies sharing a name
        for name in m["not_fasteners_sample"]:
            assert name_class(name) is None, (model, name)
        assert sum(m["counts"].values()) == sum(n for names in m["fasteners"].values() for n in names.values())
    assert {m: v["counts"]["screw"] for m, v in listed["models"].items()} == {"so101_assembly": 73, "odri_biped_6dof": 145, "krc_actuator": 22}


@pytest.mark.parametrize("name,cls", [
    ("Hex_bolt_M10x40", "bolt"), ("Stud_M10x33", "bolt"), ("ISO 4762 M6 x 20", "bolt"), ("DIN912-M4x12", "bolt"), ("Zylinderschraube", None),
    ("Hexagon Nut DIN 934 - M3 x 0.5 Steel 6 Plain v1", "nut"), ("fastener_locknut_m2.5", "nut"), ("Washer_M10", "washer"),
    ("DIN 125 A 5.3", "washer"), ("insert_M3_D5_L8", "insert"), ("pin_22mm", "pin"), ("M3_17_21mm", "bolt"), ("M3_45mm", "bolt"),
    ("hexagonal_spacer_FF_M2.5_H06_HEX5_pass_through v1", "standoff"),
    # parts whose names only look like fasteners
    ("pinion_12T", None), ("Spindle", None), ("transmission_belt_tensioner_roller", None), ("bearing_8_4_2_sbn_MR84VA", None),
    ("minute_hand", None), ("donut", None), ("Boltzmann", None), ("screwdriver_holder", None), ("", None), (None, None)])
def test_5_name_classes(name, cls):
    from mesh0_mesher.geometry_kernel.fasteners import name_class

    assert name_class(name) == cls


# ---- 6. nothing changes by default ---------------------------------------------------------------------------------
def test_6_only_the_geometry_job_asks_for_the_analysis():
    """The report is read by the connection manager alone (PR-D6: worker/connections.py, through the mesh job's payload
    when the user accepted a fastener, the settings remap and the recipe step): no export, measure, defeature or repair
    module mentions it, so a deck depends on it only when something was accepted (test_wd6_connections.py, test 6); the
    one caller that asks for the analysis is the geometry job."""
    knows = sorted(str(p.relative_to(PACKAGE)) for p in PACKAGE.rglob("*.py") if "fastener" in p.read_text())
    assert knows == ["geometry_kernel/__init__.py", "geometry_kernel/fasteners.py", "geometry_kernel/recipe.py", "models.py", "remap.py",
                     "routers/meshes.py", "routers/projects.py", "worker/connections.py", "worker/fastener_report.py",
                     "worker/geometry_worker.py", "worker/mesh_worker.py", "worker/sweep_report.py"]
    callers = [str(p.relative_to(PACKAGE)) for p in PACKAGE.rglob("*.py") if re.search(r"GmshModelJob\([^)]*fasteners=True", p.read_text())]
    assert callers == ["worker/geometry_worker.py"]
    # worker/fastener_report.py is importable by the API process: neither gmsh nor the kernel at module level
    text = (PACKAGE / "worker" / "fastener_report.py").read_text()
    assert not re.search(r"^(import gmsh|from gmsh|import OCP|from OCP|from \.\.geometry_kernel)", text, re.M)
    kernel = (PACKAGE / "geometry_kernel" / "fasteners.py").read_text()
    assert not re.search(r"^(import OCP|from OCP)", kernel, re.M)   # only geometry_kernel/_ocp.py imports OCP


def test_6_the_report_is_deterministic_and_carries_no_time(j07):
    from mesh0_mesher.geometry_kernel import fasteners

    solids, names = j07
    tags = (lambda i: i + 1, lambda i, j: 1000 * (i + 1) + j)
    a, seconds = fastener_report.analyse(solids, names, *tags)
    b, _ = fastener_report.analyse(solids, names, *tags)
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True) and seconds > 0.0
    assert "seconds" not in json.dumps(a) and "-0.0" not in json.dumps(a)
    # a budget that has run out says so per candidate; it never guesses
    late = fasteners.analyse(solids, names, budget_s=0.0)
    assert late["groups"] == [] and late["summary"]["budget_s"] == 0.0
    assert {c["context"] for c in late["candidates"] if c["shape_class"] in ("bolt", "pin")} == {"not_analysed"}


def test_6_one_body_mesh_files_and_failures_say_not_analysed(tmp_path):
    out = tmp_path / "a" / "out"
    run_worker("mesh0_mesher.worker.geometry_worker", tmp_path / "a",
               {"source_path": str(CORPUS / GEOMS["A06"]["files"]["step"]["path"]), "filename": "A06.step", "healing": {}, "out_dir": str(out)})
    f = json.loads((out / "topology.json").read_text())["fasteners"]
    assert (f["status"], f["code"], f["groups"], f["candidates"]) == ("not_analysed", "single_body", [], [])
    assert fastener_report.not_analysed("mesh_source")["reason"].startswith("The bodies come from a mesh file")
    assert fastener_report.checking()["status"] == "checking"
    # a follow-on stage that never finished (cancel, crash) must not leave "checking" behind in a published report
    from mesh0_mesher.routers.projects import _interfaces_unfinished

    path = tmp_path / "topology.json"
    path.write_text(json.dumps({"interface_status": "checking", "warnings": [], "fasteners": fastener_report.checking()}))
    _interfaces_unfinished(path, "the job was cancelled")
    left = json.loads(path.read_text())
    assert left["interface_status"] == "failed" and (left["fasteners"]["status"], left["fasteners"]["code"]) == ("not_analysed", "unfinished")
