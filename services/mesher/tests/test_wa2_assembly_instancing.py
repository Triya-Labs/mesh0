"""Wave A, PR-A2: STEP assembly reader and instanced import of large assemblies.

The eight tests of docs/qa-audit/WAVE_A_PLAN.md section 5 (PR-A2), on corpus part G01 (a plate, one bolt placed 12
times by the file, four identical blocks written as four solids, a bracket and its mirror image, named and coloured
faces), each proving its claim with an invariant or against the closed-form truth of the corpus manifest:
  1. G01: the 12 bolts are one prototype with 12 instances, the 4 blocks are one prototype, the mirrored pair is two.
  2. Placing every instance reproduces the gmsh-path model: volume and centroid of every body within 1e-9.
  3. Total volume, area and inertia of G01 equal the gmsh path (and the closed-form truth).
  4. Product names, colours and face names arrive in the topology report; NS_ face names become selections.
  5. Display buffers: triangle count = sum over the instances; every vertex lies on the CAD face it claims.
  6. "Geometry ready" does not wait for the interface checks; their result arrives afterwards and equals the result
     of gmsh's large-assembly import on C01 to C05.
  7. A near-copy (one hole moved by 0.05 mm) is not reported as an instance.
  8. (UI lane, server: tests/agentic/suites/ui/instances.test.ts) the outline groups the instances of G01.
Then what the design rests on: the report describes exactly the model a mesh job loads (entity for entity), the
prepared geometry is verified on every load and refused when it does not match, the heal step the instanced path
leaves out changes nothing, units scale, and the service publishes the geometry at "ready".
OCP is imported only inside test functions, through the kernel package, as the product does.
"""
from __future__ import annotations

import json
import math
import subprocess
import sys
import threading
import time
from pathlib import Path

import gmsh
import numpy as np
import pytest

from mesh0_mesher.models import HealingSettings, Job
from mesh0_mesher.worker import instanced
from mesh0_mesher.worker.binary import unpack
from mesh0_mesher.worker.geometry_io import _heal, init_gmsh, load_geometry
from mesh0_mesher.worker.geometry_worker import cad_named_selections, gmsh_rows
from test_pipeline import result_of, run_worker

ROOT = Path(__file__).resolve().parents[1]
CORPUS = ROOT.parents[1] / "tests" / "corpus"
G01 = CORPUS / "G" / "G01_instanced_assembly.step"
C_PARTS = sorted((CORPUS / "C").glob("C0[1-5]_*.step"))
RTOL = 1e-9
ON = {"large_assembly": "on"}                      # the instanced path (G01 is far below the automatic thresholds)
ON_GMSH = {"large_assembly": "on", "kernel": "gmsh"}  # gmsh's own large-assembly import: the path it replaces

pytestmark = pytest.mark.skipif(not G01.exists(), reason="QA corpus not present")


def geometry(base: Path, path: Path, healing: dict, name: str) -> tuple[dict, list[dict], Path]:
    """One geometry job. Its stdout must be JSON lines only: neither OpenCASCADE nor a forked helper may write there."""
    job, out = base / name, base / name / "out"
    job.mkdir(parents=True, exist_ok=True)
    (job / "input.json").write_text(json.dumps({"source_path": str(path), "filename": path.name, "healing": healing,
                                                "out_dir": str(out), "threads": 2}))
    p = subprocess.run([sys.executable, "-m", "mesh0_mesher.worker.geometry_worker", str(job)], cwd=ROOT, capture_output=True, text=True)
    lines = [line for line in p.stdout.splitlines() if line.strip()]
    assert p.returncode == 0 and all(line.startswith("{") for line in lines), (p.stdout[-800:], p.stderr[-800:])
    return json.loads((out / "topology.json").read_text()), [json.loads(line) for line in lines], out


def deck_volume(path: Path) -> float:
    """Sum of the linear tet volumes of a CalculiX deck."""
    nodes, volume, section = {}, 0.0, None
    for line in path.read_text().splitlines():
        if line.startswith("*"):
            section = "node" if line.upper().startswith("*NODE") else ("tet" if "TYPE=C3D4" in line.upper() else None)
            continue
        vals = [v for v in line.split(",") if v.strip()]
        if section == "node":
            nodes[int(vals[0])] = np.array([float(v) for v in vals[1:4]])
        elif section == "tet":
            a, b, c, d = (nodes[int(v)] for v in vals[1:5])
            volume += abs(float(np.dot(np.cross(b - a, c - a), d - a))) / 6.0
    return volume


def rel(a: float, b: float) -> float:
    return abs(a - b) / max(abs(a), abs(b), 1e-300)


@pytest.fixture(scope="module")
def truth() -> dict:
    manifest = json.loads((CORPUS / "manifest.json").read_text())
    return next(g for g in manifest["geometries"] if g["id"] == "G01")


