"""Wave C PR-C3: the curve guard and the mid-side nodes of repaired edges (docs/qa-audit/WAVE_C_PLAN.md section 5).

The six plan tests:
  1. A fixture whose elements fail only when curved (a thin curved rim): quadratic failing elements to 0, every
     straightened element reported, the largest move reported and below the element's own edge length.
  2. Elements that are not straightened keep their nodes bit for bit; A05 torus and A02 cylinder: nothing is
     straightened and the volume gates of `main` hold.
  3. An element that fails with straight sides too is left to the verdict (the guard hides nothing).
  4. Swept hexahedra and inflation layers are not touched.
  5. The count appears in the summary, the UI warning and the deck comment; the run is repeatable.
  6. Benchmark rows (not on the PR gate): impeller recipe 6 runs, ODRI foot structure. They are commands, named in
     tests/agentic/pilot/bench_wave_c.py; the test here pins what those rows read.
And the second half of the PR: the mid-side nodes of the boundary edges a repair wrote are on the CAD again and pass
both guards (a simulated short-edge collapse across a thin ring face).

The rim: a ring of radius 100 whose outer wall steps out by 0.04 to 0.08 half way up (the upper cylinder is 0.02 off
centre), meshed at size 3. The tetrahedra standing on the ring face between the two circles have one short edge
across it and one 3 mm edge along a circle; curving that edge by its 0.011 sagitta takes 13 to 100 % of what is left
of the element. Where the ring is narrow the Jacobian check straightens them (PR-P2), where it is wide they are fine,
and in between (26 elements) they are valid for the solver but at or below SICN 0.01: the case of the impeller recipe
and of the ODRI foot structure. A second rim, 0.055 off centre, also has elements that fail with straight sides.

The worker runs are started together by one fixture (time budget of the file: 10 s).
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import gmsh
import numpy as np
import pytest

from mesh0_mesher.models import MeshSummary
from mesh0_mesher.repair import metrics, report as RR
from mesh0_mesher.repair.spec import RepairSpec
from mesh0_mesher.worker import high_order, repair_stage
from mesh0_mesher.worker import quality as Q
from mesh0_mesher.worker.geometry_io import init_gmsh
from mesh0_mesher.worker.mesh_worker import _deck_comments
from test_pipeline import result_of, run_worker

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]
CORPUS = REPO / "tests" / "corpus"
A02 = CORPUS / "A" / "A02_cylinder_r25_h100.step"
A05 = CORPUS / "A" / "A05_torus_R60_r10.step"
H01 = CORPUS / "H" / "H01_stepped_shaft.step"
TRUTH = {"A02": np.pi * 25.0 ** 2 * 100.0, "A05": 2 * np.pi ** 2 * 60.0 * 10.0 ** 2}
VOLUME_REL = 0.005          # the audit's volume gate for quadratic meshes (tests/agentic/suites, mesh_volume_rel.order2)

pytestmark = pytest.mark.skipif(not all(p.exists() for p in (A02, A05, H01)), reason="QA corpus not present")

BUILD_RIM = """
import sys, gmsh
off = float(sys.argv[2]); R, ri, H, e = 100.0, 97.0, 1.5, 0.06
gmsh.initialize(); gmsh.option.setNumber("General.Terminal", 0)
a = gmsh.model.occ.addCylinder(0, 0, 0, 0, 0, H, R); b = gmsh.model.occ.addCylinder(off, 0, H, 0, 0, H, R + e)
out, _ = gmsh.model.occ.fuse([(3, a)], [(3, b)]); hole = gmsh.model.occ.addCylinder(0, 0, -1, 0, 0, 2 * H + 2, ri)
gmsh.model.occ.cut(out, [(3, hole)]); gmsh.model.occ.synchronize()
gmsh.write(sys.argv[1]); gmsh.finalize()
"""
RIM_SIZES = {"size_mode": "manual", "max_size": 3, "min_size": 0.3, "capture_curvature": False}
LAYERS = {"id": "inf_1", "name": "layers", "scope": "body", "entities": [{"dim": 3, "tag": 1}], "first_layer_thickness": 0.5,
          "growth_rate": 1.2, "num_layers": 2, "method": "prism_layers"}


def mesh_job(job: Path, source: Path, settings: dict | None = None, **global_settings) -> dict:
    payload = {"source_path": str(source), "filename": source.name, "out_dir": str(job / "out"), "mode": "mesh",
               "settings": {**(settings or {}), "global_settings": {"deterministic": True, **global_settings}},
               "body_names": {"1": "Main"}, "mesh_name": "t"}
    events = run_worker("mesh0_mesher.worker.mesh_worker", job, payload)
    return {"summary": result_of(events)["summary"], "out": job / "out",
            "log": [e["text"] for e in events if e["event"] == "log"]}


@pytest.fixture(scope="module")
def runs(tmp_path_factory) -> dict:
    """Every worker job the tests below read, started together."""
    base = tmp_path_factory.mktemp("wc3")
    rims = {"rim": base / "rim.step", "thin": base / "thin_rim.step"}
    with ThreadPoolExecutor(4) as pool:
        for f in [pool.submit(subprocess.run, [sys.executable, "-c", BUILD_RIM, str(path), off], check=True, capture_output=True)
                  for path, off in ((rims["rim"], "0.02"), (rims["thin"], "0.055"))]:
            f.result()
        jobs = {
            ("rim", "auto"): (rims["rim"], None, {**RIM_SIZES, "repair": "auto"}),
            ("rim", "again"): (rims["rim"], None, {**RIM_SIZES, "repair": "auto"}),
            ("rim", "off"): (rims["rim"], None, {**RIM_SIZES, "repair": "off"}),
            # since PR-C2 the loop repairs this part's straight-sided failures (116 to 0, test_wc2_sliver_repair.py);
            # a contract that allows no volume change keeps them, so the guard is seen beside elements it must leave
            ("thin", "auto"): (rims["thin"], None, {**RIM_SIZES, "repair": "auto",
                                                    "repair_contract": {"max_volume_change_percent": 0, "local_remesh": False}}),
            ("A02", "auto"): (A02, None, {"repair": "auto"}),
            ("A05", "auto"): (A05, None, {"repair": "auto"}),
            ("A05", "off"): (A05, None, {"repair": "off"}),
            ("hex", "auto"): (H01, None, {"repair": "auto", "element_type": "hexahedral"}),
            ("hex", "off"): (H01, None, {"repair": "off", "element_type": "hexahedral"}),
            ("layers", "auto"): (A02, {"inflation_controls": [LAYERS]}, {"repair": "auto"}),
            ("layers", "off"): (A02, {"inflation_controls": [LAYERS]}, {"repair": "off"}),
        }
        futures = {k: pool.submit(mesh_job, base / "_".join(k), src, settings, **gs) for k, (src, settings, gs) in jobs.items()}
        return {k: f.result() for k, f in futures.items()}


def rule(summary: dict, rule_id: str) -> int:
    return next(r["count"] for r in summary["gates"]["rules"] if r["id"] == rule_id)


def guard_of(run: dict) -> dict:
    return run["summary"]["high_order"]["curve_guard"]


def sha(run: dict, name: str = "mesh.inp") -> str:
    return hashlib.sha256((run["out"] / name).read_bytes()).hexdigest()


def read_tets(msh: Path) -> dict:
    """The quadratic tetrahedra of a job's .msh: node tags and coordinates, connectivity, gmsh's minSICN of every
    element as it is and of its corner tetrahedron, and the volume of the curved elements."""
    init_gmsh(1, 0)
    try:
        gmsh.open(str(msh))
        tags, lut, xyz = high_order._nodes()
        etags, nodes = gmsh.model.mesh.getElementsByType(high_order.TET10)
        conn = lut[np.asarray(nodes, dtype=np.int64).reshape(-1, 10)]
        return {"tags": tags, "xyz": xyz, "conn": conn,
                "curved": np.asarray(gmsh.model.mesh.getElementQualities(etags, "minSICN")),
                "straight": metrics.tet_sicn(xyz, conn[:, :4]),
                "volume": float(high_order.tet10_volume(xyz, conn).sum())}       # with the curved edges
    finally:
        gmsh.finalize()


# ---- 1. elements that fail only when curved get straight edges -----------------------------------------------------------
def test_1_the_rim_fails_only_because_of_curved_edges(runs):
    off = runs[("rim", "off")]
    s = off["summary"]
    failing = rule(s, "sicn_fail") + rule(s, "inverted")
    assert s["gates"]["verdict"] == "fail" and failing > 0
    assert "curve_guard" not in s["high_order"] and s["repair"]["status"] == "off"
    m = read_tets(off["out"] / "mesh.msh")
    low = m["curved"] <= Q.SICN_FAIL
    assert low.sum() == failing and (m["straight"][low] > Q.SICN_FAIL).all()      # no element fails with straight sides
    assert (m["straight"] > Q.SICN_FAIL).all()


def test_1_with_the_guard_no_quadratic_element_fails_and_every_straightened_one_is_reported(runs):
    off, auto = runs[("rim", "off")]["summary"], runs[("rim", "auto")]["summary"]
    failing = rule(off, "sicn_fail") + rule(off, "inverted")
    g = guard_of(runs[("rim", "auto")])
    assert rule(auto, "sicn_fail") == rule(auto, "inverted") == 0 and auto["gates"]["verdict"] in ("pass", "warn")
    assert auto["gates"]["failed_elements"] == 0
    assert g["curved_only"] == g["straightened"] == failing and g["left"] == 0 and g["straight_failing"] == 0
    assert g["line"] == Q.SICN_FAIL and g["checked"] == auto["num_elements"] and not g["truncated"]
    assert len(g["elements"]) == g["straightened"] and g["by_body"] == {"1": failing}
    for row in g["elements"]:
        assert row["curved_sicn"] <= Q.SICN_FAIL < row["straight_sicn"] and row["body"] == 1 and row["largest_move"] > 0
    assert [r["curved_sicn"] for r in g["elements"]] == sorted(r["curved_sicn"] for r in g["elements"])   # worst first
    # the Jacobian check of PR-P2 is unchanged beside it
    assert auto["high_order"]["straightened"] == off["high_order"]["straightened"] > 0 and g["jacobian_after"] == 0
    assert auto["high_order"]["mode"] == off["high_order"]["mode"] == "curved_straightened"
    assert auto["num_elements"] == off["num_elements"] and auto["num_nodes"] == off["num_nodes"]


def test_1_the_straightened_elements_are_straight_and_the_move_is_below_their_own_edges(runs):
    g = guard_of(runs[("rim", "auto")])
    m = read_tets(runs[("rim", "auto")]["out"] / "mesh.msh")
    assert (m["curved"] > Q.SICN_FAIL).all()
    centroids = m["xyz"][m["conn"][:, :4]].mean(axis=1)
    ea, eb = (np.array([e[i] for e in high_order.TET10_EDGES]) for i in (0, 1))
    for row in g["elements"]:
        i = int(np.argmin(np.linalg.norm(centroids - np.array(row["centroid"]), axis=1)))
        pa, pb = m["xyz"][m["conn"][i, ea]], m["xyz"][m["conn"][i, eb]]
        assert np.abs(m["xyz"][m["conn"][i, 4:]] - 0.5 * (pa + pb)).max() < 1e-12            # every edge is straight
        assert m["curved"][i] == pytest.approx(row["straight_sicn"], abs=1e-12)
        edges = np.linalg.norm(pa - pb, axis=1)
        # the move is the sagitta of the 3 mm edge on the circle: far below that edge, and below the short one too
        assert 0 < row["largest_move"] < edges.min() < edges.max()
    assert g["largest_move"] == max(r["largest_move"] for r in g["elements"]) == g["largest_boundary_move"]
    assert g["largest_move"] == pytest.approx(3.0 ** 2 / (8 * 100.0), rel=0.05)
    # inside the contract's allowed deviation (decision D1), and the curved volume changes by what the moves take away
    assert g["over_allowed_move"] == 0 and g["largest_move"] < RepairSpec().allowed_move(3.0, 200.0)
    assert 0 < g["volume_before"] - g["volume_after"] < 1e-4 * g["volume_before"]


# ---- 2. what is not straightened is not touched ---------------------------------------------------------------------------
def test_2_elements_that_are_not_straightened_keep_their_nodes_bit_for_bit(runs):
    g = guard_of(runs[("rim", "auto")])
    off, auto = read_tets(runs[("rim", "off")]["out"] / "mesh.msh"), read_tets(runs[("rim", "auto")]["out"] / "mesh.msh")
    assert np.array_equal(off["tags"], auto["tags"]) and np.array_equal(off["conn"], auto["conn"])
    moved = np.nonzero((off["xyz"] != auto["xyz"]).any(axis=1))[0]
    assert len(moved) == g["nodes_moved"] > 0
    centroids = auto["xyz"][auto["conn"][:, :4]].mean(axis=1)
    straightened = {int(np.argmin(np.linalg.norm(centroids - np.array(r["centroid"]), axis=1))) for r in g["elements"]}
    mid_nodes = set(auto["conn"][sorted(straightened), 4:].ravel().tolist())
    assert set(moved.tolist()) <= mid_nodes                       # only mid-side nodes of straightened elements moved
    assert np.linalg.norm(off["xyz"][moved] - auto["xyz"][moved], axis=1).max() == pytest.approx(g["largest_move"], rel=1e-9)
    untouched = np.array([i for i in range(len(auto["conn"])) if not (set(auto["conn"][i].tolist()) & set(moved.tolist()))])
    assert len(untouched) > 0.9 * len(auto["conn"])
    assert np.array_equal(off["xyz"][off["conn"][untouched]], auto["xyz"][auto["conn"][untouched]])
    assert np.array_equal(off["curved"][untouched], auto["curved"][untouched])


@pytest.mark.parametrize("part", ["A02", "A05"])
def test_2_nothing_is_straightened_on_the_cylinder_and_the_torus_and_the_volume_gate_holds(runs, part):
    run = runs[(part, "auto")]
    s, g = run["summary"], guard_of(run)
    assert g["checked"] == s["num_elements"] and g["curved"] > 0
    assert g["curved_only"] == g["straightened"] == g["left"] == g["nodes_moved"] == 0 and g["elements"] == []
    assert g["volume_before"] is None and g["largest_move"] == 0
    assert s["repair"]["status"] == "clean" and not s["repair"]["changed"] and s["repair"]["operators"] == []
    assert not any("fail line" in w for w in s["warnings"])
    m = read_tets(run["out"] / "mesh.msh")
    assert abs(m["volume"] - TRUTH[part]) < VOLUME_REL * TRUTH[part]
    assert (m["curved"] > Q.SICN_FAIL).all()
    assert "Curve guard" not in (run["out"] / "mesh.inp").read_text()[:600]


def test_2_a_part_the_guard_leaves_alone_gives_the_deck_of_repair_off_bit_for_bit(runs):
    assert sha(runs[("A05", "auto")]) == sha(runs[("A05", "off")])
    assert sha(runs[("A05", "auto")], "mesh.msh") == sha(runs[("A05", "off")], "mesh.msh")
    assert "curve_guard" not in runs[("A05", "off")]["summary"]["high_order"]


# ---- 3. an element that fails with straight sides too is left to the verdict ----------------------------------------------
def test_3_an_element_that_fails_with_straight_sides_is_left_to_the_verdict(runs):
    run = runs[("thin", "auto")]
    s, g = run["summary"], guard_of(run)
    m = read_tets(run["out"] / "mesh.msh")
    straight_fail = int((m["straight"] <= Q.SICN_FAIL).sum())
    assert straight_fail > 0 and g["straight_failing"] == straight_fail == s["repair"]["before"]["failing"]
    assert g["straightened"] == g["curved_only"] > 0 and g["left"] == 0
    # the verdict still fails, on exactly the elements that fail with straight sides
    assert s["gates"]["verdict"] == "fail" and rule(s, "sicn_fail") + rule(s, "inverted") == straight_fail
    assert ((m["curved"] <= Q.SICN_FAIL) == (m["straight"] <= Q.SICN_FAIL)).all()
    assert s["repair"]["curved_only"] == 0 and s["repair"]["status"] == "unchanged"      # no repair step was kept
    row = s["repair"]["operators"][-1]
    assert row["name"] == "curve_guard" and row["failing_before"] == g["curved_only"] and row["failing_after"] == 0


CORNERS = np.array([[0.0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]])
# a tetrahedron 0.03 high has straight SICN 0.052; its edge 3-0 pulled down by this much leaves SICN 0.008 and a
# scaled Jacobian of 0.16: valid for the solver (the Jacobian check passes it), below the gate's fail line
PULL = 0.0063


def one_tet10(corners: np.ndarray, pull: dict[int, np.ndarray] | None = None, first: int = 1, entity: int | None = None) -> int:
    """A hand-made tet10 on a discrete volume; pull: mid-side node (0..5) -> offset from the straight position."""
    mids = np.array([0.5 * (corners[a] + corners[b]) for a, b in high_order.TET10_EDGES])
    for k, d in (pull or {}).items():
        mids[k] = mids[k] + np.asarray(d, dtype=float)
    v = gmsh.model.addDiscreteEntity(3) if entity is None else entity
    tags = list(range(first, first + 10))
    gmsh.model.mesh.addNodes(3, v, tags, np.vstack([corners, mids]).ravel().tolist())
    gmsh.model.mesh.addElementsByType(v, high_order.TET10, [first], tags)
    return v


def test_3_guard_on_hand_made_elements():
    """Four single elements: fails only curved (straightened), fails straight and curved (left), fine curved (left),
    and one whose straightening would move a boundary node farther than allowed (left, counted)."""
    flat = CORNERS * np.array([1.0, 1.0, 0.03])              # a thin element: straight SICN about 0.03
    sliver = CORNERS * np.array([1.0, 1.0, 0.004])           # fails with straight sides
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    try:
        gmsh.model.add("hand")
        one_tet10(flat, {3: [0, 0, -PULL]}, first=1)                         # edge 3-0 pulled towards the base
        one_tet10(sliver + [5, 0, 0], {3: [0, 0, -0.0005]}, first=11)
        one_tet10(CORNERS + [10, 0, 0], {0: [0, -0.05, 0]}, first=21)
        before = high_order._nodes()[2]
        sicn = np.asarray(gmsh.model.mesh.getElementQualities([1, 11, 21], "minSICN"))
        straight = metrics.tet_sicn(before, np.array([[0, 1, 2, 3], [10, 11, 12, 13], [20, 21, 22, 23]]))
        assert 0 < sicn[0] <= Q.SICN_FAIL < straight[0] and sicn[1] < straight[1] <= Q.SICN_FAIL and sicn[2] > 0.5
        assert gmsh.model.mesh.getElementQualities([1], "minSJ")[0] > high_order.MIN_SCALED_JACOBIAN   # valid for the solver
        logs: list[str] = []
        g = high_order.curve_guard(Q.SICN_FAIL, log=logs.append)
        after = high_order._nodes()[2]
        assert g["checked"] == 3 and g["curved"] == 3 and g["curved_only"] == 1 and g["straightened"] == 1
        assert g["straight_failing"] == 1 and g["left"] == 0 and g["rounds"] == 1 and g["nodes_moved"] == 1
        assert g["largest_move"] == pytest.approx(PULL) and g["largest_boundary_move"] == 0      # no surface mesh here
        assert np.array_equal(before[10:], after[10:])                # the two other elements: bit for bit
        assert np.allclose(after[7], 0.5 * (after[3] + after[0]), atol=1e-15) and np.array_equal(np.delete(before[:10], 7, 0), np.delete(after[:10], 7, 0))
        assert gmsh.model.mesh.getElementQualities([1], "minSICN")[0] == pytest.approx(straight[0], abs=1e-12)
        assert g["elements"][0]["curved_sicn"] == pytest.approx(sicn[0]) and g["elements"][0]["straight_sicn"] == pytest.approx(straight[0])
        assert g["volume_before"] > g["volume_after"] > 0 and any(line.startswith("Curve guard: 1 of 3") for line in logs)
        # a second call finds nothing and moves nothing
        again = high_order.curve_guard(Q.SICN_FAIL)
        assert again["curved_only"] == again["straightened"] == again["nodes_moved"] == 0 and again["straight_failing"] == 1
        assert np.array_equal(after, high_order._nodes()[2])
    finally:
        gmsh.finalize()


def test_3_an_element_over_the_allowed_move_keeps_its_curved_edges():
    flat = CORNERS * np.array([1.0, 1.0, 0.03])
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    try:
        gmsh.model.add("hand")
        v = one_tet10(flat, {3: [0, 0, -PULL]})
        # the pulled edge 3-0 lies on a boundary triangle (3, 0, 1): its mid-side node is a boundary node
        f = gmsh.model.addDiscreteEntity(2)
        gmsh.model.mesh.addElementsByType(f, 9, [100], [4, 1, 2, 8, 5, 10])
        before = high_order._nodes()[2]
        blocked = high_order.curve_guard(Q.SICN_FAIL, allowed_move=lambda edge, diagonal: 0.005)
        assert blocked["curved_only"] == 1 and blocked["straightened"] == 0 and blocked["over_allowed_move"] == 1
        assert blocked["left"] == 1 and blocked["nodes_moved"] == 0 and np.array_equal(before, high_order._nodes()[2])
        warnings = high_order.guard_warnings(blocked)
        assert len(warnings) == 1 and "farther than the repair contract allows" in warnings[0]
        # the contract's own limit (a fifth of the edge, 0.5 % of the body's diagonal) refuses this move on a body of
        # diagonal 1 and takes it on one of diagonal 10
        spec = RepairSpec()
        assert spec.allowed_move(1.0, 1.0) < PULL < spec.allowed_move(1.0, 10.0)
        seen: list[tuple[float, float]] = []
        ok = high_order.curve_guard(Q.SICN_FAIL, allowed_move=lambda edge, diagonal: seen.append((edge, diagonal)) or 0.02)
        assert ok["straightened"] == 1 and ok["largest_boundary_move"] == pytest.approx(PULL) and ok["left"] == 0
        box = gmsh.model.getBoundingBox(3, v)
        assert all(d == pytest.approx(np.linalg.norm(np.subtract(box[3:], box[:3]))) for _, d in seen)
        assert sorted(e for e, _ in seen) == pytest.approx(sorted(metrics.tet_edge_lengths(flat, np.array([[0, 1, 2, 3]]))[0]))
    finally:
        gmsh.finalize()


# ---- 4. swept hexahedra and inflation layers are not touched --------------------------------------------------------------
def test_4_swept_hexahedra_are_not_touched(runs):
    auto, off = runs[("hex", "auto")], runs[("hex", "off")]
    s = auto["summary"]
    assert set(s["element_counts"]) == {"C3D20R"} and s["hex"]["swept_bodies"] >= 1
    assert sha(auto) == sha(off) and sha(auto, "mesh.msh") == sha(off, "mesh.msh")
    g = s["high_order"].get("curve_guard")
    assert g is None or (g["checked"] == 0 and g["straightened"] == 0)            # no tetrahedron: nothing to read
    assert s["repair"]["status"] == "no_tetrahedra" and s["repair"]["operators"] == []
    assert not any("fail line" in w for w in s["warnings"])


def test_4_inflation_layers_are_not_touched(runs):
    auto, off = runs[("layers", "auto")], runs[("layers", "off")]
    s = auto["summary"]
    assert s["element_counts"].get("C3D15", 0) > 0 and s["element_counts"].get("C3D10", 0) > 0
    # with layers the mesh is quadratic with straight edges from the start: the quadratic step and its guards do not run
    assert s["high_order"] == {"mode": "straight", "straightened": 0, "optimiser": None}
    assert sha(auto) == sha(off) and sha(auto, "mesh.msh") == sha(off, "mesh.msh")
    assert s["repair"]["operators"] == [] and not s["repair"]["changed"]


def test_4_the_guard_reads_and_moves_nothing_but_quadratic_tetrahedra():
    """A hexahedron, a wedge and a pyramid with a mid-side node pulled far in: the guard does not look at them."""
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    try:
        gmsh.model.add("hand")
        first = 1
        for etype in (17, 18, 19):                                   # hex20, wedge15, pyramid13
            _, _, _, nn, local, nprim = gmsh.model.mesh.getElementProperties(etype)
            xyz = np.asarray(local, dtype=float).reshape(nn, 3) + [3.0 * etype, 0, 0]
            xyz[nprim] += [0.3, 0.3, 0.3]
            v = gmsh.model.addDiscreteEntity(3)
            tags = list(range(first, first + nn))
            gmsh.model.mesh.addNodes(3, v, tags, xyz.ravel().tolist())
            gmsh.model.mesh.addElementsByType(v, etype, [etype], tags)
            first += nn
        before = high_order._nodes()[2]
        g = high_order.curve_guard(0.99)                          # a line nearly every curved element is below
        assert g == {**high_order.empty_guard(0.99)} and np.array_equal(before, high_order._nodes()[2])
        res = high_order.make_quadratic(3, "none", False, lambda _t: None, [], contract=RepairSpec(min_sicn=0.99))
        assert res["curve_guard"]["checked"] == 0 and res["curve_guard"]["straightened"] == 0
    finally:
        gmsh.finalize()


# ---- 5. summary, warning, deck comment, repair report; repeatable ---------------------------------------------------------
def test_5_the_count_is_in_the_summary_the_warning_and_the_deck(runs):
    run = runs[("rim", "auto")]
    s, g = run["summary"], guard_of(run)
    n = g["straightened"]
    assert "high_order" in MeshSummary.model_fields and g["straightened_with_copies"] == n
    line = next(w for w in s["warnings"] if "fail line" in w)                 # the Inspector lists summary.warnings
    assert line.startswith(f"{n} quadratic elements would fall to or below the quality fail line (SICN 0.01) only because "
                           "of curved mid-side nodes and use straight edges instead")
    assert f"the largest mid-side node move is {g['largest_move']:.3g}." in line
    assert sum("use straight edges instead" in w for w in s["warnings"]) == 2    # the Jacobian check's own line stays
    head = (run["out"] / "mesh.inp").read_text()[:800].splitlines()
    assert f"** Curve guard: {n} quadratic tetrahedra have straight edges; curved, they would be at or below SICN 0.01." in head
    assert any(h.startswith("** Largest mid-side node move ") for h in head) and all(len(h) <= 132 for h in head[:8])
    assert any(t.startswith(f"Curve guard: {n} of {s['num_elements']:,} quadratic tetrahedra") for t in run["log"])
    off = runs[("rim", "off")]
    assert not any("fail line" in w for w in off["summary"]["warnings"])
    assert "Curve guard" not in (off["out"] / "mesh.inp").read_text()[:800]


def test_5_the_guard_is_an_operator_row_of_the_repair_report(runs):
    s, g = runs[("rim", "auto")]["summary"], guard_of(runs[("rim", "auto")])
    r = RR.validate(s["repair"])
    assert r["status"] == "clean" and r["changed"] and r["before"] == r["after"] and r["before"]["failing"] == 0
    assert len(r["operators"]) == 1
    row = r["operators"][0]
    assert (row["name"], row["cause"], row["kept"]) == (repair_stage.CURVE_GUARD, "curved_only", True)
    assert row["elements_touched"] == row["failing_before"] == g["straightened"] and row["failing_after"] == 0
    assert row["largest_node_move"] == r["largest_node_move"] == g["largest_boundary_move"] > 0
    assert (row["volume_before"], row["volume_after"]) == (g["volume_before"], g["volume_after"])
    assert r["curved_only"] == 0 and "curve guard gave" in r["message"] and "left as it is" not in r["message"]
    # the report's own volumes are the corner skeleton's: the guard does not change them
    assert r["volume_before"] == r["volume_after"]


def test_5_add_curve_guard_rows():
    spec = RepairSpec()
    clean = RR.build("auto", spec, "clean", before=RR.counts(100, 0, 0.3), volume_before=5.0)
    repair_stage.add_curve_guard(clean, None)
    repair_stage.add_curve_guard(clean, high_order.empty_guard(0.01))
    assert clean["operators"] == [] and not clean["changed"]            # nothing found: no row, the report as it was
    found = {**high_order.empty_guard(0.01), "curved_only": 3, "left": 3, "over_allowed_move": 3, "seconds": 0.1}
    repair_stage.add_curve_guard(clean, found)                          # found but not straightened: a row, not kept
    assert len(clean["operators"]) == 1 and not clean["operators"][0]["kept"] and not clean["changed"]
    assert clean["operators"][0]["failing_after"] == 3 and "over the allowed node move" in clean["operators"][0]["note"]
    assert clean["operators"][0]["volume_before"] == clean["operators"][0]["volume_after"] == 5.0
    repair_stage.add_curve_guard(None, found)                           # no report (repair off, surface mesh): nothing


def test_5_deck_comment_counts_the_copies():
    g = {**high_order.empty_guard(0.01), "straightened": 1, "largest_move": 0.01, "largest_boundary_move": 0.01}
    assert _deck_comments(None, g)[0].startswith("Curve guard: 1 quadratic tetrahedron has straight edges; curved, it would")
    assert _deck_comments(None, {**g, "straightened": 2, "straightened_with_copies": 14})[0].startswith("Curve guard: 14 quadratic tetrahedra have")
    assert _deck_comments(None, high_order.empty_guard(0.01)) == [] and _deck_comments(None, None) == []
    assert high_order.guard_warnings(None) == [] and high_order.guard_warnings(high_order.empty_guard(0.01)) == []
    assert high_order.guard_warnings({**g, "checked": 50}, 14)[0].startswith("14 quadratic elements would fall")


def test_5_the_run_is_repeatable(runs):
    a, b = runs[("rim", "auto")], runs[("rim", "again")]
    assert sha(a) == sha(b) and sha(a, "mesh.msh") == sha(b, "mesh.msh")
    drop = lambda g: {k: v for k, v in g.items() if k != "seconds"}  # noqa: E731
    assert drop(guard_of(a)) == drop(guard_of(b))


def test_5_the_guard_needs_repair_auto_and_follows_the_contract():
    """make_quadratic on a curved part: without a contract the step is PR-P2's; with one the guard uses its target."""
    results = {}
    for name, contract in (("none", None), ("gate", RepairSpec()), ("strict", RepairSpec(min_sicn=0.3))):
        gmsh.initialize()
        gmsh.option.setNumber("General.Terminal", 0)
        try:
            gmsh.model.occ.addSphere(0, 0, 0, 10)
            gmsh.model.occ.synchronize()
            gmsh.option.setNumber("Mesh.MeshSizeMax", 6)
            gmsh.option.setNumber("Mesh.Algorithm3D", 1)
            gmsh.option.setNumber("General.NumThreads", 1)
            gmsh.model.mesh.generate(3)
            warnings: list[str] = []
            res = high_order.make_quadratic(3, "none", False, lambda _t: None, warnings, contract=contract)
            tags, nodes = gmsh.model.mesh.getElementsByType(high_order.TET10)
            _, lut, xyz = high_order._nodes()
            conn = lut[np.asarray(nodes, dtype=np.int64).reshape(-1, 10)]
            results[name] = (res, xyz, np.asarray(gmsh.model.mesh.getElementQualities(tags, "minSICN")), metrics.tet_sicn(xyz, conn[:, :4]), warnings)
        finally:
            gmsh.finalize()
    none, gate, strict = results["none"], results["gate"], results["strict"]
    assert "curve_guard" not in none[0] and gate[0]["curve_guard"]["straightened"] == 0
    assert np.array_equal(none[1], gate[1])                               # nothing at the gate's line: the same nodes
    g = strict[0]["curve_guard"]
    assert g["line"] == 0.3 and g["straightened"] > 0 and g["left"] == 0 and not np.array_equal(none[1], strict[1])
    assert ((none[2] <= 0.3) & (none[3] > 0.3)).sum() == g["curved_only"] > 0
    assert not ((strict[2] <= 0.3) & (strict[3] > 0.3)).any()
    assert strict[4] == none[4]                                           # the guard's warnings are the caller's to write


