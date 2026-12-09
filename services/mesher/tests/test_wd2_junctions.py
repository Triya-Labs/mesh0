"""Wave D, PR-D2: mid-surfaces with general junctions (geometry_kernel/junctions.py): walls at any angle and against
curved neighbours, bends, more than one wall thickness, tapered walls, and the rule for a wall that is thick against
its own curve.

The tests of docs/qa-audit/WAVE_D_PLAN.md section 5 (PR-D2), each against an oracle that does not come from the code
under test:
  1. J04, a plate with a step in thickness and a tapered end: three faces, cut at the step and at the kink; the
     thickness of the tapered face at every vertex and at points inside it equals the closed form of the manifest
     (`truth.midsurface.taper`) to 1e-6; faces, area and thickness per wall equal `walls`; the mass delta is the
     closed form's.
  2. J05, a hopper with walls at 60 and 75 degrees, a floor and a round collar 2 thick: one stitched shell, counted
     on the shape itself with the kernel's explorer; area per thickness and mass delta equal the closed form.
  3. Junctions built here with closed-form areas: a web at 60 degrees across a plate (an oblique T), the same web
     ending inside the plate (its tips are cut square), and a rib on a tube (a curved neighbour).
  4. Thin against its own curve: a tube whose wall is more than a fifth of its mid radius is refused by name. A bend
     between two walls is a wall pair although it is narrower than it is thick, and is taken as tight as the solver
     comparison of the PR covers (wall up to 1.6 x the mid radius); its face says that it is a tight bend; a sharper
     one is refused by the same name with that limit. A step in thickness with one side flush is refused by name
     ("thickness_step"). A refusal builds nothing.
  5. Nothing changes for what PR-D1 built: J01, J02, J03 come out by the rule for walls at 90 degrees with the BREP
     digests measured on `main` 51f09f6 (the decks without a shell body are held bit for bit by test 7 of
     test_wd1_midsurface.py, which this PR leaves as it is). Deterministic: J04, J05 and the parts of test 3 have the
     same digest in a fresh process with another hash seed.
  6. The import report: J04 and J05 through the geometry worker carry method "general", the thickness table, the
     thickness field and no single thickness; the recipe step of a "Shell" choice is "applied" with the walls. The
     general method has an allowance of its own: without it a body keeps its walls and says that the time ran out,
     and a hang or a crash inside it costs that body its shell only.
  7. The shell job of PR-D3 on these parts (J04 and J05 set to "Shell", the mesh worker, the audit's deck validator):
     J05 gets one shell section per wall thickness; on J04 every node of the tapered face carries, on its
     *NODAL THICKNESS card, the closed form's thickness at its own abscissa to 1e-6, and the two constant walls keep
     plain sections. Named selections on J04 resolve where the taper is: its sloping top (the elements of the tapered
     face, on the side that looks up), the underside it shares with the 4 mm wall (both faces), its end (an edge); a
     pick on the face of the step has no counterpart on the mid-surface and is left out by name.
OCP is imported only inside test functions, through the kernel package, as the product does. The parts of tests 3 and
4 are built by gmsh in one child process. Time budget of the file: 15 s.
"""
from __future__ import annotations

import json
import math
import os
import signal
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pytest

from mesh0_mesher.geometry_kernel import recipe as R
from test_wd1_midsurface import CORPUS, GEOMS, corpus, geometry_job, python, shape_facts, solid_of, truth

pytestmark = pytest.mark.skipif("J05" not in GEOMS, reason="QA corpus (tier J, PR-D2) not present")

GENERAL = ("J04", "J05")
# sha256 of the mid-surface BREP of J01, J02, J03, measured on `main` 51f09f6 (before this PR) in a checkout of its own
DIGESTS_OF_MAIN = {
    "J01": "6194e0705e0cac030c3a6d1053275ef8babd013ddf33367de1a319079b781c75",
    "J02": "87b80815d5931e2f5314ba12783bf3af932b227d2ea180fe8b35e1afc3c9a9c8",
    "J03": "52397c3410400f6811bb5f05b6842eec62efca6a3f8c62468c9b071cf128afad",
}
S60, C60 = math.sin(math.radians(60.0)), math.cos(math.radians(60.0))

