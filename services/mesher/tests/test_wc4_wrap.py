"""Wave C, PR-C4: the watertight wrap fallback (repair/wrap.py, worker/wrap_stage.py, "Wrap and mesh").

The nine tests of docs/qa-audit/WAVE_C_PLAN.md section 5 (PR-C4). Each claim is checked against something the wrap did
not compute: the deck read back by the audit oracles (its tetrahedra, its skin, its sets), `inp_validate`, CalculiX, the
plain sum of solid angles, the part's construction (the sphere of D05, the block of I02, the triangles of I03 before
they were damaged).
  1. D05 leaky: the wrap is closed and manifold, its volume is within 1 % of the sphere, the verdict is PASS or WARN,
     the deck is valid and CalculiX solves it.
  2. F01, I02, I03: the same checks (F01 has no volume of its own to compare with); the report gives the largest and
     the mean distance from the source.
  3. D05 closed (a clean STL): the wrap's volume is within 0.5 % of the direct mesh's volume.
  4. The tree winding number equals the plain sum over every triangle within 1e-6 on 1,000 points of I03; a source
     whose triangles face both ways or come twice is turned one way first.
  5. Labels: a selection on F01's bottom face and on two faces of I02 resolves on the wrap.
  6. B01 (a 1 mm plate) at a coarse size: the thin-wall warning names the plate's faces before the wrap runs, and the
     job says what size would do; a thin plate that does wrap reports its volume delta.
  7. The wrap never runs unless asked: the failing jobs fail as they do on main without the flag, the offer is only
     made on the failure diagnostics, and a job without the flag gives the deck it gave before.
  8. Time: D05 leaky at the default size in under 60 s; MMG runs in a child process under a budget, and an overrun is
     a clean failure. The service process loads none of mmgpy, scipy, OCP.
  9. The page: tests/agentic/suites/ui/wrap.test.ts and apps/web/tests/wc4-wrap.test.ts. Here: the job manager's
     side of it (failure with the offer, the estimate, the wrapped mesh, its summary, the recipe step).

Every mesh job below runs once, four at a time, in one module fixture (linear elements and coarse sizes where the claim
allows it: the suite's share of the Wave C budget is 30 s). The default size with quadratic elements, the 60 s row and
the real pilot parts are in tests/agentic/pilot/bench_wave_c.py `wrap`.
"""
from __future__ import annotations

import json
import math
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import gmsh
import numpy as np
import pytest

from mesh0_mesher import jobs as jobs_module
from mesh0_mesher.geometry_kernel import recipe as R
from mesh0_mesher.models import GlobalMeshSettings, MeshSettings, MeshSummary
from mesh0_mesher.repair import mmg
from mesh0_mesher.repair import wrap as W
from mesh0_mesher.worker.geometry_io import init_gmsh
from test_wb2_sweep_one_to_one import CORPUS, GEOMS, REPO, ROOT, corpus, oracles, service, wait, worker  # noqa: F401 (service: fixture)

pytestmark = pytest.mark.skipif(not GEOMS or "I02" not in GEOMS, reason="QA corpus not present")

SPHERE = 4.0 / 3.0 * math.pi * 40.0 ** 3            # D05: radius 40
LINEAR = {"element_order": 1, "threads": 1}


def thin_plate(folder: Path) -> Path:
    """A 10 x 6 x 1 plate no corpus file has: thin enough for the warning, small enough to wrap at half its thickness."""
    path = folder / "thin_plate.brep"
    folder.mkdir(parents=True, exist_ok=True)
    init_gmsh(1, 0)
    try:
        gmsh.model.occ.addBox(0, 0, 0, 10, 6, 1)
        gmsh.model.occ.synchronize()
        gmsh.write(str(path))
    finally:
        gmsh.finalize()
    return path


def face_at(topo: dict, locator: dict) -> int:
    """The flat face of the import report that holds the locator point and lies across the locator's normal."""
    p, axis = locator["point"], int(np.argmax(np.abs(locator["normal"])))
    hits = [f for f in topo["faces"] if all(f["bbox"][k] - 1e-6 <= p[k] <= f["bbox"][k + 3] + 1e-6 for k in range(3))
            and f["bbox"][axis + 3] - f["bbox"][axis] < 1e-6]
    assert len(hits) == 1, (locator, [f["tag"] for f in hits])
    return int(hits[0]["tag"])


