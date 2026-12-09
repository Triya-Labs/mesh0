"""Wave C PR-C2: sliver repair in the product (docs/qa-audit/WAVE_C_PLAN.md section 5, PR-C2).

The plan tests (11 is the UI lane: tests/agentic/suites/ui/repair_report.test.ts):
  1. G03 as imported: verdict FAIL to PASS or WARN, 0 failing elements, largest node move at most the suggested strip
     limit (0.0044 mm), volume within 0.001 %; three normal runs and a deterministic one.
  2. I01: the same, and the report names "short boundary edge" and the face that was absorbed.
  3. After every repair: each interior face used twice, the skin closed, no unused node, no inverted element; the
     nodes and elements outside the patches are bit for bit those of repair "off".
  4. Every named selection resolves, or is reported as absorbed with the face that lost its triangles; surface areas
     change by no more than the reported moves allow.
  5. C04 (shared topology) and C01 (ties), under a stricter contract so that the loop has work beside the interface:
     interface triangles bit for bit, the tie oracle still passes. G03 with a second body on the face its strips end
     on, sharing that face and tied to it: the triangles of the interface stay bit for bit and the report says what is
     left beside them. Instances: G03 placed twice in one file (G01's own repeated parts have nothing to repair): the
     prototype is repaired once and the copy equals it, moved.
  6. Never worse: the failing count, and the failing and warned counts together, after the loop are at most those
     without it (a rescued element is usually a warned one afterwards, so the warned count alone can rise: the reading
     of the plan's row that PR-C3 flagged); a part without a failing element is bit for bit unchanged. Here on the
     parts this file meshes anyway; the whole corpus is `bench_wave_c.py repair` (not on the PR gate: minutes).
  7. Contract: a target of 0.05 on G03 is reached or the report lists what is left; allowed deviation 0 makes no
     collapse and says so; the element cap is never exceeded.
  8. MMG operator: a planted interior sliver is removed, the surface is bit for bit.
  9. CalculiX oracle: A06's bar with a planted 0.01 mm step, repaired: tip deflection within 1.5 % of beam theory;
     G03 repaired: inp_validate passes on the quadratic deck and CalculiX solves the same mesh as C3D4 with its
     reactions in balance (the quadratic deck takes 7 s; the benchmark's rescue row solves it).
  10. The `repair` recipe step: recorded with its outcome, replayed on E04 (fillet added) without error.

Every worker job is started by one fixture, four at a time (time budget of the file: 30 s).
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import gmsh
import numpy as np
import pytest

from mesh0_mesher import repair
from mesh0_mesher.geometry_kernel import recipe as R
from mesh0_mesher.repair import metrics, report as RR
from mesh0_mesher.repair.spec import RepairSpec
from mesh0_mesher.worker import instancing, repair_stage
from mesh0_mesher.worker import quality as Q
from mesh0_mesher.worker.geometry_io import init_gmsh
from test_pipeline import result_of, run_worker
from test_wa2_assembly_instancing import ON, geometry
from test_wa3_instanced_mesh import deck_bodies, mesh as instanced_mesh, oracles, placement, tet_volumes

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]
CORPUS = REPO / "tests" / "corpus"
PARTS = {"A01": CORPUS / "A" / "A01_cube_100.step", "C01": CORPUS / "C" / "C01_stack_touching.step",
         "C04": CORPUS / "C" / "C04_groups_tie_3body.step", "G03": CORPUS / "G" / "G03_block_strip_faces.step",
         "I01": CORPUS / "I" / "I01_block_knife_edge.step",
         "E04v1": CORPUS / "E" / "E04_block_fillet_added.v1.step", "E04v2": CORPUS / "E" / "E04_block_fillet_added.v2.step"}

pytestmark = pytest.mark.skipif(not all(p.exists() for p in PARTS.values()), reason="QA corpus not present")

STRIP_LIMIT = 0.0044            # the strip limit virtual topology suggests for G03 (PR-A5): no node may move further
VOLUME_REL = 1e-5               # 0.001 %
NO_REMESH = {"local_remesh": False}      # the loop's patch operators alone: the mesh away from the patches is untouched
STRICT = {"min_sicn": 0.4, **NO_REMESH}   # a stricter contract gives parts without a failing element something to repair
COARSE = {"C04": {"size_mode": "manual", "max_size": 5.0}, "C01": {"size_mode": "manual", "max_size": 8.0}}

BUILD = """
import sys, gmsh
gmsh.initialize(); gmsh.option.setNumber("General.Terminal", 0)
occ = gmsh.model.occ
if sys.argv[2] == "pair":   # G03 with a block on its y = 0 end: the strips' 2 and 4 micron end edges lie on the shared face
    occ.importShapes(sys.argv[3]); occ.addBox(-5, -8, -2, 50, 8, 14)
elif sys.argv[2] == "twins":  # G03 twice: the second turned a quarter about z and moved away
    a = occ.importShapes(sys.argv[3]); b = occ.copy(a)
    occ.rotate(b, 0, 0, 0, 0, 0, 1, 1.5707963267948966); occ.translate(b, 80, 0, 3)
else:                       # A06's bar with a 0.01 mm step across its top at x = 80
    a = occ.addBox(0, 0, 0, 200, 20, 20); b = occ.addBox(80, 0, 20 - 0.01, 120, 20, 1); occ.cut([(3, a)], [(3, b)])
