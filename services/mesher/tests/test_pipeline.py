"""End-to-end worker tests on the bundled samples (each worker runs in its own process)."""
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "samples"


def run_worker(module: str, job_dir: Path, payload: dict) -> list[dict]:
    job_dir.mkdir(parents=True, exist_ok=True)
    (job_dir / "input.json").write_text(json.dumps(payload))
    p = subprocess.run([sys.executable, "-m", module, str(job_dir)], cwd=ROOT, capture_output=True, text=True)
    events = []
    for line in p.stdout.splitlines():
        if line.startswith("{"):
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    assert p.returncode == 0, f"worker failed: {[e for e in events if e['event']=='error']}\n{p.stderr[-2000:]}"
    return events


def result_of(events):
    return next(e for e in events if e["event"] == "result")


@pytest.mark.parametrize("sample,expected_bodies", [("bracket", 1), ("housing", 4), ("tiny_features", 1)])
def test_geometry_worker(tmp_path, sample, expected_bodies):
    ev = run_worker("mesh0_mesher.worker.geometry_worker", tmp_path / "g",
                    {"source_path": str(SAMPLES / f"{sample}.step"), "filename": f"{sample}.step", "healing": {}, "out_dir": str(tmp_path / "g" / "out")})
    r = result_of(ev)
    topo = json.loads(Path(r["topology_path"]).read_text())
    assert topo["stats"]["bodies"] == expected_bodies
    assert topo["stats"]["faces"] > 5 and topo["diagonal"] > 0
    from mesh0_mesher.worker.binary import unpack

    buffers, meta = unpack(Path(r["tess_path"]).read_bytes())
    assert buffers["positions"].shape[0] == buffers["faceId"].shape[0] == buffers["normals"].shape[0]
    assert buffers["indices"].max() < buffers["positions"].shape[0]
    assert len(meta["faces"]) == topo["stats"]["faces"]
    if sample == "tiny_features":
        kinds = {f["kind"] for f in topo["small_features"]}
        assert "short_edge" in kinds and "sliver_face" in kinds


def _mesh(tmp_path, sample, settings, mode="mesh"):
    ev = run_worker("mesh0_mesher.worker.mesh_worker", tmp_path / "m",
                    {"source_path": str(SAMPLES / f"{sample}.step"), "filename": f"{sample}.step", "settings": settings,
                     "out_dir": str(tmp_path / "m" / "out"), "mode": mode, "body_names": {"1": "Main"}, "mesh_name": "t"})
    return result_of(ev), tmp_path / "m" / "out"


def test_mesh_tet_quadratic_with_controls(tmp_path):
    settings = {
        "global_settings": {"element_order": 2, "fineness": 0.3},
        "sizing_controls": [{"kind": "face", "entities": [{"dim": 2, "tag": 2}], "element_size": 1.0}],
        "named_selections": [{"name": "Fixed", "entities": [{"dim": 2, "tag": 3}]}, {"name": "Body sel", "entities": [{"dim": 3, "tag": 1}]}],
    }
    r, out = _mesh(tmp_path, "bracket", settings)
    s = r["summary"]
    assert set(s["element_counts"]) == {"C3D10"} and s["num_elements"] > 1000
    assert {q["name"] for q in s["quality"]} >= {"sicn", "aspect", "skewness", "jacobian"}
    inp = (out / "mesh.inp").read_text()
    assert "*ELEMENT, TYPE=C3D10" in inp and "*NSET, NSET=FIXED" in inp and "*SURFACE, NAME=FIXED, TYPE=ELEMENT" in inp
    assert "*ELSET, ELSET=BODY_SEL" in inp
    # every surface face reference must point at an existing element with a face id 1..4
    refs = [l for l in inp.split("*SURFACE, NAME=FIXED, TYPE=ELEMENT\n")[1].splitlines() if l and not l.startswith("*")]
    assert refs and all(l.split(",")[1].strip() in {"S1", "S2", "S3", "S4"} for l in refs)
    from mesh0_mesher.worker.binary import unpack

    buffers, meta = unpack((out / "mesh.m0b").read_bytes())
    n = meta["num_elements"]
    assert buffers["q_sicn"].shape == (n,) and buffers["skinTris"].shape[1] == 3
    assert buffers["skinElem"].max() < n and buffers["skinTris"].max() < meta["num_nodes"]
    for f in ("mesh.msh", "mesh.vtk", "mesh.unv", "mesh.bdf"):
        assert (out / f).stat().st_size > 1000


def test_mesh_hex_and_surface(tmp_path):
    r, _ = _mesh(tmp_path / "h", "bracket", {"global_settings": {"element_type": "hexahedral", "element_order": 1, "fineness": 0.2}})
    assert set(r["summary"]["element_counts"]) == {"C3D8"}
    r, _ = _mesh(tmp_path / "s", "bracket", {"global_settings": {"element_type": "surface_quad", "element_order": 1, "fineness": 0.2}})
    assert "S4" in r["summary"]["element_counts"]


def test_prism_layers(tmp_path):
    settings = {"global_settings": {"element_order": 1, "fineness": 0.3},
                "inflation_controls": [{"scope": "body", "entities": [{"dim": 3, "tag": 1}], "first_layer_thickness": 0.4, "growth_rate": 1.3, "num_layers": 3}]}
    r, out = _mesh(tmp_path, "bracket", settings)
    assert "C3D6" in r["summary"]["element_counts"] and "C3D4" in r["summary"]["element_counts"]
    assert "*ELEMENT, TYPE=C3D6" in (out / "mesh.inp").read_text()


def test_multibody_conformal(tmp_path):
    r, out = _mesh(tmp_path, "housing", {"global_settings": {"element_order": 1, "fineness": 0.3}})
    assert len(r["summary"]["per_body"]) == 4
    # conformal: shared nodes => node count below the sum of independent meshes; check no duplicate coordinates
    from mesh0_mesher.worker.binary import unpack

    buffers, meta = unpack((out / "mesh.m0b").read_bytes())
    nodes = buffers["nodes"]
    uniq = np.unique(np.round(nodes, 6), axis=0)
    assert len(uniq) == len(nodes)


def test_estimate_mode(tmp_path):
    r, _ = _mesh(tmp_path, "bracket", {"global_settings": {"element_order": 2}}, mode="estimate")
    est = r["estimate"]
    assert est["elements"] > est["surface_elements"] > 0 and est["nodes"] > est["elements"]
