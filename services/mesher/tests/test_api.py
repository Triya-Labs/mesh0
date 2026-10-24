"""API tests with the real workers (small meshes)."""
import time

import pytest
from fastapi.testclient import TestClient

from mesh0_mesher.main import app

client = TestClient(app)


def wait_job(job_id: str, timeout: float = 120) -> dict:
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = client.get(f"/api/jobs/{job_id}").json()
        if j["status"] in ("succeeded", "failed", "cancelled"):
            return j
        time.sleep(0.3)
    raise AssertionError("job timeout")


def test_full_flow():
    assert client.get("/api/health").json()["status"] == "ok"
    p = client.post("/api/projects", json={"name": "api test", "sample": "bracket"}).json()
    pid = p["id"]
    j = wait_job(p["geometry"]["job_id"])
    assert j["status"] == "succeeded", j
    topo = client.get(f"/api/projects/{pid}/geometry/topology").json()
    assert topo["stats"]["bodies"] == 1
    assert client.get(f"/api/projects/{pid}/geometry/tessellation").status_code == 200
    e = client.post(f"/api/projects/{pid}/estimate", json={"settings": {"global_settings": {"fineness": 0.2}}}).json()
    j = wait_job(e["id"])
    assert j["status"] == "succeeded" and j["result"]["estimate"]["credits"] > 0
    m = client.post(f"/api/projects/{pid}/meshes", json={"name": "t", "settings": {"global_settings": {"fineness": 0.2, "element_order": 1}}}).json()
    j = wait_job(m["id"])
    assert j["status"] == "succeeded", j
    mid = j["result"]["mesh_id"]
    meshes = client.get(f"/api/projects/{pid}/meshes").json()
    assert meshes[0]["id"] == mid and meshes[0]["cost_credits"] > 0
    assert client.get(f"/api/projects/{pid}/meshes/{mid}/buffer").status_code == 200
    assert client.get(f"/api/projects/{pid}/meshes/{mid}/export/inp").status_code == 200
    assert client.get(f"/api/projects/{pid}/meshes/{mid}/export/vtk").status_code == 200  # derived lazily
    # billing uses the clamped core count and the receipt carries the metered amount
    assert meshes[0]["cpu_cores"] <= client.get("/api/health").json()["max_threads"]
    assert client.patch(f"/api/projects/{pid}", json={"name": None}).status_code in (200, 422)
    assert client.get(f"/api/projects/{pid}").status_code == 200
    assert client.get("/api/does-not-exist").status_code == 404
    acc = client.get("/api/account").json()
    assert acc["ledger"][0]["kind"] == "mesh" and acc["ledger"][0]["credits"] < 0
    assert client.get("/api/pricing").json()["examples"]
    # bad settings are rejected with 422
    assert client.post(f"/api/projects/{pid}/meshes", json={"settings": {"global_settings": {"element_order": 3}}}).status_code == 422
    client.delete(f"/api/projects/{pid}")
    assert client.get(f"/api/projects/{pid}").status_code == 404