occ.synchronize(); gmsh.write(sys.argv[1]); gmsh.finalize()
"""


def mesh_job(job: Path, source: Path, settings: dict | None = None, **global_settings) -> dict:
    payload = {"source_path": str(source), "filename": source.name, "out_dir": str(job / "out"), "mode": "mesh",
               "settings": {**(settings or {}), "global_settings": {"deterministic": True, **global_settings}},
               "body_names": {"1": "Main", "2": "Two", "3": "Three"}, "mesh_name": "t"}
    events = run_worker("mesh0_mesher.worker.mesh_worker", job, payload)
    return {"summary": result_of(events)["summary"], "out": job / "out",
            "log": [e["text"] for e in events if e["event"] == "log"]}


def faces_of(step: Path) -> list[dict]:
    """The faces of a one-body STEP file as gmsh numbers them: tag, area, bounding box."""
    init_gmsh(1, 0)
    try:
        gmsh.model.occ.importShapes(str(step))
        gmsh.model.occ.synchronize()
        return [{"tag": int(t), "area": float(gmsh.model.occ.getMass(2, t)), "bbox": gmsh.model.getBoundingBox(2, t)}
                for _, t in gmsh.model.getEntities(2)]
    finally:
        gmsh.finalize()


def wait(client, job_id: str, timeout: float = 120.0) -> dict:
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = client.get(f"/api/jobs/{job_id}").json()
        if j["status"] in ("succeeded", "failed", "cancelled"):
            return j
        time.sleep(0.05)
    raise AssertionError("job did not end")


def service_flow(data: Path) -> dict:
    """Test 10 through the service: E04 with a stricter contract, meshed; the recipe; the block replaced by the one
    with a fillet; meshed again; the recipe again."""
    from fastapi.testclient import TestClient

    from mesh0_mesher.main import app

    out: dict = {}
    with TestClient(app) as client:
        pid = client.post("/api/projects", json={"name": "wc2"}).json()["id"]

        def upload(path: Path) -> None:
            with path.open("rb") as fh:
                j = client.post(f"/api/projects/{pid}/geometry", files={"file": (path.name, fh, "application/step")}).json()
            assert wait(client, j["id"])["status"] == "succeeded"

        def mesh(name: str) -> dict:
            s = client.get(f"/api/projects/{pid}/mesh-settings").json()
            j = wait(client, client.post(f"/api/projects/{pid}/meshes", json={"name": name, "settings": s}).json()["id"])
            assert j["status"] == "succeeded", j.get("error")
            return next(m for m in client.get(f"/api/projects/{pid}/meshes").json() if m["name"] == name)

        try:
            upload(PARTS["E04v1"])
            out["before_any_mesh"] = client.get(f"/api/projects/{pid}/geometry/recipe").json()["steps"]
            s = client.get(f"/api/projects/{pid}/mesh-settings").json()
            s["global_settings"].update(deterministic=True, repair_contract={"min_sicn": 0.3, **NO_REMESH})
            assert client.put(f"/api/projects/{pid}/mesh-settings", json=s).status_code == 200
            out["set"] = client.get(f"/api/projects/{pid}/geometry/recipe").json()
            out["v1"] = mesh("v1")
            out["recipe_v1"] = client.get(f"/api/projects/{pid}/geometry/recipe").json()
            upload(PARTS["E04v2"])
            out["settings_v2"] = client.get(f"/api/projects/{pid}/mesh-settings").json()
            out["v2"] = mesh("v2")
            out["recipe_v2"] = client.get(f"/api/projects/{pid}/geometry/recipe").json()
        finally:
            client.delete(f"/api/projects/{pid}")
    return out


@pytest.fixture(scope="module")
def runs(tmp_path_factory) -> dict:
    """Every worker job the tests below read, started together."""
    base = tmp_path_factory.mktemp("wc2")
    built = {"pair": base / "pair.step", "step": base / "bar_step.step", "twins": base / "twins.step"}
    for kind, path in built.items():
        subprocess.run([sys.executable, "-c", BUILD, str(path), kind, str(PARTS["G03"])], check=True, capture_output=True)
    strips = sorted(f["tag"] for f in faces_of(PARTS["G03"]) if f["area"] < 0.1)
    tops = [f["tag"] for f in faces_of(PARTS["G03"]) if f["area"] > 100 and f["bbox"][2] > 9.9 and f["bbox"][5] < 10.1]
    assert len(strips) == 3 and len(tops) == 2
    sel = {"named_selections": [{"name": "STRIPS", "entities": [{"dim": 2, "tag": t} for t in strips]},
                                {"name": "TOP", "entities": [{"dim": 2, "tag": t} for t in tops]},
                                {"name": "TOP_AND_STRIP", "entities": [{"dim": 2, "tag": t} for t in tops + strips[:1]]}]}
    alone = {"healing": {"body_groups": [{"id": f"g{i}", "name": f"g{i}", "bodies": [{"dim": 3, "tag": i}]} for i in (1, 2)]}}
    jobs: dict = {
        ("G03", "off"): (PARTS["G03"], sel, {"repair": "off"}),
        ("G03", "auto"): (PARTS["G03"], sel, {}),
        ("G03", "again"): (PARTS["G03"], sel, {}),
        **{("G03", f"normal{k}"): (PARTS["G03"], None, {"deterministic": False}) for k in (1, 2, 3)},
        ("G03", "target"): (PARTS["G03"], None, {"repair_contract": {"min_sicn": 0.05, **NO_REMESH}}),
        ("G03", "no_deviation"): (PARTS["G03"], None, {"repair_contract": {"max_move_size_fraction": 0.0}}),
        ("I01", "off"): (PARTS["I01"], None, {"repair": "off"}),
        ("I01", "auto"): (PARTS["I01"], None, {}),
        ("step", "off"): (built["step"], None, {"repair": "off"}),
        ("step", "auto"): (built["step"], None, {}),
        ("pair", "off"): (built["pair"], None, {"repair": "off"}),
        ("pair", "auto"): (built["pair"], None, {"repair_contract": NO_REMESH}),
        ("pair", "remesh"): (built["pair"], None, {}),                          # the default contract: the last operator may run
        ("pair_tied", "off"): (built["pair"], alone, {"repair": "off"}),
        ("pair_tied", "auto"): (built["pair"], alone, {"repair_contract": NO_REMESH}),
        ("G03", "linear"): (PARTS["G03"], None, {"element_order": 1}),
        ("A01", "off"): (PARTS["A01"], None, {"repair": "off"}),
        ("A01", "auto"): (PARTS["A01"], None, {}),
        ("C04", "auto"): (PARTS["C04"], None, {**COARSE["C04"], "repair_contract": STRICT}),
        ("C01", "off"): (PARTS["C01"], alone, {**COARSE["C01"], "repair": "off"}),
        ("C01", "auto"): (PARTS["C01"], alone, {**COARSE["C01"], "repair_contract": STRICT}),
    }

    def twins() -> dict:
        topo, _, prepared = geometry(base, built["twins"], ON, "twins_geometry")
        return {**instanced_mesh(base / "twins_auto", built["twins"], topo, prepared, {"global_settings": {"deterministic": True}}),
                "topo": topo}

    def c04_off_then_capped() -> tuple[dict, dict]:
        """Test 7's element cap needs the count without repair first."""
        off = mesh_job(base / "C04_off", PARTS["C04"], None, **COARSE["C04"], repair="off")
        cap = off["summary"]["num_elements"] + 20
        capped = mesh_job(base / "C04_cap", PARTS["C04"], None, **COARSE["C04"], repair_contract={**STRICT, "max_elements": cap})
        return off, {**capped, "cap": cap}

    with ThreadPoolExecutor(4) as pool:
        service = pool.submit(service_flow, base / "data")
        assembly = pool.submit(twins)
        c04 = pool.submit(c04_off_then_capped)
        futures = {k: pool.submit(mesh_job, base / "_".join(k), src, settings, **gs) for k, (src, settings, gs) in jobs.items()}
        out = {k: f.result() for k, f in futures.items()}
        out[("C04", "off")], out[("C04", "cap")] = c04.result()
        out[("twins", "auto")] = assembly.result()
        out["service"] = service.result()
    out["strips"], out["tops"] = strips, tops
    return out


