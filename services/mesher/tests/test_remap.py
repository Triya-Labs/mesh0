"""Mesh controls stay attached when the geometry is re-healed or replaced (remap.py)."""
import json
import shutil
from pathlib import Path

from fastapi.testclient import TestClient

from mesh0_mesher.main import app
from mesh0_mesher.models import MeshSettings
from mesh0_mesher.remap import fingerprint_of, geometry_hash, remap_settings, with_fingerprints

from test_api import wait_job
from test_pipeline import SAMPLES, run_worker

client = TestClient(app)


def topology(tmp_path: Path, sample: str, healing: dict) -> dict:
    job = tmp_path / f"{sample}-{abs(hash(json.dumps(healing, sort_keys=True)))}"
    run_worker("mesh0_mesher.worker.geometry_worker", job,
               {"source_path": str(SAMPLES / f"{sample}.step"), "filename": f"{sample}.step", "healing": healing, "out_dir": str(job / "out")})
    return json.loads((job / "out" / "topology.json").read_text())


def all_refs_settings(topo: dict) -> dict:
    """A control on every face, edge, vertex and body of the part."""
    s = MeshSettings().model_dump()
    s["sizing_controls"] = [
        {"id": "siz_faces", "name": "Faces", "kind": "face", "entities": [{"dim": 2, "tag": f["tag"]} for f in topo["faces"]], "element_size": 2.0},
        {"id": "siz_edges", "name": "Edges", "kind": "edge", "entities": [{"dim": 1, "tag": e["tag"]} for e in topo["edges"]], "element_size": 2.0},
        {"id": "siz_body", "name": "Body", "kind": "body", "entities": [{"dim": 3, "tag": b["tag"]} for b in topo["bodies"]], "element_size": 4.0},
    ]
    s["named_selections"] = [{"id": "sel_vertices", "name": "Vertices", "entities": [{"dim": 0, "tag": v["tag"]} for v in topo["vertices"]]}]
    s["body_names"] = [{"entity": {"dim": 3, "tag": topo["bodies"][0]["tag"]}, "name": "Flange"}]
    return MeshSettings.model_validate(with_fingerprints(s, topo)).model_dump()


def test_reheal_flange_with_other_settings_keeps_every_control(tmp_path):
    before = topology(tmp_path, "flange", {})
    after = topology(tmp_path, "flange", {"fix_small_edges": False, "fix_small_faces": False, "remove_duplicates": False, "tolerance": 1e-6})
    s = all_refs_settings(before)
    out, report = remap_settings(s, before, after)
    assert report["counts"]["unmatched"] == 0 and report["counts"]["ambiguous"] == 0, report["items"][:5]
    for c in out["sizing_controls"] + out["named_selections"]:
        assert not c["outdated"] and not c["unresolved"]
    n_before = sum(len(c["entities"]) for c in s["sizing_controls"] + s["named_selections"])
    n_after = sum(len(c["entities"]) for c in out["sizing_controls"] + out["named_selections"])
    assert n_after == n_before
    # every re-attached reference points at an entity of the new geometry that looks like the old one
    for c in out["sizing_controls"]:
        for r in c["entities"]:
            assert r["fingerprint"] == fingerprint_of(after, r["dim"], r["tag"])
    assert not out["body_names"][0]["outdated"]


def _cylinder_faces_near(topo: dict, x: float, y: float) -> list[int]:
    return [f["tag"] for f in topo["faces"] if f["type"] == "Cylinder" and abs(f["centroid"][0] - x) < 0.5 and abs(f["centroid"][1] - y) < 0.5]


def test_replace_with_moved_hole_reports_unmatched(tmp_path):
    before = topology(tmp_path, "bracket", {})
    after = topology(tmp_path, "bracket_moved_hole", {})
    moved = _cylinder_faces_near(before, 15, 15)
    still = _cylinder_faces_near(before, 105, 55)
    assert len(moved) == 1 and len(still) == 1
    s = MeshSettings().model_dump()
    s["named_selections"] = [
        {"id": "sel_moved", "name": "Moved bolt hole", "entities": [{"dim": 2, "tag": moved[0]}]},
        {"id": "sel_still", "name": "Fixed bolt hole", "entities": [{"dim": 2, "tag": still[0]}]},
    ]
    s = MeshSettings.model_validate(with_fingerprints(s, before)).model_dump()
    out, report = remap_settings(s, before, after)
    moved_sel, still_sel = out["named_selections"]
    assert moved_sel["outdated"] and moved_sel["entities"] == [] and moved_sel["unresolved"][0]["tag"] == moved[0]
    assert not still_sel["outdated"] and still_sel["entities"][0]["tag"] == _cylinder_faces_near(after, 105, 55)[0]
    assert report["counts"]["unmatched"] == 1
    assert [i["owner_id"] for i in report["items"] if i["status"] == "unmatched"] == ["sel_moved"]
    # replacing back with the original brings the lost reference back
    back, report2 = remap_settings(out, after, before)
    assert not back["named_selections"][0]["outdated"] and back["named_selections"][0]["entities"][0]["tag"] == moved[0]
    assert report2["counts"]["unmatched"] == 0


