"""locate: the README locator rule on the bracket sample, and agreement with harness/locate.ts when it is present."""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from conftest import ROOT, needs_service, run_oracle

LOCATORS = {
    "top_plate": {"dim": 2, "point": [5, 35, 10], "normal": [0, 0, 1]},
    "bottom": {"dim": 2, "point": [60, 5, 0], "normal": [0, 0, -1]},
    "bottom_sign_flipped": {"dim": 2, "point": [60, 5, 0], "normal": [0, 0, 1]},
    "side_x0": {"dim": 2, "point": [0, 35, 5], "normal": [-1, 0, 0]},
    "hole": {"dim": 2, "point": [20.5, 15, 5]},
    "boss_top": {"dim": 2, "point": [73, 35, 32], "normal": [0, 0, 1]},
    "boss_side": {"dim": 2, "point": [78, 35, 20]},
    "edge": {"dim": 1, "point": [0, 0, 5]},
    "vertex": {"dim": 0, "point": [0, 0, 0]},
    "body": {"dim": 3, "point": [5, 5, 5]},
    "corner_ambiguous": {"dim": 2, "point": [0, 0, 5]},
    "far": {"dim": 2, "point": [500, 0, 0]},
    "no_vertex": {"dim": 0, "point": [1, 1, 1]},
}


@pytest.fixture(scope="module")
def located(bracket_topology):
    topo, out = bracket_topology
    res, code = run_oracle("locate", {"topology": str(out / "topology.json"), "tessellation": str(out / "tess.m0b"), "locators": LOCATORS})
    assert res["status"] != "error", res.get("traceback")
    return topo, out, res


@needs_service
def test_faces_edges_vertices_bodies_resolve(located):
    topo, _, res = located
    tags = res["tags"]
    face = {f["tag"]: f for f in topo["faces"]}
    assert face[tags["top_plate"]]["type"] == "Plane" and face[tags["top_plate"]]["bbox"][2] == pytest.approx(10, abs=1e-6)
    assert face[tags["bottom"]]["bbox"][5] == pytest.approx(0, abs=1e-6)
    assert tags["bottom_sign_flipped"] == tags["bottom"]            # sign-ignoring fallback
    assert face[tags["side_x0"]]["bbox"][3] == pytest.approx(0, abs=1e-6)
    assert face[tags["hole"]]["type"] == "Cylinder" and face[tags["hole"]]["bbox"][3] == pytest.approx(20.5, abs=1e-3)
    assert face[tags["boss_top"]]["bbox"][2] == pytest.approx(32, abs=1e-6)
    assert face[tags["boss_side"]]["type"] == "Cylinder"
    edge = {e["tag"]: e for e in topo["edges"]}[tags["edge"]]
    assert edge["length"] == pytest.approx(10, abs=1e-6)
    vert = {v["tag"]: v for v in topo["vertices"]}[tags["vertex"]]
    assert vert["xyz"] == pytest.approx([0, 0, 0], abs=1e-6)
    assert tags["body"] == topo["bodies"][0]["tag"]


@needs_service
def test_errors_are_never_guesses(located):
    _, _, res = located
    assert res["status"] == "fail"
    for name in ("corner_ambiguous", "far", "no_vertex"):
        assert res["tags"][name] is None
    assert "ambiguous" in res["details"]["corner_ambiguous"]["error"]
    assert "within" in res["details"]["far"]["error"]


@needs_service
def test_bbox_fallback_without_tessellation(bracket_topology):
    _, out = bracket_topology
    res, _ = run_oracle("locate", {"topology": str(out / "topology.json"),
                                   "locators": {"side": {"dim": 2, "point": [0, 35, 5]}, "boss_top": LOCATORS["boss_top"]}})
    assert res["tags"]["side"] is not None
    assert res["tags"]["boss_top"] is None and "bbox" in res["details"]["boss_top"]["error"]


@needs_service
@pytest.mark.skipif(not (ROOT / "tests/agentic/harness/locate.ts").exists() or not shutil.which("node"),
                    reason="harness/locate.ts (lane 1C) or node is not available")
def test_python_and_typescript_resolvers_agree(located, tmp_path):
    _, out, res = located
    (tmp_path / "loc.json").write_text(json.dumps(LOCATORS))
    script = tmp_path / "run.ts"
    script.write_text(
        f"import {{ readFileSync }} from 'node:fs'\nimport {{ locateAll }} from '{ROOT / 'tests/agentic/harness/locate.ts'}'\n"
        f"const b = readFileSync('{out / 'tess.m0b'}')\n"
        f"const r = locateAll(JSON.parse(readFileSync('{out / 'topology.json'}', 'utf8')), JSON.parse(readFileSync('{tmp_path / 'loc.json'}', 'utf8')),"
        " b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength))\n"
        "console.log(JSON.stringify(Object.fromEntries(Object.entries(r.tags).map(([k, v]) => [k, v.tag]))))\n")
    p = subprocess.run(["node", str(script)], capture_output=True, text=True, cwd=ROOT, timeout=120)
    assert p.returncode == 0, p.stderr[-2000:]
    ts = json.loads(p.stdout.strip().splitlines()[-1])
    py = {k: v for k, v in res["tags"].items() if v is not None}
    assert ts == py
