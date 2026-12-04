"""PR-22 (F-9): the topology report's model box is tight on doubly curved faces (OCC triangulation bounds), while the
diagonal that drives sizing, small-feature thresholds and the suggested sizes stays the loose OCC box it always was."""
from __future__ import annotations

import json
import math
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
A01 = ROOT / "tests/corpus/A/A01_cube_100.step"
A03 = ROOT / "tests/corpus/A/A03_sphere_r50.step"
A05 = ROOT / "tests/corpus/A/A05_torus_R60_r10.step"


def _import(path: Path) -> dict:
    """Topology of `path` from the real geometry worker (a separate process, like the server runs it)."""
    with tempfile.TemporaryDirectory() as d:
        job = Path(d)
        (job / "input.json").write_text(json.dumps({"source_path": str(path), "filename": path.name, "out_dir": str(job), "healing": {}}))
        subprocess.run([sys.executable, "-m", "mesh0_mesher.worker.geometry_worker", str(job)], check=True,
                       cwd=Path(__file__).resolve().parents[1], capture_output=True, timeout=300)
        return json.loads((job / "topology.json").read_text())


def _loose_diag(path: Path) -> float:
    """The diagonal as sizing has always read it: model_bbox() right after import, in a fresh gmsh."""
    code = (
        "import json, sys\n"
        "from mesh0_mesher.models import HealingSettings\n"
        "from mesh0_mesher.worker.geometry_io import init_gmsh, load_geometry, model_bbox\n"
        "import gmsh\n"
        "init_gmsh()\n"
        "gmsh.model.add('g')\n"
        "load_geometry(sys.argv[1], HealingSettings(), log=lambda *a, **k: None, detect_interfaces=True)\n"
        "print(json.dumps(model_bbox()[1]))\n"
        "gmsh.finalize()\n"
    )
    out = subprocess.run([sys.executable, "-c", code, str(path)], check=True, cwd=Path(__file__).resolve().parents[1],
                         capture_output=True, text=True, timeout=300).stdout
    return float(out.strip().splitlines()[-1])


def test_a05_torus_report_bbox_is_tight():
    topo = _import(A05)
    truth = [-70, -70, -10, 70, 70, 10]
    err = max(abs(a - b) for a, b in zip(topo["bbox"], truth))
    assert err < 0.1, (topo["bbox"], err)  # was 5.77 mm (OCC's control-polygon box)
    # per-body boxes are unchanged (loose OCC boxes, used for zoom-to-body), so they contain the report box
    for b in topo["bodies"]:
        assert all(b["bbox"][i] <= topo["bbox"][i] + 1e-6 and b["bbox"][i + 3] >= topo["bbox"][i + 3] - 1e-6 for i in range(3))


@pytest.mark.parametrize("path", [A01, A03, A05], ids=["A01", "A03", "A05"])
def test_sizing_diagonal_unchanged(path: Path):
    topo = _import(path)
    diag = _loose_diag(path)
    assert math.isclose(topo["diagonal"], diag, rel_tol=1e-12), (topo["diagonal"], diag)
    from mesh0_mesher.models import GlobalMeshSettings
    from mesh0_mesher.worker.sizing import resolve_sizes

    hmax, hmin = resolve_sizes(GlobalMeshSettings(), diag)
    assert topo["suggested"]["max_size"] == round(hmax, 4)
    assert topo["suggested"]["min_size"] == round(hmin, 4)


def test_a01_report_bbox_is_the_cube():
    topo = _import(A01)
    assert max(abs(a - b) for a, b in zip(topo["bbox"], [0, 0, 0, 100, 100, 100])) < 1e-3
    assert math.isclose(topo["diagonal"], math.sqrt(3) * 100, rel_tol=1e-6)