def test_ambiguous_and_legacy_refs():
    topo = {"diagonal": 100.0, "bodies": [], "edges": [], "vertices": [], "faces": [
        {"tag": 1, "type": "Plane", "area": 10.0, "bbox": [0, 0, 0, 1, 1, 0], "centroid": [0.5, 0.5, 0]},
        {"tag": 2, "type": "Plane", "area": 10.0, "bbox": [0, 0, 0, 1, 1, 0], "centroid": [0.5, 0.5, 0.01]},
        {"tag": 3, "type": "Cylinder", "area": 5.0, "bbox": [9, 9, 0, 11, 11, 4], "centroid": [10, 10, 2]},
    ]}
    s = MeshSettings().model_dump()
    fp = {"type": "Plane", "centroid": [0.5, 0.5, 0.005], "size": 10.0, "bbox": [0, 0, 0, 1, 1, 0]}
    cyl = {"type": "Cylinder", "centroid": [10.05, 10, 2], "size": 5.04, "bbox": [9, 9, 0, 11, 11, 4]}
    s["named_selections"] = [{"id": "sel_a", "name": "A", "entities": [
        {"dim": 2, "tag": 7, "fingerprint": fp}, {"dim": 2, "tag": 2}, {"dim": 2, "tag": 9}, {"dim": 2, "tag": 1, "fingerprint": cyl}]}]
    out, report = remap_settings(s, None, topo)
    sel = out["named_selections"][0]
    assert [r["tag"] for r in sel["entities"]] == [2, 3]  # legacy ref without fingerprint: tag still exists; 1 -> 3
    assert sorted(r["tag"] for r in sel["unresolved"]) == [7, 9]
    assert report["counts"] == {"kept": 1, "remapped": 1, "unmatched": 1, "ambiguous": 1}
    assert next(i for i in report["items"] if i["status"] == "ambiguous")["candidates"] == [1, 2]


def test_geometry_hash():
    src = (SAMPLES / "bracket.step").read_bytes()
    h = MeshSettings().healing.model_dump()
    assert geometry_hash(src, h) == geometry_hash(src, dict(h))
    assert geometry_hash(src, h) != geometry_hash(src, {**h, "tolerance": 1e-6})
    assert geometry_hash(src, h) != geometry_hash(src + b" ", h)


def test_api_reheal_and_replace_reattach_controls(tmp_path):
    p = client.post("/api/projects", json={"name": "remap", "sample": "bracket"}).json()
    pid = p["id"]
    assert wait_job(p["geometry"]["job_id"])["status"] == "succeeded"
    topo = client.get(f"/api/projects/{pid}/geometry/topology").json()
    moved = _cylinder_faces_near(topo, 15, 15)[0]
    s = client.get(f"/api/projects/{pid}/mesh-settings").json()
    s["sizing_controls"] = [{"id": "siz_hole", "name": "Hole", "kind": "face", "entities": [{"dim": 2, "tag": moved, "fingerprint": fingerprint_of(topo, 2, moved)}], "element_size": 1.0}]
    assert client.put(f"/api/projects/{pid}/mesh-settings", json=s).status_code == 200
    proj = client.get(f"/api/projects/{pid}").json()
    assert proj["geometry"]["hash"] and proj["geometry"]["mapping"] is None

    # re-heal: everything stays attached and the report says so
    j = client.post(f"/api/projects/{pid}/geometry/reprocess", json={**s["healing"], "fix_small_edges": False}).json()
    assert wait_job(j["id"])["status"] == "succeeded"
    proj = client.get(f"/api/projects/{pid}").json()
    m = proj["geometry"]["mapping"]
    assert m["reason"] == "reheal" and m["job_id"] == j["id"] and m["counts"]["unmatched"] == 0 and m["counts"]["kept"] == 1
    assert not proj["mesh_settings"]["sizing_controls"][0]["outdated"]

    # replace with the moved-hole design: the control is kept but marked outdated
    moved_file = tmp_path / "bracket_moved_hole.step"
    shutil.copyfile(SAMPLES / "bracket_moved_hole.step", moved_file)
    with moved_file.open("rb") as f:
        j = client.post(f"/api/projects/{pid}/geometry", files={"file": ("bracket_v2.step", f, "application/octet-stream")}).json()
    assert wait_job(j["id"])["status"] == "succeeded"
    proj = client.get(f"/api/projects/{pid}").json()
    m = proj["geometry"]["mapping"]
    assert m["reason"] == "replace" and m["previous_filename"] == "bracket.step" and m["counts"]["unmatched"] == 1
    c = proj["mesh_settings"]["sizing_controls"][0]
    assert c["outdated"] and c["entities"] == [] and c["unresolved"][0]["tag"] == moved
    client.delete(f"/api/projects/{pid}")


def test_unit_change_keeps_every_control(tmp_path):
    """Converting to metres scales every centroid by 0.001: references still match (tags are unchanged)."""
    before = topology(tmp_path, "flange", {})
    after = topology(tmp_path, "flange", {"target_unit": "m"})
    assert abs(after["scale_applied"] - 0.001) < 1e-12
    out, report = remap_settings(all_refs_settings(before), before, after)
    assert report["counts"]["unmatched"] == 0 and report["counts"]["ambiguous"] == 0 and report["counts"]["remapped"] == 0
    assert not out["body_names"][0]["outdated"]
    back, report2 = remap_settings(out, after, before)
    assert report2["counts"]["unmatched"] == 0 and report2["counts"]["remapped"] == 0