def rule(summary: dict, rule_id: str) -> int:
    return next(r["count"] for r in summary["gates"]["rules"] if r["id"] == rule_id)


def report_of(run: dict) -> dict:
    return RR.validate(run["summary"]["repair"])


def kept(report: dict) -> dict[str, int]:
    """Operator name -> single steps kept."""
    out: dict[str, int] = {}
    for o in report["operators"]:
        if o["kept"]:
            out[o["name"]] = out.get(o["name"], 0) + int(o.get("steps") or 0)
    return out


def sha(run: dict, name: str = "mesh.inp") -> str:
    return hashlib.sha256((run["out"] / name).read_bytes()).hexdigest()


def read_msh(msh: Path) -> dict:
    """A job's mesh as its corner skeleton: per tetrahedron and per boundary triangle the corner coordinates, the
    entity it is on, and for every CAD face the bodies it bounds."""
    init_gmsh(1, 0)
    try:
        gmsh.open(str(msh))
        tags, xyz, _ = gmsh.model.mesh.getNodes()
        tags = np.asarray(tags, dtype=np.int64)
        lut = np.full(int(tags.max()) + 1, -1, dtype=np.int64)
        lut[tags] = np.arange(len(tags))
        xyz = np.asarray(xyz, dtype=np.float64).reshape(-1, 3)
        tets, body, used = [], [], []
        for _, v in gmsh.model.getEntities(3):
            for etype, per in repair_stage.TET_TYPES.items():
                nodes = np.asarray(gmsh.model.mesh.getElementsByType(etype, v)[1], dtype=np.int64).reshape(-1, per)
                if len(nodes):
                    tets.append(lut[nodes[:, :4]])
                    body += [v] * len(nodes)
                    used.append(lut[nodes].ravel())
        tris, face = [], []
        owners: dict[int, list[int]] = {}
        for _, f in gmsh.model.getEntities(2):
            owners[int(f)] = [int(v) for v in gmsh.model.getAdjacencies(2, f)[0]]
            for etype, per in repair_stage.TRI_TYPES.items():
                nodes = np.asarray(gmsh.model.mesh.getElementsByType(etype, f)[1], dtype=np.int64).reshape(-1, per)
                if len(nodes):
                    tris.append(lut[nodes[:, :3]])
                    face += [int(f)] * len(nodes)
        return {"xyz": xyz, "tets": np.concatenate(tets), "body": np.asarray(body), "tris": np.concatenate(tris),
                "face": np.asarray(face), "owners": owners, "nodes": len(tags), "used": len(np.unique(np.concatenate(used)))}
    finally:
        gmsh.finalize()


def keys(xyz: np.ndarray, conn: np.ndarray) -> set[bytes]:
    """Every element as the bytes of its corner coordinates, corners in a fixed order: equal keys = the same element,
    bit for bit."""
    pts = xyz[conn]                                         # (n, k, 3)
    order = np.lexsort((pts[:, :, 2], pts[:, :, 1], pts[:, :, 0]), axis=1)
    return {row.tobytes() for row in np.take_along_axis(pts, order[:, :, None], axis=1)}


def interface_keys(m: dict, faces: list[int]) -> set[bytes]:
    return keys(m["xyz"], m["tris"][np.isin(m["face"], faces)])


@pytest.fixture(scope="module")
def meshes(runs) -> dict:
    return {k: read_msh(v["out"] / "mesh.msh") for k, v in runs.items()
            if isinstance(k, tuple) and k[0] in ("G03", "I01", "step", "pair", "pair_tied", "C04", "C01") and k[1] in ("off", "auto")}


# ---- 1. G03 as imported is rescued -----------------------------------------------------------------------------------------
@pytest.mark.parametrize("run", ["auto", "normal1", "normal2", "normal3"])
def test_1_g03_as_imported_goes_from_fail_to_pass_or_warn(runs, run):
    s = runs[("G03", run)]["summary"]
    r = report_of(runs[("G03", run)])
    assert r["api"] == repair.REPAIR_API == 2 and r["mode"] == "auto" and r["status"] == "repaired" and r["changed"]
    assert r["before"]["failing"] > 50 and r["after"]["failing"] == 0 and r["after"]["min_sicn"] > Q.SICN_FAIL
    assert s["gates"]["verdict"] in ("pass", "warn") and s["gates"]["failed_elements"] == 0 and r["curved_only"] == 0
    assert rule(s, "sicn_fail") == rule(s, "inverted") == 0
    assert 0 < r["largest_node_move"] <= STRIP_LIMIT
    assert abs(r["volume_after"] - r["volume_before"]) <= VOLUME_REL * r["volume_before"]
    assert kept(r).get("collapse", 0) > 0 and r["after"]["tetrahedra"] == s["num_elements"] < r["before"]["tetrahedra"]
    # nothing silent: the log line, the message and one row per operator with its own numbers
    assert any(line.startswith("Repair:") and "after the loop 0" in line for line in runs[("G03", run)]["log"])
    assert "were repaired" in r["message"] and "Largest node move" in r["message"]
    for o in r["operators"]:
        assert o["failing_after"] <= o["failing_before"] and o["largest_node_move"] <= r["largest_node_move"]


