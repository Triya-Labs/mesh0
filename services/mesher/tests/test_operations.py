"""Geometry operations: split a body by a plane, replayed after every import (worker/operations.py)."""
import json
import shutil
from pathlib import Path

from fastapi.testclient import TestClient

from mesh0_mesher.main import app
from mesh0_mesher.remap import fingerprint_of
from test_api import wait_job
from test_pipeline import SAMPLES, result_of, run_worker

client = TestClient(app)


def geometry(tmp_path: Path, sample: str, operations: list, name: str = "g") -> dict:
    job = tmp_path / name
    run_worker("mesh0_mesher.worker.geometry_worker", job, {"source_path": str(SAMPLES / f"{sample}.step"), "filename": f"{sample}.step",
                                                            "healing": {}, "operations": operations, "out_dir": str(job / "out")})
    return json.loads((job / "out" / "topology.json").read_text())


def split_op(topo: dict, point, normal, keep="both", op_id="op_split1") -> dict:
    b = topo["bodies"][0]
    return {"id": op_id, "name": "Split", "kind": "split", "body": {"dim": 3, "tag": b["tag"], "fingerprint": fingerprint_of(topo, 3, b["tag"])},
            "point": point, "normal": normal, "keep": keep}


def test_split_bracket_at_mid_plane_volumes_sum_to_original(tmp_path):
    before = geometry(tmp_path, "bracket", [], "before")
    v0 = before["stats"]["volume"]
    bb = before["bbox"]
    mid = [(bb[0] + bb[3]) / 2, (bb[1] + bb[4]) / 2, (bb[2] + bb[5]) / 2]
    after = geometry(tmp_path, "bracket", [split_op(before, mid, [1, 0, 0])], "after")
    assert after["stats"]["bodies"] == 2
    assert abs(sum(b["volume"] for b in after["bodies"]) - v0) <= 1e-6 * v0
    st = after["operations"][0]
    assert st["status"] == "applied" and len(st["pieces"]) == 2
    # the halves share the cut face: a conformal interface, and no stray plane faces are left over
    shared = [f for f in after["faces"] if len(f["body_tags"]) == 2]
    assert len(shared) >= 1 and all(f["type"] == "Plane" for f in shared)
    assert all(f["body_tags"] for f in after["faces"])
    # an oblique plane, keeping one side
    one = geometry(tmp_path, "bracket", [split_op(before, mid, [1, 1, 0.3], keep="negative")], "one")
    assert one["stats"]["bodies"] == 1 and 0 < one["stats"]["volume"] < v0
    pos = geometry(tmp_path, "bracket", [split_op(before, mid, [1, 1, 0.3], keep="positive")], "pos")
    assert abs(one["stats"]["volume"] + pos["stats"]["volume"] - v0) <= 1e-6 * v0


def test_split_that_misses_or_lost_body_is_reported(tmp_path):
    before = geometry(tmp_path, "bracket", [], "before")
    miss = geometry(tmp_path, "bracket", [split_op(before, [500, 0, 0], [1, 0, 0])], "miss")
    assert miss["operations"][0]["status"] == "missed" and miss["stats"]["bodies"] == 1
    op = split_op(before, [60, 35, 5], [1, 0, 0])
    op["body"]["fingerprint"]["size"] *= 2  # a body that is not in this geometry
    lost = geometry(tmp_path, "bracket", [op], "lost")
    assert lost["operations"][0]["status"] == "unmatched" and lost["stats"]["bodies"] == 1


def test_mesh_worker_replays_the_split(tmp_path):
    before = geometry(tmp_path, "bracket", [], "before")
    settings = {"global_settings": {"fineness": 0.1, "element_order": 1}, "operations": [split_op(before, [60, 35, 5], [1, 0, 0])]}
    ev = run_worker("mesh0_mesher.worker.mesh_worker", tmp_path / "m",
                    {"source_path": str(SAMPLES / "bracket.step"), "filename": "bracket.step", "settings": settings, "out_dir": str(tmp_path / "m" / "out"),
                     "mode": "mesh", "body_names": {}, "mesh_name": "t"})
    assert len(result_of(ev)["summary"]["per_body"]) == 2


def test_api_split_remaps_controls_and_survives_reheal(tmp_path):
    p = client.post("/api/projects", json={"name": "split", "sample": "bracket"}).json()
    pid = p["id"]
    assert wait_job(p["geometry"]["job_id"])["status"] == "succeeded"
    topo = client.get(f"/api/projects/{pid}/geometry/topology").json()
    hole = next(f["tag"] for f in topo["faces"] if f["type"] == "Cylinder" and abs(f["centroid"][0] - 105) < 0.5 and abs(f["centroid"][1] - 55) < 0.5)
    s = client.get(f"/api/projects/{pid}/mesh-settings").json()
    s["named_selections"] = [{"id": "sel_hole", "name": "Hole", "entities": [{"dim": 2, "tag": hole, "fingerprint": fingerprint_of(topo, 2, hole)}]}]
    s["operations"] = [split_op(topo, [60, 35, 5], [1, 0, 0])]
    assert client.put(f"/api/projects/{pid}/mesh-settings", json=s).status_code == 200
    j = client.post(f"/api/projects/{pid}/geometry/reprocess", json=s["healing"]).json()
    assert wait_job(j["id"])["status"] == "succeeded"
    proj = client.get(f"/api/projects/{pid}").json()
    assert proj["geometry"]["stats"]["bodies"] == 2
    sel = proj["mesh_settings"]["named_selections"][0]
    assert not sel["outdated"] and len(sel["entities"]) == 1  # the hole is untouched by the cut: re-attached
    assert not proj["mesh_settings"]["operations"][0]["outdated"]
    hash_split = proj["geometry"]["hash"]
    # re-heal with other settings: the split is replayed
    j = client.post(f"/api/projects/{pid}/geometry/reprocess", json={**s["healing"], "fix_small_edges": False}).json()
    assert wait_job(j["id"])["status"] == "succeeded"
    proj = client.get(f"/api/projects/{pid}").json()
    assert proj["geometry"]["stats"]["bodies"] == 2 and proj["geometry"]["hash"] != hash_split
    m = client.post(f"/api/projects/{pid}/meshes", json={"name": "t", "settings": {**proj["mesh_settings"], "global_settings": {"fineness": 0.1, "element_order": 1}}}).json()
    j = wait_job(m["id"])
    assert j["status"] == "succeeded", j
    assert len(j["result"]["summary"]["per_body"]) == 2
    client.delete(f"/api/projects/{pid}")


def test_split_follows_a_unit_change(tmp_path):
    before = geometry(tmp_path, "bracket", [], "before")
    v0 = before["stats"]["volume"]
    op = split_op(before, [60, 35, 5], [1, 0, 0])
    job = tmp_path / "m"
    run_worker("mesh0_mesher.worker.geometry_worker", job, {"source_path": str(SAMPLES / "bracket.step"), "filename": "bracket.step",
                                                            "healing": {"target_unit": "m"}, "operations": [op], "out_dir": str(job / "out")})
    after = json.loads((job / "out" / "topology.json").read_text())
    assert after["operations"][0]["status"] == "applied" and after["stats"]["bodies"] == 2
    assert abs(after["stats"]["volume"] - v0 * 1e-9) <= 1e-6 * v0 * 1e-9
