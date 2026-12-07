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
    assert "topology_path" not in r  # no server paths in results
    out = tmp_path / "g" / "out"
    topo = json.loads((out / "topology.json").read_text())
    assert topo["stats"]["bodies"] == expected_bodies
    assert topo["stats"]["faces"] > 5 and topo["diagonal"] > 0
    from mesh0_mesher.worker.binary import unpack

    buffers, meta = unpack((out / "tess.m0b").read_bytes())
    assert buffers["positions"].shape[0] == buffers["faceId"].shape[0] == buffers["normals"].shape[0]
    assert buffers["indices"].max() < buffers["positions"].shape[0]
    assert len(meta["faces"]) == topo["stats"]["faces"]
    if sample == "tiny_features":
        kinds = {f["kind"] for f in topo["small_features"]}
        assert "short_edge" in kinds and "sliver_face" in kinds


def _mesh(tmp_path, sample, settings, mode="mesh", **extra):
    ev = run_worker("mesh0_mesher.worker.mesh_worker", tmp_path / "m",
                    {"source_path": str(SAMPLES / f"{sample}.step"), "filename": f"{sample}.step", "settings": settings,
                     "out_dir": str(tmp_path / "m" / "out"), "mode": mode, "body_names": {"1": "Main"}, "mesh_name": "t", **extra})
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
    g = s["gates"]
    assert g["verdict"] in ("pass", "warn") and buffers["q_gate"].shape == (n,) and s["dof"] == 3 * meta["num_nodes"]
    assert ("*ELSET, ELSET=QUALITY_WARN" in inp) == (g["warned_elements"] > 0)
    assert {q["name"] for q in s["quality"]} >= {"min_angle", "max_angle", "shape_factor"} and all("tail" in q for q in s["quality"])
    assert buffers["skinElem"].max() < n and buffers["skinTris"].max() < meta["num_nodes"]
    assert (out / "mesh.msh").stat().st_size > 1000  # vtk/unv/bdf are derived on demand


def test_mesh_hex_and_surface(tmp_path):
    r, out = _mesh(tmp_path / "h", "bracket", {"global_settings": {"element_type": "hexahedral", "hex_method": "subdivision", "element_order": 1, "fineness": 0.2}})
    assert set(r["summary"]["element_counts"]) == {"C3D8"}  # full integration by default for subdivision hexes (F-3)
    deck = (out / "mesh.inp").read_text()
    assert "*ELEMENT, TYPE=C3D8" in deck and "TYPE=C3D8I" not in deck
    # the set 36 deg angle: gmsh 4.15.2 segfaults in Blossom recombination (Frontal-Delaunay for quads) on the bracket's
    # cylinder face 14 at 25-33 deg, which the automatic angle gives at fineness 0.2 (PR-20, reported as a finding)
    r, _ = _mesh(tmp_path / "s", "bracket", {"global_settings": {"element_type": "surface_quad", "element_order": 1, "fineness": 0.2, "curvature_auto": False}})
    assert "S4" in r["summary"]["element_counts"]


def test_hxt_failure_retries_with_delaunay(tmp_path):
    # compounding the fillet (face 2) with the boss cylinder (face 11) makes HXT fail boundary recovery
    settings = {"global_settings": {"element_order": 1, "fineness": 0.3}, "virtual_topology": [{"dim": 2, "tags": [2, 11]}]}
    r, _ = _mesh(tmp_path, "bracket", settings)
    assert set(r["summary"]["element_counts"]) == {"C3D4"} and r["summary"]["num_elements"] > 1000
    assert any("retrying with the Delaunay algorithm" in w for w in r["summary"]["warnings"])


def _element_volume_sum(buffers, meta):
    nodes = buffers["nodes"].astype(np.float64)
    total = 0.0
    for t in meta["types"]:
        conn = buffers[t["buffer"]]
        if t["corners"] == 4:
            p = nodes[conn]
            total += np.abs(np.einsum("ij,ij->i", p[:, 1] - p[:, 0], np.cross(p[:, 2] - p[:, 0], p[:, 3] - p[:, 0]))).sum() / 6
        elif t["corners"] == 6:  # wedge: split into 3 tets
            p = nodes[conn]
            for a, b, c, d in [(0, 1, 2, 3), (1, 2, 3, 4), (2, 3, 4, 5)]:
                total += np.abs(np.einsum("ij,ij->i", p[:, b] - p[:, a], np.cross(p[:, c] - p[:, a], p[:, d] - p[:, a]))).sum() / 6
    return total