def test_1_g03_without_repair_still_fails_and_the_repair_is_repeatable(runs):
    off, auto, again = (runs[("G03", k)] for k in ("off", "auto", "again"))
    assert off["summary"]["gates"]["verdict"] == "fail" and report_of(off)["status"] == "off"
    assert off["summary"]["gates"]["failed_elements"] == report_of(auto)["before"]["failing"]
    assert sha(auto) == sha(again) and sha(auto, "mesh.msh") == sha(again, "mesh.msh") and sha(auto) != sha(off)
    timing = {"seconds"}
    strip = lambda r: {k: ([{a: b for a, b in o.items() if a not in timing} for o in v] if k == "operators" else v)
                       for k, v in r.items() if k not in timing}
    assert strip(report_of(auto)) == strip(report_of(again))


# ---- 2. I01 ---------------------------------------------------------------------------------------------------------------
def test_2_i01_is_rescued_and_the_report_names_the_cause_and_the_absorbed_face(runs):
    off, auto = runs[("I01", "off")], runs[("I01", "auto")]
    assert off["summary"]["gates"]["verdict"] == "fail" and off["summary"]["gates"]["failed_elements"] > 100
    s, r = auto["summary"], report_of(auto)
    assert r["status"] == "repaired" and r["after"]["failing"] == 0 and s["gates"]["verdict"] in ("pass", "warn")
    assert s["gates"]["failed_elements"] == 0 and r["curved_only"] == 0
    # every failing element stood on a short boundary edge, and the report says so in words
    before = r["before"]
    assert before["by_cause"]["short_boundary_edge"] + before["by_cause"]["short_boundary_edge_apex_inside"] == before["failing"]
    assert any("short boundary edge" in line for line in auto["log"])
    assert r["operators"][0]["name"] == "collapse" and r["operators"][0]["cause"] == "short_boundary_edge" and r["operators"][0]["kept"]
    # the strip face (the manifest's small face) lost every triangle: named in the report and in a warning
    manifest = next(g for g in json.loads((CORPUS / "manifest.json").read_text())["geometries"] if g["id"] == "I01")
    width = manifest["mesh_expect"]["repair"]["strip_width"]
    strip = min(faces_of(PARTS["I01"]), key=lambda f: f["area"])
    assert strip["area"] == pytest.approx(width * 420.0, rel=1e-6)
    assert r["absorbed"]["faces"] == [strip["tag"]] and len(r["absorbed"]["curves"]) == 2
    assert any("absorbed 1 CAD face" in w and f"({strip['tag']})" in w for w in s["warnings"])
    # no node moved further than across the strip, the volume stays
    assert 0 < r["largest_node_move"] <= 1.1 * width
    assert abs(r["volume_after"] - r["volume_before"]) <= VOLUME_REL * r["volume_before"]
    assert abs(r["volume_after"] - manifest["truth"]["volume"]) <= 1e-4 * manifest["truth"]["volume"]
    assert r["regions"] and all(len(g["bbox"]) == 6 and g["radius"] > 0 for g in r["regions"])


# ---- 3. the repaired mesh is a mesh ------------------------------------------------------------------------------------------
@pytest.mark.parametrize("part", ["G03", "I01", "step", "pair"])
def test_3_conforming_closed_no_unused_node_no_inverted_element(runs, meshes, part):
    m, s = meshes[(part, "auto")], runs[(part, "auto")]["summary"]
    assert report_of(runs[(part, "auto")])["changed"]
    faces = np.concatenate([m["tets"][:, list(f)] for f in metrics.TET_FACES])
    body = np.tile(m["body"], 4)
    _, inverse, count = np.unique(np.sort(faces, axis=1), axis=0, return_inverse=True, return_counts=True)
    count = count[inverse.ravel()]
    assert set(count.tolist()) <= {1, 2}                                     # an interior face is used twice, never more
    # the skin of every body is exactly the triangles on its CAD faces, each once: closed, nothing left over
    for b in np.unique(m["body"]):
        own = faces[body == b]
        _, inv, cnt = np.unique(np.sort(own, axis=1), axis=0, return_inverse=True, return_counts=True)
        skin = keys(m["xyz"], own[cnt[inv.ravel()] == 1])
        cad = keys(m["xyz"], m["tris"][[b in m["owners"][f] for f in m["face"].tolist()]])
        assert skin == cad, (part, int(b), len(skin), len(cad))
    assert m["used"] == m["nodes"] == s["num_nodes"]
    assert (metrics.tet_volume(m["xyz"], m["tets"]) > 0).all() and rule(s, "inverted") == 0
    if part in ("I01", "step"):          # G03's deck is validated in tests 4 and 9
        inp_validate = oracles()[3]
        rep = inp_validate.validate({"inp": str(runs[(part, "auto")]["out"] / "mesh.inp"), "summary": s, "expect": {"order": 2}})
        assert [c["name"] for c in rep.checks if c["status"] == "fail"] == []


@pytest.mark.parametrize("part", ["G03", "I01", "step", "pair"])
def test_3_outside_the_patches_the_mesh_is_bit_for_bit_that_of_repair_off(runs, meshes, part):
    off, auto, r = meshes[(part, "off")], meshes[(part, "auto")], report_of(runs[(part, "auto")])
    before, after = keys(off["xyz"], off["tets"]), keys(auto["xyz"], auto["tets"])
    written = r["written"]
    assert len(before - after) == written["tetrahedra_removed"] and len(after - before) == written["tetrahedra_added"]
    assert 0 < written["tetrahedra_removed"] <= r["patches"]["tetrahedra"] < len(before)
    # no node moved and none was made: every corner node of the repaired mesh is a node of the mesh without repair
    nodes = lambda m: {p.tobytes() for p in m["xyz"][np.unique(m["tets"])]}
    assert nodes(auto) <= nodes(off) and written["nodes_added"] == 0
    # what went lies in the reported regions (their boxes, widened by the two rings of the patch)
    gone = np.array([np.frombuffer(k, dtype=np.float64).reshape(4, 3).mean(axis=0) for k in before - after])
    size = float(np.median(metrics.tet_edge_lengths(off["xyz"], off["tets"]).max(axis=1)))
    inside = np.zeros(len(gone), dtype=bool)
    for g in r["regions"]:
        lo, hi = np.array(g["bbox"][:3]) - 3 * size, np.array(g["bbox"][3:]) + 3 * size
        inside |= ((gone >= lo) & (gone <= hi)).all(axis=1)
    assert inside.all()