# the parts of tests 3 and 4, built with gmsh (argv: the directory to write them to)
PARTS = """
import math, sys
import gmsh
out = sys.argv[1]
S, C = math.sin(math.radians(60.0)), math.cos(math.radians(60.0))

def outline(occ, pts, width):
    p = [occ.addPoint(x, 0, z) for x, z in pts]
    loop = occ.addCurveLoop([occ.addLine(p[i], p[(i + 1) % len(p)]) for i in range(len(p))])
    return occ.extrude([(2, occ.addPlaneSurface([loop]))], 0, width, 0)

def oblique_t(occ):          # a plate 100 x 60 x 3 with a web 3 thick at 60 degrees across its whole width, 40 up the slope
    w = 3 / S
    outline(occ, [(0, 0), (100, 0), (100, 3), (50 + w, 3), (50 + w + 40 * C, 3 + 40 * S), (50 + 40 * C, 3 + 40 * S), (50, 3), (0, 3)], 60)

def oblique_rib(occ):        # the same web from y = 10 to y = 50: its two ends stand on the plate
    w = 3 / S
    p = [occ.addPoint(x, 10, z) for x, z in ((50, 3), (50 + w, 3), (50 + w + 40 * C, 3 + 40 * S), (50 + 40 * C, 3 + 40 * S))]
    f = occ.addPlaneSurface([occ.addCurveLoop([occ.addLine(p[i], p[(i + 1) % 4]) for i in range(4)])])
    occ.fuse([(3, occ.addBox(0, 0, 0, 100, 60, 3))], [d for d in occ.extrude([(2, f)], 0, 40, 0) if d[0] == 3])

def rib_on_tube(occ):        # a tube of mid radius 40, wall 2, 80 long, with a rib 2 thick, 50 long, to z = 61
    tube = occ.cut([(3, occ.addCylinder(0, 0, 0, 0, 80, 0, 41))], [(3, occ.addCylinder(0, 0, 0, 0, 80, 0, 39))])[0]
    occ.fuse(tube, [(3, occ.addBox(-1, 15, 40, 2, 50, 21))])

def bent(ri):                # an L of sheet 2 thick, legs 60 x 60, bent at the inner radius ri
    def build(occ):
        ro = ri + 2.0
        ring = occ.cut([(3, occ.addCylinder(ro, 0, ro, 0, 60, 0, ro))], [(3, occ.addCylinder(ro, 0, ro, 0, 60, 0, ri))])[0]
        quarter = occ.intersect(ring, [(3, occ.addBox(0, 0, 0, ro, 60, ro))])[0]
        occ.fuse([(3, occ.addBox(ro, 0, 0, 60, 60, 2.0))], [(3, occ.addBox(0, 0, ro, 2.0, 60, 60))] + quarter)
    return build

def thick_tube(occ):         # wall 3 at mid radius 9.5
    occ.cut([(3, occ.addCylinder(0, 0, 0, 0, 0, 200, 11))], [(3, occ.addCylinder(0, 0, 0, 0, 0, 200, 8))])

def flush_step(occ):         # 2 thick, then 4 thick, the underside in one plane
    outline(occ, [(0, 0), (160, 0), (160, 4), (80, 4), (80, 2), (0, 2)], 120)

gmsh.initialize()
gmsh.option.setNumber("General.Terminal", 0)
for name, build in (("oblique_t", oblique_t), ("oblique_rib", oblique_rib), ("rib_on_tube", rib_on_tube), ("bend_1", bent(1.0)),
                    ("bend_quarter", bent(0.25)), ("bend_sharp", bent(0.1)), ("thick_tube", thick_tube), ("flush_step", flush_step)):
    gmsh.model.add(name)
    build(gmsh.model.occ)
    gmsh.model.occ.synchronize()
    assert len(gmsh.model.getEntities(3)) == 1, name
    gmsh.write(f"{out}/{name}.brep")
    gmsh.model.remove()
gmsh.finalize()
print("[]")
"""

