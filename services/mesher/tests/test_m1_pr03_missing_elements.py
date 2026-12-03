"""PR-03 (F-27, C-3): a mesh with missing elements is never a success.

* A volume that produced no elements fails the job (VolumeMeshError -> diagnostics / retries), it does not fall back to
  a surface-only "success".
* Pyramids from body inflation layers are split into two tets each, so the deck has every element and its volume equals
  the body volume; a deck that would still skip an element type fails the job.
"""
import itertools
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from mesh0_mesher.worker.elements import split_pyramids, unsupported_types

ROOT = Path(__file__).resolve().parents[1]
CORPUS = ROOT.parents[1] / "tests" / "corpus"
A01 = CORPUS / "A" / "A01_cube_100.step"
F01 = CORPUS / "F" / "F01_self_intersecting.step"


def _vol(p):
    return np.einsum("ij,ij->i", np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]), p[:, 3] - p[:, 0]) / 6


def _pyramid_volume(p):  # base 0-3, apex 4: exact for a planar base
    return _vol(p[:, [0, 1, 2, 4]]) + _vol(p[:, [0, 2, 3, 4]])


# --- pure helpers ---------------------------------------------------------------------------------------------------
def test_split_pyramids_positive_and_volume_preserving():
    base = np.array([[-1, -1, 0], [1, -1, 0], [1, 1, 0], [-1, 1, 0], [0, 0, 1]], dtype=float)
    for perm in itertools.permutations(range(4)):  # node ids in every order: both diagonals get picked
        ids = np.array([[*perm, 4]])
        coords = np.zeros((5, 3))
        coords[list(perm) + [4]] = base  # node id perm[k] sits at base corner k
        tets = split_pyramids(ids)
        assert tets.shape == (2, 4)
        v = _vol(coords[tets])
        assert np.all(v > 0)
        assert v.sum() == pytest.approx(4 / 3)  # 2 x 2 base, height 1
        diag = set(tets[0]) & set(tets[1]) - {4}
        assert min(perm) in diag  # cut through the smallest node id


def test_split_pyramids_shared_base_same_diagonal():
    # two pyramids back to back on the same quad (opposite orientation of the base) pick the same diagonal
    a = np.array([[5, 9, 2, 7, 11]])
    b = np.array([[5, 7, 2, 9, 12]])
    da = set(split_pyramids(a)[0]) & set(split_pyramids(a)[1]) - {11}
    db = set(split_pyramids(b)[0]) & set(split_pyramids(b)[1]) - {12}
    assert da == db == {2, 5}  # same diagonal, through the smallest id 2


def test_split_pyramids_many_rows_order():
    conn = np.arange(20).reshape(4, 5)
    out = split_pyramids(conn)
    assert out.shape == (8, 4)
    for i in range(4):  # element i -> rows 2i, 2i + 1, every node of the pyramid is used
        assert set(out[2 * i]) | set(out[2 * i + 1]) == set(conn[i])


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
    assert any("split into two tetrahedra" in w for w in r["warnings"]), r["warnings"]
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


@pytest.mark.parametrize("order", [1, 2])
def test_split_pyramids_in_model(order):
    """Twin of the TypeScript splitPyramidsInModel test: two back-to-back pyramids and a tet in a discrete volume."""
    import gmsh

    from mesh0_mesher.worker.mesh_worker import _split_pyramids_in_model

    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("pyr")
        v = gmsh.model.addDiscreteEntity(3)
        gmsh.model.mesh.addNodes(3, v, [1, 2, 3, 4, 5, 6, 7], [-1, -1, 0, 1, -1, 0, 1, 1, 0, -1, 1, 0, 0, 0, 1, 0, 0, -1, 3, 3, 3])
        gmsh.model.mesh.addElementsByType(v, 7, [1, 2], [1, 2, 3, 4, 5, 1, 4, 3, 2, 6])
        gmsh.model.mesh.addElementsByType(v, 4, [3], [2, 3, 5, 7])
        if order == 2:
            gmsh.model.mesh.setOrder(2)
        warnings: list[str] = []
        assert _split_pyramids_in_model(order, warnings) == 2
        assert warnings[0].startswith("2 pyramid element(s)")
        et, tg, _ = gmsh.model.mesh.getElements(3)
        assert [int(t) for t in et] == [11 if order == 2 else 4]
        assert len(tg[0]) == 5
        vols = np.asarray(gmsh.model.mesh.getElementQualities(tg[0], "volume"))
        assert np.all(vols > 0)
        extra = _vol(np.array([[[1, -1, 0], [1, 1, 0], [0, 0, 1], [3, 3, 3]]], dtype=float))[0]
        assert vols.sum() == pytest.approx(8 / 3 + extra)
    finally:
        gmsh.finalize()