def test_prism_layers(tmp_path):
    settings = {"global_settings": {"element_order": 1, "fineness": 0.3},
                "inflation_controls": [{"scope": "body", "entities": [{"dim": 3, "tag": 1}], "first_layer_thickness": 0.4, "growth_rate": 1.3, "num_layers": 3}]}
    r, out = _mesh(tmp_path, "bracket", settings)
    assert "C3D6" in r["summary"]["element_counts"] and "C3D4" in r["summary"]["element_counts"]
    assert "*ELEMENT, TYPE=C3D6" in (out / "mesh.inp").read_text()
    # layers must lie INSIDE the part: node bbox within the CAD bbox and summed volume ~ CAD volume
    from mesh0_mesher.worker.binary import unpack

    buffers, meta = unpack((out / "mesh.m0b").read_bytes())
    nodes = buffers["nodes"]
    bb = meta["bbox"]
    eps = 1e-3
    assert nodes.min(axis=0).tolist() >= [bb[0] - eps, bb[1] - eps, bb[2] - eps]
    assert nodes.max(axis=0).tolist() <= [bb[3] + eps, bb[4] + eps, bb[5] + eps]
    vol = _element_volume_sum(buffers, meta)
    assert abs(vol - 94675.5) / 94675.5 < 0.03, vol


def test_prism_layers_quadratic_and_thick_fallback(tmp_path):
    # quadratic + layers must finish (straight mid-side nodes) and a too-thick layer stack falls back with a warning
    settings = {"global_settings": {"element_order": 2, "fineness": 0.3},
                "inflation_controls": [{"scope": "body", "entities": [{"dim": 3, "tag": 1}], "first_layer_thickness": 0.3, "growth_rate": 1.2, "num_layers": 2}]}
    r, _ = _mesh(tmp_path / "q", "bracket", settings)
    assert "C3D15" in r["summary"]["element_counts"]
    thick = {"global_settings": {"element_order": 1, "fineness": 0.3},
             "inflation_controls": [{"scope": "body", "entities": [{"dim": 3, "tag": 1}], "first_layer_thickness": 2.0, "growth_rate": 1.3, "num_layers": 5}]}
    r, _ = _mesh(tmp_path / "t", "bracket", thick)
    assert "C3D6" not in r["summary"]["element_counts"]
    assert any("graded" in w for w in r["summary"]["warnings"])


def test_local_sizing_below_global_min_is_honoured(tmp_path):
    settings = {"global_settings": {"element_order": 1, "fineness": 0.3},
                "sizing_controls": [{"kind": "face", "entities": [{"dim": 2, "tag": 1}], "element_size": 0.3}]}
    # ~770 k linear tets: over the beta's 500 k per-part cap (PR-P3), within the 1 M ceiling
    r, out = _mesh(tmp_path, "bracket", settings, max_tets_per_part=1_000_000)
    from mesh0_mesher.worker.binary import unpack

    buffers, meta = unpack((out / "mesh.m0b").read_bytes())
    tris = buffers["skinTris"][buffers["skinFace"] == 1]
    nodes = buffers["nodes"]
    e = np.linalg.norm(nodes[tris[:, 0]] - nodes[tris[:, 1]], axis=1)
    assert e.mean() < 0.45, e.mean()


def test_hex20_lines_fit_calculix(tmp_path):
    r, out = _mesh(tmp_path, "bracket", {"global_settings": {"element_type": "hexahedral", "hex_method": "subdivision", "element_order": 2, "fineness": 0.15}})
    assert set(r["summary"]["element_counts"]) == {"C3D20R"}  # reduced integration by default for quadratic hexes
    assert "*ELEMENT, TYPE=C3D20R" in (out / "mesh.inp").read_text()
    for line in (out / "mesh.inp").read_text().splitlines():
        if line and not line.startswith("*"):
            assert len([x for x in line.split(",") if x.strip()]) <= 16, line


