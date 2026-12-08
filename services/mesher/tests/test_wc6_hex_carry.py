"""Wave C, PR-C6: the hex rows Wave B left open (docs/qa-audit/WAVE_C_PLAN.md section 5, PR-C6; findings B6-1 to B6-3,
B6-5 and B6-8 of docs/qa-audit/WAVE_B_RESULTS.md).

  1. B03 (50 mm cube with a 0.2 fillet, a 0.1 chamfer and a 0.05 step on its source face) is all hexahedra inside the
     gate in a normal and in a deterministic run. The source is the new rung `graded_quad` (worker/quad_source.py):
     triangles graded away from the short edges, paired into quads by the mesher's own rule, never into a quad with
     two edges on a smooth piece of the boundary. The older rungs still measure under the bar on this face (0.26 and
     0.21) and say so in the row. The layers are held to 100 times the smallest quads of such a source, not to 8 (at 8,
     limited to four times the layers, B03 had 83,904 elements and 360,701 nodes, and CalculiX's iterative solver left
     0.31 % of the load unbalanced on that deck); the row says how long the elements at the short edges are, and the
     deck stays under the size where the oracle changes to the iterative solver.
  2. G03 after its recipe (the virtual-topology suggestion of its import) is all hexahedra. The recipe step measured
     0.004 mm between the collapsed edges and the surfaces; the job carries that number to the sweep's matching rules
     and to its check on the CAD (decision D4 a), the row and a warning state it, and every free node of the deck is
     within it of the part AS BUILT by tests/corpus/generate_corpus.py (not of the model the mesher worked on). The
     volume is within 0.05 %. A body with no such step is held to the exact rule, as before: G03 as imported keeps
     tetrahedra, now with the reason that its 2 micron strips would give elements 600 times longer than wide.
  3. B04 after its recipe: the swept mesh is what it was (50,842 hexahedra), the
     solver for its 227,180 nodes is CalculiX's iterative one by the oracle's rule (decision D4 b), and the row names
     the level 0.02 thick that makes the mesh 17 times its tetrahedral estimate. The deck and its solver run (some
     minutes) are the row "B04+recipe" of tests/agentic/pilot/bench_wave_b.py hex; the rule, the interpolating tie check and a
     tie of two hex meshes that do not match are tested in tests/agentic/oracles/tests/test_ccx_check.py.
  4. G02 as imported is refused for the per-part cap in under 5 s (33 s before: the 30 s rung ran first, B6-5), with
     the exact count; a body nowhere near the cap still tries its rungs in the old order.
And the pieces by themselves: the pairing rule, the rough count that decides the order, which bodies are tolerant.

The seven jobs of this file are started once, four at a time (the Wave C test budget, plan section 5). B03's normal run
is linear and its deterministic run quadratic; both orders of both kinds of run are rows of bench_wave_b.py hex.
"""
from __future__ import annotations

import json
import math
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pytest

from mesh0_mesher.worker import hex_sweep, quad_source
from test_wb2_sweep_one_to_one import GEOMS, Msh, body, corpus, oracles, worker
from test_wb3_stacked_revolve import gate, skin

pytestmark = pytest.mark.skipif(not GEOMS, reason="QA corpus not present")

CAP = 500_000          # the beta cap (tets per part)
G03_LIMIT = 0.00439    # the limit the import suggests for G03, rounded up to three digits as the workspace stores it
G03_STRIP = 0.004      # the widest of G03's three strips (generate_corpus.G03: the sliver between the tangent faces)


def g03_recipe() -> list[dict]:
    return [{"id": "op_strips", "kind": "merge_faces", "max_width": G03_LIMIT}, {"id": "op_edges", "kind": "collapse_edges", "max_length": G03_LIMIT}]


def b04_recipe() -> list[dict]:
    return [{"id": "df_holes", "name": "holes", "kind": "defeature", "enabled": True, "feature": "holes", "max_size": None, "faces": []}]


