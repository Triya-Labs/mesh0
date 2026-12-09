"""Wave D, PR-D1: wall analysis (geometry_kernel/thinwall.py), the mid-surface of thin-walled bodies
(geometry_kernel/midsurface.py), and their place in the topology report, the mesh settings and the Prep Recipe.

The seven tests of docs/qa-audit/WAVE_D_PLAN.md section 5 (PR-D1), each against an oracle that does not come from the
code under test:
  1. Wall pairs: B01 1.000, B02 1.500 and J01, J02, J03 at the thickness the corpus generator built them with, to
     1e-9; A06 and A03 are "solid"; the two ends of the tube A04 are not a pair.
  2. J01, J02, J03: one stitched shell. Free edges, face count, area and thickness per face equal `truth.midsurface`
     (closed form, written by the generator from how the part is built); the test counts shells, free edges and area
     on the returned shape itself with the kernel's explorer, not from the report. Every mid face names the wall pair
     it came from.
  3. Mass delta: reported, and equal to the closed form. J02 by hand in this file: every rib foot is counted in the
     rib and in the wall it stands on, so the shell is 2.353 % heavier than the solid.
  4. Refusals by name, and nothing built: H03 ("thick": its wall is 6.55 % of the diagonal), the torus A05 ("no wall
     pair"), and a plate with a wall at 60 degrees built here ("junction not supported", until PR-D2).
  5. Deterministic: the BREP of the mid-surface has the same hash in this process, again, and in a fresh process with
     another hash seed; two imports give the same report. G01 through the instanced import: the walls of the 5
     distinct shapes are analysed once, and the 12 bolts carry one entry.
  6. Recipe: the `midsurface` step round trips and is validated; a "Shell" choice on E04 is recorded, follows the
     bodies when the block is replaced by the one with a fillet, and is replayed with its outcome (both bodies are
     refused by name: they are solid); on J02 the outcome carries the numbers of the truth. Every Wave A, B and C
     recipe fixture parses and is written back unchanged.
  7. With no shell body chosen the decks of A06, C04 and G01 are bit for bit the decks of `main` before this PR
     (sha256 measured on `main` 24eff1d, see DECKS_OF_MAIN). A body set to "Shell" whose mid-surface the kernel
     refuses (A06 is solid) is still meshed as the solid it is, with a warning that names the reason, and gives the
     same deck (shells themselves: test_wd3_shell_deck.py).
OCP is imported only inside test functions, through the kernel package, as the product does. Every worker job and
child process is started by one fixture, four at a time (time budget of the file: 20 s).
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from mesh0_mesher.geometry_kernel import KERNEL_API, recipe as R
from mesh0_mesher.models import MeshSettings
from test_pipeline import result_of, run_worker

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]
CORPUS = REPO / "tests" / "corpus"
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "recipes"
MANIFEST = json.loads((CORPUS / "manifest.json").read_text()) if (CORPUS / "manifest.json").exists() else {"geometries": []}
GEOMS = {g["id"]: g for g in MANIFEST["geometries"]}
SHEETS = ("J01", "J02", "J03")

pytestmark = pytest.mark.skipif("J01" not in GEOMS, reason="QA corpus (tier J) not present")

# sha256 of mesh.inp of a deterministic mesh job with default settings (payload of `mesh_job` below), measured on
# `main` 24eff1d, the commit this PR starts from, in a checkout of its own. mesh.msh and mesh.m0b were compared too.
DECKS_OF_MAIN = {
    "A06": "6685e1b4e7054bf69c4b29bee2aa0dfc9b24d14600bc4a59c90d9314a143c687",
    "C04": "d24ca2b0bf2d1b3a624340fd6fe260338474758913af38f96ea889e3427db6ca",
    "G01": "32b5e0c781ec57680246b18ee81ced37059daa0f50c8816739f3a62a5b43864d",
}

# the mid-surface digests of J01, J02, J03 in a process of its own (argv: the three files)
DIGESTS = """
import json, sys
from mesh0_mesher.geometry_kernel import midsurface, shapes
out = []
for path in sys.argv[1:]:
    solid = shapes.subshapes(shapes.read_cad(path), "body")[0]
    shape, report = midsurface.build(solid)
    out.append(midsurface.brep_digest(shape))
print(json.dumps(out))
"""

# the service as a browser uses it, in a process of its own (argv: E04 v1, E04 v2, J02): a "Shell" choice on every
# body, the Prep Recipe, the block replaced, the recipe again; then J02. Prints what the tests read, and whether
# this API process ever loaded OCP, mmgpy or scipy (the rule of every wave: only workers do)
SERVICE = """
import json, sys, time
from fastapi.testclient import TestClient
from mesh0_mesher.main import app

def wait(client, job_id):
    t0 = time.time()
    while time.time() - t0 < 120:
        j = client.get(f"/api/jobs/{job_id}").json()
        if j["status"] in ("succeeded", "failed", "cancelled"):
            return j
        time.sleep(0.05)
    raise AssertionError("job did not end")