def deck_checks(out: Path, summary: dict) -> tuple[dict, dict]:
    """`inp_validate` and the quick CalculiX run of the pilot on a job's deck."""
    for p in (str(REPO), str(REPO / "tests" / "agentic" / "pilot")):
        if p not in sys.path:
            sys.path.insert(0, p)
    import run_pilot

    row = {"id": out.parent.name, "mesh": {"deck": str(out / "mesh.inp"), "nodes": summary["num_nodes"]}}
    return run_pilot.validate_deck(row), run_pilot.ccx_quick(row, out.parent, 120.0, 10 ** 9)


# ---- the jobs, once ---------------------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def runs(tmp_path_factory) -> dict[str, dict]:
    root = tmp_path_factory.mktemp("wc4")
    plate = thin_plate(root / "built")
    rc, events, out = worker(root / "topo_i02", corpus("I02"), {}, module="geometry_worker")
    assert rc == 0, [e for e in events if e["event"] == "error"]
    topo = json.loads((out / "topology.json").read_text())
    loc = GEOMS["I02"]["locators"]
    picked = {"BOTTOM": face_at(topo, loc["bottom"]), "END": face_at(topo, loc["end"])}
    selections = [{"name": n, "entities": [{"dim": 2, "tag": t}]} for n, t in picked.items()]
    wrap = {**LINEAR, "wrap": True}
    plan: dict[str, tuple[Path, dict, dict, bool]] = {
        # name: (file, global settings, other settings, run the deck checks)
        "d05_leaky": (corpus("D05", "stl_leaky"), wrap, {}, True),                               # the default size
        "d05_closed": (corpus("D05", "stl_closed"), {**wrap, "fineness": 0.0}, {}, False),
        "d05_direct": (corpus("D05", "stl_closed"), {**LINEAR, "fineness": 0.0}, {}, False),
        "i02": (corpus("I02"), {**wrap, "fineness": 0.35}, {"named_selections": selections}, True),
        "i03": (corpus("I03", "stl"), {**wrap, "fineness": 0.25}, {}, True),
        "b01": (corpus("B01"), {**wrap, "fineness": 0.0}, {}, False),
        "plate": (plate, {**wrap, "size_mode": "manual", "max_size": 0.6, "min_size": 0.3}, {}, False),
        "i02_plain": (corpus("I02"), LINEAR, {}, False),
        "i03_plain": (corpus("I03", "stl"), {**LINEAR, "wrap": False}, {}, False),
        "d05_leaky_plain": (corpus("D05", "stl_leaky"), LINEAR, {}, False),
    }

    def one(name: str) -> tuple[str, dict]:
        path, gs, extra, check = plan[name]
        t0 = time.monotonic()
        rc, events, out = worker(root / name, path, {"global_settings": gs, **extra})
        row = {"rc": rc, "out": out, "seconds": time.monotonic() - t0, "picked": picked,
               "error": next((e.get("error") or e.get("message") for e in events if e["event"] == "error"), None),
               "log": [(e.get("level"), e.get("text") or "") for e in events if e["event"] == "log"],
               "summary": next((e["summary"] for e in events if e["event"] == "result" and "summary" in e), None)}
        if check and row["summary"]:
            row["validate"], row["ccx"] = deck_checks(out, row["summary"])
        return name, row

    with ThreadPoolExecutor(4) as pool:
        return dict(pool.map(one, plan))


def tetrahedra(out: Path) -> tuple[np.ndarray, np.ndarray]:
    """Corner coordinates and connectivity (rows of the coordinates) of the deck's tetrahedra."""
    _, _, _, inp_parse = oracles()
    deck = inp_parse.parse(out / "mesh.inp")
    assert {b.type for b in deck.blocks} <= {"C3D4", "C3D10"}, {b.type for b in deck.blocks}
    index = np.full(int(deck.node_ids.max()) + 1, -1, dtype=np.int64)
    index[deck.node_ids] = np.arange(len(deck.node_ids))
    return deck.coords, index[np.concatenate([b.conn[:, :4] for b in deck.blocks])]


def volume_of(xyz: np.ndarray, tets: np.ndarray) -> float:
    a, b, c, d = (xyz[tets[:, k]] for k in range(4))
    return float(np.abs(np.einsum("ij,ij->i", np.cross(b - a, c - a), d - a)).sum() / 6.0)


def skin_edges(tets: np.ndarray) -> np.ndarray:
    """How often each edge of the boundary triangles is used (a closed, manifold skin: every edge exactly twice)."""
    faces = np.sort(np.concatenate([tets[:, [0, 1, 2]], tets[:, [0, 1, 3]], tets[:, [0, 2, 3]], tets[:, [1, 2, 3]]]), axis=1)
    uniq, count = np.unique(faces, axis=0, return_counts=True)
    skin = uniq[count == 1]
    assert (count <= 2).all(), "a face shared by three tetrahedra"
    edges = np.sort(np.concatenate([skin[:, [0, 1]], skin[:, [1, 2]], skin[:, [0, 2]]]), axis=1)
    return np.unique(edges, axis=0, return_counts=True)[1]