# name: (part, global settings, other settings, mode)
PLAN: dict[str, tuple] = {
    "B03": ("B03", {"element_order": 1}, {}, "mesh"),
    "B03_det": ("B03", {"element_order": 2, "deterministic": True}, {}, "mesh"),
    "G03_recipe": ("G03", {"element_order": 2}, {"operations": g03_recipe()}, "mesh"),
    "G03_recipe_det": ("G03", {"element_order": 2, "deterministic": True}, {"operations": g03_recipe()}, "mesh"),
    "G03_recipe_det_again": ("G03", {"element_order": 2, "deterministic": True}, {"operations": g03_recipe()}, "mesh"),
    # G03 as imported: the unrepaired failure is pinned to repair "off" (plan decision D1), the default is the row beside it
    "G03_det": ("G03", {"element_order": 2, "deterministic": True, "repair": "off"}, {}, "mesh"),
    "G03_det_repaired": ("G03", {"element_order": 2, "deterministic": True}, {}, "mesh"),
    # the count of a swept body is exact before anything is built: the estimate of the job is its row
    "B04_recipe": ("B04", {"element_order": 2, "deterministic": True}, {"defeature_steps": b04_recipe()}, "estimate"),
}


@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    root = tmp_path_factory.mktemp("wc6")

    def one(item: tuple[str, tuple]) -> dict:
        name, (part, gs, settings, mode) = item
        rc, events, out = worker(root / name, corpus(part), {"global_settings": {"element_type": "hexahedral", **gs}, **settings}, mode, mesh_name="wc6")
        assert rc == 0, (name, [e for e in events if e["event"] == "error"])
        return {**next(e for e in events if e["event"] == "result"), "out": out}

    with ThreadPoolExecutor(max_workers=4) as pool:
        return dict(zip(PLAN, pool.map(one, PLAN.items())))


def said_by(res: dict) -> list[str]:
    return list(res.get("warnings") or res["summary"].get("warnings") or [])


def rung(row: dict, name: str) -> dict:
    return next(r for r in row["rungs"] if r["rung"] == name)


# ---- 1. B03 --------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name,order", [("B03", 1), ("B03_det", 2)])
def test_1_b03_is_all_hexahedra_inside_the_gate(runs, name, order):
    res = runs[name]
    xyz, conn = gate(res, order)
    row = body(res)
    assert row["class"] == "one_to_one" and row["source_rung"] == "graded_quad"
    assert row["source_scaled_jacobian"]["min"] >= quad_source.SOURCE_MIN_SJ and row["source_scaled_jacobian"]["median"] >= quad_source.SOURCE_MEDIAN_SJ
    # one conformal mesh whose skin is the part's (area from the corner nodes; the fillet is 0.2 mm)
    _, area = skin(xyz, conn)
    assert area == pytest.approx(GEOMS["B03"]["truth"]["area"], rel=2e-3)
    assert row["volume_error"] == pytest.approx(0.0, abs=5e-4) and row["cad_deviation"] <= 1e-9 * 100
    # the rungs before it ran and measured under the bar: nothing was skipped to get here
    full = rung(row, "full_quad")
    assert full["status"] == "below_bar" and full["sj_min"] < quad_source.SOURCE_MIN_SJ
    if order == 1:      # the normal run asks Algorithm 11 first
        assert rung(row, "quasi_structured")["status"] == "below_bar"
    else:
        assert rung(row, "quasi_structured")["status"] == "skipped"
    graded = rung(row, "graded_quad")
    assert graded["status"] == "used" and graded["child"]["separate_process"] is True
    assert graded["graded"]["short_edges"] >= 3 and graded["graded"]["triangles_left"] >= 0
    # the short edges keep their own size: the 0.05 step is two quads wide at most
    assert graded["graded"]["smallest_size"] == pytest.approx(0.025, rel=1e-6)
    # the layers: held to GRADED_ASPECT times the smallest quads, said in the row; about as many elements as tetrahedra
    # at this size, and a deck CalculiX's direct solver takes (the oracle's rule)
    (note,) = row["size_limits"]
    assert "smallest quads of the graded source" in note and "hold the layer height to 100 times their size" in note
    assert 19 < row["layers"] <= 4 * 19 and row["elements"] < 30_000 and row["tet_estimate"]["times"] < 1.5
    ccx_check, _, _, _ = oracles()
    assert ccx_check.solver_for(res["summary"]["num_nodes"])[0] is None


def test_1_the_graded_source_repeats(runs):
    """The graded rung has no random step: a deterministic job that uses it gives the same deck when it is run again."""
    a, b = runs["G03_recipe_det"], runs["G03_recipe_det_again"]
    assert body(a)["source_rung"] == body(b)["source_rung"] == "graded_quad"
    assert (a["out"] / "mesh.inp").read_bytes() == (b["out"] / "mesh.inp").read_bytes()