out = {}
with TestClient(app) as client:
    def upload(pid, path):
        with open(path, "rb") as fh:
            j = client.post(f"/api/projects/{pid}/geometry", files={"file": (path.split("/")[-1], fh, "application/step")}).json()
        assert wait(client, j["id"])["status"] == "succeeded"
        return client.get(f"/api/projects/{pid}/geometry/topology").json()

    def choose_shell(pid, topo):
        s = client.get(f"/api/projects/{pid}/mesh-settings").json()
        s["body_methods"] = [{"id": "shell", "method": "shell", "bodies": [{"dim": 3, "tag": b["tag"]} for b in topo["bodies"]]}]
        r = client.put(f"/api/projects/{pid}/mesh-settings", json=s)
        assert r.status_code == 200, r.text

    def state(pid):
        return {"recipe": client.get(f"/api/projects/{pid}/geometry/recipe").json(),
                "settings": client.get(f"/api/projects/{pid}/mesh-settings").json(),
                "topology": client.get(f"/api/projects/{pid}/geometry/topology").json()}

    pid = client.post("/api/projects", json={"name": "wd1 e04"}).json()["id"]
    try:
        topo = upload(pid, sys.argv[1])
        out["before"] = state(pid)["recipe"]
        choose_shell(pid, topo)
        out["v1"] = state(pid)
        upload(pid, sys.argv[2])
        out["v2"] = state(pid)
    finally:
        client.delete(f"/api/projects/{pid}")
    pid = client.post("/api/projects", json={"name": "wd1 j02"}).json()["id"]
    try:
        choose_shell(pid, upload(pid, sys.argv[3]))
        out["j02"] = state(pid)
    finally:
        client.delete(f"/api/projects/{pid}")
