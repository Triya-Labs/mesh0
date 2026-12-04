"""PR-19 (F-29, C-8, D05, M1-N3): our own self-intersection finder names the failing faces for any 3D algorithm,
controls on suppressed bodies say so instead of "no longer exist", and a leaky STL refuses solid meshing.
Twin: apps/web/tests/m2-pr19-diagnostics.test.ts."""
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from mesh0_mesher.models import MeshSettings
from mesh0_mesher.worker.diagnostics import diagnose
from mesh0_mesher.worker.intersect import MAX_PAIRS, intersecting_pairs, log_lines
from mesh0_mesher.worker.mesh_worker import drop_suppressed, no_volume_message

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]
CORPUS = REPO / "tests" / "corpus"
SAMPLES = ROOT / "samples"


# ---- finder -------------------------------------------------------------------------------------------------------
def _tris(*ts):
    return np.asarray(ts, dtype=float), np.arange(3 * len(ts), dtype=np.int64).reshape(-1, 3)


def test_crossing_triangles_are_found_with_the_crossing_point():
    tris, nodes = _tris([[0, 0, 0], [2, 0, 0], [0, 2, 0]], [[0.5, 0.5, -1], [0.5, 0.5, 1], [1.5, 0.2, 0.5]])
    (i, j, p), = intersecting_pairs(tris, nodes)
    assert (i, j) == (0, 1)
    assert p[2] == pytest.approx(0, abs=1e-12) and 0 < p[0] < 2 and 0 < p[1] < 2


@pytest.mark.parametrize("other", [
    [[0, 0, 0], [2, 0, 0], [0, -2, 0]],  # neighbour on the other side of an edge (coplanar, touching)
    [[0.2, 0.2, 0], [1, 0.2, 0], [0.2, 1, 0]],  # coplanar overlap: coincident faces of unshared bodies are not reported
    [[0.5, 0.5, 0], [0.5, 0.5, 1], [1.0, 0.5, 1]],  # touches the plane at one vertex only
    [[0, 0, 1], [2, 0, 1], [0, 2, 1]],  # parallel, apart
])
def test_touching_coplanar_and_separate_triangles_are_not_reported(other):
    tris, nodes = _tris([[0, 0, 0], [2, 0, 0], [0, 2, 0]], other)
    assert intersecting_pairs(tris, nodes) == []


def test_neighbours_sharing_a_node_are_not_reported():
    tris = np.asarray([[[0, 0, 0], [2, 0, 0], [0, 2, 0]], [[0, 0, 0], [0.5, 0.5, -1], [0.5, 0.5, 1]]], dtype=float)
    nodes = np.asarray([[1, 2, 3], [1, 4, 5]])
    assert intersecting_pairs(tris, nodes) == []
    nodes[1, 0] = 6  # the same triangles without the shared node do cross
    assert len(intersecting_pairs(tris, nodes)) == 1


def test_finder_stops_at_the_limit():
    rows = []
    for k in range(80):  # a fan of separate crossing pairs along x
        x = 3.0 * k
        rows += [[[x, 0, 0], [x + 2, 0, 0], [x, 2, 0]], [[x + 0.5, 0.5, -1], [x + 0.5, 0.5, 1], [x + 1.5, 0.2, 0.5]]]
    tris, nodes = _tris(*rows)
    assert len(intersecting_pairs(tris, nodes)) == MAX_PAIRS


def test_log_line_is_parsed_into_failing_faces():
    lines = log_lines([{"faces": [1, 9], "pairs": 3, "point": [6.25, 8.808321, 1e-12]}, {"faces": [1, 8], "pairs": 2, "point": [6.8, 6.25, 0.0]}])
    assert lines[0] == "Self-intersection: surface 1 and surface 9 at (6.25, 8.80832, 1e-12)"
    d = diagnose("Volume meshing failed: PLC Error:  A segment and a facet intersect at point", [("warning", t) for t in lines])
    assert d["category"] == "intersection"
    assert d["entities"] == [{"dim": 2, "tag": 1}, {"dim": 2, "tag": 9}, {"dim": 2, "tag": 8}]
    assert d["point"] == [6.25, 8.80832, 1e-12]
    # the "nothing found" line is not a failure and names nothing
    d = diagnose("Volume meshing failed: x", [("info", log_lines([])[0])])
    assert d["entities"] == []


