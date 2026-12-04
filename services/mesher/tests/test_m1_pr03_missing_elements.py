"""PR-03 (F-27, C-3): a mesh with missing elements is never a success.

* A volume that produced no elements fails the job (VolumeMeshError -> diagnostics / retries), it does not fall back to
  a surface-only "success".
* Pyramids from body inflation layers are split into tets (4 around a base-centre node when linear, 2 with a diagonal
  mid-node when quadratic; the new node tied to a neighbouring prism face by *EQUATION), so the deck has every element
  and its volume equals the body volume; a deck that would still skip an element type fails the job.
"""
import itertools
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from mesh0_mesher.worker.elements import bilinear_centre_equation, diagonal_rotation, face_centre_equation, split_pyramids_centre, unsupported_types

ROOT = Path(__file__).resolve().parents[1]
CORPUS = ROOT.parents[1] / "tests" / "corpus"
A01 = CORPUS / "A" / "A01_cube_100.step"
F01 = CORPUS / "F" / "F01_self_intersecting.step"


def _vol(p):
    return np.einsum("ij,ij->i", np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]), p[:, 3] - p[:, 0]) / 6


def _pyramid_volume(p):  # base 0-3, apex 4: exact for a planar base
    return _vol(p[:, [0, 1, 2, 4]]) + _vol(p[:, [0, 2, 3, 4]])


# --- pure helpers ---------------------------------------------------------------------------------------------------
BASE = np.array([[-1, -1, 0], [1, -1, 0], [1, 1, 0], [-1, 1, 0], [0, 0, 1]], dtype=float)


def test_split_pyramids_centre_positive_and_volume_preserving():
    coords = np.vstack([BASE, [[0, 0, 0]]])  # node 5 = base centre
    tets = split_pyramids_centre(np.array([[0, 1, 2, 3, 4]]), np.array([5]))
    assert tets.shape == (4, 4)
    v = _vol(coords[tets])
    assert np.all(v > 0) and v.sum() == pytest.approx(4 / 3)  # 2 x 2 base, height 1
    assert all(set(t) >= {4, 5} for t in tets)


def test_diagonal_rotation_through_smallest_id_and_shared_bases():
    for perm in itertools.permutations(range(4)):
        r = int(diagonal_rotation(np.array([[*perm, 9]]))[0])
        assert min(perm) in (perm[r], perm[r + 2])
    # two pyramids back to back on one quad (base listed the other way round) cut the same diagonal
    a, b = np.array([[5, 9, 2, 7, 11]]), np.array([[5, 7, 2, 9, 12]])
    ra, rb = int(diagonal_rotation(a)[0]), int(diagonal_rotation(b)[0])
    assert {a[0, ra], a[0, ra + 2]} == {b[0, rb], b[0, rb + 2]} == {2, 5}


def test_centre_equations():
    eq = bilinear_centre_equation(99, [1, 2, 3, 4])
    assert eq[0] == (99, 1.0) and sum(c for _, c in eq) == 0
    eq = face_centre_equation(99, [1, 2, 3, 4], [5, 6, 7, 8])
    assert eq[0] == (99, 1.0) and sum(c for _, c in eq) == 0  # a constant field satisfies both


def test_unsupported_types():
    assert unsupported_types(["C3D4", "C3D6", "PYR5", "PYR5", "C3D20R"]) == ["PYR5"]
    assert unsupported_types(["C3D10", "C3D15", "S6"]) == []


# --- worker ---------------------------------------------------------------------------------------------------------
def _run(job_dir: Path, source: Path, settings: dict) -> tuple[int, list[dict]]:
    job_dir.mkdir(parents=True, exist_ok=True)
    payload = {"source_path": str(source), "filename": source.name, "settings": settings, "out_dir": str(job_dir / "out"), "mode": "mesh"}
    (job_dir / "input.json").write_text(json.dumps(payload))
    p = subprocess.run([sys.executable, "-m", "mesh0_mesher.worker.mesh_worker", str(job_dir)], cwd=ROOT, capture_output=True, text=True)
    events = []
    for line in p.stdout.splitlines():
        if line.startswith("{"):
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    return p.returncode, events