# ---- 4. named selections ----------------------------------------------------------------------------------------------------
def test_4_every_selection_resolves_or_is_reported_absorbed(runs, meshes):
    inp_parse, inp_validate = oracles()[2], oracles()[3]
    off, auto = runs[("G03", "off")], runs[("G03", "auto")]
    r, strips, tops = report_of(auto), runs["strips"], runs["tops"]
    assert r["absorbed"]["faces"] == strips
    named = {x["name"]: x for x in r["absorbed"]["selections"]}
    assert named["STRIPS"] == {"name": "STRIPS", "dim": 2, "tags": strips, "all": True}
    assert named["TOP_AND_STRIP"]["tags"] == strips[:1] and not named["TOP_AND_STRIP"]["all"] and "TOP" not in named
    warned = [w for w in auto["summary"]["warnings"] if w.startswith("Named selection")]
    assert len(warned) == 2 and any("'STRIPS'" in w and "the selection is empty" in w for w in warned)
    assert not [w for w in off["summary"]["warnings"] if "absorbed" in w]
    d_off, d_auto = inp_parse.parse(off["out"] / "mesh.inp"), inp_parse.parse(auto["out"] / "mesh.inp")

    def area(m: dict, faces: list[int]) -> float:
        p = m["xyz"][m["tris"][np.isin(m["face"], faces)]]
        return float(np.linalg.norm(np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]), axis=1).sum() / 2)

    m_off, m_auto = meshes[("G03", "off")], meshes[("G03", "auto")]
    limit = r["largest_node_move"] * 2 * (25 + 15 + 10 + 15)          # the outlines of the two top faces, moved by the largest move
    for name, faces in (("TOP", tops), ("TOP_AND_STRIP", tops + strips[:1])):
        # the selection's element surface is the triangles of its faces in the repaired mesh, and its area stays
        key = next(k for k in d_auto.surfaces if k.upper().endswith(name))
        assert len(d_auto.surfaces[key]["faces"]) == int(np.isin(m_auto["face"], faces).sum()) > 20
        assert len(d_off.surfaces[key]["faces"]) == int(np.isin(m_off["face"], faces).sum())
        a0, a1 = area(m_off, faces), area(m_auto, faces)
        assert a0 > 300 and abs(a1 - a0) <= limit, (name, a0, a1)
        nset = next(k for k in d_auto.nsets if k.upper().endswith(name))
        assert len(d_auto.nsets[nset]) > 100

        def box(d) -> np.ndarray:
            index = d.node_index()
            p = d.coords[[index[int(n)] for n in d.nsets[nset]]]
            return np.concatenate([p.min(axis=0), p.max(axis=0)])

        assert np.allclose(box(d_off), box(d_auto), atol=STRIP_LIMIT)
    # the emptied selection is not in the deck as a surface with nothing on it
    assert not [k for k in d_auto.surfaces if k.upper().endswith("STRIPS") and not d_auto.surfaces[k]["faces"]]
    # every element face of a surface is on the skin of the repaired mesh (inp_validate's check)
    rep = inp_validate.validate({"inp": str(auto["out"] / "mesh.inp"), "summary": auto["summary"], "expect": {"order": 2}})
    status = {c["name"]: c["status"] for c in rep.checks}
    assert status["surface_faces_on_boundary"] == "pass" and "fail" not in status.values()


# ---- 5. interfaces stay locked; instances are repaired once -----------------------------------------------------------------
def tied_faces(m: dict) -> list[int]:
    """The faces of a tie: one of each body, on top of each other (the same box, different bodies)."""
    def box(f: int) -> bytes:
        p = m["xyz"][m["tris"][m["face"] == f]].reshape(-1, 3)
        return np.round(np.concatenate([p.min(axis=0), p.max(axis=0)]), 6).tobytes()

    by_box: dict[bytes, list[int]] = {}
    for f in m["owners"]:
        by_box.setdefault(box(f), []).append(f)
    return [f for group in by_box.values() if len(group) == 2 and m["owners"][group[0]] != m["owners"][group[1]] for f in group]


def test_5_c04_shared_faces_are_bit_for_bit(runs, meshes):
    off, auto, r = meshes[("C04", "off")], meshes[("C04", "auto")], report_of(runs[("C04", "auto")])
    shared = [f for f, v in off["owners"].items() if len(v) == 2]
    assert len(shared) >= 2 and r["changed"] and kept(r) == {"mmg": 1} and r["patches"]["locked_triangles"] > 20
    assert interface_keys(off, shared) == interface_keys(auto, shared) and len(interface_keys(off, shared)) > 20
    assert keys(off["xyz"], off["tets"]) != keys(auto["xyz"], auto["tets"])
    assert r["after"]["failing"] < r["before"]["failing"] and r["largest_node_move"] == 0.0     # MMG works inside the bodies
    # the skin, shared faces and outer faces alike, is untouched: MMG ran with the surface frozen
    assert keys(off["xyz"], off["tris"]) == keys(auto["xyz"], auto["tris"])


@pytest.mark.parametrize("part", ["pair", "pair_tied"])
def test_5_the_interface_under_the_strips_is_bit_for_bit_and_the_report_says_what_is_left(runs, meshes, part):
    off, auto, r = meshes[(part, "off")], meshes[(part, "auto")], report_of(runs[(part, "auto")])
    # shared topology: the one face both bodies own; tied: the faces of the two bodies in the plane y = 0
    in_plane = [f for f in off["owners"] if (np.abs(off["xyz"][off["tris"][off["face"] == f]][:, :, 1]) < 1e-9).all()]
    locked = [f for f, v in off["owners"].items() if len(v) == 2] if part == "pair" else in_plane
    assert len(locked) == (1 if part == "pair" else 2) and set(locked) <= set(in_plane)
    assert interface_keys(off, locked) == interface_keys(auto, locked) and len(interface_keys(off, locked)) > 50
    assert (runs[(part, "auto")]["out"] / "mesh.inp").read_text().count("*TIE,") == (0 if part == "pair" else 1)
    assert r["status"] == "improved" and kept(r)["collapse"] > 10 and 0 < r["after"]["failing"] < r["before"]["failing"] / 4
    assert f"{r['after']['failing']:,} are left" in r["message"] and "no new mesh with a finer local size" in r["message"]
    # what is left stands on the locked face (y = 0): the loop does not change a triangle two bodies share or a tie holds
    sicn = metrics.tet_sicn(auto["xyz"], auto["tets"])
    left = auto["tets"][sicn <= Q.SICN_FAIL]
    assert len(left) == r["after"]["failing"] and (np.abs(auto["xyz"][left][:, :, 1]).min(axis=1) < 1e-9).all()