def _job(tmp: Path, src: Path, settings: dict) -> tuple[int, list[dict]]:
    tmp.mkdir(parents=True, exist_ok=True)
    (tmp / "input.json").write_text(json.dumps({"source_path": str(src), "filename": src.name, "settings": settings, "out_dir": str(tmp / "out"),
                                                "mode": "mesh", "body_names": {}, "mesh_name": "t"}))
    p = subprocess.run([sys.executable, "-m", "mesh0_mesher.worker.mesh_worker", str(tmp)], cwd=ROOT, capture_output=True, text=True)
    return p.returncode, [json.loads(line) for line in p.stdout.splitlines() if line.startswith("{")]


def _face_bboxes(path: Path) -> dict[int, list[float]]:
    import gmsh

    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.occ.importShapes(str(path))
        gmsh.model.occ.synchronize()
        return {t: list(gmsh.model.getBoundingBox(2, t)) for _, t in gmsh.model.getEntities(2)}
    finally:
        gmsh.finalize()


@pytest.mark.parametrize("deterministic", [True, False], ids=["delaunay", "hxt-then-retry"])
def test_f01_names_the_crossing_faces(tmp_path, deterministic):
    """F01 with Delaunay (deterministic) and with the HXT default (its Delaunay retry fails too): the finder's line names
    the bottom face and a side face piercing it (below z = 0), which tetgen alone never did."""
    src = CORPUS / "F" / "F01_self_intersecting.step"
    rc, ev = _job(tmp_path, src, {"global_settings": {"deterministic": deterministic}})
    assert rc == 2
    err = next(e for e in ev if e["event"] == "error")["error"]
    log = [(e["level"], e["text"]) for e in ev if e["event"] == "log"]
    assert any(t.startswith("Self-intersection: surface") for _, t in log)
    d = diagnose(err, log)
    assert d["category"] == "intersection"
    faces = [e["tag"] for e in d["entities"] if e["dim"] == 2]
    bb = _face_bboxes(src)
    bottom = [t for t, b in bb.items() if abs(b[2]) < 1e-6 and abs(b[5]) < 1e-6]
    assert faces and any(t in bottom for t in faces) and any(bb[t][2] < -1e-6 for t in faces)
    assert d["point"] is not None and abs(d["point"][2]) < 1e-6


# ---- D05: leaky STL refuses solid meshing ------------------------------------------------------------------------
LEAKY = CORPUS / "D" / "D05_stl_sphere_and_leaky.leaky.stl"


def test_leaky_stl_refuses_solid_meshing(tmp_path):
    rc, ev = _job(tmp_path / "solid", LEAKY, {})
    assert rc == 2 and not any(e["event"] == "result" for e in ev)
    err = next(e for e in ev if e["event"] == "error")["error"]
    assert err == ("The STL surface is not closed (3 open edges), so it has no volume to fill with solid elements. "
                   "Close the holes in the source, or mesh it as a surface.")
    assert not (tmp_path / "solid" / "out" / "mesh.inp").exists()
    assert diagnose(err, [])["category"] == "empty_volume"
    # a surface mesh of the same file still works
    rc, ev = _job(tmp_path / "surface", LEAKY, {"global_settings": {"element_type": "surface_tri"}})
    assert rc == 0 and any(e["event"] == "result" for e in ev)


def test_cad_surface_model_keeps_the_surface_fallback(tmp_path):
    """D3: only mesh sources refuse; a STEP/IGES with faces only keeps the warned surface fallback."""
    rc, ev = _job(tmp_path, CORPUS / "D" / "D04_open_shell_box.step", {})
    assert rc == 0
    r = next(e for e in ev if e["event"] == "result")
    assert any("No solid body available" in w for w in r["summary"]["warnings"])


@pytest.mark.parametrize("stats,why", [
    ({"free_edges": 1, "nonmanifold_edges": 0}, " (1 open edge)"),
    ({"free_edges": 0, "nonmanifold_edges": 4}, " (4 non-manifold edges)"),
    ({"free_edges": 0, "nonmanifold_edges": 0}, ""),
])
def test_no_volume_message(stats, why):
    msg = no_volume_message({"format": ".obj", "mesh_shell": {"stats": stats}})
    assert msg.startswith(f"The OBJ surface is not closed{why}, so it has no volume")