def test_multibody_conformal(tmp_path):
    r, out = _mesh(tmp_path, "housing", {"global_settings": {"element_order": 1, "fineness": 0.3},
                                          "inflation_controls": [{"scope": "body", "entities": [{"dim": 3, "tag": 2}], "first_layer_thickness": 0.2, "growth_rate": 1.2, "num_layers": 2}]})
    assert len(r["summary"]["per_body"]) == 4
    assert any("interface" in w for w in r["summary"]["warnings"])  # shared faces excluded from the layers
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


def test_interfaces_overlaps_and_gaps(tmp_path):
    ev = run_worker("mesh0_mesher.worker.geometry_worker", tmp_path / "g",
                    {"source_path": str(SAMPLES / "interference.step"), "filename": "interference.step", "healing": {}, "out_dir": str(tmp_path / "g" / "out")})
    topo = json.loads((tmp_path / "g" / "out" / "topology.json").read_text())
    assert result_of(ev)["stats"]["overlaps"] == 1
    # A and B overlap (their overlap region becomes a fifth body), D rests on A, C is 0.05 mm from B
    assert topo["stats"]["bodies"] == 5
    kinds = sorted(i["kind"] for i in topo["interfaces"])
    assert kinds == ["contact", "overlap"]
    overlap = next(i for i in topo["interfaces"] if i["kind"] == "overlap")
    assert overlap["volume"] == pytest.approx(6000.0, rel=1e-6)
    assert len(overlap["overlap_bodies"]) == 1 and overlap["face_tags"]
    vol = {b["tag"]: b["volume"] for b in topo["bodies"]}
    assert vol[overlap["overlap_bodies"][0]] == pytest.approx(6000.0, rel=1e-6)
    assert vol[overlap["body_a"]] == pytest.approx(18000.0) and vol[overlap["body_b"]] == pytest.approx(18000.0)
    contact = next(i for i in topo["interfaces"] if i["kind"] == "contact")
    assert contact["area"] == pytest.approx(750.0) and sorted(round(vol[contact[k]]) for k in ("body_a", "body_b")) == [7500, 18000]
    assert len(topo["gaps"]) == 1
    gap = topo["gaps"][0]
    assert gap["distance"] == pytest.approx(0.05, abs=1e-9)
    assert sorted(round(vol[gap[k]]) for k in ("body_a", "body_b")) == [12000, 18000]
    # within the default 0.1 mm gap tolerance only; a tighter tolerance drops the gap
    run_worker("mesh0_mesher.worker.geometry_worker", tmp_path / "h",
               {"source_path": str(SAMPLES / "interference.step"), "filename": "interference.step", "healing": {"gap_tolerance": 0.01},
                "out_dir": str(tmp_path / "h" / "out")})
    assert json.loads((tmp_path / "h" / "out" / "topology.json").read_text())["gaps"] == []


def test_housing_contacts_from_shared_faces(tmp_path):
    run_worker("mesh0_mesher.worker.geometry_worker", tmp_path / "g",
               {"source_path": str(SAMPLES / "housing.step"), "filename": "housing.step", "healing": {}, "out_dir": str(tmp_path / "g" / "out")})
    topo = json.loads((tmp_path / "g" / "out" / "topology.json").read_text())
    assert [i["kind"] for i in topo["interfaces"]] == ["contact"] * 3
    faces = {f["tag"]: f for f in topo["faces"]}
    for i in topo["interfaces"]:
        assert all(sorted(faces[t]["body_tags"]) == [i["body_a"], i["body_b"]] for t in i["face_tags"])


@pytest.mark.parametrize("sample", ["interference", "housing"])
def test_interface_detection_keeps_entity_tags(sample):
    """The mesh job imports without the checks: both must produce the same model, tag for tag."""
    code = f"""
import json, gmsh
from mesh0_mesher.models import HealingSettings
from mesh0_mesher.worker.geometry_io import init_gmsh, load_geometry
init_gmsh()
out = []
for detect in (False, True):
    gmsh.model.add(str(detect))
    load_geometry({str(SAMPLES / f'{sample}.step')!r}, HealingSettings(), log=lambda *a: None, detect_interfaces=detect)
    out.append([[list(e) for e in gmsh.model.getEntities(d)] + [list(gmsh.model.getBoundingBox(*e)) for e in gmsh.model.getEntities(d)] for d in range(4)])
    gmsh.model.remove()
print(json.dumps(out))
"""
    p = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
    assert p.returncode == 0, p.stderr[-2000:]
    plain, detected = json.loads(p.stdout.strip().splitlines()[-1])
    assert plain == detected