# ---- mid-side nodes of repaired edges ---------------------------------------------------------------------------------------
def collapse_across_the_ring() -> np.ndarray:
    """A stepped shaft with a 0.05 wide ring face in the current gmsh model, meshed linear; then every short edge
    across the ring is collapsed onto its node on the outer circle and the elements are written back the way a
    repair operator does (linear, on their CAD entities, no line element repeating an edge of another curve).
    Returns the gmsh tags of the corner nodes of every element that was rewritten."""
    a = gmsh.model.occ.addCylinder(0, 0, 0, 0, 0, 10, 10.0)
    b = gmsh.model.occ.addCylinder(0, 0, 10, 0, 0, 10, 10.05)
    gmsh.model.occ.fuse([(3, a)], [(3, b)])
    gmsh.model.occ.synchronize()
    gmsh.option.setNumber("Mesh.MeshSizeMax", 3)
    gmsh.option.setNumber("Mesh.MeshSizeMin", 0.5)
    gmsh.option.setNumber("Mesh.Algorithm3D", 1)
    gmsh.option.setNumber("General.NumThreads", 1)
    gmsh.model.mesh.generate(3)
    tags, lut, xyz = high_order._nodes()
    ring = next(t for d, t in gmsh.model.getEntities(2)
                if abs(gmsh.model.getBoundingBox(d, t)[2] - 10) < 1e-6 and abs(gmsh.model.getBoundingBox(d, t)[5] - 10) < 1e-6)
    tris = gmsh.model.mesh.getElementsByType(2, ring)[1].astype(np.int64).reshape(-1, 3)
    radius = np.hypot(xyz[:, 0], xyz[:, 1])
    merge: dict[int, int] = {}
    for tri in tris:
        for i in range(3):
            p, q = int(tri[i]), int(tri[(i + 1) % 3])
            if np.linalg.norm(xyz[lut[p]] - xyz[lut[q]]) < 0.2:
                lo, hi = (p, q) if radius[lut[p]] < radius[lut[q]] else (q, p)
                if lo not in merge and hi not in merge.values():
                    merge[lo] = hi
    assert len(merge) >= 8
    to = np.arange(int(tags.max()) + 1)
    for lo, hi in merge.items():
        to[lo] = hi
    seen: dict[tuple[int, int], int] = {}
    written: set[int] = set()
    for dim in (1, 2, 3):
        for _, ent in gmsh.model.getEntities(dim):
            for etype, etags, nodes in zip(*gmsh.model.mesh.getElements(dim, ent)):
                per = {1: 2, 2: 3, 4: 4}[int(etype)]
                old = nodes.astype(np.int64).reshape(-1, per)
                new = to[old]
                keep = np.array([len(set(row)) == per for row in new])
                if dim == 1:
                    keep &= np.array([seen.setdefault((min(row), max(row)), ent) == ent for row in new])
                if keep.all() and np.array_equal(old, new):
                    continue
                written.update(new[keep & (new != old).any(axis=1)].ravel().tolist())
                gmsh.model.mesh.removeElements(dim, ent)
                if keep.any():
                    gmsh.model.mesh.addElementsByType(ent, int(etype), etags[keep].tolist(), new[keep].ravel().tolist())
    return np.array(sorted(written), dtype=np.int64)