# ---- C-8: controls on suppressed bodies ----------------------------------------------------------------------------
def test_drop_suppressed_classifies_and_strips():
    s = MeshSettings.model_validate({
        "sizing_controls": [{"id": "a", "name": "B top", "kind": "face", "entities": [{"dim": 2, "tag": 7}]},
                            {"id": "b", "name": "Mixed", "kind": "face", "entities": [{"dim": 2, "tag": 7}, {"dim": 2, "tag": 3}]},
                            {"id": "c", "name": "Kept", "kind": "face", "entities": [{"dim": 2, "tag": 3}]}],
        "inflation_controls": [{"id": "i", "name": "B wall layers", "entities": [{"dim": 2, "tag": 8}]}],
        "named_selections": [{"id": "n", "name": "B_SET", "entities": [{"dim": 2, "tag": 8}]}],
    })
    w: list[str] = []
    r = drop_suppressed(s, {(2, 7), (2, 8), (3, 2)}, w)
    assert w == ["Sizing 'B top' applies to a suppressed body; it is skipped.",
                 "Sizing 'Mixed' partly applies to a suppressed body: 1 entity skipped.",
                 "Inflation 'B wall layers' applies to a suppressed body; it is skipped."
                 , "Named selection 'B_SET' applies to a suppressed body; it is skipped."]
    assert [c.enabled for c in r.sizing_controls] == [False, True, True]
    assert [e.tag for e in r.sizing_controls[1].entities] == [3]
    assert not r.inflation_controls[0].enabled and r.named_selections == []
    assert s.sizing_controls[0].enabled, "the input settings are not mutated"


def _locate(src: Path, healing: dict, operations: list, locators: dict) -> dict[str, list[int]]:
    req = {"source_path": str(src), "healing": healing, "operations": operations, "locators": locators}
    p = subprocess.run([sys.executable, str(CORPUS / "locate_exact.py")], input=json.dumps(req), capture_output=True, text=True, cwd=REPO, check=True)
    return json.loads(p.stdout)


def _e02_settings() -> dict:
    """The canonical E02 settings resolved on v1, as the audit harness resolves them (corpus E02.settings.json)."""
    raw = json.loads((CORPUS / "E" / "E02.settings.json").read_text())["settings"]
    src = CORPUS / "E" / "E02_assembly_reordered.v1.step"

    def collect(node, out):
        if isinstance(node, dict):
            if "locator" in node and "name" in node:
                out[node["name"]] = node["locator"]
            for v in node.values():
                collect(v, out)
        elif isinstance(node, list):
            for v in node:
                collect(v, out)
        return out

    op_locs = collect(raw["operations"], {})
    ops_tags = _locate(src, {}, [], op_locs)
    ops = [{**o, "body": {"dim": 3, "tag": ops_tags[o["body"]["name"]][0]}} for o in raw["operations"]]
    healing = json.loads(json.dumps(raw["healing"]))
    body_locs = collect(healing, {})
    tags0 = _locate(src, {}, ops, body_locs)
    for g in healing["body_groups"]:
        g["bodies"] = [{"dim": 3, "tag": tags0[b["name"]][0]} for b in g["bodies"]]
    other = {k: v for k, v in raw.items() if k not in ("operations", "healing")}
    tags = _locate(src, healing, ops, collect(other, {}))

    def ref(e):
        (t,) = tags[e["name"]]
        return {"dim": e["locator"]["dim"], "tag": t}

    s = {"global_settings": raw["global_settings"], "healing": healing, "operations": ops,
         "bodies": [ref(b)["tag"] for b in raw["bodies"]],
         "sizing_controls": [{**c, "entities": [ref(e) for e in c["entities"]]} for c in raw["sizing_controls"]],
         "inflation_controls": [{**c, "entities": [ref(e) for e in c["entities"]]} for c in raw["inflation_controls"]],
         "named_selections": [{**c, "entities": [ref(e) for e in c["entities"]]} for c in raw["named_selections"]],
         "virtual_topology": [{"id": v["id"], "name": v["name"], "dim": v["dim"], "tags": [ref(e)["tag"] for e in v["entities"]]} for v in raw["virtual_topology"]]}
    return s


def test_e02_canonical_settings_report_suppressed_body(tmp_path):
    """E02's canonical settings mesh bodies A, C_left and C_right: 'B top' and 'B wall layers' are on body B, which is
    suppressed. They are reported as applying to a suppressed body, never as entities that no longer exist."""
    settings = _e02_settings()
    settings["global_settings"] = {**settings["global_settings"], "element_order": 1, "fineness": 0.2}
    rc, ev = _job(tmp_path, CORPUS / "E" / "E02_assembly_reordered.v1.step", settings)
    assert rc == 0, [e for e in ev if e["event"] == "error"]
    warnings = next(e for e in ev if e["event"] == "result")["summary"]["warnings"]
    assert "Sizing 'B top' applies to a suppressed body; it is skipped." in warnings
    assert "Inflation 'B wall layers' applies to a suppressed body; it is skipped." in warnings
    assert not [w for w in warnings if "no longer exist" in w or "no valid" in w], warnings