def _deck_volume(out: Path) -> tuple[float, dict[str, int]]:
    """Volume of the written elements, from the viewer buffers (corner nodes; straight-sided layers)."""
    from mesh0_mesher.worker.binary import unpack

    buffers, meta = unpack((out / "mesh.m0b").read_bytes())
    n = buffers["nodes"].astype(np.float64)
    total = 0.0
    for t in meta["types"]:
        c = buffers[t["buffer"]].astype(np.int64)
        if t["corners"] == 4:
            total += np.abs(_vol(n[c])).sum()
        elif t["corners"] == 6:
            for q in ([0, 1, 2, 3], [1, 2, 3, 4], [2, 3, 4, 5]):
                total += np.abs(_vol(n[c[:, q]])).sum()
        else:
            raise AssertionError(f"unexpected element type in the mesh: {t['ccx']}")
    return total, {t["ccx"]: t["count"] for t in meta["types"]}


@pytest.mark.skipif(not A01.exists(), reason="QA corpus not present")
@pytest.mark.parametrize("order", [1, 2])
def test_a01_body_inflation_writes_every_element(tmp_path, order):
    settings = {"global_settings": {"element_order": order, "threads": 1},
                "inflation_controls": [{"scope": "body", "entities": [{"dim": 3, "tag": 1}], "first_layer_thickness": 0.2,
                                        "growth_rate": 1.2, "num_layers": 5, "method": "prism_layers"}]}
    code, ev = _run(tmp_path / "j", A01, settings)
    assert code == 0, [e for e in ev if e.get("event") == "error"]
    r = next(e for e in ev if e["event"] == "result")["summary"]
    assert not any(k.startswith("PYR") for k in r["element_counts"]), r["element_counts"]
    assert any(k in r["element_counts"] for k in ("C3D6", "C3D15"))  # the layers are still prisms
    assert any("tetrahedra each" in w for w in r["warnings"]), r["warnings"]
    if any("*EQUATION" in w for w in r["warnings"]):
        assert "*EQUATION" in (tmp_path / "j" / "out" / "mesh.inp").read_text()
    assert not any("left out of the .inp" in w for w in r["warnings"])
    vol, counts = _deck_volume(tmp_path / "j" / "out")
    assert vol == pytest.approx(1e6, rel=1e-6)
    inp = (tmp_path / "j" / "out" / "mesh.inp").read_text()
    assert "PYR" not in inp
    assert sum(counts.values()) == r["num_elements"]


@pytest.mark.skipif(not F01.exists(), reason="QA corpus not present")
def test_f01_frontal_empty_volume_fails(tmp_path):
    code, ev = _run(tmp_path / "j", F01, {"global_settings": {"algorithm_3d": "frontal", "threads": 1}})
    assert code != 0
    assert not any(e.get("event") == "result" for e in ev)
    err = next(e for e in ev if e.get("event") == "error")
    assert "produced no elements" in err["error"] and err["error"].startswith("Volume meshing failed")
    assert not (tmp_path / "j" / "out" / "mesh.inp").exists()