# digests in a process of its own (argv: files)
DIGESTS = """
import json, sys
from mesh0_mesher.geometry_kernel import midsurface, shapes
out = []
for path in sys.argv[1:]:
    shape, report = midsurface.build(shapes.subshapes(shapes.read_cad(path), "body")[0])
    out.append(None if shape is None else midsurface.brep_digest(shape))
print(json.dumps(out))
"""
DETERMINISTIC = ("oblique_t", "oblique_rib", "rib_on_tube", "bend_1")


@pytest.fixture(scope="module")
def runs(tmp_path_factory) -> dict:
    """Every child process the tests below read, started together."""
    base = tmp_path_factory.mktemp("wd2")
    parts = base / "parts"
    parts.mkdir()
    with ThreadPoolExecutor(4) as pool:
        made = pool.submit(python, PARTS, str(parts))
        f = {("topo", g): pool.submit(geometry_job, base / f"topo_{g}", corpus(g)) for g in GENERAL}
        made.result()
        f.update({("shell", g): pool.submit(shell_job, base / f"shell_{g}", corpus(g), J04_PICKS if g == "J04" else None) for g in GENERAL})
        f["digests"] = pool.submit(python, DIGESTS, *(str(corpus(g)) for g in GENERAL), *(str(parts / f"{n}.brep") for n in DETERMINISTIC),
                                   env={"PYTHONHASHSEED": "4711"})
        return {"parts": parts, **{k: v.result() for k, v in f.items()}}


# faces of J04 picked for test 7, by their number in the file; the test checks on the deck that each lies where its name says
J04_PICKS = {"taper_top": 5, "underside": 3, "taper_end": 4, "step_up": 2}


def shell_job(job_dir: Path, source: Path, picks: dict | None = None) -> dict:
    """The mesh worker with the body set to "Shell" (the helper of the shell tests of PR-D3)."""
    import test_wd3_shell_deck as S

    return S.worker(job_dir, source, S.shell_settings(picks))


def built(solid) -> dict:
    from mesh0_mesher.geometry_kernel import midsurface, thinwall

    walls = thinwall.analyse_body(solid)
    shape, report = midsurface.build(solid, walls)
    return {"solid": solid, "walls": walls, "shape": shape, "report": report}


@pytest.fixture(scope="module")
def sheets() -> dict:
    return {g: built(solid_of(g)) for g in GENERAL}


@pytest.fixture(scope="module")
def parts(runs) -> dict:
    from mesh0_mesher.geometry_kernel import shapes

    return {p.stem: built(shapes.subshapes(shapes.read_cad(str(p)), "body")[0]) for p in sorted(runs["parts"].glob("*.brep"))}


def one_shell(s: dict, faces: int, free: int, junctions: int, area: float) -> dict:
    """The mid-surface is one stitched shell with these counts and this area, counted on the shape itself."""
    report = s["report"]
    assert report["status"] == "shell" and report["reason"] is None and report["method"] == "general" and s["shape"] is not None, report["reason"]
    seen = shape_facts(s["shape"])
    assert (seen["shells"], seen["faces"], seen["free"], seen["junctions"]) == (1, faces, free, junctions)
    assert seen["area"] == pytest.approx(area, rel=1e-6) and report["area"] == pytest.approx(seen["area"], rel=1e-9)
    assert (report["face_count"], report["edges"], report["free_edges"], report["junction_edges"]) == (seen["faces"], seen["edges"], seen["free"], seen["junctions"])
    pairs = [set(p["faces"]) for p in s["walls"]["pairs"]]
    for f in report["faces"]:       # every mid face names the two sides of a wall
        assert any(p <= set(f["origin_faces"]) for p in pairs) and set(f["origin_faces"]) <= {x for p in pairs for x in p}
    assert report["shell_volume"] == pytest.approx(sum(f["area"] * f["thickness"] for f in report["faces"]), rel=1e-12)
    assert report["mass_delta_percent"] == pytest.approx(100.0 * (report["shell_volume"] - report["volume"]) / report["volume"], abs=1e-9)
    return report