# ---- 2. G03 after its recipe ----------------------------------------------------------------------------------------------
def g03_distance(xyz: np.ndarray) -> np.ndarray:
    """Distance of points to the surface of G03 as tests/corpus/generate_corpus.py builds it: the profile in the xz
    plane (six lines and the nose arc, strips included) extruded from y = 0 to 15."""
    h, cw = 0.002, 0.002
    c, zt = cw / math.sqrt(2), 10.0 + h
    R = zt / 2
    pts = [(5, 0), (40, 0), (40, 10 - c), (40 - c, 10), (15, 10), (15, zt), (5, zt)]
    p = xyz[:, [0, 2]]
    best = np.full(len(p), np.inf)
    for a, b in zip(pts, pts[1:]):
        a, b = np.asarray(a, dtype=float), np.asarray(b, dtype=float)
        t = np.clip(((p - a) @ (b - a)) / ((b - a) @ (b - a)), 0.0, 1.0)
        best = np.minimum(best, np.linalg.norm(p - (a + t[:, None] * (b - a)), axis=1))
    nose = np.abs(np.hypot(p[:, 0] - 5, p[:, 1] - R) - R)
    best = np.where(p[:, 0] <= 5, np.minimum(best, nose), best)
    return np.minimum(best, np.minimum(np.abs(xyz[:, 1]), np.abs(xyz[:, 1] - 15.0)))


@pytest.mark.parametrize("name", ["G03_recipe", "G03_recipe_det"])
def test_2_g03_after_its_recipe_is_all_hexahedra_within_the_stated_deviation(runs, name):
    res = runs[name]
    xyz, conn = gate(res)
    row = body(res)
    truth = GEOMS["G03"]["truth"]
    diag = math.dist(truth["bbox"][:3], truth["bbox"][3:])
    # the recipe step's own measurement travels with the body: no more than the widest strip, far above the exact rule
    stated = row["recipe_deviation"]
    assert 1e-3 < stated <= G03_STRIP * (1 + 1e-6)
    assert row["cad_tolerance"] == pytest.approx(hex_sweep.NODE_RTOL * diag + stated, rel=1e-6)
    assert hex_sweep.NODE_RTOL * diag < row["cad_deviation"] <= row["cad_tolerance"]
    # every free node of the deck against the part as built (mid-side nodes included)
    free, area = skin(xyz, conn)
    nodes = np.unique(free)
    worst = float(g03_distance(xyz[nodes]).max())
    assert worst <= stated + 1e-9 * diag, (worst, stated)
    assert area == pytest.approx(truth["area"], rel=2e-2)
    # the volume of the written mesh, integrated by gmsh, against the part as built
    with Msh(res["out"]) as m:
        volume = m.volume()
    assert abs(volume / truth["volume"] - 1.0) <= 5e-4 and abs(row["volume_error"]) <= 5e-4
    # it is said: the row, and a warning with both numbers
    said = [w for w in said_by(res) if "virtual-topology recipe step with a stated deviation" in w]
    assert len(said) == 1 and f"{stated:.3g}" in said[0] and "instead of the exact tolerance" in said[0]
    assert res["summary"]["gates"]["verdict"] == "pass"


def test_2_g03_as_imported_keeps_tetrahedra_and_says_why(runs):
    """No recipe step, no tolerance. The graded rung does give a source that clears the bar on the 2 to 4 micron
    strips, but the elements on them would be 600 times longer than wide: the body is not swept, the reason says so
    and points at the remedy, and with repair "off" the mesh is what it was before this PR (tetrahedra, verdict FAIL
    by design)."""
    res = runs["G03_det"]
    row = body(res)
    assert "recipe_deviation" not in row and not any("stated deviation" in w for w in said_by(res))
    assert row["method"] == "tet" and row["reason"]["code"] == "thin_quads"
    assert "times longer than wide (at most 150 is taken)" in row["reason"]["text"] and "removing the small feature first" in row["reason"]["text"]
    assert rung(row, "graded_quad")["status"] == "used" and rung(row, "graded_quad")["sj_min"] >= quad_source.SOURCE_MIN_SJ
    assert set(res["summary"]["element_counts"]) == {"C3D10"} and res["summary"]["gates"]["verdict"] == "fail"
    assert any("meshed with tetrahedra, not swept hexahedra" in w and "fail the quality check" in w for w in said_by(res))


