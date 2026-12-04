"""PR-18 (F-36): body colour and opacity are saved with the project (Project.display.body_styles, by body fingerprint),
never in MeshSettings; the PWA twin is apps/web/src/local/localApi.ts (projectDisplay)."""
from fastapi.testclient import TestClient

from mesh0_mesher.main import app

client = TestClient(app)

FP = {"type": "Volume", "centroid": [10.0, 10.0, 10.0], "size": 8000.0, "bbox": [0, 0, 0, 20, 20, 20]}
STYLE = {"entity": {"dim": 3, "tag": 1, "fingerprint": FP}, "color": "#ff0000", "opacity": 0.5, "scale": 1.0}


def _project() -> dict:
    return client.post("/api/projects", json={"name": "pr18 display"}).json()


def test_new_project_has_empty_display():
    p = _project()
    assert p["display"] == {"body_styles": []}
    client.delete(f"/api/projects/{p['id']}")


def test_patch_display_round_trip_and_settings_untouched():
    p = _project()
    pid = p["id"]
    before = client.get(f"/api/projects/{pid}/mesh-settings").json()
    r = client.patch(f"/api/projects/{pid}", json={"display": {"body_styles": [STYLE]}})
    assert r.status_code == 200, r.text
    got = client.get(f"/api/projects/{pid}").json()
    assert got["display"]["body_styles"] == [STYLE]
    assert got["name"] == "pr18 display"
    # a style change is not a mesh setting: settings stay byte-identical
    assert client.get(f"/api/projects/{pid}/mesh-settings").json() == before
    # a rename does not drop the styles; an empty list clears them
    client.patch(f"/api/projects/{pid}", json={"name": "renamed"})
    assert client.get(f"/api/projects/{pid}").json()["display"]["body_styles"] == [STYLE]
    client.patch(f"/api/projects/{pid}", json={"display": {"body_styles": []}})
    assert client.get(f"/api/projects/{pid}").json()["display"]["body_styles"] == []
    client.delete(f"/api/projects/{pid}")


def test_patch_display_validation():
    p = _project()
    pid = p["id"]
    bad = [
        {**STYLE, "color": "red"},
        {**STYLE, "opacity": 1.5},
        {**STYLE, "opacity": -0.1},
        {**STYLE, "entity": {"dim": 2, "tag": 1}},
    ]
    for b in bad:
        r = client.patch(f"/api/projects/{pid}", json={"display": {"body_styles": [b]}})
        assert r.status_code == 422, (b, r.text)
    assert client.get(f"/api/projects/{pid}").json()["display"]["body_styles"] == []
    client.delete(f"/api/projects/{pid}")


def test_old_project_json_without_display_loads():
    from mesh0_mesher.models import Project

    p = Project.model_validate({"id": "prj_old", "name": "old"})
    assert p.display.body_styles == []