def against_walls(report: dict, t: dict) -> None:
    """Faces, area and thickness per wall thickness equal the truth's `walls`; the body has no single thickness."""
    assert report["thickness"] is None and len(report["thickness_table"]) == len(t["walls"])
    for row, want in zip(report["thickness_table"], t["walls"]):
        assert row["thickness"] == pytest.approx(want["thickness"], abs=1e-9) and row["faces"] == want["faces"]
        assert row["area"] == pytest.approx(want["area"], rel=1e-6) and bool(row.get("tapered")) == bool(want.get("tapered"))
    assert report["shell_volume"] == pytest.approx(t["shell_volume"], rel=1e-9)
    assert report["mass_delta_percent"] == pytest.approx(t["mass_delta_percent"], abs=1e-6)


# ---- 1. J04: thickness step and taper ------------------------------------------------------------------------------------------
def test_1_j04_thickness_field_equals_the_closed_form(sheets):
    from mesh0_mesher.geometry_kernel import midsurface

    s, t = sheets["J04"], truth("J04")
    report = one_shell(s, t["faces"], t["free_edges"], 0, t["area"])
    against_walls(report, t)
    taper = t["taper"]

    def closed_form(x: float) -> float:
        return 2.0 * (taper["apex_x"] - x) * math.tan(taper["half_angle"]) / math.cos(taper["half_angle"])

    thin, tapered, thick = sorted(report["faces"], key=lambda f: f["thickness"])
    assert thin["thickness"] == pytest.approx(2.0, abs=1e-9) and thick["thickness"] == pytest.approx(4.0, abs=1e-9)
    assert "thickness_field" not in thin and "thickness_field" not in thick
    field = tapered["thickness_field"]
    assert field["kind"] == "linear" and len(field["vertices"]) == 4
    xs = sorted(v["point"][0] for v in field["vertices"])
    assert xs[0] == xs[1] == pytest.approx(taper["x_from"], abs=1e-6) and xs[2] == xs[3] == pytest.approx(taper["x_to"], abs=1e-6)   # from the kink to the end
    for v in field["vertices"]:
        assert v["thickness"] == pytest.approx(closed_form(v["point"][0]), abs=1e-6)
        assert midsurface.thickness_at(tapered, v["point"]) == pytest.approx(v["thickness"], abs=1e-9)
    assert field["min"] == pytest.approx(closed_form(taper["x_to"]), abs=1e-6) and field["max"] == pytest.approx(closed_form(taper["x_from"]), abs=1e-6)
    # inside the face: points of the mid-plane, which climbs from the apex at the half angle
    for x in (85.0, 100.0, 123.4, 139.0):
        for y in (1.0, 50.0, 99.0):
            p = [x, y, taper["apex_z"] + (taper["apex_x"] - x) * math.tan(taper["half_angle"])]
            assert midsurface.thickness_at(tapered, p) == pytest.approx(closed_form(x), abs=1e-6)
    assert tapered["thickness"] == pytest.approx(closed_form(0.5 * (taper["x_from"] + taper["x_to"])), abs=1e-6)      # the mean
    assert midsurface.thickness_at(thin, [10.0, 10.0, 0.0]) == 2.0
    # the wall report: the tapered pair is not of constant thickness, and it is a pair of planes
    spread = sorted(p["spread"] for p in s["walls"]["pairs"])
    assert len(spread) == 3 and spread[1] == 0.0 and spread[2] > 0.3 and s["walls"]["thickness"] is None


# ---- 2. J05: a hopper -------------------------------------------------------------------------------------------------------------
def test_2_j05_is_one_stitched_shell_with_the_mass_of_its_closed_form(sheets):
    s, t = sheets["J05"], truth("J05")
    report = one_shell(s, t["faces"], t["free_edges"], 0, t["area"])
    against_walls(report, t)
    assert sorted(f["type"] for f in report["faces"]) == ["Cylinder"] + ["Plane"] * 5
    collar = next(f for f in report["faces"] if f["type"] == "Cylinder")
    assert collar["thickness"] == pytest.approx(2.0, abs=1e-9) and all(f["thickness"] == pytest.approx(3.0, abs=1e-9) for f in report["faces"] if f is not collar)
    # the rule for walls at 90 degrees refuses the body for its thicknesses, by name
    from mesh0_mesher.geometry_kernel import midsurface

    shape, square = midsurface.build(s["solid"], s["walls"], general_s=0)
    assert shape is None and square["reason"]["code"] == "several_thicknesses" and square["reason"]["general"] == "not_tried" and square["faces"] == []


