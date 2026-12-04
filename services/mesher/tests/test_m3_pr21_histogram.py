"""PR-21 (F-35): histogram counts are binned on the float32 q_* buffer with the UI's isolation rule
(apps/web/src/lib/gates.ts binRange / inRange), so clicking a bin isolates exactly the count its label shows."""
from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pytest

from mesh0_mesher.worker.binary import unpack
from mesh0_mesher.worker.quality import BINS, METRICS, bin_counts, summarize, viewer_values
from test_pipeline import run_worker

ROOT = Path(__file__).resolve().parents[1]
CORPUS = ROOT.parents[1] / "tests" / "corpus"
SAMPLES = ROOT / "samples"


def ui_recount(m: dict, buf: np.ndarray) -> list[int]:
    """Count per bin exactly as the viewer isolates: binRange edges in float64, inRange on the float32 values."""
    n, lo0, hi0 = len(m["counts"]), m["range_min"], m["range_max"]
    w = (hi0 - lo0) / n
    v = buf.astype(np.float64)
    out = []
    for i in range(n):
        lo = -math.inf if i == 0 else lo0 + i * w
        hi = math.inf if i == n - 1 else lo0 + (i + 1) * w
        with np.errstate(invalid="ignore"):
            out.append(int(np.sum((v >= lo) & ((v < hi) | (hi == math.inf)))))
    return out


def test_float32_rounding_never_carries_a_value_across_a_bin_edge():
    # 44.99999999 (float64) is in min_angle bin 9; plain float32 rounding gives 45.0, which would isolate in bin 10
    a = np.array([44.99999999, 45.0, 45.00000001, 44.9, 45.1, 89.9999999, 90.0])
    assert np.float32(44.99999999) == np.float32(45.0)
    buf = viewer_values("min_angle", a)
    assert buf.dtype == np.float32 and buf[0] < 45.0 and abs(float(buf[0]) - 45.0) < 1e-5
    m = {"counts": bin_counts(a, 0.0, 90.0), "range_min": 0.0, "range_max": 90.0}
    assert m["counts"][9] == 2 and m["counts"][10] == 3 and m["counts"][19] == 2
    assert m["counts"] == ui_recount(m, buf)
    # elsewhere the buffer is plain float32 rounding
    assert np.array_equal(buf[1:], a[1:].astype(np.float32))


def test_summary_bins_equal_numpy_float64_histogram():
    # the summary keeps the float64 histogram the .msh recomputation grades (quality.stats rows)
    rng = np.random.default_rng(21)
    for key, (_, _, (lo, hi), _) in METRICS.items():
        a = np.concatenate([rng.uniform(lo - 1, hi + 1, 5000), np.linspace(lo, hi, BINS + 1)])
        ref, _ = np.histogram(np.clip(a, lo, hi), bins=BINS, range=(lo, hi))
        (entry,) = [e for e in summarize({key: a}) if e["name"] == key]
        assert entry["counts"] == [int(c) for c in ref], key
        assert entry["counts"] == ui_recount(entry, viewer_values(key, a)), key


def test_nan_is_in_no_bin_and_stays_nan_in_the_buffer():
    # an undefined metric (Jacobian of straight tets beside layer wedges) must not land in bin 0 as a written 0
    a = np.array([np.nan, np.nan, 0.5, 0.97, 0.03])
    buf = viewer_values("jacobian", a)
    assert buf.dtype == np.float32 and np.isnan(buf[:2]).all()
    (entry,) = [e for e in summarize({"jacobian": a}) if e["name"] == "jacobian"]
    assert sum(entry["counts"]) == 3 and entry["counts"][0] == 1 and entry["counts"][-1] == 1
    assert entry["counts"] == ui_recount(entry, buf)
    assert entry["min"] == 0.03 and entry["max"] == 0.97


def test_infinite_values_are_written_as_1e6():
    buf = viewer_values("aspect", np.array([np.inf, -np.inf, 2.0]))
    assert buf[0] == 1e6 and buf[1] == -1e6 and buf[2] == 2.0


@pytest.fixture(scope="module", params=[("A01", CORPUS / "A" / "A01_cube_100.step", 1), ("bracket_tet2", SAMPLES / "bracket.step", 2)],
                ids=lambda p: p[0])
def meshed(request, tmp_path_factory):
    tag, src, order = request.param
    job = tmp_path_factory.mktemp(tag)
    run_worker("mesh0_mesher.worker.mesh_worker", job, {"source_path": str(src), "filename": src.name, "out_dir": str(job / "out"),
                                                         "mode": "mesh", "settings": {"global_settings": {"element_order": order}}})
    buffers, _ = unpack((job / "out" / "mesh.m0b").read_bytes())
    summary = json.loads((job / "out" / "summary.json").read_text())
    return summary, buffers


def test_every_bin_of_every_metric_matches_isolation(meshed):
    summary, buffers = meshed
    names = [m["name"] for m in summary["quality"]]
    assert {"min_angle", "max_angle", "sicn"} <= set(names)
    for m in summary["quality"]:
        buf = buffers[f"q_{m['name']}"]
        assert buf.dtype == np.float32
        assert m["counts"] == ui_recount(m, buf), m["name"]
        assert sum(m["counts"]) == int(np.sum(~np.isnan(buf)))
    for k in METRICS:  # a metric that is all NaN (linear-tet Jacobian) has no histogram and a NaN buffer, not zeros
        if k not in names and f"q_{k}" in buffers:
            assert np.isnan(buffers[f"q_{k}"]).all()