@pytest.fixture(scope="module")
def g01(tmp_path_factory) -> dict:
    base = tmp_path_factory.mktemp("g01")
    topo, ev, out = geometry(base, G01, ON, "instanced")
    ref, _, _ = geometry(base, G01, ON_GMSH, "gmsh")
    return {"topo": topo, "events": ev, "out": out, "gmsh": ref, "base": base}


@pytest.fixture
def gm():
    init_gmsh(1, 0)
    try:
        yield gmsh
    finally:
        gmsh.finalize()


def body_at(topo: dict, locator: dict) -> dict:
    """The body of the report whose box holds the locator point and whose centroid is nearest to it."""
    p = locator["point"]
    inside = [b for b in topo["bodies"] if all(b["bbox"][k] - 1e-9 <= p[k] <= b["bbox"][k + 3] + 1e-9 for k in range(3))]
    return min(inside, key=lambda b: math.dist(b["centroid"], p))


def face_at(topo: dict, locator: dict) -> dict:
    """The planar face whose centre of mass is the locator point (the G01 face locators are face centres)."""
    return min(topo["faces"], key=lambda f: math.dist(f["centroid"], locator["point"]))


def total_inertia(topo: dict) -> np.ndarray:
    """Inertia of all bodies about the model's centre of mass (parallel-axis theorem on the report's rows)."""
    vol = sum(b["volume"] for b in topo["bodies"])
    c = sum(np.array(b["centroid"]) * b["volume"] for b in topo["bodies"]) / vol
    out = np.zeros((3, 3))
    for b in topo["bodies"]:
        d = np.array(b["centroid"]) - c
        out += np.array(b["inertia"]).reshape(3, 3) + b["volume"] * (d @ d * np.eye(3) - np.outer(d, d))
    return out


# ---- 1. families ----------------------------------------------------------------------------------------------------
def test_1_g01_families(g01, truth):
    topo, want = g01["topo"], truth["truth"]["instancing"]
    assert topo["kernel"]["path"] == "ocp" and topo["kernel"]["instanced"] is True
    inst = topo["instancing"]
    assert inst["bodies"] == 19 and inst["prototypes"] == want["prototypes"] == 5
    assert {(f["name"], f["count"]) for f in inst["families"]} == {(f["name"], f["count"]) for f in want["families"]}
    by_tag = {b["tag"]: b for b in topo["bodies"]}
    for fam in want["families"]:
        members = [body_at(topo, truth["locators"][k]) for k in fam["bodies"]]
        assert len({b["tag"] for b in members}) == fam["count"]
        assert len({b["prototype"] for b in members}) == 1, fam["name"]
        proto = by_tag[members[0]["prototype"]]
        assert proto in members and proto["instance"] == "prototype"
        kinds = sorted(b["instance"] for b in members if b is not proto)
        # the bolt is one solid the file places 12 times; the blocks are four solids found equal by shape
        assert kinds == ["file" if fam["placed_by"] == "file" else "geometric"] * (fam["count"] - 1)
        for b in members:
            m = np.array(b["transform"]).reshape(3, 4)
            r, t = m[:, :3], m[:, 3]
            assert np.allclose(r @ r.T, np.eye(3), atol=1e-12) and np.linalg.det(r) == pytest.approx(1.0, abs=1e-12)  # rigid, no mirror
            assert math.dist(r @ np.array(proto["centroid"]) + t, b["centroid"]) <= RTOL * topo["diagonal"]
            assert rel(b["volume"], proto["volume"]) <= RTOL
    # the plate and the two brackets are their own prototypes; the mirrored pair has equal volume and area and is two parts
    unique = [body_at(topo, truth["locators"][k]) for k in want["unique"]]
    assert all(b["prototype"] == b["tag"] and b["instance"] == "prototype" for b in unique)
    left, right = (body_at(topo, truth["locators"][k]) for k in want["mirrored_pair"])
    assert rel(left["volume"], right["volume"]) <= 1e-12 and rel(left["area"], right["area"]) <= 1e-12
    assert left["prototype"] != right["prototype"] and inst["candidates_rejected"] >= 1
    assert inst["file_instances"] == 11 and inst["geometric_instances"] == 3


# ---- 2 and 3. the placed instances are the gmsh-path model ----------------------------------------------------------
def test_2_every_instance_reproduces_the_gmsh_body(g01, truth):
    topo, ref = g01["topo"], g01["gmsh"]
    assert ref["kernel"]["path"] == "gmsh" and not ref.get("instancing")
    assert [len(topo[k]) for k in ("bodies", "faces", "edges", "vertices")] == [len(ref[k]) for k in ("bodies", "faces", "edges", "vertices")] == [19, 212, 486, 324]
    diag = ref["diagonal"]
    assert topo["diagonal"] == pytest.approx(diag, rel=1e-12)
    for a, b in zip(ref["bodies"], topo["bodies"]):
        assert a["tag"] == b["tag"] and a["face_tags"] == b["face_tags"] and a["edge_tags"] == b["edge_tags"]
        assert rel(a["volume"], b["volume"]) <= RTOL and rel(a["area"], b["area"]) <= RTOL
        assert math.dist(a["centroid"], b["centroid"]) <= RTOL * diag
        assert np.abs(np.array(a["inertia"]) - b["inertia"]).max() <= 1e-9 * np.abs(a["inertia"]).max()
    # and against the closed-form truth of the manifest, body by body
    for t in truth["truth"]["body_list"]:
        b = body_at(topo, t["locator"])
        assert rel(b["volume"], t["volume"]) <= 1e-9 and math.dist(b["centroid"], t["centroid"]) <= 1e-9 * diag
        assert rel(b["area"], t["area"]) <= 1e-9