# ---- 3. junctions with closed-form areas ---------------------------------------------------------------------------------------
def test_3_an_oblique_t_and_a_rib_on_a_tube_join(parts):
    web = 40.0 + 1.5 / S60            # up the slope, from the plate's mid-plane to the level top of the web
    t = one_shell(parts["oblique_t"], 2, 9, 1, 100.0 * 60.0 + web * 60.0)
    assert t["thickness"] == pytest.approx(3.0, abs=1e-9) and t["mass_delta_percent"] > 0        # the foot of the web is counted twice
    rib = one_shell(parts["oblique_rib"], 2, 7, 1, 100.0 * 60.0 + web * 40.0)
    assert rib["cuts"] == 4                                                # a square cut at each tip, from each side of the web
    tube = one_shell(parts["rib_on_tube"], 2, 5, 1, 2.0 * math.pi * 40.0 * 80.0 + 50.0 * 21.0)
    assert sorted(f["type"] for f in tube["faces"]) == ["Cylinder", "Plane"] and tube["thickness"] == pytest.approx(2.0, abs=1e-9)
    from mesh0_mesher.geometry_kernel import midsurface

    for name in ("oblique_t", "oblique_rib", "rib_on_tube"):       # each is beyond the rule for walls at 90 degrees
        shape, square = midsurface.build(parts[name]["solid"], parts[name]["walls"], general_s=0)
        assert shape is None and square["reason"]["code"] == "junction_not_supported"


# ---- 4. thin against its own curve, and what is refused ---------------------------------------------------------------------
def test_4_thick_against_its_curve_is_refused_by_name_and_a_bend_is_a_wall(parts):
    from mesh0_mesher.geometry_kernel import midsurface
    from mesh0_mesher.worker import thinwall_report

    tube = parts["thick_tube"]["report"]
    assert parts["thick_tube"]["shape"] is None and tube["status"] == "refused" and tube["reason"]["code"] == "thick_for_curvature"
    n = tube["reason"]["numbers"]
    assert (n["thickness"], n["radius"], n["limit"]) == (pytest.approx(3.0), pytest.approx(9.5), midsurface.THICK_OVER_RADIUS) and n["thickness"] > n["limit"] * n["radius"]
    # a bend at inner radius 1 of a sheet 2 thick: its two cylinders are a wall pair, and the shell runs through it
    walls = parts["bend_1"]["walls"]
    bends = [p for p in walls["pairs"] if p.get("bend")]
    assert walls["class"] == "sheet" and len(walls["pairs"]) == 3 and len(bends) == 1 and bends[0]["radius"] == pytest.approx(2.0) and bends[0]["thickness"] > 0.5 * bends[0]["width"]
    report = one_shell(parts["bend_1"], 3, 8, 0, (60.0 + 60.0 + 0.5 * math.pi * 2.0) * 60.0)
    assert report["mass_delta_percent"] == pytest.approx(0.0, abs=1e-6)
    tight = [f for f in report["faces"] if "bend" in f]
    assert len(tight) == 1 and tight[0]["type"] == "Cylinder" and tight[0]["bend"] == {"radius": pytest.approx(2.0), "thickness_over_radius": pytest.approx(1.0)}
    # as tight as the solver comparison covers, and no further
    quarter = one_shell(parts["bend_quarter"], 3, 8, 0, (60.0 + 60.0 + 0.5 * math.pi * 1.25) * 60.0)
    assert next(f for f in quarter["faces"] if "bend" in f)["bend"]["thickness_over_radius"] == pytest.approx(midsurface.BEND_THICK_OVER_RADIUS)
    sharp = parts["bend_sharp"]["report"]
    assert parts["bend_sharp"]["shape"] is None and sharp["reason"]["code"] == "thick_for_curvature"
    assert sharp["reason"]["numbers"]["limit"] == midsurface.BEND_THICK_OVER_RADIUS and sharp["reason"]["numbers"]["radius"] == pytest.approx(1.1)
    # a step with one side flush: the two mid-planes run side by side
    step = parts["flush_step"]["report"]
    assert parts["flush_step"]["shape"] is None and step["reason"]["code"] == "thickness_step" and step["reason"]["first"] == "several_thicknesses"
    for r in (tube, sharp, step):        # no partial shell
        assert r["faces"] == [] and r["face_count"] == 0 and r["area"] == 0.0 and r["thickness_table"] == [] and r["shell_volume"] is None
        assert r["reason"]["code"] in midsurface.REASONS and r["method"] is None
    entry = thinwall_report.entry(parts["bend_sharp"]["walls"], sharp, lambda j: 100 + j)
    assert entry["shell"]["offered"] is False and "too thick against its own radius" in entry["shell"]["reason"]["text"] and "1.6 x the radius" in entry["shell"]["reason"]["text"]
    assert "side by side" in thinwall_report.entry(parts["flush_step"]["walls"], step, lambda j: j)["shell"]["reason"]["text"]


