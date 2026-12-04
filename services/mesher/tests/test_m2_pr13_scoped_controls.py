"""PR-13 (F-23): the engine resolves sizing and inflation controls scoped by a named selection, so an API client that
sends a stale `entities` list gets the set's current entities (twin: apps/web/tests/m2-pr13-scoped-controls.test.ts)."""
from mesh0_mesher.models import MeshSettings
from mesh0_mesher.worker.scoped_controls import resolve_scoped_controls
from test_pipeline import _mesh

SET = {"id": "sel1", "name": "Holes", "entities": [{"dim": 2, "tag": 4}, {"dim": 2, "tag": 7}, {"dim": 1, "tag": 3}, {"dim": 3, "tag": 1}]}


def _ents(c):
    return [(e.dim, e.tag) for e in c.entities]


def test_scoped_controls_take_the_set_entities_by_dimension():
    s = MeshSettings.model_validate({
        "named_selections": [SET],
        "sizing_controls": [
            {"id": "s1", "kind": "face", "entities": [{"dim": 2, "tag": 99}], "named_selection": "sel1"},
            {"id": "s2", "kind": "edge", "named_selection": "sel1"},
            {"id": "s3", "kind": "body", "named_selection": "sel1"},
            {"id": "s4", "kind": "vertex", "entities": [{"dim": 0, "tag": 5}], "named_selection": "sel1"},
            {"id": "s5", "kind": "face", "entities": [{"dim": 2, "tag": 5}]},
        ],
        "inflation_controls": [{"id": "i1", "named_selection": "sel1"}, {"id": "i2", "scope": "body", "named_selection": "sel1"}],
    })
    r = resolve_scoped_controls(s)
    assert [_ents(c) for c in r.sizing_controls] == [[(2, 4), (2, 7)], [(1, 3)], [(3, 1)], [], [(2, 5)]]
    assert [_ents(c) for c in r.inflation_controls] == [[(2, 4), (2, 7)], [(3, 1)]]
    assert all(c.named_selection == "sel1" for c in r.sizing_controls[:4])
    assert _ents(s.sizing_controls[0]) == [(2, 99)], "the input settings are not mutated"


def test_deleted_set_keeps_last_entities_and_unlinks():
    s = MeshSettings.model_validate({"sizing_controls": [{"kind": "face", "entities": [{"dim": 2, "tag": 8}], "named_selection": "gone"}]})
    r = resolve_scoped_controls(s)
    assert _ents(r.sizing_controls[0]) == [(2, 8)] and r.sizing_controls[0].named_selection is None


def test_nothing_scoped_returns_the_same_object():
    s = MeshSettings.model_validate({"sizing_controls": [{"kind": "face", "entities": [{"dim": 2, "tag": 8}]}], "named_selections": [SET]})
    assert resolve_scoped_controls(s) is s


def _settings(control: dict) -> dict:
    return {"global_settings": {"fineness": 0.3, "threads": 1, "algorithm_3d": "delaunay"},
            "named_selections": [{"id": "ns_holes", "name": "HOLES", "entities": [{"dim": 2, "tag": 3}]}],
            "sizing_controls": [{"kind": "face", "element_size": 0.5, **control}]}


def test_mesh_job_resolves_a_stale_scoped_control(tmp_path):
    """A job sent straight to the worker with a stale entity list meshes exactly like one with the set's entities."""
    direct, _ = _mesh(tmp_path / "a", "bracket", _settings({"entities": [{"dim": 2, "tag": 2}], "named_selection": "ns_holes"}))
    resolved, _ = _mesh(tmp_path / "b", "bracket", _settings({"entities": [{"dim": 2, "tag": 3}]}))
    stale, _ = _mesh(tmp_path / "c", "bracket", _settings({"entities": [{"dim": 2, "tag": 2}]}))
    assert direct["summary"]["num_elements"] == resolved["summary"]["num_elements"]
    assert direct["summary"]["num_nodes"] == resolved["summary"]["num_nodes"]
    assert stale["summary"]["num_elements"] != resolved["summary"]["num_elements"], "faces 2 and 3 must refine differently"


def test_estimate_job_resolves_a_stale_scoped_control(tmp_path):
    direct, _ = _mesh(tmp_path / "a", "bracket", _settings({"entities": [{"dim": 2, "tag": 2}], "named_selection": "ns_holes"}), mode="estimate")
    resolved, _ = _mesh(tmp_path / "b", "bracket", _settings({"entities": [{"dim": 2, "tag": 3}]}), mode="estimate")
    assert direct["estimate"] == resolved["estimate"]
