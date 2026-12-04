"""PR-05 (F-18, F-19, F-42, N-1, N-2): virtual topology is safe and no deck carries a free node.

* A compound whose members meet at more than VT_MAX_ANGLE (B05 side + bottom, 90 degrees; every E-pair canonical
  setting) is skipped with a warning instead of crashing (threads=4) or stalling the quadratic optimiser.
* A tangent compound (B05 side + fillet) meshes in both orders with 4 threads; quadratic elements get straight mid-side
  nodes; the internal edge is gone from the mesh (.msh included) and the faces keep their own elements.
* Nodes no element uses are dropped before quality, deck and viewer (virtual topology and prism-layer leftovers).
"""
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from mesh0_mesher.worker.mesh_worker import VT_MAX_ANGLE, compact_nodes

ROOT = Path(__file__).resolve().parents[1]
CORPUS = ROOT.parents[1] / "tests" / "corpus"
B05 = CORPUS / "B" / "B05_selection_fixture.step"
A06 = CORPUS / "A" / "A06_cantilever_200x20x20.step"
# B05 face tags (gmsh 4.15 OCC import): 6 side_ymin (plane), 3 fillet_x0 (cylinder, tangent to 6 along curve 31),
# 5 bottom (plane, 90 degrees to 6 along curve 34)
SIDE, FILLET, BOTTOM, INTERNAL = 6, 3, 5, 31


# --- pure helper ------------------------------------------------------------------------------------------------------
def test_compact_nodes_drops_unused_and_composes_the_lookup():
    coords = np.arange(18, dtype=float).reshape(6, 3)
    lut = np.array([-1, 0, 1, 2, 3, 4, 5, -1])  # gmsh tags 1..6
    a = np.array([[0, 2, 4]])
    b = np.array([[4, 5, 2]])
    out, lut2 = compact_nodes(coords, lut, [a, b])  # nodes 1 and 3 unused
    assert out.tolist() == coords[[0, 2, 4, 5]].tolist()
    assert a.tolist() == [[0, 1, 2]] and b.tolist() == [[2, 3, 1]]
    assert lut2.tolist() == [-1, 0, -1, 1, -1, 2, 3, -1]
    # nothing to drop: same objects back
    c = np.array([[0, 1, 2, 3]])
    out2, lut3 = compact_nodes(out, lut2, [c])
    assert out2 is out and lut3 is lut2


# --- geometry checks --------------------------------------------------------------------------------------------------
@pytest.mark.skipif(not B05.exists(), reason="QA corpus not present")
def test_compound_crease_and_dissolved_entities():
    import gmsh

    from mesh0_mesher.worker.geometry_io import init_gmsh
    from mesh0_mesher.worker.mesh_worker import _dissolved_entities, compound_crease

    init_gmsh(1)
    try:
        gmsh.model.add("b05")
        gmsh.model.occ.importShapes(str(B05))
        gmsh.model.occ.synchronize()
        assert gmsh.model.getType(2, SIDE) == "Plane" and gmsh.model.getType(2, FILLET) == "Cylinder"
        angle, connected = compound_crease(2, [SIDE, FILLET])
        assert connected and angle < 1.0
        angle, connected = compound_crease(2, [SIDE, BOTTOM])
        assert connected and abs(angle - 90) < 1e-6 and angle > VT_MAX_ANGLE
        far = next(t for _, t in gmsh.model.getEntities(2) if t not in (SIDE, FILLET)
                   and not ({abs(c) for _, c in gmsh.model.getBoundary([(2, t)], oriented=False)}
                            & {abs(c) for _, c in gmsh.model.getBoundary([(2, SIDE)], oriented=False)}))
        assert compound_crease(2, [SIDE, far])[1] is False
        assert _dissolved_entities([(2, [SIDE, FILLET])]) == [(1, INTERNAL)]
    finally:
        gmsh.finalize()


# --- worker -----------------------------------------------------------------------------------------------------------
def _run(job_dir: Path, source: Path, settings: dict, timeout: float = 120) -> tuple[int, list[dict]]:
    job_dir.mkdir(parents=True, exist_ok=True)
    payload = {"source_path": str(source), "filename": source.name, "settings": settings, "out_dir": str(job_dir / "out"), "mode": "mesh"}
    (job_dir / "input.json").write_text(json.dumps(payload))
    p = subprocess.run([sys.executable, "-m", "mesh0_mesher.worker.mesh_worker", str(job_dir)], cwd=ROOT, capture_output=True,
                       text=True, timeout=timeout)
    events = []
    for line in p.stdout.splitlines():
        if line.startswith("{"):
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    return p.returncode, events


def _summary(code: int, ev: list[dict]) -> dict:
    assert code == 0, [e for e in ev if e.get("event") == "error"]
    return next(e for e in ev if e["event"] == "result")["summary"]


def _node_rule(summary: dict, rule: str) -> int:
    return next(r["count"] for r in summary["gates"]["rules"] if r["id"] == rule)