def test_5_c01_tied_faces_are_bit_for_bit_and_the_tie_oracle_passes(runs, meshes, tmp_path):
    off, auto, r = meshes[("C01", "off")], meshes[("C01", "auto")], report_of(runs[("C01", "auto")])
    deck = (runs[("C01", "auto")]["out"] / "mesh.inp").read_text()
    assert deck.count("*TIE,") == 1 and r["changed"] and kept(r) == {"mmg": 1} and r["patches"]["locked_triangles"] > 20
    tied = tied_faces(off)
    assert len(tied) == 2
    assert interface_keys(off, tied) == interface_keys(auto, tied) and len(interface_keys(off, tied)) > 20
    assert keys(off["xyz"], off["tets"]) != keys(auto["xyz"], auto["tets"])
    ccx_check = oracles()[0]
    if not ccx_check.find_ccx():
        pytest.skip("CalculiX (ccx) is not installed")
    lo, hi = auto["xyz"].min(axis=0), auto["xyz"].max(axis=0)
    rep = ccx_check.run({"inp": str(runs[("C01", "auto")]["out"] / "mesh.inp"), "workdir": str(tmp_path / "ccx"), "timeout_s": 120,
                         "fixed": {"plane": {"point": lo.tolist(), "normal": [0, 0, 1], "tol": 1e-6}},
                         "load": {"on": {"plane": {"point": hi.tolist(), "normal": [0, 0, 1], "tol": 1e-6}}, "force": [100, 0, -1000]}})
    assert rep.status == "pass", rep.to_json()
    assert len(rep.extra["tie_jump"]) == 1          # the oracle's tie check ran (and passed above)


def test_5_an_instance_copy_equals_its_repaired_prototype(runs):
    auto = runs[("twins", "auto")]
    s, r, topo = auto["summary"], report_of(auto), auto["topo"]
    assert s["instancing"]["copied_bodies"] == 1 and len(topo["bodies"]) == 2
    # the stage saw the prototype only and repaired it as it repairs G03 alone
    alone = report_of(runs[("G03", "auto")])
    assert r["status"] == "repaired" and [b["body"] for b in r["bodies"]] == [1]
    assert r["before"]["failing"] > 20 and set(kept(r)) == set(kept(alone)) and r["absorbed"]["faces"] == alone["absorbed"]["faces"]
    assert s["gates"]["verdict"] in ("pass", "warn") and s["gates"]["failed_elements"] == 0
    _, bodies = deck_bodies(auto["out"] / "mesh.inp", topo)
    m = placement(topo, 2)
    assert instancing.is_rigid(m) and not np.allclose(m[:, :3], np.eye(3), atol=1e-6)
    assert bodies[2].shape == bodies[1].shape and len(bodies[1]) == r["after"]["tetrahedra"]
    assert np.abs(bodies[2] - instancing.moved(bodies[1], m)).max() <= 1e-7
    assert (tet_volumes(bodies[1]) > 0).all() and (tet_volumes(bodies[2]) > 0).all()
    assert s["num_elements"] == 2 * r["after"]["tetrahedra"]


# ---- 6. never worse ----------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("part", ["G03", "I01", "step", "pair", "pair_tied", "C04", "C01"])
def test_6_never_worse(runs, part):
    off, auto = runs[(part, "off")]["summary"]["gates"], runs[(part, "auto")]["summary"]["gates"]
    r = report_of(runs[(part, "auto")])
    # as worded in decision D4 of the Wave D plan (PR-D7): failing never higher, failing plus warned never higher except
    # where the finer re-mesh takes the mesh from FAIL to not FAIL, verdict never worse
    counts = lambda g: {"failed": g["failed_elements"], "warned": g["warned_elements"], "verdict": g["verdict"]}  # noqa: E731
    graded = RR.never_worse(counts(off), counts(auto), r)
    assert graded["ok"], graded
    assert graded["remesh_exception"] or auto["failed_elements"] + auto["warned_elements"] <= off["failed_elements"] + off["warned_elements"]
    assert r["after"]["failing"] <= r["before"]["failing"]
    assert all(o["failing_after"] <= o["failing_before"] for o in r["operators"] if o["kept"])


def test_6_the_loop_counts_warnings_by_the_gates_own_limits():
    assert (metrics.GATE_EDGE_RATIO_WARN, metrics.GATE_SKEWNESS_WARN) == (Q.ASPECT_WARN, Q.SKEWNESS_WARN)
    assert (metrics.GATE_ANGLE_MIN, metrics.GATE_ANGLE_MAX) == Q.ANGLE_LIMITS[True]
    regular = np.array([[1.0, 1, 1], [1, -1, -1], [-1, 1, -1], [-1, -1, 1]])
    tet = np.array([[0, 1, 2, 3]])
    assert metrics.tet_skewness(regular, tet)[0] == pytest.approx(0.0, abs=1e-12)
    assert np.allclose(metrics.tet_dihedral_angles(regular, tet), np.degrees(np.arccos(1 / 3)))
    assert not metrics.tet_gate_warned(regular, tet)[0]
    needle = regular * np.array([1.0, 1.0, 12.0])                    # edge ratio above 10
    flat = regular * np.array([1.0, 1.0, 0.02])                      # dihedral angles near 0 and 180 degrees, skewness near 1
    assert metrics.tet_gate_warned(needle, tet)[0] and metrics.tet_gate_warned(flat, tet)[0]
    assert metrics.tet_flagged(flat * np.array([1.0, 1.0, 1e-3]), tet, Q.SICN_FAIL)[0]


def test_6_a_part_without_a_failing_element_is_bit_for_bit_unchanged(runs):
    off, auto = runs[("A01", "off")], runs[("A01", "auto")]
    r = report_of(auto)
    assert r["status"] == "clean" and not r["changed"] and r["operators"] == [] and "written" not in r
    for name in ("mesh.inp", "mesh.msh", "mesh.m0b"):
        assert sha(off, name) == sha(auto, name), name