def corner_points(repaired: np.ndarray) -> np.ndarray:
    tags, lut, xyz = high_order._nodes()
    return xyz[lut[repaired]]


def repaired_boundary_mid_nodes(points: np.ndarray) -> list[tuple[int, int, int, float]]:
    """(dim, entity, mid-side node tag, edge length) of every boundary edge between two repaired nodes. The nodes are
    found by their coordinates: gmsh renumbers them when it raises the order of a mesh that was edited by hand."""
    tags, lut, xyz = high_order._nodes()
    known = {p.tobytes() for p in np.ascontiguousarray(points)}
    mark = np.zeros(int(tags.max()) + 1, dtype=bool)
    mark[tags] = [xyz[i].tobytes() in known for i in range(len(tags))]
    out, seen = [], set()
    for dim, etype, per, edges in ((1, 8, 3, ((0, 1, 2),)), (2, 9, 6, ((0, 1, 3), (1, 2, 4), (2, 0, 5)))):
        for _, ent in gmsh.model.getEntities(dim):
            for row in gmsh.model.mesh.getElementsByType(etype, ent)[1].astype(np.int64).reshape(-1, per):
                for a, b, m in edges:
                    if mark[row[a]] and mark[row[b]] and int(row[m]) not in seen:
                        seen.add(int(row[m]))
                        out.append((dim, int(ent), int(row[m]), float(np.linalg.norm(xyz[lut[row[a]]] - xyz[lut[row[b]]]))))
    return out