out["engines_in_api_process"] = sorted(m for m in ("OCP", "mmgpy", "scipy") if m in sys.modules)
print(json.dumps(out))
"""


def corpus(gid: str, key: str = "step") -> Path:
    return CORPUS / GEOMS[gid]["files"][key]["path"]


def truth(gid: str) -> dict:
    return GEOMS[gid]["truth"]["midsurface"]["bodies"][0]


def solid_of(gid: str):
    from mesh0_mesher.geometry_kernel import shapes

    return shapes.subshapes(shapes.read_cad(str(corpus(gid))), "body")[0]


def geometry_job(job: Path, path: Path, healing: dict | None = None) -> dict:
    out = job / "out"
    run_worker("mesh0_mesher.worker.geometry_worker", job, {"source_path": str(path), "filename": path.name, "healing": healing or {}, "out_dir": str(out)})
    return json.loads((out / "topology.json").read_text())


def mesh_job(job: Path, source: Path, **settings) -> dict:
    payload = {"source_path": str(source), "filename": source.name, "out_dir": str(job / "out"), "mode": "mesh",
               "settings": {"global_settings": {"deterministic": True}, **settings}, "body_names": {"1": "Main"}, "mesh_name": "t"}
    events = run_worker("mesh0_mesher.worker.mesh_worker", job, payload)
    summary = result_of(events)["summary"]
    return {"summary": summary, "sha256": hashlib.sha256((job / "out" / "mesh.inp").read_bytes()).hexdigest(),
            "warnings": summary.get("warnings") or []}


def python(code: str, *args: str, env: dict | None = None) -> dict | list:
    p = subprocess.run([sys.executable, "-c", code, *args], cwd=ROOT, capture_output=True, text=True, env={**os.environ, **(env or {})})
    assert p.returncode == 0, p.stderr[-3000:]
    return json.loads(p.stdout.strip().splitlines()[-1])


@pytest.fixture(scope="module")
def runs(tmp_path_factory) -> dict:
    """Every worker job and child process the tests below read, started together."""
    base = tmp_path_factory.mktemp("wd1")
    shell = {"body_methods": [{"method": "shell", "bodies": [{"dim": 3, "tag": 1}]}]}
    with ThreadPoolExecutor(4) as pool:
        f = {("deck", g): pool.submit(mesh_job, base / f"deck_{g}", corpus(g)) for g in DECKS_OF_MAIN}
        f[("deck", "A06 shell")] = pool.submit(mesh_job, base / "deck_A06_shell", corpus("A06"), **shell)
        f["service"] = pool.submit(python, SERVICE, str(corpus("E04", "step_v1")), str(corpus("E04", "step_v2")), str(corpus("J02")),
                                   env={"MESH0_DATA_DIR": str(base / "data")})
        f["digests"] = pool.submit(python, DIGESTS, *(str(corpus(g)) for g in SHEETS), env={"PYTHONHASHSEED": "4711"})
        for g in SHEETS:
            f[("topo", g)] = pool.submit(geometry_job, base / f"topo_{g}", corpus(g))
        f[("topo", "J02 again")] = pool.submit(geometry_job, base / "topo_J02_again", corpus("J02"))
        f[("topo", "G01 instanced")] = pool.submit(geometry_job, base / "topo_G01", corpus("G01"), {"large_assembly": "on"})
        f[("topo", "D01 stl")] = pool.submit(geometry_job, base / "topo_D01_stl", corpus("D01", "stl"))
        return {k: v.result() for k, v in f.items()}


@pytest.fixture(scope="module")
def sheets() -> dict:
    """J01, J02, J03 in the kernel: the solid, its wall report, the mid-surface and its report."""
    from mesh0_mesher.geometry_kernel import midsurface, thinwall

    out = {}
    for gid in SHEETS:
        solid = solid_of(gid)
        walls = thinwall.analyse_body(solid)
        shape, report = midsurface.build(solid, walls)
        out[gid] = {"solid": solid, "walls": walls, "shape": shape, "report": report}
    return out


def shape_facts(shape) -> dict:
    """Counted on the shape itself with the kernel's explorer: shells, faces, the edges used by one face (free) and
    by three or more (junctions), and the area. A seam or an edge inside a face is used twice by that face."""
    from mesh0_mesher.geometry_kernel import _ocp as K, shapes

    uses: dict[int, int] = {}
    edges = K.shape_map()
    area = 0.0
    faces = shapes.subshapes(shape, "face")
    for face in faces:
        props = K.GProp_GProps()
        K.BRepGProp.SurfaceProperties_s(face, props)
        area += props.Mass()
        ex = K.TopExp_Explorer(face, K.TopAbs_EDGE)
        while ex.More():
            edge = K.TopoDS.Edge(ex.Current())
            if not K.BRep_Tool.Degenerated_s(edge):
                i = edges.Add(edge)
                uses[i] = uses.get(i, 0) + (1 if edge.Orientation() in (K.TopAbs_FORWARD, K.TopAbs_REVERSED) else 2)
            ex.Next()
    return {"shells": len(shapes.subshapes(shape, "shell")), "faces": len(faces), "edges": len(uses), "area": area,
            "free": sum(1 for n in uses.values() if n == 1), "junctions": sum(1 for n in uses.values() if n >= 3)}


# ---- 1. wall pairs ---------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("gid,thickness", [("B01", 1.0), ("B02", 1.5)])
def test_1_thin_corpus_parts_have_their_wall(gid, thickness):
    from mesh0_mesher.geometry_kernel import thinwall

    r = thinwall.analyse_body(solid_of(gid))
    assert r["class"] == "sheet" and r["analysed"] is True and r["reason"] is None
    assert r["thickness"] == pytest.approx(thickness, abs=1e-9) and [w["thickness"] for w in r["walls"]] == pytest.approx([thickness], abs=1e-9)
    assert r["pairs"] and all(p["thickness"] == pytest.approx(thickness, abs=1e-9) and p["exact"] and p["spread"] == 0.0 for p in r["pairs"])


@pytest.mark.parametrize("gid", SHEETS)
def test_1_tier_j_walls_equal_the_truth(sheets, gid):
    r, t = sheets[gid]["walls"], truth(gid)
    assert r["class"] == t["class"] == "sheet" and r["thickness"] == pytest.approx(t["thickness"], abs=1e-9)
    assert all(p["thickness"] == pytest.approx(t["thickness"], abs=1e-9) for p in r["pairs"])
    # every face of the body has one role: a side of a wall, a face across the thickness, or a face without a partner
    paired = [f for p in r["pairs"] for f in p["faces"]]
    assert len(paired) == len(set(paired)) and not set(paired) & set(r["edge_faces"])
    assert sorted(set(paired) | set(r["edge_faces"]) | set(r["unpaired_faces"])) == list(range(1, r["faces"] + 1))
    # nothing is left without a partner, and the walls account for the body (the rest is the rims and the junctions)
    assert not r["unpaired_faces"] and r["paired_share"] > 0.85 and r["wall_volume_share"] > 0.9


@pytest.mark.parametrize("gid", ["A06", "A03"])
def test_1_solid_parts_are_solid(gid):
    from mesh0_mesher.geometry_kernel import thinwall

    r = thinwall.analyse_body(solid_of(gid))
    assert r["class"] == "solid" and r["thickness"] is None and r["walls"] == [] and r["reason"]["code"] == "no_wall_pair"


def test_1_the_two_ends_of_a_tube_are_not_a_pair():
    """A04: outer radius 25, inner 20, length 100. Its wall is the pair of cylinders, 5 apart; the two annular ends
    are 100 apart and face away from each other through the wall material, never through 5 of it."""
    from mesh0_mesher.geometry_kernel import thinwall

    r = thinwall.analyse_body(solid_of("A04"))
    assert [(p["surface"], p["thickness"]) for p in r["pairs"]] == [("Cylinder", pytest.approx(5.0, abs=1e-9))]
    ends = sorted(set(range(1, r["faces"] + 1)) - set(r["pairs"][0]["faces"]))
    assert len(ends) == 2 and sorted(r["edge_faces"]) == ends and r["thickness"] == pytest.approx(5.0, abs=1e-9)


# ---- 2. one stitched shell ---------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("gid", SHEETS)
def test_2_one_stitched_shell_with_the_truth_of_the_manifest(sheets, gid):
    s, t = sheets[gid], truth(gid)
    report, walls = s["report"], s["walls"]
    assert report["status"] == "shell" and report["reason"] is None and s["shape"] is not None
    seen = shape_facts(s["shape"])                                  # counted on the shape, not read from the report
    assert seen["shells"] == 1 and seen["faces"] == t["faces"] and seen["free"] == t["free_edges"]
    assert seen["area"] == pytest.approx(t["area"], rel=1e-6)
    assert (report["face_count"], report["edges"], report["free_edges"], report["junction_edges"]) == (seen["faces"], seen["edges"], seen["free"], seen["junctions"])
    assert report["area"] == pytest.approx(seen["area"], rel=1e-9)
    pairs = [set(p["faces"]) for p in walls["pairs"]]
    assert len(report["faces"]) == t["faces"] and sum(f["area"] for f in report["faces"]) == pytest.approx(t["area"], rel=1e-6)
    for f in report["faces"]:
        assert f["thickness"] == pytest.approx(t["thickness"], abs=1e-9)             # thickness per face, exact
        assert len(f["origin_faces"]) >= 2 and any(p <= set(f["origin_faces"]) for p in pairs)   # both sides of a wall
        assert set(f["origin_faces"]) <= {x for p in pairs for x in p}
    assert report["thickness"] == pytest.approx(t["thickness"], abs=1e-9)
    assert report["thickness_table"] == [{"thickness": pytest.approx(t["thickness"], abs=1e-9), "faces": t["faces"], "area": pytest.approx(t["area"], rel=1e-6)}]


def test_2_j02_ribs_join_the_walls_along_shared_edges(sheets):
    """Where a rib stands on the base or on the upright, three faces meet along its foot: the rib once, and the wall
    on both sides of the foot. J02 has 4 feet (2 ribs, each on the base and on the upright), and each foot is in two
    pieces, because the rib's corner patch ends on it: 8 junction edges. J01 and J03 have corners only (two faces
    per edge), so none."""
    seen = shape_facts(sheets["J02"]["shape"])
    assert seen["junctions"] == sheets["J02"]["report"]["junction_edges"] == 8
    assert sheets["J01"]["report"]["junction_edges"] == 0 and sheets["J03"]["report"]["junction_edges"] == 0


def test_2_the_report_of_an_import_carries_the_walls_in_its_own_tags(runs):
    for gid in SHEETS:
        topo, t = runs[("topo", gid)], truth(gid)
        body = topo["bodies"][0]
        w = body["thin_wall"]
        assert w["class"] == "sheet" and w["analysed"] and w["entities_listed"] and w["summary"] == f"sheet, wall {t['thickness']:g}"
        faces = set(body["face_tags"])
        assert all(len(p["faces"]) == 2 and set(p["faces"]) <= faces and p["thickness"] == pytest.approx(t["thickness"], abs=1e-9) for p in w["pairs"])
        assert set(w["edge_faces"]) <= faces and w["unpaired_faces"] == []
        shell = w["shell"]
        assert shell["offered"] is True and shell["status"] == "shell" and shell["reason"] is None and len(shell["digest"]) == 64
        assert (shell["face_count"], shell["free_edges"]) == (t["faces"], t["free_edges"]) and shell["area"] == pytest.approx(t["area"], rel=1e-6)
        assert all(set(f["origin_faces"]) <= faces and f["thickness"] == pytest.approx(t["thickness"], abs=1e-9) for f in shell["faces"])
        s = topo["thin_wall"]
        assert s["status"] == "done" and s["classes"] == {"sheet": 1, "mixed": 0, "solid": 0} and s["analysed"] == 1 and s["not_analysed"] == 0
        assert s["shell_offered"] == 1 and s["shell_refused"] == 0 and s["api"] == KERNEL_API == 5 and s["engine"].startswith("ocp ")
        # times live in the stage table, so two imports of one file give the same report
        assert "seconds" not in s and 0.0 < topo["stats"]["stage_seconds"]["thin_wall"] < 2.0
    stl = runs[("topo", "D01 stl")]
    w = stl["bodies"][0]["thin_wall"]
    assert w["analysed"] is False and w["summary"] == "not analysed" and w["reason"]["code"] == "mesh_source" and w["shell"]["offered"] is False
    assert stl["thin_wall"]["status"] == "not_analysed" and stl["thin_wall"]["not_analysed"] == 1


def test_2_a_body_past_the_time_budget_says_so(sheets):
    """The wall analysis of an import has one time budget (10 s); a body it does not reach is "not analysed" with
    that reason, never "solid" by default, and the summary counts it."""
    from mesh0_mesher.worker import thinwall_report

    entries, summary = thinwall_report.run_contained([(g, sheets[g]["solid"], lambda j: j) for g in SHEETS], budget_s=0.0)
    assert summary["budget_s"] == 0.0 and thinwall_report.BUDGET_S == 10.0 and sorted(entries) == sorted(SHEETS)
    for entry in entries.values():
        assert entry["analysed"] is False and entry["summary"] == "not analysed" and entry["reason"]["code"] == "budget"
        assert entry["shell"]["offered"] is False and entry["shell"]["status"] == "not_built" and entry["shell"]["reason"]["code"] == "budget"
    counts = thinwall_report.summarize([{"tag": k, "thin_wall": e} for k, e in enumerate(entries.values())])
    assert (counts["analysed"], counts["not_analysed"], counts["shell_offered"], counts["shell_refused"]) == (0, 3, 0, 0)


def test_2_a_crash_or_a_hang_in_one_body_costs_only_that_body(sheets, monkeypatch):
    """The kernel work runs in a child process that sends one entry per body. A body that ends the child (here: the
    process is killed inside J02, as OpenCASCADE does on some bad geometry) is named, and the others are analysed in
    a fresh child. A child that hangs inside a body is stopped after the budget and a grace time; what was done
    before is kept."""
    from mesh0_mesher.worker import thinwall_report as T

    real = T.analyse_solid
    j02 = sheets["J02"]["solid"]
    jobs = [(g, sheets[g]["solid"], lambda j: j) for g in SHEETS]

    def crashing(solid, seconds_left):
        if solid is j02:
            os.kill(os.getpid(), signal.SIGKILL)
        return real(solid, seconds_left)

    monkeypatch.setattr(T, "analyse_solid", crashing)
    entries, summary = T.run_contained(jobs)
    # the bodies are taken by face count, fewest first: J03 (5 faces), J02 (17), J01 (18)
    assert summary["crashed"] == 1 and "budget_s" not in summary and list(entries) == ["J03", "J02", "J01"]
    assert entries["J02"]["analysed"] is False and entries["J02"]["reason"]["code"] == "crashed" and "left out" in entries["J02"]["reason"]["text"]
    for g in ("J01", "J03"):
        assert entries[g]["shell"]["offered"] and entries[g]["shell"]["free_edges"] == truth(g)["free_edges"]

    def hanging(solid, seconds_left):
        if solid is j02:
            time.sleep(60.0)
        return real(solid, seconds_left)

    monkeypatch.setattr(T, "analyse_solid", hanging)
    t0 = time.monotonic()
    entries, summary = T.run_contained(jobs, budget_s=0.8, grace_s=0.2)
    assert time.monotonic() - t0 < 3.0 and summary["budget_s"] == 0.8 and "crashed" not in summary
    assert entries["J03"]["shell"]["offered"] and [entries[g]["reason"]["code"] for g in ("J02", "J01")] == ["budget", "budget"]


# ---- 3. mass delta ---------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("gid", SHEETS)
def test_3_mass_delta_is_reported_and_equals_the_truth(sheets, runs, gid):
    report, t = sheets[gid]["report"], truth(gid)
    volume = GEOMS[gid]["truth"]["volume"]
    assert report["volume"] == pytest.approx(volume, rel=1e-9) and report["shell_volume"] == pytest.approx(t["shell_volume"], rel=1e-9)
    assert report["shell_volume"] == pytest.approx(report["area"] * t["thickness"], rel=1e-12)
    assert report["mass_delta_percent"] == pytest.approx(t["mass_delta_percent"], abs=1e-6)
    assert runs[("topo", gid)]["bodies"][0]["thin_wall"]["shell"]["mass_delta_percent"] == pytest.approx(t["mass_delta_percent"], abs=1e-6)


def test_3_j02_closed_form_by_hand(sheets):
    """J02: base 100 x 60 x 3, upright 3 thick up to z = 80, two ribs 3 thick with legs of 50, base holes r 4 (two) and
    an upright hole r 5. Mid-surface: the base reaches the upright's mid plane (100 - 1.5), the upright the base's
    (80 - 1.5), and a rib is its triangle plus the two strips and the corner that carry it to both mid planes."""
    X, Y, Z, T, L = 100.0, 60.0, 80.0, 3.0, 50.0
    area = (X - T / 2) * Y - 2 * math.pi * 4.0 ** 2 + (Z - T / 2) * Y - math.pi * 5.0 ** 2 + 2 * (L * L / 2 + L * T + T * T / 4)
    solid = X * Y * T + (Z - T) * Y * T + 2 * (L * L / 2) * T - (2 * math.pi * 16.0 + math.pi * 25.0) * T
    report = sheets["J02"]["report"]
    assert report["area"] == pytest.approx(area, rel=1e-9) and report["volume"] == pytest.approx(solid, rel=1e-9)
    delta = 100.0 * (area * T - solid) / solid
    assert report["mass_delta_percent"] == pytest.approx(delta, abs=1e-6) and 2.35 < delta < 2.36
    # the corners of J01 are neutral (each wall reaches the other's mid plane: nothing is counted twice or left out),
    # and the tube with its end plate loses a sliver at the rim
    assert abs(sheets["J01"]["report"]["mass_delta_percent"]) < 1e-9 and -0.005 < sheets["J03"]["report"]["mass_delta_percent"] < -0.004


# ---- 4. refusals by name -------------------------------------------------------------------------------------------------------
def oblique_wall():
    """A plate 60 x 40 x 2 with a wall 2 thick that leans at 60 degrees to it: one prism of this outline."""
    from mesh0_mesher.geometry_kernel import _ocp as K

    c, s = math.cos(math.radians(60.0)), math.sin(math.radians(60.0))
    a, w, h = 20.0, 2.0 / s, 30.0
    outline = [(0, 0), (60, 0), (60, 2), (a + w, 2), (a + w + h * c, 2 + h * s), (a + (h + 2 * c / s) * c, 2 + (h + 2 * c / s) * s), (a, 2), (0, 2)]
    poly = K.BRepBuilderAPI_MakePolygon()
    for x, z in outline:
        poly.Add(K.gp_Pnt(x, 0.0, z))
    poly.Close()
    face = K.BRepBuilderAPI_MakeFace(poly.Wire()).Face()
    return K.TopoDS.Solid(K.BRepPrimAPI_MakePrism(face, K.gp_Vec(0.0, 40.0, 0.0)).Shape())


def test_4_refused_by_name_and_nothing_built():
    from mesh0_mesher.geometry_kernel import midsurface, thinwall
    from mesh0_mesher.worker import thinwall_report

    # H03: an L-bracket 8 thick, too thick for a shell against its size (the wall is 6.55 % of the diagonal)
    h03 = solid_of("H03")
    walls = thinwall.analyse_body(h03)
    shape, report = midsurface.build(h03, walls)
    assert shape is None and report["status"] == "refused" and report["reason"]["code"] == "thick"
    assert report["reason"]["numbers"]["wall_over_diagonal"] == pytest.approx(0.0655, abs=5e-4) and report["reason"]["numbers"]["limit"] == midsurface.THICK_OVER_DIAGONAL
    # A05: a torus has no wall
    a05 = solid_of("A05")
    shape, torus = midsurface.build(a05)
    assert shape is None and torus["status"] == "refused" and torus["reason"]["code"] == "no_wall_pair"
    # a wall at 60 degrees: both walls are found, and the rule for walls at 90 degrees refuses the junction by name (the
    # general method of PR-D2, left out here with general_s=0, builds it: test_wd2_junctions.py)
    solid = oblique_wall()
    walls = thinwall.analyse_body(solid)
    assert walls["class"] == "sheet" and walls["thickness"] == pytest.approx(2.0, abs=1e-9) and len(walls["pairs"]) >= 2
    shape, oblique = midsurface.build(solid, walls, general_s=0)
    assert shape is None and oblique["status"] == "refused" and oblique["reason"]["code"] == "junction_not_supported"
    assert oblique["reason"]["numbers"]["angle_degrees"] in (pytest.approx(60.0, abs=1e-6), pytest.approx(120.0, abs=1e-6)) and oblique["reason"]["faces"]
    # no partial shell: a refused report has no faces, no area, no thickness table
    for r in (report, torus, oblique):
        assert r["faces"] == [] and r["face_count"] == 0 and r["area"] == 0.0 and r["thickness_table"] == [] and r["shell_volume"] is None
        assert r["reason"]["code"] in midsurface.REASONS
    # the sentence the page shows names the reason
    entry = thinwall_report.entry(walls, oblique, lambda j: 100 + j)
    assert entry["shell"]["offered"] is False and entry["shell"]["status"] == "refused" and entry["shell"]["digest"] is None
    assert "junction that is not supported" in entry["shell"]["reason"]["text"] and "60 degrees" in entry["shell"]["reason"]["text"].replace("120", "60")
    assert all(f > 100 for f in entry["shell"]["reason"]["faces"])


# ---- 5. deterministic, and once per prototype -----------------------------------------------------------------------------------
def test_5_the_same_brep_hash_in_every_run(sheets, runs):
    from mesh0_mesher.geometry_kernel import midsurface

    here = [midsurface.brep_digest(sheets[g]["shape"]) for g in SHEETS]
    again = [midsurface.brep_digest(midsurface.build(sheets[g]["solid"])[0]) for g in SHEETS]
    assert here == again == runs["digests"] and len(set(here)) == 3 and all(len(d) == 64 for d in here)
    # through the product: two imports of J02 give the same report, digest included
    a, b = runs[("topo", "J02")], runs[("topo", "J02 again")]
    assert a["thin_wall"] == b["thin_wall"] and a["bodies"][0]["thin_wall"] == b["bodies"][0]["thin_wall"]


def test_5_g01_instances_are_analysed_once(runs):
    """G01 through the instanced import: 19 bodies, 5 distinct shapes (the manifest's instancing truth). The summary
    counts the shapes analysed; the 12 bolts carry the entry of their one prototype, in their own face tags."""
    topo = runs[("topo", "G01 instanced")]
    s = topo["thin_wall"]
    assert topo["instancing"]["enabled"] and s["status"] == "done" and s["prototypes"] == GEOMS["G01"]["truth"]["instancing"]["prototypes"] == 5
    assert s["analysed"] == len(topo["bodies"]) == 19 and s["not_analysed"] == 0 and s["entities_not_listed"] == 0
    bolts = [b for b in topo["bodies"] if len([x for x in topo["bodies"] if x.get("prototype") == b.get("prototype")]) == 12]
    assert len(bolts) == 12

    def local(b: dict) -> dict:     # the entry with its faces counted from the body's first face
        f0 = b["face_tags"][0]
        w = json.loads(json.dumps(b["thin_wall"]))
        for key in ("edge_faces", "unpaired_faces"):
            w[key] = [t - f0 for t in w[key]]
        for p in w["pairs"]:
            p["faces"] = [t - f0 for t in p["faces"]]
        for r in (w["reason"], w["shell"]["reason"]):
            if r:
                r["faces"] = [t - f0 for t in r["faces"]]
                r.pop("text", None)
        return w

    assert all(local(b) == local(bolts[0]) for b in bolts) and bolts[0]["thin_wall"]["class"] == "solid"
    assert all(set(b["thin_wall"]["unpaired_faces"]) <= set(b["face_tags"]) for b in topo["bodies"])
    # the plate (6 thick) and the two brackets (4 thick) have walls, too thick to be offered as shells
    sheets_found = [b for b in topo["bodies"] if b["thin_wall"]["class"] == "sheet"]
    assert s["classes"]["sheet"] == len(sheets_found) == s["shell_refused"] and s["shell_offered"] == 0
    assert {b["thin_wall"]["shell"]["reason"]["code"] for b in sheets_found} == {"thick"}


# ---- 6. recipe -----------------------------------------------------------------------------------------------------------------
BODY = {"kind": "body", "type": "Solid", "size": 38822.8, "centroid": [73.07, 30.0, 18.97], "bbox": [0, 0, 0, 100, 60, 80], "tag": 1}


def test_6_the_midsurface_step_round_trips_and_is_validated():
    assert R.STEP_KINDS[9] == "midsurface" and R.STEP_KINDS[:9] == ("split", "defeature", "merge_faces", "collapse_edges", "instancing",
                                                                 "partition", "hex_method", "repair", "wrap") and R.RECIPE_VERSION == 1
    assert set(R.STEP_KINDS) == {s["properties"]["kind"]["const"] for s in R.recipe_json_schema()["$defs"].values()
                                 if "kind" in s.get("properties", {}) and "const" in s["properties"]["kind"]}
    step = {"id": "bdm_1", "kind": "midsurface", "name": "Shell on the mid-surface", "bodies": [BODY],
            "walls": [{"thickness": 3.0, "faces": 4, "area": 13245.43}],
            "outcome": {"status": "applied", "engine": "ocp", "numbers": {"bodies": 1, "shells": 1, "faces": 4, "free_edges": 15, "mass_delta_percent": 2.353}}}
    doc = {"schema": "mesh0.prep-recipe", "version": 1, "units": "mm", "steps": [step]}
    recipe = R.parse_recipe(doc)
    written = R.dump_recipe(recipe)
    assert R.parse_recipe(written) == recipe == R.parse_recipe(json.dumps(doc)) and R.dump_recipe(R.parse_recipe(written)) == written
    got = written["steps"][0]
    assert got["kind"] == "midsurface" and got["walls"] == step["walls"] and got["bodies"][0]["size"] == 38822.8 and got["outcome"]["numbers"]["free_edges"] == 15.0
    for broken in ({**step, "bodies": []}, {**step, "bodies": [{**BODY, "kind": "face"}]}, {**step, "walls": [{"thickness": 0.0, "faces": 1, "area": 1.0}]},
                   {**step, "thickness": 3.0}):
        with pytest.raises(R.RecipeError):
            R.parse_recipe({**doc, "steps": [broken]})


def test_6_the_outcome_names_what_was_built_and_what_was_refused(runs):
    sig = R.Signature(**BODY)
    shell = runs[("topo", "J02")]["bodies"][0]["thin_wall"]
    solid = runs[("topo", "G01 instanced")]["bodies"][1]["thin_wall"]
    both = R.midsurface_step("s", "", True, 1.0, [(sig, "Bracket", shell), (sig, "Bolt", solid)])
    assert both.outcome.status == "partly_applied" and both.outcome.message.startswith("Bolt: The body is solid") and both.outcome.numbers["shells"] == 1.0
    assert both.walls == [R.MidsurfaceWall(thickness=3.0, faces=4, area=shell["shell"]["area"])]
    assert R.midsurface_step("s", "", True, 1.0, [(sig, "Bolt", solid)]).outcome.status == "failed"
    assert R.midsurface_step("s", "", True, 1.0, [(sig, "Bracket", None)]).outcome.status == "skipped"
    lost = R.midsurface_step("s", "", True, 1.0, [], [sig])
    assert lost.outcome.status == "not_found" and lost.outcome.unresolved == [sig] and lost.bodies == [sig]


def test_6_a_shell_choice_is_recorded_and_replayed_on_e04(runs):
    """E04: a block and a bar; version 2 has a fillet on the block, and the file lists the bodies the other way
    round. The choice "Shell" on both bodies follows them; both are solid, so the step says "failed" and names the
    reason for each body, in both versions; nothing else of the recipe changes."""
    svc = runs["service"]
    assert svc["engines_in_api_process"] == []                      # the API process loads neither OCP nor mmgpy nor scipy
    assert [s for s in svc["before"]["steps"] if s["kind"] == "midsurface"] == []
    for version in ("v1", "v2"):
        state = svc[version]
        assert R.dump_recipe(R.parse_recipe(state["recipe"])) == state["recipe"]
        steps = [s for s in state["recipe"]["steps"] if s["kind"] == "midsurface"]
        assert len(steps) == 1 and steps[0]["id"] == "shell" and steps[0]["walls"] == []
        bodies = {b["tag"]: b for b in state["topology"]["bodies"]}
        assert len(steps[0]["bodies"]) == len(bodies) == 2
        for sig in steps[0]["bodies"]:      # each body by its signature in this version's geometry
            assert sig["size"] == pytest.approx(bodies[sig["tag"]]["volume"], rel=1e-9)
        o = steps[0]["outcome"]
        assert o["status"] == "failed" and o["numbers"] == {"bodies": 2.0, "shells": 0.0} and o["engine"] == "ocp"
        assert o["message"].count("The body is solid: no two of its faces are the opposite sides of a thin wall") == 2
        choice = state["settings"]["body_methods"]
        assert len(choice) == 1 and choice[0]["method"] == "shell" and sorted(e["tag"] for e in choice[0]["bodies"]) == [1, 2]
        assert choice[0]["outdated"] is False and choice[0]["unresolved"] == []
        assert MeshSettings.model_validate(state["settings"]).shell_bodies() == [1, 2]
    # the block of version 2 is the one that changed (the fillet removed material), and the step names the new block
    size = lambda v: sorted(s["size"] for s in next(x for x in svc[v]["recipe"]["steps"] if x["kind"] == "midsurface")["bodies"])   # noqa: E731
    assert size("v1")[0] == pytest.approx(size("v2")[0], rel=1e-12) and size("v2")[1] < size("v1")[1]


def test_6_the_step_of_a_sheet_body_carries_the_numbers_of_the_truth(runs):
    state, t = runs["service"]["j02"], truth("J02")
    step = next(s for s in state["recipe"]["steps"] if s["kind"] == "midsurface")
    o = step["outcome"]
    assert o["status"] == "applied" and o["message"] == "" and o["unresolved"] == []
    n = o["numbers"]
    assert (n["bodies"], n["shells"], n["faces"], n["free_edges"]) == (1.0, 1.0, float(t["faces"]), float(t["free_edges"]))
    assert n["area"] == pytest.approx(t["area"], rel=1e-6) and n["mass_delta_percent"] == pytest.approx(t["mass_delta_percent"], abs=1e-6)
    assert n["volume"] == pytest.approx(GEOMS["J02"]["truth"]["volume"], rel=1e-9) and n["shell_volume"] == pytest.approx(t["shell_volume"], rel=1e-9)
    assert step["walls"] == [{"thickness": pytest.approx(t["thickness"], abs=1e-9), "faces": t["faces"], "area": pytest.approx(t["area"], rel=1e-6)}]


OLD_RECIPES = sorted(p.name for p in FIXTURES.glob("wave_[abc]_*.json"))


@pytest.mark.parametrize("name", OLD_RECIPES or ["missing"])
def test_6_every_wave_a_b_and_c_recipe_still_parses(name):
    """wave_a_*: written by the recipe module before PR-B1; wave_b_*: before PR-C1; wave_c_*: by the module on `main`
    24eff1d, before this PR. They parse, and writing them again gives the same document."""
    assert name != "missing", "no recipe fixtures found"
    doc = json.loads((FIXTURES / name).read_text())
    assert R.dump_recipe(R.parse_recipe(doc)) == doc and "midsurface" not in {s["kind"] for s in doc["steps"]}


def test_6_the_fixtures_cover_every_step_kind_before_wave_d():
    assert {n[:6] for n in OLD_RECIPES} == {"wave_a", "wave_b", "wave_c"}
    kinds = {s["kind"] for n in OLD_RECIPES if n.startswith("wave_c_") for s in json.loads((FIXTURES / n).read_text())["steps"]}
    assert kinds == set(R.STEP_KINDS) - {"midsurface", "connections"}


# ---- 7. nothing changes by default ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("part", sorted(DECKS_OF_MAIN))
def test_7_decks_are_bit_for_bit_the_decks_of_main(runs, part):
    assert runs[("deck", part)]["sha256"] == DECKS_OF_MAIN[part]
    assert not [w for w in runs[("deck", part)]["warnings"] if "Shell" in w]


def test_7_a_body_set_to_shell_is_meshed_as_a_solid_and_the_job_says_so(runs):
    """A06 is a solid block: the kernel refuses its mid-surface, so the body keeps its solid mesh (the deck of `main`)
    and the job names the body and the kernel's reason. Since PR-D3 a body the kernel can turn into a shell is meshed
    as one (test_wd3_shell_deck.py); in PR-D1 the warning said that shell meshing was not built yet."""
    run = runs[("deck", "A06 shell")]
    assert run["sha256"] == DECKS_OF_MAIN["A06"]
    said = [w for w in run["warnings"] if "\"Shell\"" in w]
    assert len(said) == 1 and "Main' is set to \"Shell\" and stays a solid: The body is solid" in said[0], run["warnings"]
    s = MeshSettings.model_validate({"body_methods": [{"method": "shell", "bodies": [{"dim": 3, "tag": 2}, {"dim": 3, "tag": 5}]},
                                                      {"method": "solid", "bodies": [{"dim": 3, "tag": 5}]},
                                                      {"method": "shell", "enabled": False, "bodies": [{"dim": 3, "tag": 7}]}]})
    assert s.shell_bodies() == [2] and MeshSettings().body_methods == [] and MeshSettings().shell_bodies() == []
    with pytest.raises(ValueError):
        MeshSettings.model_validate({"body_methods": [{"method": "membrane", "bodies": []}]})