def _deck_unused_nodes(inp: Path) -> int:
    """Nodes of the *NODE block that no element of the deck references. Element rows are id + up to 15 nodes, with the
    rest on continuation lines (quadratic wedges/hexes); a row ending in ',' continues."""
    nodes, used = set(), set()
    section, cont = None, False
    for line in inp.read_text().splitlines():
        if line.startswith("*"):
            head = line.upper().split(",")[0].strip()
            section = "node" if head == "*NODE" else "element" if head == "*ELEMENT" else None
            cont = False
            continue
        vals = [v.strip() for v in line.split(",") if v.strip()]
        if not vals:
            continue
        if section == "node":
            nodes.add(int(vals[0]))
        elif section == "element":
            ids = [int(v) for v in vals]
            used.update(ids if cont else ids[1:])
            cont = line.rstrip().endswith(",")
    return len(nodes - used)


def _msh_check(msh: Path) -> tuple[int, int, dict[int, int]]:
    """(nodes no element uses, nodes on the open internal curve 31, 2D element count per face) of a .msh file."""
    import gmsh

    from mesh0_mesher.worker.geometry_io import init_gmsh

    init_gmsh(1)
    try:
        gmsh.model.add("ref")
        gmsh.model.occ.importShapes(str(B05))
        gmsh.model.occ.synchronize()
        lo, hi = gmsh.model.getParametrizationBounds(1, INTERNAL)
        a = np.asarray(gmsh.model.getValue(1, INTERNAL, list(lo)))
        b = np.asarray(gmsh.model.getValue(1, INTERNAL, list(hi)))
        gmsh.clear()
        gmsh.open(str(msh))
        tags, xyz, _ = gmsh.model.mesh.getNodes()
        xyz = np.asarray(xyz).reshape(-1, 3)
        used = np.unique(np.concatenate([np.asarray(n) for n in gmsh.model.mesh.getElements()[2]]))
        ab = b - a
        L = float(np.linalg.norm(ab))
        t = np.clip((xyz - a) @ ab / (L * L), 0, 1)
        d = np.linalg.norm(xyz - (a + t[:, None] * ab), axis=1)
        on_edge = int(((d <= 1e-4) & (t * L > 0.5) & (t * L < L - 0.5)).sum())
        faces = {f: sum(len(x) for x in gmsh.model.mesh.getElements(2, f)[1]) for f in (SIDE, FILLET)}
        return int(len(np.setdiff1d(tags, used))), on_edge, faces
    finally:
        gmsh.finalize()


@pytest.mark.skipif(not B05.exists(), reason="QA corpus not present")
@pytest.mark.parametrize("order", [1, 2])
def test_b05_tangent_pair_meshes_without_the_internal_edge(tmp_path, order):
    settings = {"global_settings": {"element_order": order, "threads": 4},
                "virtual_topology": [{"name": "side + fillet", "dim": 2, "tags": [SIDE, FILLET]}],
                "named_selections": [{"name": "SIDE", "entities": [{"dim": 2, "tag": SIDE}]}]}
    r = _summary(*_run(tmp_path / "j", B05, settings))
    assert _node_rule(r, "free_nodes") == 0 and _node_rule(r, "duplicate_nodes") == 0
    assert not any("ignored" in w for w in r["warnings"]), r["warnings"]
    assert any("straight mid-side nodes" in w for w in r["warnings"]) == (order == 2)
    out = tmp_path / "j" / "out"
    assert _deck_unused_nodes(out / "mesh.inp") == 0
    orphans, on_edge, faces = _msh_check(out / "mesh.msh")
    assert orphans == 0 and on_edge == 0
    assert faces[SIDE] > 0 and faces[FILLET] > 0  # the compound mesh is back on the original faces
    inp = (out / "mesh.inp").read_text()
    assert "*NSET, NSET=SIDE\n" in inp and "*SURFACE, NAME=SIDE, TYPE=ELEMENT\n" in inp


@pytest.mark.skipif(not B05.exists(), reason="QA corpus not present")
def test_b05_perpendicular_pair_is_skipped_not_crashed(tmp_path):
    settings = {"global_settings": {"threads": 4},
                "virtual_topology": [{"name": "side + bottom", "dim": 2, "tags": [SIDE, BOTTOM]}]}
    r = _summary(*_run(tmp_path / "j", B05, settings, timeout=60))
    w = [x for x in r["warnings"] if x.startswith("Virtual topology 'side + bottom' ignored")]
    assert len(w) == 1 and "90°" in w[0], r["warnings"]
    assert _node_rule(r, "free_nodes") == 0


@pytest.mark.skipif(not A06.exists(), reason="QA corpus not present")
def test_a06_body_layers_leave_no_free_or_duplicate_nodes(tmp_path):
    settings = {"global_settings": {"element_order": 2, "threads": 1},
                "inflation_controls": [{"scope": "body", "entities": [{"dim": 3, "tag": 1}], "first_layer_thickness": 0.2,
                                        "growth_rate": 1.2, "num_layers": 3, "method": "prism_layers"}]}
    r = _summary(*_run(tmp_path / "j", A06, settings, timeout=300))
    assert _node_rule(r, "free_nodes") == 0 and _node_rule(r, "duplicate_nodes") == 0
    assert _deck_unused_nodes(tmp_path / "j" / "out" / "mesh.inp") == 0