def test_3_totals_equal_the_gmsh_path_and_the_truth(g01, truth):
    topo, ref, t = g01["topo"], g01["gmsh"], truth["truth"]
    assert rel(topo["stats"]["volume"], ref["stats"]["volume"]) <= RTOL and rel(topo["stats"]["area"], ref["stats"]["area"]) <= RTOL
    i_new, i_ref = total_inertia(topo), total_inertia(ref)
    assert np.abs(i_new - i_ref).max() <= RTOL * np.abs(i_ref).max()
    assert rel(topo["stats"]["volume"], t["volume"]) <= 1e-9 and rel(topo["stats"]["area"], t["area"]) <= 1e-9
    assert np.abs(i_new - np.array(t["inertia_unit_density"])).max() <= 1e-9 * np.abs(i_new).max()
    # the default import (gmsh importer, conformal) sees the same model: nothing touches in G01
    default, _, _ = geometry(g01["base"], G01, {}, "default")
    assert default["kernel"]["path"] == "gmsh" and not default["stats"]["large_assembly"]
    assert rel(default["stats"]["volume"], topo["stats"]["volume"]) <= RTOL and rel(default["stats"]["area"], topo["stats"]["area"]) <= RTOL


# ---- 4. names, colours, face names ----------------------------------------------------------------------------------
def check_labels(topo: dict, truth: dict) -> None:
    want, loc, diag = truth["truth"]["instancing"], truth["locators"], topo["diagonal"]
    for t in truth["truth"]["body_list"]:
        name = body_at(topo, t["locator"])["name"]
        assert name == t["name"] or (name.startswith(t["name"] + " (") and name.endswith(")")), (name, t["name"])  # copies get " (2)", ...
    for key, color in want["body_colors"].items():
        assert body_at(topo, loc[key])["color"] == pytest.approx(color, abs=1e-4)
    named = {}
    for f in topo["faces"]:
        if f.get("name"):
            named.setdefault(f["name"], []).append(f)
    assert set(named) == {n["name"] for n in want["face_names"]}
    for n in want["face_names"]:
        got = sorted(f["tag"] for f in named[n["name"]])
        hit = sorted(face_at(topo, loc[k])["tag"] for k in n["faces"])
        assert got == hit, n["name"]                      # the name sits on the face the file put it on, on every copy
        for k in n["faces"]:
            assert math.dist(face_at(topo, loc[k])["centroid"], loc[k]["point"]) <= 1e-9 * diag
    for c in want["face_colors"]:
        for k in c["faces"]:
            assert face_at(topo, loc[k])["color"] == pytest.approx(c["color"], abs=1e-4)
    selections = {s["name"]: s for s in topo["cad_named_selections"]}
    assert {(s["name"], s["dim"], len(s["tags"])) for s in selections.values()} == {(s["name"], s["dim"], s["count"]) for s in want["named_selections"]}
    for n in want["face_names"]:
        if n["name"].startswith("NS_"):
            assert sorted(selections[n["name"][3:]]["tags"]) == sorted(f["tag"] for f in named[n["name"]])


def test_4_names_colours_and_face_names_reach_the_report(g01, truth):
    check_labels(g01["topo"], truth)
    assert sum(1 for f in g01["topo"]["faces"] if f.get("name") == "NS_bolt_tips") == 12
    # the kernel path without instancing (healing.kernel "ocp", default import: healed, fragmented, renumbered by
    # gmsh) carries the same labels, matched to the final bodies and faces by size and centre
    plain, _, _ = geometry(g01["base"], G01, {"kernel": "ocp"}, "plain")
    assert plain["kernel"]["path"] == "ocp" and plain["kernel"]["instanced"] is False and not plain.get("instancing")
    assert plain["kernel"]["labelled"] == {"bodies": 19, "bodies_in_file": 19, "faces": 18, "faces_labelled_in_file": 18}
    check_labels(plain, truth)


def test_4b_face_and_body_selections_do_not_collide():
    bodies = [{"tag": 1, "name": "NS_fixed"}, {"tag": 2, "name": "Pin"}]
    faces = [{"tag": 7, "name": "NS_fixed"}, {"tag": 8, "name": "NS_load"}, {"tag": 9, "name": "NS_load"}, {"tag": 10, "name": "datum"}, {"tag": 11}]
    assert cad_named_selections(bodies, faces) == [{"name": "fixed", "dim": 3, "tags": [1]}, {"name": "fixed (faces)", "dim": 2, "tags": [7]},
                                                   {"name": "load", "dim": 2, "tags": [8, 9]}]
    assert cad_named_selections(bodies) == [{"name": "fixed", "dim": 3, "tags": [1]}]