# ---- 7. the contract -----------------------------------------------------------------------------------------------------------
def test_7_a_target_of_0p05_is_reached_or_the_report_lists_what_is_left(runs):
    r, base = report_of(runs[("G03", "target")]), report_of(runs[("G03", "auto")])
    assert r["contract"]["min_sicn"] == 0.05 and r["before"]["failing"] >= base["before"]["failing"]
    assert r["after"]["failing"] < r["before"]["failing"]
    if r["status"] == "repaired":
        assert r["after"]["failing"] == 0 and r["after"]["min_sicn"] > 0.05
    else:
        assert r["status"] == "improved" and sum(r["after"]["by_cause"].values()) == r["after"]["failing"] > 0
        assert f"{r['after']['failing']:,} are left (" in r["message"]
    assert runs[("G03", "target")]["summary"]["gates"]["failed_elements"] == 0


def test_7_allowed_deviation_zero_makes_no_collapse_and_says_so(runs):
    run = runs[("G03", "no_deviation")]
    r = report_of(run)
    assert r["contract"]["max_move_size_fraction"] == 0.0 and r["largest_node_move"] == 0.0
    assert "collapse" not in kept(r) and "snap" not in kept(r)
    row = next(o for o in r["operators"] if o["name"] == "collapse")
    assert not row["kept"] and "allows no deviation" in row["note"]
    assert r["absorbed"]["faces"] == [] and r["after"]["failing"] > 0
    with pytest.raises(ValueError):
        RepairSpec(max_move_size_fraction=-0.1)


def test_7_the_element_cap_is_never_exceeded(runs):
    free, capped = report_of(runs[("C04", "auto")]), runs[("C04", "cap")]
    r, cap = report_of(capped), capped["cap"]
    assert free["after"]["tetrahedra"] > cap == r["before"]["tetrahedra"] + 20          # without the cap the same job grows past it
    assert r["contract"]["max_elements"] == cap and r["after"]["tetrahedra"] <= cap
    assert capped["summary"]["num_elements"] == r["after"]["tetrahedra"]
    row = next(o for o in r["operators"] if o["name"] == "mmg")
    assert not row["kept"] and "over the element cap of the contract" in row["note"]


def test_7_the_last_operator_is_kept_only_by_its_rule():
    """One re-mesh with a finer local size: fewer targets, inside the cap, and no more flagged elements than before
    unless it takes the mesh from failing the gate to not failing it (warnings may be traded for the verdict FAIL,
    for nothing else)."""
    keep = repair_stage.keep_remesh
    more = "it has more elements with a quality warning"
    assert keep(41, 0, (41, 0), (241, 529), 67_000, None) == (True, "")               # the blower of the pilot suite: FAIL to WARN
    assert keep(12, 8, (12, 8), (12, 19), 19_752, None) == (False, more)              # the pair below: fewer, still FAIL
    assert keep(12, 8, (12, 8), (12, 12), 19_752, None) == (True, "")
    assert keep(5, 2, (0, 0), (0, 10), 9_000, None) == (False, more)                  # a stricter contract on a part that passes
    assert keep(5, 2, (0, 0), (10, 10), 9_000, None) == (True, "")
    assert keep(12, 12, (12, 0), (12, 12), 100, None) == (False, "") and keep(12, None, (12, 0), (12, 12), 100, None) == (False, "")
    assert keep(12, 0, (12, 0), (12, 0), 101, 100) == (False, "it is over the element cap of the contract")


def test_7_a_refused_re_mesh_puts_the_model_back_exactly(runs):
    """The pair's 12 elements on the shared face: the finer mesh has fewer of them but more flagged elements and still
    fails, so it is refused, the report says why, and the deck is the deck of the job that never tried it."""
    tried, local = runs[("pair", "remesh")], runs[("pair", "auto")]
    r = report_of(tried)
    row = next(o for o in r["operators"] if o["name"] == "local_size")
    assert not row["kept"] and "more elements with a quality warning" in row["note"] and "the mesh was put back" in row["note"]
    assert r["status"] == "improved" and r["after"] == report_of(local)["after"] and r["left"] == report_of(local)["left"]
    assert (tried["out"] / "mesh.inp").read_bytes() == (local["out"] / "mesh.inp").read_bytes()


# ---- 8. MMG on an interior sliver ---------------------------------------------------------------------------------------------
def test_8_a_planted_interior_sliver_is_removed_and_the_surface_is_bit_for_bit(tmp_path):
    init_gmsh(1, 0)
    try:
        gmsh.model.occ.addBox(0, 0, 0, 10, 10, 10)
        gmsh.model.occ.synchronize()
        gmsh.option.setNumber("Mesh.MeshSizeMax", 1.2)
        gmsh.option.setNumber("Mesh.MeshSizeMin", 1.2)
        gmsh.model.mesh.generate(3)
        before = repair_stage.read(None)
        mesh = before.mesh
        on_skin = mesh.boundary_nodes()
        # an element deep inside: one node is put a hair above the middle of the opposite face
        centre = mesh.xyz[mesh.tets].mean(axis=1)
        deep = np.nonzero(~on_skin[mesh.tets].any(axis=1) & (np.abs(centre - 5.0).max(axis=1) < 2.0))[0]
        planted = None
        for e in deep.tolist():
            t = mesh.tets[e]
            a, b, c = mesh.xyz[t[1:]]
            normal = np.cross(b - a, c - a)
            side = np.sign((mesh.xyz[t[0]] - a) @ normal)
            xyz = mesh.xyz.copy()
            xyz[t[0]] = (a + b + c) / 3 + side * 1e-4 * np.linalg.norm(b - a) * normal / np.linalg.norm(normal)
            around = np.nonzero((mesh.tets == t[0]).any(axis=1))[0]
            q = metrics.tet_sicn(xyz, mesh.tets[around])
            if q.min() > 0 and (q <= Q.SICN_FAIL).sum() >= 1 and (metrics.tet_volume(xyz, mesh.tets[around]) > 0).all():
                planted = (int(before.node_tags[t[0]]), xyz[t[0]])
                break
        assert planted is not None
        gmsh.model.mesh.setNode(planted[0], planted[1].tolist(), [])
        skin = lambda: (gmsh.model.mesh.getNodes(2, -1, includeBoundary=True), [gmsh.model.mesh.getElements(2, f) for _, f in gmsh.model.getEntities(2)])
        nodes_0, tris_0 = skin()
        r = RR.validate(repair_stage.run("auto", RepairSpec(), scratch=str(tmp_path)))
        assert r["status"] == "repaired" and r["before"]["failing"] >= 1 and r["after"]["failing"] == 0
        assert r["before"]["by_cause"]["interior"] == r["before"]["failing"]
        assert kept(r) == {"mmg": 1} and r["largest_node_move"] == 0.0 and r["absorbed"]["faces"] == []
        assert abs(r["volume_after"] - 1000.0) < 1e-9 * 1000.0
        nodes_1, tris_1 = skin()
        assert np.array_equal(nodes_0[0], nodes_1[0]) and np.array_equal(nodes_0[1], nodes_1[1])       # tags and coordinates
        for (t0, g0, n0), (t1, g1, n1) in zip(tris_0, tris_1):
            assert all(np.array_equal(x, y) for x, y in zip(g0, g1)) and all(np.array_equal(x, y) for x, y in zip(n0, n1))
        # the model holds a valid mesh: gmsh's own measure of every tetrahedron is above the fail line
        tags = gmsh.model.mesh.getElementsByType(4)[0]
        assert np.asarray(gmsh.model.mesh.getElementQualities(tags, "minSICN")).min() > Q.SICN_FAIL
        assert len(tags) == r["after"]["tetrahedra"] and r["written"]["nodes_added"] >= 0
    finally:
        gmsh.finalize()
        repair_stage.run("off", RepairSpec())      # the stage ran in this process: leave it as a new job finds it


