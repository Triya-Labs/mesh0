"""PR-12 (F-22, D1): proximity refinement beats the size floor for gaps at least as wide as the floor; narrower gaps stay
floored and are reported. Twin: apps/web/tests/m2-pr12-proximity-floor.test.ts."""
from __future__ import annotations

import pytest

from mesh0_mesher.worker.sizing import proximity_floor_notes, proximity_groups, proximity_sizes
from test_pipeline import _elements_through_thickness, _mesh

# faces 1/2: a 1 mm wall; faces 3/4: a 0.3 mm slot; faces 5/6: a 40 mm gap (no refinement needed)
PAIRS = [(1, 2, 1.0), (3, 4, 0.3), (5, 6, 40.0)]
FACES = {1, 2, 3, 4, 5, 6}
HMAX, HMIN_FREE, FLOOR = 4.0, 0.2, 0.537  # B01-like: floored hmin = 0.537


def test_gap_wider_than_floor_goes_below_it():
    best = proximity_sizes(PAIRS, FACES, HMAX, FLOOR, 3, FLOOR, HMIN_FREE)
    size, gap, limited = best[1]
    assert size == pytest.approx(1.0 / 3) and gap == 1.0 and not limited
    assert 5 not in best and 6 not in best


def test_gap_narrower_than_floor_stays_floored():
    size, gap, limited = proximity_sizes(PAIRS, FACES, HMAX, FLOOR, 3, FLOOR, HMIN_FREE)[3]
    assert size == pytest.approx(FLOOR) and gap == 0.3 and limited


def test_unfloored_minimum_still_bounds_the_size():
    size, _, limited = proximity_sizes([(1, 2, 0.6)], FACES, HMAX, FLOOR, 10, FLOOR, HMIN_FREE)[1]
    assert size == pytest.approx(HMIN_FREE) and limited


def test_floor_off_and_legacy_call_unchanged():
    # floor off: hmin is already the unfloored minimum
    assert proximity_sizes(PAIRS, FACES, HMAX, HMIN_FREE, 3, None, HMIN_FREE)[3][0] == pytest.approx(0.2)
    # callers that pass no floor information keep the old rule max(gap / cells, hmin)
    legacy = proximity_groups(PAIRS, FACES, HMAX, FLOOR, 3)
    assert min(g[1] for g in legacy) == pytest.approx(FLOOR)


def test_groups_bands_include_sizes_below_hmin():
    groups = proximity_groups(PAIRS, FACES, HMAX, FLOOR, 3, FLOOR, HMIN_FREE)
    by_face = {f: size for faces, size, _ in groups for f in faces}
    assert by_face[1] == pytest.approx(1.0 / 3) and by_face[3] == pytest.approx(FLOOR)
    assert len(groups) == 2


def test_notes_report_limited_faces_and_lowered_minimum():
    sizes = {"hmax": HMAX, "hmin": FLOOR, "effective_min": FLOOR, "floor": FLOOR, "hmin_free": HMIN_FREE}
    notes = proximity_floor_notes(PAIRS, FACES, sizes, 3)
    assert notes == ["Proximity limited by the size floor to 0.56 cells across on 2 face(s)",
                     "Minimum size lowered to 0.3333 so that proximity refinement is honoured"]
    assert proximity_floor_notes([], FACES, sizes, 3) == []


def _logs(tmp_path, sample, settings) -> list[str]:
    from test_pipeline import run_worker
    from test_pipeline import SAMPLES
    ev = run_worker("mesh0_mesher.worker.mesh_worker", tmp_path / "m",
                    {"source_path": str(SAMPLES / f"{sample}.step"), "filename": f"{sample}.step", "settings": settings,
                     "out_dir": str(tmp_path / "m" / "out"), "mode": "mesh", "body_names": {"1": "Main"}, "mesh_name": "t"})
    return [e["text"] for e in ev if e["event"] == "log"]


def test_proximity_beats_the_floor_on_thin_plate(tmp_path):
    """thin_plate's 2 mm sheet with a floor of 0.866 (fraction 0.012): proximity wants 0.667, which used to be floored
    to 0.866 (~2.3 cells, ~1.9 measured); now Mesh.MeshSizeMin goes down to it."""
    settings = {"global_settings": {"element_order": 1, "threads": 1, "capture_proximity": True},
                "healing": {"small_feature_fraction": 0.012}}
    logs = _logs(tmp_path / "a", "thin_plate", settings)
    assert any(t.startswith("Minimum size lowered to 0.6667 so that proximity refinement") for t in logs), logs
    assert not any("Proximity limited by the size floor" in t for t in logs), logs
    _, out = _mesh(tmp_path / "b", "thin_plate", settings)
    assert _elements_through_thickness(out, 2.0) > 2.2, _elements_through_thickness(out, 2.0)


def test_gaps_under_the_floor_are_reported(tmp_path):
    """Floor 2.16 (fraction 0.03) is wider than the 2 mm sheet, which stays floored (2 / 2.164 = 0.92 cells) and is
    reported; the 3 mm slot is wider than the floor and still goes below it."""
    settings = {"global_settings": {"element_order": 1, "threads": 1, "capture_proximity": True},
                "healing": {"small_feature_fraction": 0.03}}
    logs = _logs(tmp_path, "thin_plate", settings)
    assert any(t.startswith("Proximity limited by the size floor to 0.92 cells across on 2 face(s)") for t in logs), logs