def off_cad(dim: int, ent: int, node: int) -> float:
    xyz = gmsh.model.mesh.getNode(node)[0]
    return float(np.linalg.norm(np.asarray(gmsh.model.getClosestPoint(dim, ent, xyz)[0]) - xyz))


def test_mid_side_nodes_of_repaired_edges_are_on_the_cad_and_pass_both_guards():
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    try:
        repaired = collapse_across_the_ring()
        points = corner_points(repaired)
        before = high_order._nodes()
        logs: list[str] = []
        res = high_order.make_quadratic(3, "none", False, logs.append, [], contract=RepairSpec(), repaired_nodes=repaired)
        rep, g = res["repaired_edges"], res["curve_guard"]
        # the reason for the hand-over by coordinates: raising the order gave the corner nodes new tags
        after = high_order._nodes()
        assert sum(np.array_equal(before[2][before[1][t]], after[2][after[1][t]]) for t in repaired) < len(repaired)
        edges = repaired_boundary_mid_nodes(points)
        assert rep["nodes"] == len(repaired) and rep["edges"] == len(edges) > 40
        # gmsh's setOrder(2) had every one of them on its entity already: nothing to project, nothing left off
        assert rep["on_cad"] == rep["edges"] and rep["projected"] == rep["kept"] == 0 and rep["largest_distance"] < 1e-9
        assert any(line.startswith("Repaired edges:") for line in logs)
        # around the collapse curving makes elements invalid or failing: both guards work on them
        assert res["straightened"] > 0 and g["straightened"] > 0 and g["left"] == 0
        tags, lut, xyz = high_order._nodes()
        etags, nodes = gmsh.model.mesh.getElementsByType(high_order.TET10)
        conn = lut[nodes.astype(np.int64).reshape(-1, 10)]
        curved = np.asarray(gmsh.model.mesh.getElementQualities(etags, "minSICN"))
        straight = metrics.tet_sicn(xyz, conn[:, :4])
        assert (np.asarray(gmsh.model.mesh.getElementQualities(etags, "minSJ")) >= high_order.MIN_SCALED_JACOBIAN).all()
        assert not ((curved <= Q.SICN_FAIL) & (straight > Q.SICN_FAIL)).any()
        assert ((curved <= Q.SICN_FAIL) == (straight <= Q.SICN_FAIL)).all() and g["straight_failing"] == int((straight <= Q.SICN_FAIL).sum())
        # after the guards a repaired mid-side node is on its CAD entity, or it is the straight midpoint of its edge
        ea = {int(tags[conn[i, 4 + k]]): (conn[i, a], conn[i, b]) for i in range(len(conn)) for k, (a, b) in enumerate(high_order.TET10_EDGES)}
        on_cad = straightened = 0
        for dim, ent, node, length in edges:
            if off_cad(dim, ent, node) <= 1e-9:
                on_cad += 1
            else:
                a, b = ea[node]
                assert np.linalg.norm(xyz[lut[node]] - 0.5 * (xyz[a] + xyz[b])) <= 1e-12 * length
                straightened += 1
        assert on_cad > straightened > 0
    finally:
        gmsh.finalize()


