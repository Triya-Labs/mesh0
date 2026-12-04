"""PR-24a: STEP body names and body-level NS_ named-selection tags (server).

gmsh reads STEP product names through XDE (Geometry.OCCImportLabels). The topology lists every body whose name starts
with NS_ in `cad_named_selections`, and the first import of a project turns each into a body named selection."""
import json
import sys
from pathlib import Path

import gmsh
from fastapi.testclient import TestClient

from mesh0_mesher.main import app
from mesh0_mesher.remap import fingerprint_of
from mesh0_mesher.worker.geometry_worker import cad_named_selections
from test_api import wait_job
from test_operations import split_op
from test_pipeline import run_worker

client = TestClient(app)
CORPUS = Path(__file__).resolve().parents[3] / "tests" / "corpus"
D06 = CORPUS / "D" / "D06_named_assembly.step"
sys.path.insert(0, str(CORPUS))
from generate_corpus import name_step_products  # noqa: E402


def topology(tmp_path: Path, src: Path, name: str = "g", healing: dict | None = None, operations: list | None = None) -> dict:
    job = tmp_path / name
    ev = run_worker("mesh0_mesher.worker.geometry_worker", job, {"source_path": str(src), "filename": src.name, "healing": healing or {},
                                                               "operations": operations or [], "out_dir": str(job / "out")})
    assert (job / "out" / "topology.json").exists(), ev
    return json.loads((job / "out" / "topology.json").read_text())


def body_at(topo: dict, x: float) -> dict:
    return next(b for b in topo["bodies"] if b["bbox"][0] - 1e-6 <= x <= b["bbox"][3] + 1e-6)


def named_step(path: Path, boxes: list[tuple], names: list[str]) -> Path:
    """A STEP of boxes whose products carry the given names (the corpus generator's patch)."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("t")
        for b in boxes:
            gmsh.model.occ.addBox(*b)
        gmsh.model.occ.synchronize()
        gmsh.write(str(path))
    finally:
        gmsh.finalize()
    path.write_text(name_step_products(path.read_text(encoding="latin-1"), names, "asm"), encoding="latin-1")
    return path


def test_ns_prefix_rule():
    bodies = [{"tag": 1, "name": "Bracket"}, {"tag": 2, "name": "NS_fixed"}, {"tag": 3, "name": "NS_fixed"},
              {"tag": 4, "name": "NS_"}, {"tag": 5, "name": "ns_lower"}, {"tag": 6, "name": "NS_load "}]
    assert cad_named_selections(bodies) == [{"name": "fixed", "dim": 3, "tags": [2, 3]}, {"name": "load", "dim": 3, "tags": [6]}]


def test_d06_body_names_and_ns_tag(tmp_path):
    for label, healing in (("default", {}), ("healing_off", {"enabled": False})):
        topo = topology(tmp_path, D06, label, healing)
        names = {round(b["bbox"][0]): b["name"] for b in topo["bodies"]}
        assert names == {0: "Bracket", 75: "Pin", 100: "NS_fixed_support"}, (label, names)
        support = body_at(topo, 110)
        assert topo["cad_named_selections"] == [{"name": "fixed_support", "dim": 3, "tags": [support["tag"]]}], label


def test_unnamed_step_has_no_cad_selections(tmp_path):
    topo = topology(tmp_path, CORPUS / "D" / "D01_bar_format_parity.step")
    assert topo["cad_named_selections"] == []


def test_names_survive_conformal_fragment_and_split(tmp_path):
    # touching parts (C01-style): fragmented into a conformal assembly, names kept
    src = named_step(tmp_path / "touch.step", [(0, 0, 0, 50, 50, 50), (0, 0, 50, 50, 50, 50)], ["lower", "NS_upper"])
    topo = topology(tmp_path, src, "touch")
    assert sorted(b["name"] for b in topo["bodies"]) == ["NS_upper", "lower"]
    assert any(len(f["body_tags"]) == 2 for f in topo["faces"])  # shared contact face
    upper = next(b for b in topo["bodies"] if b["name"] == "NS_upper")
    assert topo["cad_named_selections"] == [{"name": "upper", "dim": 3, "tags": [upper["tag"]]}]
    # a plane split of the NS_ body: both pieces keep the part name, so the tag covers both
    split = topology(tmp_path, src, "split", operations=[split_op({"bodies": [upper], **{k: topo[k] for k in ("faces", "edges", "vertices")}},
                                                                    [25, 25, 75], [1, 0, 0])])
    assert split["operations"][0]["status"] == "applied"
    pieces = [b for b in split["bodies"] if b["bbox"][2] >= 50 - 1e-6]
    assert len(pieces) == 2
    assert sorted(b["name"] for b in split["bodies"]) == ["NS_upper", "NS_upper (2)", "lower"]
    assert split["cad_named_selections"] == [{"name": "upper", "dim": 3, "tags": sorted(b["tag"] for b in pieces)}]


def _upload(pid: str, path: Path) -> dict:
    with open(path, "rb") as f:
        r = client.post(f"/api/projects/{pid}/geometry", files={"file": (path.name, f, "application/step")})
    assert r.status_code == 202, r.text
    j = wait_job(r.json()["id"])
    assert j["status"] == "succeeded", j
    return client.get(f"/api/projects/{pid}").json()


def test_first_import_creates_the_named_selection_once():
    pid = client.post("/api/projects", json={"name": "pr24 d06"}).json()["id"]
    proj = _upload(pid, D06)
    topo = client.get(f"/api/projects/{pid}/geometry/topology").json()
    support = body_at(topo, 110)
    sels = proj["mesh_settings"]["named_selections"]
    assert [s["name"] for s in sels] == ["fixed_support"]
    assert [(e["dim"], e["tag"]) for e in sels[0]["entities"]] == [(3, support["tag"])]
    assert sels[0]["entities"][0]["fingerprint"] == fingerprint_of(topo, 3, support["tag"])
    # re-heal: the remap keeps it, nothing is added
    s = proj["mesh_settings"]
    j = client.post(f"/api/projects/{pid}/geometry/reprocess", json={**s["healing"], "fix_small_edges": False}).json()
    assert wait_job(j["id"])["status"] == "succeeded"
    sels = client.get(f"/api/projects/{pid}").json()["mesh_settings"]["named_selections"]
    assert [s["name"] for s in sels] == ["fixed_support"] and not sels[0]["outdated"] and len(sels[0]["entities"]) == 1
    # a user who deletes it does not get it back on replace
    s = client.get(f"/api/projects/{pid}/mesh-settings").json()
    s["named_selections"] = []
    assert client.put(f"/api/projects/{pid}/mesh-settings", json=s).status_code == 200
    proj = _upload(pid, D06)
    assert proj["mesh_settings"]["named_selections"] == []
    client.delete(f"/api/projects/{pid}")


def test_first_import_keeps_an_existing_selection_of_that_name():
    pid = client.post("/api/projects", json={"name": "pr24 taken"}).json()["id"]
    s = client.get(f"/api/projects/{pid}/mesh-settings").json()
    s["named_selections"] = [{"id": "sel_user", "name": "fixed_support", "entities": []}]
    assert client.put(f"/api/projects/{pid}/mesh-settings", json=s).status_code == 200
    proj = _upload(pid, D06)
    sels = proj["mesh_settings"]["named_selections"]
    assert [(x["id"], x["name"], x["entities"]) for x in sels] == [("sel_user", "fixed_support", [])]
    client.delete(f"/api/projects/{pid}")