def _elements_through_thickness(out: Path, thickness: float) -> float:
    """thickness / median z-extent of the tets: about 1 when tets span a sheet, n when there are n elements through it."""
    from mesh0_mesher.worker.binary import unpack

    buffers, meta = unpack((out / "mesh.m0b").read_bytes())
    nodes = buffers["nodes"].reshape(-1, 3)
    t = next(t for t in meta["types"] if t["corners"] == 4)
    z = nodes[buffers[t["buffer"]].reshape(-1, t["corners"])[:, :4]][:, :, 2]
    return thickness / float(np.median(z.max(axis=1) - z.min(axis=1)))


def test_proximity_pairs_on_thin_plate():
    """The 2 mm sheet pairs its top and bottom faces; the 3 mm slot pairs its two walls."""
    import gmsh

    from mesh0_mesher.models import GlobalMeshSettings, HealingSettings
    from mesh0_mesher.worker.geometry_io import load_geometry, model_bbox
    from mesh0_mesher.worker.sizing import find_proximity, proximity_limit, resolve_sizes

    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        load_geometry(str(SAMPLES / "thin_plate.step"), HealingSettings(), log=lambda *a, **k: None)
        _, diag = model_bbox()
        gs = GlobalMeshSettings()
        hmax, _ = resolve_sizes(gs, diag)
        pairs = find_proximity(proximity_limit(gs, hmax), diag)
    finally:
        gmsh.finalize()
    assert sorted(round(g, 6) for _, _, g in pairs) == [2.0, 3.0], pairs


def test_proximity_refines_through_thin_plate(tmp_path):
    base = {"element_order": 1, "threads": 1}
    _, out_off = _mesh(tmp_path / "off", "thin_plate", {"global_settings": base})
    _, out_on = _mesh(tmp_path / "on", "thin_plate", {"global_settings": {**base, "capture_proximity": True}})
    # size field gap / 3 across the 2 mm sheet; unstructured tets come out ~1.2x the field size, so ~2.5 through it
    assert _elements_through_thickness(out_off, 2.0) < 1.2
    assert _elements_through_thickness(out_on, 2.0) > 2.2, _elements_through_thickness(out_on, 2.0)


def test_proximity_detection_is_cheap_on_housing(tmp_path):
    """Detection alone (cells_across=1 finds no gap under hmax on housing) adds < 30% to the job's wall time."""
    def wall(sub, gs):
        r, _ = _mesh(tmp_path / sub, "housing", {"global_settings": {"element_order": 1, "threads": 1, **gs}})
        return r["summary"]["wall_seconds"]

    off = min(wall(f"off{i}", {}) for i in range(2))
    on = min(wall(f"on{i}", {"capture_proximity": True, "proximity_cells_across": 1}) for i in range(2))
    assert on < off * 1.3, (on, off)


def _metres_copy(tmp_path: Path, sample: str = "bracket") -> Path:
    """The sample with its STEP header declaring metres instead of millimetres (same numbers)."""
    text = (SAMPLES / f"{sample}.step").read_text(encoding="latin-1")
    assert "SI_UNIT(.MILLI.,.METRE.)" in text
    dest = tmp_path / f"{sample}_m.step"
    dest.write_text(text.replace("SI_UNIT(.MILLI.,.METRE.)", "SI_UNIT($,.METRE.)"), encoding="latin-1")
    return dest


def _topology(tmp_path, path: Path, healing: dict) -> dict:
    out = tmp_path / "g" / "out"
    run_worker("mesh0_mesher.worker.geometry_worker", tmp_path / "g",
               {"source_path": str(path), "filename": path.name, "healing": healing, "out_dir": str(out)})
    return json.loads((out / "topology.json").read_text())