# ---- 5. what PR-D1 built is unchanged; deterministic ---------------------------------------------------------------------------
def test_5_square_bodies_are_those_of_main_and_the_general_method_is_deterministic(sheets, parts, runs):
    from mesh0_mesher.geometry_kernel import midsurface

    for gid, digest in DIGESTS_OF_MAIN.items():
        shape, report = midsurface.build(solid_of(gid))
        assert report["method"] == "square" and report["seconds_general"] == 0.0 and midsurface.brep_digest(shape) == digest
        assert all("tapered" not in row for row in report["thickness_table"]) and report["thickness"] == truth(gid)["thickness"]
    here = [midsurface.brep_digest(sheets[g]["shape"]) for g in GENERAL] + [midsurface.brep_digest(parts[n]["shape"]) for n in DETERMINISTIC]
    again = [midsurface.brep_digest(midsurface.build(sheets[g]["solid"])[0]) for g in GENERAL]
    assert all(len(d) == 64 for d in here) and len(set(here)) == len(here) and again == here[:2]
    assert runs["digests"] == here                       # a fresh process, another hash seed


# ---- 6. the import report and the allowance of the general method ----------------------------------------------------------
def test_6_the_report_of_an_import_carries_the_general_shell(runs):
    for gid in GENERAL:
        topo, t = runs[("topo", gid)], truth(gid)
        body = topo["bodies"][0]
        w = body["thin_wall"]
        lo, hi = t["walls"][0]["thickness"], max(x["thickness"] for x in t["walls"] if not x.get("tapered"))
        assert w["class"] == "sheet" and w["analysed"] and w["entities_listed"] and w["summary"] == f"sheet, walls {lo:g} to {hi:g}" and w["thickness"] is None
        shell = w["shell"]
        assert shell["offered"] is True and shell["status"] == "shell" and shell["method"] == "general" and shell["reason"] is None
        assert len(shell["digest"]) == 64       # (of the body as gmsh hands it over: not the digest of the file read by the kernel)
        assert (shell["face_count"], shell["free_edges"], shell["thickness"]) == (t["faces"], t["free_edges"], None)
        against_walls(shell, t)
        assert all(set(f["origin_faces"]) <= set(body["face_tags"]) for f in shell["faces"])
        s = topo["thin_wall"]
        assert s["status"] == "done" and s["shell_offered"] == 1 and s["shell_refused"] == 0 and s["seconds_general"] > 0 and "general_budget_s" not in s
        # the recipe step of a "Shell" choice
        sig = R.Signature(kind="body", type="Solid", size=t["shell_volume"], centroid=[0.0, 0.0, 0.0])
        step = R.midsurface_step("s", "", True, 1.0, [(sig, "Main", w)])
        assert step.outcome.status == "applied" and [x.thickness for x in step.walls] == pytest.approx([x["thickness"] for x in t["walls"]], abs=1e-9)
        assert step.outcome.numbers["free_edges"] == t["free_edges"] and step.outcome.numbers["mass_delta_percent"] == pytest.approx(t["mass_delta_percent"], abs=1e-6)
    fields = [f["thickness_field"] for f in runs[("topo", "J04")]["bodies"][0]["thin_wall"]["shell"]["faces"] if "thickness_field" in f]
    assert len(fields) == 1 and fields[0]["min"] == pytest.approx(truth("J04")["walls"][1]["min"], abs=1e-6)