# ---- 9. CalculiX ----------------------------------------------------------------------------------------------------------------
def test_9_the_bar_with_a_planted_step_repaired_matches_beam_theory(runs, tmp_path):
    off, auto = runs[("step", "off")], runs[("step", "auto")]
    r = report_of(auto)
    assert off["summary"]["gates"]["verdict"] == "fail" and auto["summary"]["gates"]["verdict"] in ("pass", "warn")
    assert r["status"] == "repaired" and r["largest_node_move"] <= 0.0100001 and auto["summary"]["element_counts"] == {"C3D10": auto["summary"]["num_elements"]}
    ccx_check = oracles()[0]
    if not ccx_check.find_ccx():
        pytest.skip("CalculiX (ccx) is not installed")
    rep = ccx_check.run({"inp": str(auto["out"] / "mesh.inp"), "workdir": str(tmp_path / "ccx"), "timeout_s": 120,
                         "fixed": {"plane": {"point": [0, 0, 0], "normal": [1, 0, 0], "tol": 1e-6}},
                         "load": {"on": {"plane": {"point": [200, 0, 0], "normal": [1, 0, 0], "tol": 1e-6}}, "force": [0, 0, -1000]},
                         "analytic": {"kind": "cantilever", "length": 200, "width": 20, "height": 20, "axis": 2},
                         "expect": {"tip_rel": 0.015}})
    assert rep.status == "pass", rep.to_json()
    assert abs(rep.extra["cantilever"]["ratio"] - 1.0) <= 0.015, rep.extra["cantilever"]


def test_9_the_repaired_g03_deck_is_valid_and_solves(runs, tmp_path):
    auto = runs[("G03", "auto")]
    ccx_check, _, _, inp_validate = oracles()
    truth = next(g for g in json.loads((CORPUS / "manifest.json").read_text())["geometries"] if g["id"] == "G03")["truth"]
    rep = inp_validate.validate({"inp": str(auto["out"] / "mesh.inp"), "summary": auto["summary"],
                                 "expect": {"order": 2, "volume": truth["volume"]}})
    status = {c["name"]: c["status"] for c in rep.checks}
    assert "fail" not in status.values() and status["winding_positive_jacobian"] == status["mesh_volume_vs_truth"] == "pass"
    if not ccx_check.find_ccx():
        pytest.skip("CalculiX (ccx) is not installed")
    linear = runs[("G03", "linear")]
    assert report_of(linear)["status"] == "repaired" and linear["summary"]["element_counts"] == {"C3D4": linear["summary"]["num_elements"]}
    for key in ("tetrahedra", "failing"):                                    # the same repaired mesh, kept linear
        assert report_of(linear)["after"][key] == report_of(auto)["after"][key]
    rep = ccx_check.run({"inp": str(linear["out"] / "mesh.inp"), "workdir": str(tmp_path / "ccx"), "timeout_s": 120,
                         "fixed": {"plane": {"point": [0, 0, 0], "normal": [0, 1, 0], "tol": 1e-6}},
                         "load": {"on": {"plane": {"point": [0, 15, 0], "normal": [0, 1, 0], "tol": 1e-6}}, "force": [0, 0, 100]}})
    assert rep.status == "pass", rep.to_json()


# ---- 10. the recipe step ---------------------------------------------------------------------------------------------------------
def test_10_the_repair_step_is_recorded_with_its_outcome_and_replayed_on_e04(runs):
    f = runs["service"]
    assert [s for s in f["before_any_mesh"] if s["kind"] == "repair"] == []          # default settings, no mesh: nothing to say
    (step,) = [s for s in R.parse_recipe(f["set"]).steps if s.kind == "repair"]
    assert step.mode == "auto" and step.contract.min_sicn == 0.3 and not step.contract.local_remesh and step.outcome is None
    for key, mesh in (("recipe_v1", "v1"), ("recipe_v2", "v2")):
        recipe = R.parse_recipe(f[key])                                              # the document validates
        (step,) = [s for s in recipe.steps if s.kind == "repair"]
        report = RR.validate(f[mesh]["repair"])
        assert step.enabled and step.mode == "auto" and step.contract == RepairSpec(min_sicn=0.3, local_remesh=False)
        out = step.outcome
        assert out is not None and out.message == report["message"]
        assert out.status == {"repaired": "applied", "improved": "partly_applied", "unchanged": "failed", "clean": "skipped"}[report["status"]]
        assert out.numbers["failing_before"] == report["before"]["failing"] and out.numbers["failing_after"] == report["after"]["failing"]
        assert out.numbers["largest_node_move"] == report["largest_node_move"] and out.numbers["volume_after"] == report["volume_after"]
        assert R.parse_recipe(R.dump_recipe(recipe)) == recipe
    # the contract came through the replacement of the geometry, and the replay repaired to it
    assert f["settings_v2"]["global_settings"]["repair_contract"]["min_sicn"] == 0.3
    assert f["v2"]["repair"]["contract"]["min_sicn"] == 0.3 and f["v2"]["repair"]["mode"] == "auto"
    assert f["v2"]["repair"]["after"]["failing"] <= f["v2"]["repair"]["before"]["failing"]
    # the outcome's statuses for every report status
    assert R.repair_outcome({"status": "off"}).status == "skipped" and R.repair_outcome({"status": "unchanged"}).status == "failed"