def wrapped_ok(row: dict, name: str) -> dict:
    """The checks every wrapped job gets; returns its wrap report."""
    assert row["rc"] == 0 and row["summary"], (name, row["error"])
    s = row["summary"]
    w = s["wrap"]
    xyz, tets = tetrahedra(row["out"])
    assert (skin_edges(tets) == 2).all(), f"{name}: the skin is not closed and manifold"
    assert volume_of(xyz, tets) == pytest.approx(w["volume"], rel=1e-9)             # the report's volume is the deck's
    assert s["gates"]["verdict"] in ("pass", "warn") and s["gates"]["failed_elements"] == 0, (name, s["gates"]["verdict"])
    assert s["element_counts"] == {"C3D4": s["num_elements"]} and s["algorithm_3d_used"] == "mmg_levelset"
    # honesty: the numbers are in the report, the first warning, the log and the deck header
    assert w["asked"] is True and w["distance"]["max"] >= w["distance"]["mean"] > 0 and w["distance"]["max"] < 2.0 * w["size"]
    assert s["warnings"][0] == w["banner"] and w["banner"].startswith("WRAPPED GEOMETRY") and f"{w['distance']['max']:.3g}" in w["banner"]
    assert ("warning", w["banner"]) in row["log"]
    head = (row["out"] / "mesh.inp").read_text()[:1500]
    assert "** Geometry: WRAPPED" in head and "Largest distance from the source" in head
    assert row["validate"]["status"] == "pass", (name, row["validate"])
    if row["ccx"]["status"] != "skip":
        assert row["ccx"]["status"] in ("pass", "warn"), (name, row["ccx"])
    return w


# ---- 1, 2. the wrapped parts ------------------------------------------------------------------------------------------
def test_1_the_leaky_sphere_is_closed_within_one_percent_and_solves(runs, record_property):
    w = wrapped_ok(runs["d05_leaky"], "D05 leaky")
    assert w["source"]["open_edges"] == 3 and w["source_kind"] == "mesh"            # one triangle of the sphere is missing
    assert abs(w["volume"] - SPHERE) / SPHERE < 0.01
    # the source does not close, so the report says its own reference is approximate, and gives the delta against it
    assert w["reference_exact"] is False and w["reference"] == "volume enclosed by the source triangles"
    assert abs(w["volume_delta_percent"]) < 1.0 and "approximate" in w["banner"]
    record_property("d05_leaky", {"volume_vs_sphere_percent": (w["volume"] - SPHERE) / SPHERE * 100, "tetrahedra": w["tetrahedra"],
                                  "seconds": runs["d05_leaky"]["seconds"], "ccx": runs["d05_leaky"]["ccx"]["status"]})


def test_2_overlapping_faces_wrap_to_the_block(runs):
    w = wrapped_ok(runs["i02"], "I02")
    block = GEOMS["I02"]["mesh_expect"]["wrap"]["volume"]
    assert block == 6000.0 and w["reference_volume"] == pytest.approx(block, rel=1e-9) and w["reference_exact"] is True
    assert abs(w["volume"] - block) / block < 0.01 and w["volume_delta_percent"] == pytest.approx((w["volume"] - block) / block * 100)
    assert w["bodies"] == 1 and w["source_kind"] == "cad" and w["source"]["nonmanifold_edges"] == 0


def test_2_the_damaged_stl_wraps_to_the_part_before_the_damage(runs):
    w = wrapped_ok(runs["i03"], "I03")
    stl = GEOMS["I03"]["truth"]["stl"]
    clean = stl["clean"]["triangle_volume"]
    # (holes dent the wrap a little: 1 % at this coarse size is not promised here; the benchmark row at the default
    # size measures -0.4 %)
    assert abs(w["volume"] - clean) / clean < 0.015
    # what was wrong with the file, as the wrap found it: holes, and one patch that faces the other way. The doubled
    # patch is left out by the importer (its warning) or by the wrap; either way it is not counted twice.
    # what reaches the wrap: the triangles before the damage less the holes. The importer leaves the doubled patch
    # out (its warning) and turns the patch that faced the other way; on a soup that comes as written the wrap does
    # both itself (test 4).
    src = w["source"]
    missing = sum(h["triangles"] for h in stl["defects"]["holes"])
    assert src["triangles"] == stl["clean"]["triangles"] - missing and src["open_edges"] > 0
    assert any(f"{stl['defects']['doubled']['triangles']} duplicate" in x for x in runs["i03"]["summary"]["warnings"])
    assert src["flipped_edges"] == 0 and src["duplicates_dropped"] == 0 and src["triangles_turned"] == 0
    assert w["bodies"] == 1 and w["reference_exact"] is False