def test_2_g03_as_imported_with_the_default_repair_keeps_tetrahedra_that_pass(runs):
    """The row beside it (PR-C2): the same refusal and the same reason, and the tetrahedra it keeps are repaired."""
    res = runs["G03_det_repaired"]
    row = body(res)
    assert row["method"] == "tet" and row["reason"]["code"] == "thin_quads"
    assert set(res["summary"]["element_counts"]) == {"C3D10"}
    rep = res["summary"]["repair"]
    assert rep["status"] == "repaired" and rep["before"]["failing"] > 0 and rep["after"]["failing"] == 0
    assert res["summary"]["gates"]["verdict"] in ("pass", "warn")


def test_2_the_layer_rule_of_a_graded_source():
    class Src:
        def __init__(self, rung: str, shortest: float):
            self.rung, self.shortest = rung, shortest

        def min_edge(self) -> float:
            return self.shortest

    rule = {"h": 2.68, "divisions": None}
    assert hex_sweep.min_aspect_of(Src("graded_quad", 0.02)) == hex_sweep.GRADED_ASPECT == 100.0
    assert hex_sweep.min_aspect_of(Src("full_quad", 0.02)) == hex_sweep.MAX_ASPECT
    # B03: 50 long, quads of 2.4 on average and 0.0219 at the step: 23 layers, not the 76 the rule for other sources gives
    assert hex_sweep.layer_count(50.0, rule, 2.4, 0.0219, hex_sweep.GRADED_ASPECT) == (23, "aspect")
    assert hex_sweep.layer_count(50.0, rule, 2.4, 0.0219) == (76, "aspect")
    assert hex_sweep.layer_count(50.0, rule, 2.4, 0.5, hex_sweep.GRADED_ASPECT) == (19, None)
    # elements longer than 150 times their width are not taken; other rungs are not asked
    hex_sweep.check_needles(Src("graded_quad", 0.0219), 50.0 / 23)
    hex_sweep.check_needles(Src("full_quad", 0.000568), 15.0 / 44)
    with pytest.raises(hex_sweep.Refused) as e:
        hex_sweep.check_needles(Src("graded_quad", 0.000568), 15.0 / 44)
    assert e.value.code == "thin_quads" and "thin_quads" in hex_sweep.REASON_TEXT
    assert hex_sweep.GRADED_REFUSE_ASPECT == 150.0 > hex_sweep.GRADED_ASPECT


def test_2_only_bodies_with_an_applied_step_are_tolerant():
    notes = {"virtual_topology": {"applied": True, "max_deviation": 0.004, "bodies": [{"tag": 3, "deviation": 0.004}, {"tag": 5, "deviation": 0.0}]}}
    assert hex_sweep.tolerant_bodies(notes) == {3: 0.004}
    assert hex_sweep.tolerant_bodies({"virtual_topology": {**notes["virtual_topology"], "applied": False}}) == {}
    assert hex_sweep.tolerant_bodies({}) == {} and hex_sweep.tolerant_bodies({"virtual_topology": None}) == {}


# ---- 3. B04 after its recipe -----------------------------------------------------------------------------------------------
def test_3_b04_after_its_recipe_names_its_thin_level_and_its_solver(runs):
    res = runs["B04_recipe"]
    est = res["estimate"]
    row = next(b for b in est["hex"]["per_body"] if b["tag"] == 1)
    assert row["class"] == "stacked" and row["method"] == "sweep" and row["elements"] == est["elements"] == 50842 and est["nodes"] == 227180
    # the solver for a deck of this size (decision D4 b): never the direct one, which took 13.5 GB on it
    ccx_check, _, _, _ = oracles()
    truth = GEOMS["B04"]["truth"]
    solver, why = ccx_check.solver_for(est["nodes"])
    assert solver == "ITERATIVE CHOLESKY" and "227,180 nodes" in why and est["nodes"] > ccx_check.ITERATIVE_ABOVE_NODES
    # many times the tetrahedral estimate, and why: the level left by the 0.02 notch
    tets = row["tet_estimate"]
    assert tets["times"] >= hex_sweep.MANY_TIMES and tets["times"] == pytest.approx(row["elements"] / tets["elements"], abs=0.01)
    assert 0.5 * 5045 < tets["elements"] < 1.5 * 5045          # the tet mesh of the same part after the recipe: 5,045 (PR-B6)
    (thin,) = row["thin_levels"]
    assert thin["thickness"] == pytest.approx(0.02, abs=1e-9) and thin["layers"] == 1 and thin["of"] == len(row["layers_per_interval"])
    said = [w for w in said_by(res) if "times the" in w and "tetrahedra estimated" in w]
    assert len(said) == 1 and "0.02 thick" in said[0] and "50,842 hexahedra" in said[0]
    assert truth["bbox"][4] == pytest.approx(thin["to"])      # it is the last 0.02 of the plate's width