# ---- 5. display buffers ---------------------------------------------------------------------------------------------
def test_5_display_buffers_are_the_prototypes_placed_per_instance(g01):
    from mesh0_mesher.geometry_kernel import shapes, tessellate

    topo, out = g01["topo"], g01["out"]
    buf, meta = unpack((out / "tess.m0b").read_bytes())
    assert meta["kind"] == "tessellation" and meta["engine"] == "BRepMesh"
    tris = {r["tag"]: r["count"] // 3 for r in meta["faces"]}
    assert set(tris) == {f["tag"] for f in topo["faces"]}                         # every face of every instance is drawn
    per_body = {b["tag"]: sum(tris[f] for f in b["face_tags"]) for b in topo["bodies"]}
    protos = sorted({b["prototype"] for b in topo["bodies"]})
    # triangle count = sum over the instances of their prototype's triangles (and the prototypes were meshed once)
    assert meta["triangles"] == len(buf["indices"]) // 3 == sum(per_body[b["prototype"]] for b in topo["bodies"])
    assert meta["prototype_triangles"] == sum(per_body[p] for p in protos) < meta["triangles"]
    assert all(per_body[b["tag"]] == per_body[b["prototype"]] for b in topo["bodies"])
    # every vertex of an instance lies on the CAD face it claims, within the tessellation deflection
    solids = shapes.subshapes(shapes.read_brep(str(out / "prepared.brep")), "body")
    deflection = meta["settings"]["linear"]
    assert 0 < deflection <= 3e-4 * topo["diagonal"]
    face_id, pos = buf["faceId"], buf["positions"].astype(float)
    worst = 0.0
    for b in topo["bodies"]:
        first = b["face_tags"][0]
        for f in b["face_tags"]:
            pts = pos[face_id == f]
            assert len(pts) >= 3
            worst = max(worst, float(np.max(tessellate.distance_to_face(solids[b["tag"] - 1], f - first + 1, pts[::3]))))
    assert worst <= deflection, worst
    # a copy's triangles are its prototype's, moved by its transform (same indices, positions within float32 rounding)
    by_tag = {b["tag"]: b for b in topo["bodies"]}
    copy = next(b for b in topo["bodies"] if b["instance"] == "file" and not np.allclose(np.array(b["transform"]).reshape(3, 4)[:, :3], np.eye(3)))
    proto = by_tag[copy["prototype"]]
    m = np.array(copy["transform"]).reshape(3, 4)
    for fc, fp in zip(copy["face_tags"], proto["face_tags"]):
        assert np.allclose(pos[face_id == fc], pos[face_id == fp] @ m[:, :3].T + m[:, 3], atol=1e-4)
    assert len(buf["vertexTag"]) == len(topo["vertices"]) and {r["tag"] for r in meta["edges"]} <= {e["tag"] for e in topo["edges"]}


# ---- 6. interface checks follow "geometry ready" --------------------------------------------------------------------
def interface_rows(topo: dict) -> list[tuple]:
    return [(i["id"], i["kind"], i["body_a"], i["body_b"], tuple(i["face_tags"]), tuple(i.get("faces_a", [])), tuple(i.get("faces_b", [])),
             tuple(i.get("overlap_bodies", []))) for i in topo["interfaces"]]


@pytest.mark.parametrize("part", C_PARTS, ids=lambda p: p.name[:3])
def test_6_geometry_ready_does_not_wait_for_the_interface_checks(tmp_path, part):
    topo, ev, _ = geometry(tmp_path, part, ON, "instanced")
    kinds = [e["event"] for e in ev]
    ready = next(e for e in ev if e["event"] == "ready")
    at = ev.index(ready)
    # at "geometry ready" no interface stage has run, and the report says the checks are still running
    assert ready["interface_status"] == "checking" and ready["stats"]["interfaces"] == 0
    assert not {"interface_import", "interfaces", "interface_faces", "kernel_check"} & set(ready["stage_seconds"])
    assert not any(e["event"] == "log" and e["text"].startswith("Stage interface") for e in ev[:at])
    assert any(e["event"] == "log" and e["text"].startswith("Stage interfaces:") for e in ev[at:])
    assert kinds.index("result") > at
    res = result_of(ev)
    assert res["seconds"] == ready["seconds"] <= res["seconds_total"] and res["interface_seconds"] > 0   # "seconds" = time to geometry ready
    assert {"interface_import", "interfaces", "interface_faces"} <= set(res["stage_seconds"])
    assert topo["interface_status"] == "done" and res["interface_status"] == "done"
    # the result that arrives afterwards is the one gmsh's large-assembly import gives today
    ref, _, _ = geometry(tmp_path, part, ON_GMSH, "gmsh")
    assert ref.get("interface_status") is None and ref["kernel"]["path"] == "gmsh"
    assert interface_rows(topo) == interface_rows(ref)
    assert len(topo["interfaces"]) + len(topo["gaps"]) > 0, "C01 to C05 all hold an interface or a gap"
    for a, b in zip(topo["interfaces"], ref["interfaces"]):
        assert a["area"] == pytest.approx(b["area"], rel=1e-9, abs=1e-12) and a["volume"] == pytest.approx(b["volume"], rel=1e-9, abs=1e-12)
    assert [(g["body_a"], g["body_b"]) for g in topo["gaps"]] == [(g["body_a"], g["body_b"]) for g in ref["gaps"]]
    for a, b in zip(topo["gaps"], ref["gaps"]):
        assert a["distance"] == pytest.approx(b["distance"], rel=1e-9, abs=1e-12)
    for k in ("interfaces", "overlaps", "gaps"):
        assert topo["stats"][k] == ref["stats"][k]


def test_6b_job_manager_publishes_at_ready_before_the_job_ends(tmp_path, monkeypatch):
    """jobs.py: a worker's "ready" event calls on_ready while the job is still running; on_done follows at the end."""
    from mesh0_mesher.jobs import JobManager

    worker = tmp_path / "fake_ready_worker.py"
    worker.write_text(
        "import json, os, sys, time\n"
        "def emit(**ev):\n    sys.stdout.write(json.dumps(ev) + '\\n'); sys.stdout.flush()\n"
        "emit(event='ready', stats={'bodies': 2}, seconds=1.5, interface_status='checking')\n"
        "emit(event='progress', progress=90, phase='interfaces', message='Geometry ready; checking interfaces')\n"
        "go = os.path.join(sys.argv[1], 'go')\n"
        "while not os.path.exists(go):\n    time.sleep(0.02)\n"
        "emit(event='result', stats={'bodies': 2, 'interfaces': 1}, seconds=1.5, interface_status='done')\n")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    manager = JobManager()
    job = manager.create(Job(project_id="proj_abcdef", kind="geometry"))
    seen: dict[str, dict] = {}
    at_ready, at_done = threading.Event(), threading.Event()

    def on_ready(j: Job) -> None:
        seen["ready"] = {"status": manager.get(job.id).status, "result": dict(j.result or {})}
        at_ready.set()

    def on_done(j: Job) -> None:
        seen["done"] = {"status": j.status, "result": dict(j.result or {})}
        at_done.set()

    manager.start(job, "fake_ready_worker", tmp_path / "job", {}, on_done, on_ready=on_ready)
    assert at_ready.wait(20)
    assert seen["ready"]["status"] == "running" and seen["ready"]["result"]["interface_status"] == "checking"
    deadline = time.time() + 10
    while not (job.result or {}).get("geometry_ready") and time.time() < deadline:
        time.sleep(0.02)
    assert job.status == "running" and job.result["geometry_ready"] is True and "done" not in seen
    (tmp_path / "job" / "go").write_text("")
    assert at_done.wait(20)
    assert seen["done"]["status"] == "succeeded" and seen["done"]["result"]["interface_status"] == "done"
    assert "geometry_ready" not in seen["done"]["result"]


def test_6c_service_publishes_the_geometry_and_marks_unfinished_checks(tmp_path):
    """The service end to end on a forced large assembly (G01): the project's geometry, prepared files and CAD
    selections are published, a mesh job reads the prepared geometry; and a report whose checks never finished says so."""
    from fastapi.testclient import TestClient

    from mesh0_mesher import store
    from mesh0_mesher.main import app
    from mesh0_mesher.routers.projects import _interfaces_unfinished
    from test_api import wait_job

    client = TestClient(app)
    pid = client.post("/api/projects", json={"name": "wa2"}).json()["id"]
    client.put(f"/api/projects/{pid}/mesh-settings", json={"healing": ON})
    with open(G01, "rb") as fh:
        job = client.post(f"/api/projects/{pid}/geometry", files={"file": (G01.name, fh, "application/step")}).json()
    done = wait_job(job["id"])
    assert done["status"] == "succeeded", done
    assert done["result"]["interface_status"] == "done" and done["result"]["instancing"]["prototypes"] == 5
    log = [l["text"] for l in done["log"]]
    assert next(i for i, t in enumerate(log) if t.startswith("Geometry ready")) < next(i for i, t in enumerate(log) if t.startswith("Stage interfaces:"))
    project = client.get(f"/api/projects/{pid}").json()
    assert project["geometry"]["status"] == "ready"
    gdir = store.geometry_dir(pid)
    assert all((gdir / name).is_file() for name in instanced.PREPARED_FILES)
    topo = client.get(f"/api/projects/{pid}/geometry/topology").json()
    assert topo["interface_status"] == "done" and topo["instancing"]["prototypes"] == 5
    # NS_ face names of the file became the project's named selections (first import), with one face per copy
    selections = {s["name"]: s for s in project["mesh_settings"]["named_selections"]}
    assert {k: len(v["entities"]) for k, v in selections.items()} == {"fixed": 1, "bolt_tips": 12, "pad": 4}
    assert all(e["dim"] == 2 for s in selections.values() for e in s["entities"])
    # a mesh job loads the prepared geometry (no kernel, tags verified) and meshes all 19 bodies
    m = client.post(f"/api/projects/{pid}/meshes", json={"name": "t", "settings": {"healing": ON, "global_settings": {"fineness": 0.1, "element_order": 1}}}).json()
    mesh = wait_job(m["id"], timeout=180)
    assert mesh["status"] == "succeeded", mesh.get("error")
    assert any(l["text"].startswith("Prepared geometry in gmsh: 19 bodies") for l in mesh["log"])
    per_body = mesh["result"]["summary"]["per_body"]
    assert len(per_body) == 19 and all(b["elements"] > 0 for b in per_body)
    assert {b["name"] for b in per_body} == {b["name"] for b in topo["bodies"]}
    # measuring uses the same route: distance between the plate's two large faces is its thickness
    faces = {f.get("name"): f["tag"] for f in topo["faces"] if f.get("name") in ("NS_fixed", "datum_A")}
    d = client.post(f"/api/projects/{pid}/geometry/measure", json={"a": {"dim": 2, "tag": faces["NS_fixed"]}, "b": {"dim": 2, "tag": faces["datum_A"]}})
    assert d.status_code == 200 and d.json()["distance"] == pytest.approx(6.0, abs=1e-9)
    # a published report whose follow-on checks ended without a result is marked, not left at "checking"
    stale = tmp_path / "topology.json"
    stale.write_text(json.dumps({**topo, "interface_status": "checking", "interfaces": [], "warnings": []}))
    _interfaces_unfinished(stale, "the job was cancelled")
    marked = json.loads(stale.read_text())
    assert marked["interface_status"] == "failed" and "did not finish (the job was cancelled)" in marked["warnings"][-1]
    client.delete(f"/api/projects/{pid}")


# ---- 7. a near-copy is not an instance ------------------------------------------------------------------------------
def write_plates(path: Path) -> None:
    """Plate A (hole at 12, 10), plate B = A turned 90 degrees and moved, plate C = A moved with its hole 0.05 mm off."""
    init_gmsh(1, 0)
    try:
        gmsh.model.add("plates")
        occ = gmsh.model.occ

        def plate(dx: float, hole_x: float) -> int:
            body = occ.addBox(dx, 0, 0, 40, 30, 5)
            occ.cut([(3, body)], [(3, occ.addCylinder(dx + hole_x, 10, -1, 0, 0, 7, 3))])
            return body

        plate(0.0, 12.0)
        b = plate(0.0, 12.0)
        occ.rotate([(3, b)], 0, 0, 0, 0, 0, 1, math.pi / 2)
        occ.translate([(3, b)], 100, 0, 8)
        plate(120.0, 12.05)
        occ.synchronize()
        gmsh.write(str(path))
    finally:
        gmsh.finalize()


@pytest.fixture(scope="module")
def plates(tmp_path_factory) -> dict:
    base = tmp_path_factory.mktemp("plates")
    path = base / "plates.step"
    write_plates(path)
    topo, ev, out = geometry(base, path, ON, "instanced")
    return {"path": path, "topo": topo, "events": ev, "out": out, "base": base}


def test_7_a_near_copy_is_not_an_instance(plates):
    topo = plates["topo"]
    a, b, c = topo["bodies"]
    assert (a["instance"], b["instance"], c["instance"]) == ("prototype", "geometric", "prototype")
    assert b["prototype"] == a["tag"] and c["prototype"] == c["tag"]
    inst = topo["instancing"]
    assert inst["prototypes"] == 2 and inst["geometric_instances"] == 1 and inst["max_deviation"] <= 1e-9
    # the near-copy has the volume and area of the plate; only the proof of every face position tells them apart
    assert rel(a["volume"], c["volume"]) <= 1e-12 and rel(a["area"], c["area"]) <= 1e-12
    tol = instanced_tolerance(topo)
    assert tol < 0.05 / 50, "the position tolerance is far below the 0.05 mm the hole moved"


def instanced_tolerance(topo: dict) -> float:
    from mesh0_mesher.geometry_kernel import instancing

    extent = max(max(b["bbox"][k + 3] - b["bbox"][k] for k in range(3)) for b in topo["bodies"])
    return min(instancing.POSITION_TOL_MODEL * topo["diagonal"], instancing.POSITION_TOL_BODY * extent)


# ---- the report is the model a mesh job loads -----------------------------------------------------------------------
def test_report_rows_equal_gmsh_rows_of_the_prepared_model(g01, gm):
    """Entity for entity: load the prepared geometry the way a mesh job does and read gmsh's own rows."""
    topo, out = g01["topo"], g01["out"]
    notes = load_geometry(str(G01), HealingSettings(**ON), log=lambda *a, **k: None, route=topo["kernel"], prepared_dir=str(out))
    assert notes["kernel"]["prepared"] == "read" and notes["kernel"]["instanced"] is True
    assert notes["kernel"]["handoff"]["verified"] == ["body", "face"]
    assert max(notes["kernel"]["handoff"]["max_error"].values()) <= instanced.VERIFY_RTOL
    rows, diag = gmsh_rows(notes), topo["diagonal"]
    for kind, size in (("bodies", "volume"), ("faces", "area"), ("edges", "length"), ("vertices", None)):
        assert len(rows[kind]) == len(topo[kind])
        for a, b in zip(rows[kind], topo[kind]):
            assert a["tag"] == b["tag"]
            for key in ("face_tags", "edge_tags", "body_tags", "type"):
                if key in a:
                    assert a[key] == b[key], (kind, a["tag"], key)
            if "vertex_tags" in a:
                assert sorted(a["vertex_tags"]) == sorted(b["vertex_tags"])
            if size:
                assert a[size] == pytest.approx(b[size], rel=1e-9, abs=1e-12), (kind, a["tag"])
                assert math.dist(a["centroid"], b["centroid"]) <= 1e-9 * diag
                assert np.abs(np.array(a["bbox"]) - b["bbox"]).max() <= 1e-6 * diag, (kind, a["tag"])
            else:
                assert math.dist(a["xyz"], b["xyz"]) <= 1e-9 * diag
    for a, b in zip(rows["bodies"], topo["bodies"]):
        assert np.abs(np.array(a["inertia"]) - b["inertia"]).max() <= 1e-9 * np.abs(a["inertia"]).max()


def test_prepared_geometry_is_rebuilt_or_refused_never_trusted(g01, tmp_path, gm):
    topo, out = g01["topo"], g01["out"]
    quiet = lambda *a, **k: None  # noqa: E731
    key = instanced.prepared_key(str(G01), 1.0)
    assert instanced.read_prepared(str(out), key) is not None
    assert instanced.read_prepared(str(out), instanced.prepared_key(str(G01), 25.4)) is None      # built at another scale
    assert instanced.read_prepared(str(tmp_path / "nowhere"), key) is None
    # without prepared files the kernel rebuilds the same model from the source file (and writes them)
    notes = load_geometry(str(G01), HealingSettings(**ON), log=quiet, route=topo["kernel"], prepared_dir=str(tmp_path / "rebuilt"))
    assert notes["kernel"]["prepared"] == "rebuilt" and (tmp_path / "rebuilt" / "prepared.brep").is_file()
    again = gmsh_rows(notes)
    assert [(b["tag"], b["face_tags"]) for b in again["bodies"]] == [(b["tag"], b["face_tags"]) for b in topo["bodies"]]
    assert max(rel(a["volume"], b["volume"]) for a, b in zip(again["bodies"], topo["bodies"])) <= RTOL
    # a prepared file that does not describe the BREP beside it is refused: nothing runs on an unproven tag map
    gmsh.clear()
    with np.load(out / "prepared.npz") as z:
        expected = {k: z[k].copy() for k in z.files}
    plate_bottom, bolt_tip = (next(f["tag"] for f in topo["faces"] if f.get("name") == n) for n in ("NS_fixed", "NS_bolt_tips"))
    for k in ("face_area", "face_centroid"):
        expected[k][[plate_bottom - 1, bolt_tip - 1]] = expected[k][[bolt_tip - 1, plate_bottom - 1]]   # two faces swapped
    with pytest.raises(instanced.HandoffMismatch, match="is not face"):
        instanced.import_prepared(str(out / "prepared.brep"), expected)
    gmsh.clear()
    expected["counts"] = expected["counts"] + np.array([0, 1, 0, 0])
    with pytest.raises(instanced.HandoffMismatch, match="dimension 2"):
        instanced.import_prepared(str(out / "prepared.brep"), expected)


def test_the_heal_the_instanced_path_leaves_out_changes_nothing(tmp_path, gm):
    """gmsh's large-assembly import runs one ShapeFix pass with the small-feature fixes off; the instanced path does
    not. That pass leaves the model byte for byte as imported (G01, and a model with a sphere's pole edges)."""
    for k, path in enumerate([G01, CORPUS / "A" / "A03_sphere_r50.step", CORPUS / "C" / "C01_stack_touching.step"]):
        gmsh.clear()
        gmsh.model.occ.importShapes(str(path))
        before, after = tmp_path / f"before{k}.brep", tmp_path / f"after{k}.brep"
        gmsh.model.occ.synchronize()
        gmsh.write(str(before))
        lite = HealingSettings().model_copy(update={"fix_degenerated": False, "fix_small_edges": False, "fix_small_faces": False})
        _heal(lite, 1e-8, surface_only=False)
        gmsh.write(str(after))
        assert before.read_bytes() == after.read_bytes(), path.name


def test_routing_follows_the_settings_and_the_recorded_route(plates, tmp_path):
    step, small = str(plates["path"]), ".step"
    plan = lambda healing, ops=None, route=None: instanced.plan_import(step, small, HealingSettings(**healing), ops, route)  # noqa: E731
    assert plan({})["instanced"] is None and plan({})["path"] == "gmsh"                 # 3 bodies: decided after the import
    assert plan(ON) == {"path": "ocp", "instanced": True, "reason": "large-assembly mode is on"}
    assert plan(ON_GMSH)["path"] == "gmsh" and plan(ON_GMSH)["instanced"] is False
    assert plan({"large_assembly": "off", "kernel": "ocp"}) == {"path": "ocp", "instanced": False, "reason": "large-assembly mode is off"}
    # whatever gives each copy its own shape rules instancing out, and the reason is kept
    for healing, ops, word in (({**ON, "large_assembly_small_feature_fixes": True}, None, "small-feature fixes"),
                               ({**ON, "large_assembly_conformal": True}, None, "conformal"),
                               (ON, [{"kind": "split"}], "operations")):
        p = plan(healing, ops)
        assert p["instanced"] is False and p["path"] == "gmsh" and word in p["reason"]
    # a mesh or measure job follows the route of the topology report, whatever the settings say now
    assert plan({}, route={"path": "ocp", "instanced": True})["instanced"] is True
    assert plan(ON, route={"path": "gmsh"}) == {"path": "gmsh", "instanced": False, "reason": "as the geometry was imported"}
    # above the automatic thresholds the STEP text is enough to choose the instanced path before any import
    big = tmp_path / "big.step"
    big.write_text("ISO-10303-21;\n" + "#1 = MANIFOLD_SOLID_BREP('',#2);\n" * 251 + "END-ISO-10303-21;\n")
    auto = instanced.plan_import(str(big), ".step", HealingSettings(), None)
    assert auto["path"] == "ocp" and auto["instanced"] is True and "251 solids" in auto["reason"]
    assert instanced.plan_import(str(big), ".iges", HealingSettings(), None)["path"] == "gmsh"   # IGES stays with gmsh


def test_instances_in_another_unit_scale_with_the_model(plates):
    """A file read as metres: prototypes are scaled once, copies placed at scaled positions; totals are 1000^3 / 1000^2."""
    topo = plates["topo"]
    scaled, _, _ = geometry(plates["base"], plates["path"], {**ON, "source_unit": "m"}, "metres")
    ref, _, _ = geometry(plates["base"], plates["path"], {**ON_GMSH, "source_unit": "m"}, "metres_gmsh")
    assert scaled["scale_applied"] == 1000.0 and scaled["instancing"]["prototypes"] == 2
    assert rel(scaled["stats"]["volume"], topo["stats"]["volume"] * 1e9) <= RTOL and rel(scaled["stats"]["area"], topo["stats"]["area"] * 1e6) <= RTOL
    assert scaled["interface_status"] == "done"   # the prepared model at this scale was loaded into gmsh and verified
    for a, b in zip(ref["bodies"], scaled["bodies"]):
        assert rel(a["volume"], b["volume"]) <= RTOL and math.dist(a["centroid"], b["centroid"]) <= RTOL * ref["diagonal"]
    m = np.array(scaled["bodies"][1]["transform"]).reshape(3, 4)
    assert np.allclose(m[:, 3], 1000.0 * np.array(topo["bodies"][1]["transform"]).reshape(3, 4)[:, 3], rtol=1e-12, atol=1e-6)


def test_mesh_job_reads_the_prepared_geometry(plates, tmp_path):
    """The mesh worker on an instanced import: prepared BREP into gmsh, tags verified, all three bodies meshed."""
    topo = plates["topo"]
    ev = run_worker("mesh0_mesher.worker.mesh_worker", tmp_path / "m",
                    {"source_path": str(plates["path"]), "filename": "plates.step",
                     "settings": {"healing": ON, "global_settings": {"element_order": 1, "fineness": 0.2}},
                     "out_dir": str(tmp_path / "m" / "out"), "mode": "mesh", "body_names": {str(b["tag"]): b["name"] for b in topo["bodies"]},
                     "mesh_name": "t", "route": topo["kernel"], "prepared_dir": str(plates["out"])})
    r = result_of(ev)
    assert any(e["event"] == "log" and e["text"].startswith("Prepared geometry in gmsh: 3 bodies") for e in ev)
    assert not any(e["event"] == "log" and "OCP kernel" in e["text"] and "Reading" in e["text"] for e in ev)   # the kernel is not needed
    assert set(r["summary"]["element_counts"]) == {"C3D4"} and [b["elements"] > 0 for b in r["summary"]["per_body"]] == [True] * 3
    # planar plates with one drilled hole each: the tets fill the three bodies to within the faceting of the holes
    assert deck_volume(tmp_path / "m" / "out" / "mesh.inp") == pytest.approx(topo["stats"]["volume"], rel=5e-3)