@pytest.mark.parametrize("healing,expected_x,units,scale", [
    ({}, 120000.0, "mm", 1.0),                               # declared metres -> converted to mm by OCC
    ({"target_unit": "m"}, 120.0, "m", 0.001),               # model / deck in metres
    ({"source_unit": "mm"}, 120.0, "mm", 0.001),             # file declares metres but was modelled in mm
    ({"scale_factor": 0.5}, 60000.0, "mm", 0.5),             # extra uniform scale
])
def test_units_and_scale(tmp_path, healing, expected_x, units, scale):
    topo = _topology(tmp_path, _metres_copy(tmp_path), healing)
    assert topo["source_units"] == "m"
    assert topo["units"] == units
    assert topo["scale_applied"] == pytest.approx(scale)
    assert topo["bbox"][3] - topo["bbox"][0] == pytest.approx(expected_x, rel=1e-6)
    ref = _topology(tmp_path / "ref", SAMPLES / "bracket.step", {})
    factor = (expected_x / 120.0) ** 3
    assert topo["stats"]["volume"] == pytest.approx(ref["stats"]["volume"] * factor, rel=1e-6)
    body = topo["bodies"][0]
    assert len(body["inertia"]) == 9 and body["inertia"][0] > 0


def test_unitless_format_scaled_by_source_unit(tmp_path):
    import gmsh

    brep = tmp_path / "bracket.brep"
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.occ.importShapes(str(SAMPLES / "bracket.step"))
    gmsh.model.occ.synchronize()
    gmsh.write(str(brep))
    gmsh.finalize()
    topo = _topology(tmp_path, brep, {"source_unit": "in"})
    assert topo["source_units"] is None
    assert topo["bbox"][3] - topo["bbox"][0] == pytest.approx(120.0 * 25.4, rel=1e-6)


def test_deck_declares_unit_system(tmp_path):
    path = _metres_copy(tmp_path)
    ev = run_worker("mesh0_mesher.worker.mesh_worker", tmp_path / "m",
                    {"source_path": str(path), "filename": path.name,
                     "settings": {"healing": {"target_unit": "m"}, "global_settings": {"element_order": 1, "fineness": 0.1}},
                     "out_dir": str(tmp_path / "m" / "out"), "mode": "mesh", "body_names": {}, "mesh_name": "t"})
    result_of(ev)
    deck = (tmp_path / "m" / "out" / "mesh.inp").read_text()
    assert "** Units: m (length). Consistent set: m, N, Pa, kg, s" in deck
    xs = [float(line.split(",")[1]) for line in deck.split("*NODE")[1].split("*")[0].strip().splitlines()[1:] if "," in line]
    assert max(xs) == pytest.approx(120.0, rel=1e-3)


def _skin_edges(out):
    from mesh0_mesher.worker.binary import unpack

    b, _ = unpack((out / "mesh.m0b").read_bytes())
    t, n = b["skinTris"], b["nodes"]
    return np.concatenate([np.linalg.norm(n[t[:, i]] - n[t[:, (i + 1) % 3]], axis=1) for i in range(3)])


def test_small_feature_size_floor(tmp_path):
    # the floor (healing.small_feature_fraction x diagonal) raises the min size: fewer elements, no refinement below it
    off, out_off = _mesh(tmp_path / "off", "tiny_features", {"global_settings": {"element_order": 1, "fineness": 0.3, "size_floor_from_defeature": False}})
    on, out_on = _mesh(tmp_path / "on", "tiny_features", {"global_settings": {"element_order": 1, "fineness": 0.3}})
    s_off, s_on = off["summary"]["sizes"], on["summary"]["sizes"]
    assert s_off["floor"] is None
    diag = float(np.linalg.norm(np.subtract(on["summary"]["bbox"][3:], on["summary"]["bbox"][:3])))
    assert abs(s_on["floor"] - 0.004 * diag) < 1e-6 * diag
    assert s_on["hmin"] == max(s_off["hmin"], s_on["floor"]) and s_on["hmin"] > s_off["hmin"]
    assert on["summary"]["num_elements"] < 0.95 * off["summary"]["num_elements"]
    e_off, e_on = _skin_edges(out_off), _skin_edges(out_on)
    # only edges the geometry itself forces (the 0.15 mm step) stay below the floor
    assert (e_on < 0.7 * s_on["floor"]).mean() < (e_off < 0.7 * s_on["floor"]).mean()
    assert e_on.min() >= 0.15 * 0.99