def test_a_mid_side_node_gmsh_left_off_the_cad_is_put_back():
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    try:
        repaired = collapse_across_the_ring()
        points = corner_points(repaired)
        gmsh.model.mesh.setOrder(2)
        edges = repaired_boundary_mid_nodes(points)
        tags, lut, xyz = high_order._nodes()
        # as if gmsh could not read the corners' parameters: every repaired boundary edge straight
        corners = {}
        for dim, etype, per, trip in ((1, 8, 3, ((0, 1, 2),)), (2, 9, 6, ((0, 1, 3), (1, 2, 4), (2, 0, 5)))):
            for row in gmsh.model.mesh.getElementsByType(etype)[1].astype(np.int64).reshape(-1, per):
                for a, b, m in trip:
                    corners[int(row[m])] = (int(row[a]), int(row[b]))
        curved_before = {}
        for dim, ent, node, length in edges:
            a, b = corners[node]
            mid = 0.5 * (xyz[lut[a]] + xyz[lut[b]])
            curved_before[node] = xyz[lut[node]].copy()
            gmsh.model.mesh.setNode(node, mid.tolist(), [])
        off = [(dim, ent, node) for dim, ent, node, _ in edges if off_cad(dim, ent, node) > 1e-6]
        assert len(off) > 10
        other = np.array([i for i in range(len(tags)) if int(tags[i]) not in curved_before])
        farthest = max(off_cad(*o) for o in off)
        rep = high_order.recurve_repaired(points)
        assert rep["nodes"] == len(repaired) and rep["edges"] == len(edges)
        assert rep["projected"] == len(off) and rep["kept"] == 0 and rep["on_cad"] == len(edges) - len(off)
        assert rep["largest_distance"] == pytest.approx(farthest, rel=1e-9)
        assert max(off_cad(dim, ent, node) for dim, ent, node, _ in edges) < 1e-9
        after = high_order._nodes()[2]
        assert np.array_equal(xyz[other], after[other])                    # no other node moved
        # no repaired node, or an empty hand-over: nothing is read
        assert high_order.recurve_repaired(np.zeros((0, 3))) == {"nodes": 0, "edges": 0, "on_cad": 0, "projected": 0, "kept": 0, "largest_distance": 0.0, "seconds": 0.0}
        assert high_order.recurve_repaired(points)["projected"] == 0       # a second call: all on the CAD already
    finally:
        gmsh.finalize()