def _pyramid_prism_model(gmsh, order: int, incomplete: bool) -> int:
    """Discrete volume: two pyramids back to back on the base 1-2-3-4, a tet, and a prism whose quad face is a third
    pyramid's base (5 elements before the split)."""
    gmsh.model.add("pyr")
    v = gmsh.model.addDiscreteEntity(3)
    xyz = {1: (-1, -1, 0), 2: (1, -1, 0), 3: (1, 1, 0), 4: (-1, 1, 0), 5: (0, 0, 1), 6: (0, 0, -1), 7: (3, 3, 3),
           11: (5, -1, 0), 12: (5, 1, 0), 13: (7, 1, 0), 14: (7, -1, 0), 15: (6, 0, 1), 16: (6, -1, -1), 17: (6, 1, -1)}
    gmsh.model.mesh.addNodes(3, v, list(xyz), [c for p in xyz.values() for c in p])
    gmsh.model.mesh.addElementsByType(v, 7, [1, 2, 3], [1, 2, 3, 4, 5, 1, 4, 3, 2, 6, 11, 14, 13, 12, 15])
    gmsh.model.mesh.addElementsByType(v, 4, [4], [2, 3, 5, 7])
    gmsh.model.mesh.addElementsByType(v, 6, [5], [11, 16, 14, 12, 17, 13])  # quad face (0,2,5,3) = 11-14-13-12
    if order == 2:
        gmsh.option.setNumber("Mesh.SecondOrderIncomplete", 1 if incomplete else 0)
        gmsh.model.mesh.setOrder(2)
    return v


@pytest.mark.parametrize("order,incomplete", [(1, False), (2, False), (2, True)])
def test_split_pyramids_in_model(order, incomplete):
    """Twin of the TypeScript splitPyramidsInModel test. Every new tet is positive, the volume is kept, quadratic
    mid-nodes sit on their edges, and only the pyramid on the prism gets an *EQUATION."""
    import gmsh

    from mesh0_mesher.worker.mesh_worker import _split_pyramids_in_model

    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        _pyramid_prism_model(gmsh, order, incomplete)
        before = sum(np.asarray(gmsh.model.mesh.getElementQualities(t, "volume")).sum() for t in gmsh.model.mesh.getElements(3)[1])
        warnings: list[str] = []
        count, eqs = _split_pyramids_in_model(order, warnings)
        assert count == 3 and warnings[0].startswith("3 pyramid element(s)")
        et, tg, nd = gmsh.model.mesh.getElements(3)
        tet = 11 if order == 2 else 4
        assert sorted(int(t) for t in et) == sorted([tet, {1: 6, 2: 18 if incomplete else 13}[order]])
        k = [int(t) for t in et].index(tet)
        assert len(tg[k]) == (7 if order == 2 else 13)
        vols = np.asarray(gmsh.model.mesh.getElementQualities(tg[k], "volume"))
        assert np.all(vols > 0)
        after = sum(np.asarray(gmsh.model.mesh.getElementQualities(t, "volume")).sum() for t in tg)
        assert after == pytest.approx(before)
        ntags, coords, _ = gmsh.model.mesh.getNodes()
        pos = dict(zip(np.asarray(ntags).tolist(), np.asarray(coords).reshape(-1, 3)))
        if order == 2:  # gmsh tet10 order: edges 01, 12, 02, 03, 23, 13
            for row in np.asarray(nd[k], dtype=np.int64).reshape(-1, 10):
                for m, (i, j) in zip(range(4, 10), [(0, 1), (1, 2), (0, 2), (0, 3), (2, 3), (1, 3)]):
                    assert np.allclose(pos[row[m]], (pos[row[i]] + pos[row[j]]) / 2)
            assert len(eqs) == 1  # only the pyramid sitting on the prism
            (dep, c), *rest = eqs[0]
            assert c == 1.0 and sorted(tuple(pos[n][:2]) for n, w in rest if w == 0.25) == [(5, -1), (5, 1), (7, -1), (7, 1)]  # setOrder renumbers nodes
            assert sum(w for _, w in eqs[0]) == pytest.approx(0)  # a constant field satisfies the tie
            assert np.allclose(pos[dep], [6, 0, 0])  # on the face centre (diagonal mid-point of a square)
        else:
            assert len(eqs) == 1
            (dep, c), *rest = eqs[0]
            assert c == 1.0 and sorted(n for n, _ in rest) == [11, 12, 13, 14] and all(w == -0.25 for _, w in rest)
            assert np.allclose(pos[dep], [6, 0, 0])
            assert len(ntags) == 14 + 2  # one centre node per base: the back-to-back pair shares theirs
    finally:
        gmsh.finalize()