def test_3_a_plain_swept_body_is_not_reported_as_dense(runs):
    for name in ("B03_det", "G03_recipe"):
        row = body(runs[name])
        assert row["tet_estimate"]["times"] < hex_sweep.MANY_TIMES and "thin_levels" not in row
        assert not any("tetrahedra estimated" in w for w in said_by(runs[name]))


# ---- 4. the cap before the slow rung ----------------------------------------------------------------------------------------
def test_4_g02_as_imported_is_refused_for_the_cap_before_the_slow_rung(tmp_path):
    t0 = time.time()
    rc, events, out = worker(tmp_path / "g02", corpus("G02"), {"global_settings": {"element_type": "hexahedral", "element_order": 2}}, max_tets_per_part=CAP)
    seconds = time.time() - t0
    assert rc == 2 and not (out / "mesh.inp").exists()
    err = next(e for e in events if e["event"] == "error")
    assert "exceeds the per-part element cap of 500,000 hexahedra (725,000 nodes)" in err["error"]
    assert err["part_cap"][0]["hex"] is True and err["part_cap"][0]["nodes"] > 725_000       # the exact count of a real source
    assert seconds < 5.0, seconds


def test_4_the_rough_count_only_changes_the_order_near_the_cap():
    # G03's source face at the default size: about 400 mm2 at 1.33 with 11 layers is nowhere near the cap
    assert quad_source.count_first(400.0, 1.33, 11, 2, CAP) is False
    # the same face at a tenth of the size: counted with the quick rung first
    assert quad_source.count_first(400.0, 0.133, 110, 2, CAP) is True
    assert quad_source.count_first(400.0, 0.133, 110, 2, None) is False       # no cap, nothing to check
    assert quad_source.COUNT_FIRST_MARGIN >= 10      # the rough count misses small features by an order of magnitude


def test_4_a_body_away_from_the_cap_tries_its_rungs_in_the_old_order(runs):
    rungs = [r["rung"] for r in body(runs["G03_recipe"])["rungs"]]
    assert rungs[-1] == "quasi_structured" and body(runs["G03_recipe"])["source_rung"] == "quasi_structured"
    assert not any(r.get("ran_first") for r in body(runs["G03_recipe"])["rungs"])
    assert quad_source.CHILD_RUNGS == ("quasi_structured", "full_quad", "graded_quad")


# ---- the pairing rule ----------------------------------------------------------------------------------------------------------
def test_pairing_never_makes_a_quad_with_two_edges_on_a_smooth_boundary():
    """An octagon as a fan of 8 triangles about its centre: every pair of neighbours would be a quad with two edges on
    the boundary meeting at 135 degrees, which subdivision turns into a 157 degree corner. The rule pairs none of them.
    A square cut along its diagonal has 90 degree corners there: it is paired."""
    ang = np.arange(8) * math.pi / 4
    uv = np.vstack([[0.0, 0.0], np.stack([np.cos(ang), np.sin(ang)], axis=1)])
    fan = np.array([[0, 1 + k, 1 + (k + 1) % 8] for k in range(8)])
    quads, rest, _ = quad_source._pair_triangles(fan, uv)
    assert len(quads) == 0 and len(rest) == 8
    square = np.array([[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]])
    quads, rest, _ = quad_source._pair_triangles(np.array([[0, 1, 2], [0, 2, 3]]), square)
    assert len(quads) == 1 and len(rest) == 0 and sorted(int(v) for v in np.asarray(quads)[0]) == [0, 1, 2, 3]


def test_rung_words_and_report_fields_are_named():
    assert quad_source.RUNG_WORDS["graded_quad"] == "graded quads from paired triangles"
    web = (Path(__file__).resolve().parents[3] / "apps" / "web" / "src" / "lib" / "hexMesh.ts").read_text()
    assert "graded_quad:" in web
    types = (Path(__file__).resolve().parents[3] / "apps" / "web" / "src" / "lib" / "types.ts").read_text()
    for field in ("recipe_deviation?", "cad_tolerance?", "tet_estimate?", "thin_levels?"):
        assert field in types, field
    assert json.dumps(hex_sweep.MANY_TIMES)     # a plain number the web twin (DENSE_SWEEP_TIMES) repeats
    assert f"DENSE_SWEEP_TIMES = {hex_sweep.MANY_TIMES:g}" in web