def test_6_the_general_method_runs_on_an_allowance_of_its_own(sheets, monkeypatch):
    """Without an allowance a body keeps its walls and says that the time ran out, not that its junctions are not
    supported. A hang inside the general method is stopped when the allowance is used up, a crash inside it is
    contained: either costs that body its shell, never its walls, and never another body."""
    from mesh0_mesher.worker import thinwall_report as T

    j03 = solid_of("J03")
    jobs = [("J03", j03, lambda j: j)] + [(g, sheets[g]["solid"], lambda j: j) for g in GENERAL]      # by face count: J03, J04, J05
    entries, summary = T.run_contained(jobs, general_s=0.0)
    assert summary["general_budget_s"] == 0.0 and "budget_s" not in summary and "crashed" not in summary
    assert entries["J03"]["shell"]["offered"] and entries["J03"]["shell"]["method"] == "square"
    for g, first in (("J04", "variable_thickness"), ("J05", "several_thicknesses")):
        e = entries[g]
        assert e["analysed"] and e["class"] == "sheet" and len(e["pairs"]) == len(sheets[g]["walls"]["pairs"])
        assert e["shell"]["offered"] is False and e["shell"]["reason"]["code"] == "budget" and e["shell"]["reason"]["first"] == first
        assert "time budget" in e["shell"]["reason"]["text"] and e["shell"]["faces"] == [] and e["shell"]["digest"] is None

    real = T.analyse_general
    j04 = sheets["J04"]["solid"]

    def hanging(solid, walls, first, seconds_left):
        if solid is j04:
            time.sleep(60.0)
        return real(solid, walls, first, seconds_left)

    monkeypatch.setattr(T, "analyse_general", hanging)
    t0 = time.monotonic()
    entries, summary = T.run_contained(jobs, general_s=0.4, grace_s=0.2)
    assert time.monotonic() - t0 < 3.0 and summary["general_budget_s"] == 0.4 and "budget_s" not in summary and "crashed" not in summary
    assert entries["J03"]["shell"]["offered"]
    assert [(entries[g]["class"], entries[g]["shell"]["reason"]["code"]) for g in GENERAL] == [("sheet", "budget")] * 2      # J05 was not tried

    def crashing(solid, walls, first, seconds_left):
        if solid is j04:
            os.kill(os.getpid(), signal.SIGKILL)
        return real(solid, walls, first, seconds_left)

    monkeypatch.setattr(T, "analyse_general", crashing)
    entries, summary = T.run_contained(jobs)
    assert summary["crashed"] == 1 and "general_budget_s" not in summary and "budget_s" not in summary
    e = entries["J04"]
    assert e["class"] == "sheet" and e["analysed"] and e["shell"]["offered"] is False and e["shell"]["reason"]["code"] == "error"
    assert "stopped its helper process" in e["shell"]["reason"]["text"] and e["shell"]["reason"]["first"] == "variable_thickness"
    assert entries["J03"]["shell"]["offered"] and entries["J05"]["shell"]["offered"] and entries["J05"]["shell"]["method"] == "general"


