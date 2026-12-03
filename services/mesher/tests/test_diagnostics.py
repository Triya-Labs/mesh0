"""Failure diagnostics: a mesh that cannot be made names the failing entities and says what to try."""
import time
from pathlib import Path

from fastapi.testclient import TestClient

from mesh0_mesher.main import app
from mesh0_mesher.worker.diagnostics import diagnose

client = TestClient(app)
SAMPLE = Path(__file__).resolve().parents[1] / "samples" / "self_intersecting.step"


def wait_job(job_id: str, timeout: float = 120) -> dict:
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = client.get(f"/api/jobs/{job_id}").json()
        if j["status"] in ("succeeded", "failed", "cancelled"):
            return j
        time.sleep(0.3)
    raise AssertionError("job timeout")


def test_self_intersecting_sample_names_the_pierced_face():
    p = client.post("/api/projects", json={"name": "diagnostics"}).json()
    pid = p["id"]
    with SAMPLE.open("rb") as f:
        j = client.post(f"/api/projects/{pid}/geometry", files={"file": ("self_intersecting.step", f, "application/octet-stream")}).json()
    assert wait_job(j["id"])["status"] == "succeeded"
    m = client.post(f"/api/projects/{pid}/meshes", json={"name": "t", "settings": {"global_settings": {"element_order": 1}}}).json()
    j = wait_job(m["id"])
    assert j["status"] == "failed"
    # gmsh's warnings and errors (stderr) are in the job log now
    assert any(l["level"] == "error" and "HXT 3D mesh failed" in l["text"] for l in j["log"])
    d = j["result"]["diagnostics"]
    assert d["category"] == "intersection"
    # the faces that intersect (the bottom face and the side faces that pierce it; which pair HXT reports varies
    # with threading) contain the reported intersection point
    faces = {f["tag"]: f for f in client.get(f"/api/projects/{pid}/geometry/topology").json()["faces"]}
    named = [e["tag"] for e in d["entities"] if e["dim"] == 2]
    assert named and d["point"] is not None and abs(d["point"][2]) < 1e-6  # the bottom face is at z = 0
    tol = 1e-6
    assert all(faces[t]["bbox"][k] - tol <= d["point"][k] <= faces[t]["bbox"][k + 3] + tol for t in named for k in range(3))
    assert f"surface {named[0]}" in d["message"] and d["hint"]
    client.delete(f"/api/projects/{pid}")


def test_rules():
    log = [("info", "Meshing 1D..."), ("info", "Done meshing 1D (Wall 0.01s, CPU 0.01s)"), ("info", "Meshing 2D..."),
           ("info", "[ 40%] Meshing surface 12 (BSpline surface, Frontal-Delaunay)")]
    d = diagnose("Meshing failed", log)
    assert d["category"] == "surface" and d["entities"] == [{"dim": 2, "tag": 12}]
    d = diagnose(None, [("info", "Meshing 3D..."), ("warning", "No elements in volume 3"), ("info", "Done meshing 3D")])
    assert d["category"] == "empty_volume" and d["entities"] == [{"dim": 3, "tag": 3}]
    d = diagnose("Volume meshing failed: Invalid boundary mesh (overlapping facets) on surface 7 surface 9", [("info", "Meshing 3D...")])
    assert d["category"] == "intersection" and d["entities"] == [{"dim": 2, "tag": 7}, {"dim": 2, "tag": 9}]
    d = diagnose("Unable to recover the edge 1234 on curve 5 (on surface 3)", [])
    assert d["category"] == "boundary_recovery" and d["entities"] == [{"dim": 1, "tag": 5}, {"dim": 2, "tag": 3}]
    d = diagnose("RuntimeError: something else", [])
    assert d["category"] == "other" and d["entities"] == []