def test_the_repair_stage_hands_the_repaired_nodes_over_and_forgets_them_per_job():
    repair_stage.note_repaired_nodes([5, 3, 5])
    repair_stage.note_repaired_nodes(np.array([[9, 3]]))
    assert repair_stage.repaired_nodes().tolist() == [3, 5, 9]
    assert repair_stage.run("off", RepairSpec())["status"] == "off"       # every job starts with none
    assert repair_stage.repaired_nodes().tolist() == []


# ---- 6. what the benchmark rows read ------------------------------------------------------------------------------------------
def test_6_the_benchmark_rows_read_the_guard_from_the_report(runs):
    """bench_wave_a.py imp --defeature (impeller recipe, 6 runs) and bench_wave_c.py repair <odri_foot_structure.step>
    grade verdict and failing elements and print the repair report's operators; the pilot benchmark counts a model as
    repaired when `repair.changed` is true. Both are true of a run the guard changed, and of no other."""
    sys.path.insert(0, str(REPO / "tests" / "agentic" / "pilot"))
    try:
        import bench_wave_c
    finally:
        sys.path.pop(0)
    changed = bench_wave_c.repair_facts(runs[("rim", "auto")]["summary"])
    assert changed["changed"] and changed["curved_only"] == 0 and changed["failing_before"] == changed["failing_after"] == 0
    assert [(o["name"], o["cause"], o["kept"]) for o in changed["operators"]] == [("curve_guard", "curved_only", True)]
    assert changed["operators"][0]["failing_before"] > 0 and changed["operators"][0]["failing_after"] == 0
    untouched = bench_wave_c.repair_facts(runs[("A05", "auto")]["summary"])
    assert not untouched["changed"] and untouched["operators"] == [] and untouched["curved_only"] == 0
    assert bench_wave_c.gate_counts(runs[("rim", "auto")]["summary"])["failed"] == 0
    assert bench_wave_c.gate_counts(runs[("rim", "off")]["summary"])["failed"] > 0
    assert "odri_foot_structure" in bench_wave_c.__doc__ and "imp --defeature" in bench_wave_c.__doc__