# ---- 7. the shell job on these parts -----------------------------------------------------------------------------------------
def test_7_shell_decks_of_j04_and_j05_carry_the_thickness_of_every_wall(runs):
    import test_wd3_shell_deck as S

    _, inp_parse, inp_validate = S.oracles()
    decks = {}
    for g in GENERAL:
        run = runs[("shell", g)]
        assert len(run["warnings"]) == (1 if g == "J04" else 0), run["warnings"]
        rep = inp_validate.validate({"inp": str(run["out"] / "mesh.inp"), "summary": run["summary"]})
        assert rep.status == "pass", [c for c in rep.checks if c["status"] == "fail"]
        decks[g] = (run["summary"]["shell"], S.deck_of(run), rep.extra["stats"]["shell"])
    # J05: a section per wall thickness, with the area of the truth's row
    shell, d, stats = decks["J05"]
    sections = shell["bodies"][0]["sections"]
    walls = truth("J05")["walls"]
    assert [(s["thickness"], s["nodal"]) for s in sections] == [(w["thickness"], False) for w in walls] and shell["nodal_thickness_nodes"] == 0
    assert [s["area"] for s in sections] == pytest.approx([w["area"] for w in walls], rel=1e-9)
    assert sorted(s["thickness"] for s in inp_parse.shell_sections(d)) == [w["thickness"] for w in walls]
    assert shell["quad_fraction"] >= 0.9 and shell["normals"]["conflicts"] == 0
    # J04: two plain sections and the tapered wall by node
    shell, d, stats = decks["J04"]
    t = truth("J04")
    taper, tapered = t["taper"], next(w for w in t["walls"] if w.get("tapered"))
    sections = {s["elset"]: s for s in shell["bodies"][0]["sections"]}
    assert sorted((s["thickness"], s["nodal"]) for s in sections.values() if not s["nodal"]) == [(2.0, False), (4.0, False)]
    by_node = next(s for s in sections.values() if s["nodal"])
    assert by_node["thickness_min"] == pytest.approx(tapered["min"], abs=1e-6) and by_node["thickness_max"] == pytest.approx(tapered["max"], abs=1e-6)
    nodal, index = inp_parse.nodal_thickness(d), d.node_index()
    assert len(nodal) == shell["nodal_thickness_nodes"] == stats["nodal_thickness_nodes"] > 100
    xs = []
    for n, got in nodal.items():
        x = float(d.coords[index[n]][0])
        xs.append(x)
        assert got == pytest.approx(2.0 * (taper["apex_x"] - x) * math.tan(taper["half_angle"]) / math.cos(taper["half_angle"]), abs=1e-6)
    assert min(xs) == pytest.approx(taper["x_from"], abs=1e-6) and max(xs) == pytest.approx(taper["x_to"], abs=1e-6)
    assert max(nodal.values()) > 1.9 * min(nodal.values())                 # and it is a taper, 4 to 2
    # named selections: the sloping top is the tapered face, picked on the side that looks up (S1 is the side against
    # the element normal); the underside runs under the 4 mm wall and the taper; the end of the taper is an edge
    said = {x["name"]: x for x in shell["selections"]}
    assert set(said) == {"taper_top", "underside", "taper_end"} and all(x["unresolved"] == 0 for x in said.values())
    assert "'step_up'" in runs[("shell", "J04")]["warnings"][0] and "no counterpart on the mid-surface" in runs[("shell", "J04")]["warnings"][0]
    normals = S.element_normals(d)
    top = S.nodes_of(d, "taper_top")
    assert sorted(top[:, 0].round(9).tolist()) == sorted(round(x, 9) for x in xs) and said["taper_top"]["elements"] == by_node["elements"]
    assert all((normals[e][2] < -0.99) == (k == 1) and k in (1, 2) for e, k in d.surfaces["TAPER_TOP"]["faces"])
    under = S.nodes_of(d, "underside")
    assert under[:, 0].min() == pytest.approx(40.0) and under[:, 0].max() == pytest.approx(taper["x_to"], abs=1e-6)
    assert all((normals[e][2] < -0.99) == (k == 2) and k in (1, 2) for e, k in d.surfaces["UNDERSIDE"]["faces"])
    end = S.nodes_of(d, "taper_end")
    assert np.allclose(end[:, 0], taper["x_to"], atol=1e-6) and all(3 <= k <= 6 for _, k in d.surfaces["TAPER_END"]["faces"])


def test_corpus_files_of_this_pr_are_listed():
    ids = [g["id"] for g in json.loads((CORPUS / "manifest.json").read_text())["geometries"]]
    assert ids[ids.index("J04") + 1] == "J05" and ids.index("J04") >= len(ids) - 3 and list(GEOMS).index("J05") == list(GEOMS).index("J04") + 1   # appended last (J06 of PR-D4 after them)
    assert [GEOMS[g]["files"]["step"]["path"] for g in GENERAL] == ["J/J04_stepped_tapered_plate.step", "J/J05_hopper_collar.step"]
    assert isinstance(Path(CORPUS / GEOMS["J04"]["files"]["step"]["path"]).stat().st_size, int)