# ---- 3. a clean STL -------------------------------------------------------------------------------------------------
def test_3_a_clean_stl_wraps_to_the_volume_of_its_direct_mesh(runs):
    wrapped, direct = runs["d05_closed"], runs["d05_direct"]
    assert wrapped["rc"] == 0 and direct["rc"] == 0, (wrapped["error"], direct["error"])
    assert direct["summary"].get("wrap") is None
    v_wrap, v_direct = volume_of(*tetrahedra(wrapped["out"])), volume_of(*tetrahedra(direct["out"]))
    assert abs(v_wrap - v_direct) / v_direct < 0.005, (v_wrap, v_direct)
    # the report's delta is against the volume the STL's own triangles enclose, which the file states
    w = wrapped["summary"]["wrap"]
    stl = GEOMS["D05"]["truth"]["stl"]["closed"]["triangle_volume"]
    assert w["source"]["closed"] and w["reference_exact"] is True and w["reference_volume"] == pytest.approx(stl, rel=1e-6)
    assert w["volume_delta_percent"] == pytest.approx((v_wrap - stl) / stl * 100.0, abs=1e-6)
    assert (skin_edges(tetrahedra(wrapped["out"])[1]) == 2).all()


# ---- 4. the winding number --------------------------------------------------------------------------------------------
def stl_soup(path: Path) -> tuple[np.ndarray, np.ndarray]:
    data = path.read_bytes()
    n = int(np.frombuffer(data[80:84], dtype="<u4")[0])
    v = np.frombuffer(data[84:84 + 50 * n], dtype=np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")]))["v"].astype(np.float64)
    return v.reshape(-1, 3), np.arange(3 * n).reshape(-1, 3)


def test_4_the_tree_winding_number_is_the_exact_sum_on_i03():
    xyz, tris = stl_soup(corpus("I03", "stl"))
    xyz, tris, _ = W.weld(xyz, tris)
    stl = GEOMS["I03"]["truth"]["stl"]
    assert len(tris) == stl["written"]["triangles"]
    rng = np.random.default_rng(4)
    lo, hi = xyz.min(axis=0), xyz.max(axis=0)
    points = np.concatenate([rng.uniform(lo - 5.0, hi + 5.0, size=(700, 3)),
                             xyz[rng.choice(len(xyz), 300)] + rng.normal(0.0, 0.05, size=(300, 3))])      # and 300 next to the surface
    tree = W.WindingTree(xyz, tris)
    exact = W.winding_exact(points, xyz, tris)
    assert np.abs(tree(points) - exact).max() < 1e-6
    assert np.abs(tree(points, threads=3) - exact).max() < 1e-6
    # as written the soup is no solid: under the patch that faces the other way the number drops to about -1 ...
    under_flipped = np.array([[20.0, 0.4, 10.0]])
    assert W.winding_exact(under_flipped, xyz, tris)[0] < 0.2
    # ... turned one way (and the doubled patch kept once) it is 1 inside and 0 outside, holes or not
    turned, _, did = W.orient(xyz, tris, np.zeros(len(tris), dtype=np.int64))
    assert did["duplicates_dropped"] == stl["defects"]["doubled"]["triangles"] and did["triangles_turned"] == stl["defects"]["flipped"]["triangles"]
    assert len(turned) == stl["clean"]["triangles"] - sum(h["triangles"] for h in stl["defects"]["holes"])
    inside = np.array([[5.0, 15.0, 10.0], [20.0, 0.4, 10.0], [30.0, 22.0, 0.4], [35.0, 25.0, 15.0]])
    outside = np.array([[20.0, 15.0, 10.0], [-3.0, 15.0, 10.0], [20.0, -0.4, 10.0], [30.0, 22.0, -0.4]])    # the first is in the hole
    assert np.abs(W.winding_exact(inside, xyz, turned) - 1.0).max() < 0.05
    assert np.abs(W.winding_exact(outside, xyz, turned)).max() < 0.05


def test_4_a_shell_that_faces_inwards_is_turned_and_a_cavity_is_kept():
    def box(lo, hi, inward=False):
        x = np.array([[i, j, k] for i in (lo, hi) for j in (lo, hi) for k in (lo, hi)], dtype=np.float64)
        q = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
        t = np.array([[a, b, c] for a, b, c, d in q] + [[a, c, d] for a, b, c, d in q])
        return x, (t[:, [0, 2, 1]] if inward else t)

    x, t = box(0.0, 10.0, inward=True)
    assert W.soup_stats(x, t)["signed_volume"] == pytest.approx(-1000.0)
    turned, _, did = W.orient(x, t, np.zeros(len(t), dtype=np.int64))
    assert did["components_turned"] == 1 and W.soup_stats(x, turned)["signed_volume"] == pytest.approx(1000.0)
    # a box with a box-shaped cavity: the inner shell faces into the cavity and stays so
    xi, ti = box(3.0, 7.0, inward=True)
    xo, to = box(0.0, 10.0)
    xyz, tris = np.concatenate([xo, xi]), np.concatenate([to, ti + len(xo)])
    kept, _, did = W.orient(xyz, tris, np.zeros(len(tris), dtype=np.int64))
    assert did["components"] == 2 and did["components_turned"] == 0 and did["triangles_turned"] == 0
    assert W.soup_stats(xyz, kept)["signed_volume"] == pytest.approx(1000.0 - 64.0)


# ---- 5. labels ----------------------------------------------------------------------------------------------------------
def test_5_selections_on_two_faces_of_i02_resolve_on_the_wrap(runs):
    _, _, _, inp_parse = oracles()
    row = runs["i02"]
    deck = inp_parse.parse(row["out"] / "mesh.inp")
    index = {int(n): i for i, n in enumerate(deck.node_ids)}
    size = row["summary"]["wrap"]["size"]
    for name, axis, at, extent in (("BOTTOM", 2, 0.0, [(0, 30.0), (1, 20.0)]), ("END", 0, 0.0, [(1, 20.0), (2, 10.0)])):
        assert name in deck.nsets and name in deck.surfaces and len(deck.surfaces[name]["faces"]) > 20, name
        x = deck.coords[[index[int(n)] for n in deck.nsets[name]]]
        off = np.abs(x[:, axis] - at)
        # the nodes of the set are on the face (the few on its rounded border are within an element of it)
        assert np.median(off) < 1e-9 and off.max() < size, (name, off.max())
        for k, length in extent:
            assert x[:, k].max() - x[:, k].min() > 0.8 * length, (name, k)
    w = row["summary"]["wrap"]
    assert set(row["picked"].values()) <= set(range(1, w["faces"]["source"] + 1)) and not set(row["picked"].values()) & set(w["faces"]["not_on_wrap"])
    assert not any("selection" in x.lower() and "not on the wrap" in x.lower() for x in row["summary"]["warnings"])


# ---- 6. thin walls ------------------------------------------------------------------------------------------------------
def test_6_the_thin_plate_is_named_before_the_wrap_runs(runs, tmp_path):
    row = runs["b01"]
    rc, events, out = worker(tmp_path / "g", corpus("B01"), {}, module="geometry_worker")
    assert rc == 0
    topo = json.loads((out / "topology.json").read_text())
    loc = GEOMS["B01"]["locators"]
    plate = {face_at(topo, loc["top"]), face_at(topo, loc["bottom"])}
    thin = [(i, text) for i, (level, text) in enumerate(row["log"]) if level == "warning" and text.startswith("Thin walls")]
    assert len(thin) == 1
    at, text = thin[0]
    named = {int(v) for v in text.split("bound")[0].replace("Thin walls: faces", "").replace("...", "").split(",")}
    assert plate <= named and "thinner than two elements" in text and "0.6 mm" in text            # the 0.6 mm slot is the thinnest
    # ... before MMG is started, and the job then says what the matter is and what size would do
    assert all("level set" not in t.lower() for _, t in row["log"][:at])
    assert row["rc"] != 0 and "Wrap and mesh failed" in row["error"] and "thinner than the element size" in row["error"]
    assert "under about 0.3" in row["error"]


def test_6_a_thin_plate_that_wraps_reports_its_volume_delta(runs):
    row = runs["plate"]
    assert row["rc"] == 0, row["error"]
    w = row["summary"]["wrap"]
    assert w["reference_volume"] == pytest.approx(60.0) and w["volume_delta_percent"] == pytest.approx((w["volume"] - 60.0) / 0.6)
    assert f"{w['volume_delta_percent']:+.2f} %" in w["banner"]
    assert [t["thickness"] for t in w["thin_walls"]][0] == pytest.approx(1.0, abs=0.05) and w["thin_limit"] == pytest.approx(1.2)
    assert any(x.startswith("Thin walls") for x in row["summary"]["warnings"])


# ---- 7. never unasked ---------------------------------------------------------------------------------------------------
def test_7_without_the_flag_the_failing_jobs_fail_as_before(runs):
    # (F01 without the flag: test 9, through the job manager)
    want = {"i02_plain": "Volume meshing failed: Invalid boundary mesh (overlapping facets)",
            "i03_plain": "The STL surface is not closed (", "d05_leaky_plain": "The STL surface is not closed (3 open edges)"}
    for name, start in want.items():
        row = runs[name]
        assert row["rc"] != 0 and row["summary"] is None and row["error"].startswith(start), (name, row["error"])
        assert not any("wrap" in text.lower() for _, text in row["log"]), name
        assert not (row["out"] / "mesh.inp").exists()
    assert jobs_module.NO_VOLUME_MARK in runs["i03_plain"]["error"] and jobs_module.NO_VOLUME_MARK in runs["d05_leaky_plain"]["error"]


def test_7_the_flag_is_off_unless_given_and_a_job_without_it_does_not_reach_the_wrap(runs):
    assert GlobalMeshSettings().wrap is False and MeshSettings.model_validate({}).global_settings.wrap is False
    assert MeshSettings.model_validate({"global_settings": {"fineness": 0.3}}).global_settings.wrap is False
    # a job that succeeds without the flag carries no wrap: not in its summary, its log or its deck
    direct = runs["d05_direct"]
    assert direct["rc"] == 0 and direct["summary"].get("wrap") is None and direct["summary"]["algorithm_3d_used"] != "mmg_levelset"
    assert not any("wrap" in text.lower() for _, text in direct["log"]) and "WRAPPED" not in (direct["out"] / "mesh.inp").read_text()[:2000]
    # the mesh worker reaches the wrap through one switch, and every use of the wrapped body is behind it
    src = (ROOT / "mesh0_mesher" / "worker" / "mesh_worker.py").read_text()
    assert src.count("wrap_stage.run(") == 1 and src.count("wrap_stage.estimate(") == 1
    assert "    if gs.wrap and mode == \"estimate\":" in src and "    if gs.wrap:\n" in src and "\n        settings, wrapped = wrap_stage.run(" in src
    assert "wrapped: wrap_stage.Wrapped | None = None" in src


def test_7_the_offer_is_made_only_on_failures_a_wrap_can_help():
    def payload(**gs):
        return {"mode": "mesh", "settings": {"global_settings": gs}}

    offer = jobs_module.wrap_offer
    assert offer("Volume meshing failed: PLC Error", {"category": "intersection"}, payload())["reason"] == "volume_mesh_failed"
    assert offer(f"The STL surface is not closed (3 open edges), so it {jobs_module.NO_VOLUME_MARK}", {"category": "other"}, payload())["reason"] == "open_surface"
    for category in jobs_module.WRAP_OFFER_CATEGORIES:
        assert offer("x", {"category": category}, payload())["offered"] is True
    for category in ("surface", "curve", "other", "part_cap"):
        assert offer("x", {"category": category}, payload()) is None
    assert offer("x", {"category": "intersection"}, payload(wrap=True)) is None                  # the wrap itself failed
    assert offer("x", {"category": "intersection"}, payload(element_type="triangular")) is None  # a shell mesh
    assert offer("x", {"category": "intersection"}, {"mode": "estimate", "settings": {}}) is None
    assert "never" not in jobs_module.WRAP_OFFER_TEXT and "volume delta" in jobs_module.WRAP_OFFER_TEXT


# ---- 8. time and the child process ------------------------------------------------------------------------------------
def test_8_the_leaky_sphere_at_the_default_size_is_far_inside_a_minute(runs, record_property):
    row = runs["d05_leaky"]
    w = row["summary"]["wrap"]
    record_property("seconds", {"job": row["seconds"], **w["seconds"]})
    assert row["seconds"] < 60.0 and w["seconds"]["mmg"] < mmg.WRAP_BUDGET_S
    assert w["size"] == pytest.approx(80.0 * math.sqrt(3.0) * math.sqrt(0.08 * 0.012), rel=1e-3)      # the automatic size at fineness 0.5
    assert w["mmg"]["versions"]["mmg"].startswith("5.")


def cube_soup() -> tuple[np.ndarray, np.ndarray]:
    x = np.array([[i, j, k] for i in (0.0, 1.0) for j in (0.0, 1.0) for k in (0.0, 1.0)])
    q = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    return x, np.array([[a, b, c] for a, b, c, d in q] + [[a, c, d] for a, b, c, d in q])


def test_8_mmg_runs_in_a_child_and_an_overrun_is_a_clean_failure(tmp_path):
    x, t = cube_soup()
    assert W.soup_stats(x, t)["closed"] and W.soup_stats(x, t)["signed_volume"] == pytest.approx(1.0)
    seen = {}

    def spy(*args, **kwargs):
        res = mmg.levelset(*args, **kwargs)
        seen["pid"], seen["result"] = res.pid, res
        return res

    import os

    res = W.wrap(x, t, None, 0.25, scratch=str(tmp_path / "ok"), levelset=spy)
    assert seen["pid"] not in (None, os.getpid()) and "mmgpy" not in sys.modules
    assert res.report["closed"] and abs(res.report["volume"] - 1.0) < 0.1 and res.report["bodies"] == 1
    with pytest.raises(W.WrapError, match="did not finish the wrap within its 0.01 s budget"):
        W.wrap(x, t, None, 0.25, budget_s=0.01, scratch=str(tmp_path / "late"))
    with pytest.raises(W.WrapError, match="over the limit of 10 per part"):
        W.wrap(x, t, None, 0.25, levelset=lambda *a, **k: seen["result"], max_elements=10)       # the first run's answer again


def test_8_the_service_process_loads_no_engine_of_the_wrap():
    code = ("import sys, mesh0_mesher.main, mesh0_mesher.jobs, mesh0_mesher.geometry_kernel.recipe;"
            "print([m for m in ('mmgpy', 'scipy', 'OCP') if m in sys.modules])")
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip().splitlines()[-1]
    assert out == "[]", out
    # ... and mmgpy is imported by repair/mmg.py alone, inside functions that run in the child
    package = ROOT / "mesh0_mesher"
    users = sorted(str(p.relative_to(package)) for p in package.rglob("*.py") if "import mmgpy" in p.read_text())
    assert users == ["repair/mmg.py"]
    assert "\nimport mmgpy" not in (package / "repair" / "mmg.py").read_text() and "mmgpy" not in (package / "repair" / "wrap.py").read_text()


# ---- 9. the job manager's side of the page ----------------------------------------------------------------------------
def test_9_f01_fails_with_the_offer_then_wraps_through_the_job_manager(service, tmp_path):
    path = corpus("F01")
    pid = service.post("/api/projects", json={"name": "wc4 F01"}).json()["id"]
    try:
        with open(path, "rb") as f:
            job = service.post(f"/api/projects/{pid}/geometry", files={"file": (path.name, f, "application/octet-stream")}).json()
        assert wait(service, job["id"])["status"] == "succeeded"
        topo = service.get(f"/api/projects/{pid}/geometry/topology").json()
        bottom = face_at(topo, GEOMS["F01"]["locators"]["bottom"])
        gs = {"fineness": 0.0, "threads": 1}
        settings = {"global_settings": gs, "named_selections": [{"name": "BOTTOM", "entities": [{"dim": 2, "tag": bottom}]}]}
        # as on main: the job fails, with its diagnostics; new: the diagnostics carry the offer
        failed = wait(service, service.post(f"/api/projects/{pid}/meshes", json={"name": "plain", "settings": settings}).json()["id"])
        assert failed["status"] == "failed" and failed["error"].startswith("Volume meshing failed")
        d = failed["result"]["diagnostics"]
        assert d["category"] == "intersection" and d["wrap"] == {"offered": True, "reason": "volume_mesh_failed", "text": jobs_module.WRAP_OFFER_TEXT}
        assert service.get(f"/api/projects/{pid}/geometry/recipe").json()["steps"] == []
        # asked for: the estimate says it is of a wrap, the mesh is one
        # (at fineness 0.25: at 0.0 the wrap keeps about three quarters of this part and is refused since PR-D7)
        asked = {**settings, "global_settings": {**gs, "fineness": 0.25, "wrap": True}}
        e = wait(service, service.post(f"/api/projects/{pid}/estimate", json={"settings": asked}).json()["id"])
        assert e["status"] == "succeeded" and e["result"]["estimate"]["wrap"] is True and e["result"]["estimate"]["elements"] > 0
        assert any("Wrap and mesh is on" in x for x in e["result"]["estimate"]["warnings"])
        j = wait(service, service.post(f"/api/projects/{pid}/meshes", json={"name": "wrapped", "settings": asked}).json()["id"])
        assert j["status"] == "succeeded", j["error"]
        s = service.get(f"/api/projects/{pid}/meshes/{j['result']['mesh_id']}").json()
        MeshSummary.model_validate(s)
        w = s["wrap"]
        assert s["element_counts"] == {"C3D10": s["num_elements"]} and s["gates"]["verdict"] in ("pass", "warn")
        assert s["warnings"][0] == w["banner"] and w["volume_delta_percent"] is not None and w["distance"]["max"] > w["distance"]["mean"] > 0
        # PR-D7: the kernel counts the space behind the faces that cross as negative, and the banner says so
        assert w["reference"] == "volume of the CAD bodies" and w["reference_exact"] is False and w["proposal"] is None
        assert w["reference_note"].startswith("bodies of the source overlap or its faces cross") and w["reference_note"] in w["banner"]
        assert w["source"]["cover"]["inside_out_nodes"] > 0 and w["midside"]["moved"] > 0 and w["units"] == "mm"
        assert any(x.startswith("Thin walls") for x in s["warnings"])                 # the wedge under the twisted corner
        out = tmp_path / "out"
        out.mkdir()
        (out / "mesh.inp").write_bytes(service.get(f"/api/projects/{pid}/meshes/{j['result']['mesh_id']}/export/inp").content)
        validate, ccx = deck_checks(out, s)
        assert validate["status"] == "pass", validate
        if ccx["status"] != "skip":
            assert ccx["status"] in ("pass", "warn"), ccx
        # the selection on the bottom face is on the wrap, in the plane z = 0
        _, _, _, inp_parse = oracles()
        deck = inp_parse.parse(out / "mesh.inp")
        index = {int(n): i for i, n in enumerate(deck.node_ids)}
        z = np.abs(deck.coords[[index[int(n)] for n in deck.nsets["BOTTOM"]], 2])
        assert len(z) > 10 and np.median(z) < 1e-9 and z.max() < w["size"] and len(deck.surfaces["BOTTOM"]["faces"]) > 5
        # the recipe of the project records the wrap, with what it did
        recipe = service.get(f"/api/projects/{pid}/geometry/recipe").json()
        steps = [x for x in recipe["steps"] if x["kind"] == "wrap"]
        assert len(steps) == 1 and steps[0]["fineness"] == 0.25 and steps[0]["size"] is None
        numbers = steps[0]["outcome"]["numbers"]
        assert numbers["volume_delta_percent"] == pytest.approx(w["volume_delta_percent"]) and numbers["distance_max"] == pytest.approx(w["distance"]["max"])
        assert R.dump_recipe(R.parse_recipe(recipe)) == recipe
    finally:
        service.delete(f"/api/projects/{pid}")


def test_9_the_wrap_step_of_the_recipe():
    assert R.STEP_KINDS[-1] == "wrap" and R.RECIPE_VERSION == 1
    manual = R.wrap_step({"size_mode": "manual", "max_size": 2.5, "fineness": 0.5})
    auto = R.wrap_step({"size_mode": "auto", "fineness": 0.7}, {"banner": "WRAPPED GEOMETRY: ...", "volume": 99.0, "reference_volume": 100.0,
                                                                "volume_delta_percent": -1.0, "distance": {"max": 0.3, "mean": 0.01}, "tetrahedra": 1200,
                                                                "thin_walls": [{"label": 1}], "faces": {"not_on_wrap": [4, 5]}})
    assert (manual.size, manual.fineness, manual.outcome) == (2.5, None, None)
    assert (auto.size, auto.fineness) == (None, 0.7) and auto.outcome.status == "applied" and auto.outcome.engine == "mmg"
    assert auto.outcome.numbers == {"volume": 99.0, "reference_volume": 100.0, "volume_delta_percent": -1.0, "distance_max": 0.3,
                                    "distance_mean": 0.01, "tetrahedra": 1200.0, "thin_walls": 1.0, "faces_not_on_wrap": 2.0}
    doc = R.dump_recipe(R.PrepRecipe(units="mm", steps=[manual, auto.model_copy(update={"id": "wrap_2"})]))
    assert R.parse_recipe(json.dumps(doc)) == R.parse_recipe(doc) and R.dump_recipe(R.parse_recipe(doc)) == doc
    with pytest.raises(R.RecipeError, match="size"):
        R.parse_recipe({**doc, "steps": [{**doc["steps"][0], "size": -1.0}]})
    with pytest.raises(R.RecipeError, match="signature of a body"):
        R.parse_recipe({**doc, "steps": [{**doc["steps"][0], "bodies": [{"kind": "face", "size": 1.0, "centroid": [0, 0, 0]}]}]})
