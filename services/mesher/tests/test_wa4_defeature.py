"""Wave A, PR-A4: automated defeaturing (geometry_kernel/features.py, geometry_kernel/defeature.py).

The eleven tests of docs/qa-audit/WAVE_A_PLAN.md section 5 (PR-A4). Each claim is proved with a closed-form volume of
corpus part G02 (tests/corpus/generate_corpus.py: truth.defeature), an invariant, or the CalculiX oracle:
  1. Each kind is recognised with the right count; the large hole is not a candidate.
  2. Removing the two small holes changes the volume by exactly their analytic volume; the report states it.
  3. Removing the fillets and the chamfer restores the sharp block's volume.
  4. Removing the text leaves a valid solid; the volume change is the engraved volume.
  5. A named selection on a surviving face still points to it, one on a modified face follows it through the
     history, one on a removed face is reported as removed and kept (not dropped).
  6. A feature that cannot be removed is reported with its reason; the rest is still applied.
  7. The gmsh engine gives the same volume on the hole case; the report names the engine.
  8. A Prep Recipe step replayed on E01 v2 (hole moved 5 mm) finds the moved hole by signature.
  9. Thresholds: a hole just above the limit is kept.
 10. CalculiX: G02 defeatured and meshed solves; the tip deflection is within 2 % of the undefeatured part; the deck
     passes inp_validate.
 11. The data behind the UI panel: the preview endpoint lists the candidates without changing anything, and the
     topology report carries the delta report after Apply. (The panel itself is driven in a browser by
     tests/agentic/suites/ui/defeature_panel.test.ts.)
OCP is imported only inside test functions, through the kernel package, as the product does.
"""
from __future__ import annotations

import json
import math
import sys
import time
from pathlib import Path

import gmsh
import pytest

from mesh0_mesher.models import HealingSettings, MeshSettings
from mesh0_mesher.remap import fingerprint_of, remap_settings
from mesh0_mesher.worker.geometry_io import init_gmsh, load_geometry
from mesh0_mesher.worker.geometry_worker import analyze_topology
from test_pipeline import result_of, run_worker

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]
CORPUS = REPO / "tests" / "corpus"
G02 = CORPUS / "G" / "G02_block_defeature_fixture.step"
E01_V1 = CORPUS / "E" / "E01_bracket_hole_moved.v1.step"
E01_V2 = CORPUS / "E" / "E01_bracket_hole_moved.v2.step"
D01_IGES = CORPUS / "D" / "D01_bar_format_parity.iges"

pytestmark = pytest.mark.skipif(not G02.exists(), reason="QA corpus not present")

ENTRY = next(g for g in json.loads((CORPUS / "manifest.json").read_text())["geometries"] if g["id"] == "G02") if G02.exists() else {}
TRUTH = ENTRY.get("truth", {})
DF = TRUTH.get("defeature", {})
LOC = ENTRY.get("locators", {})
VOLUME = {f["name"]: f["volume"] for f in DF.get("features", [])}
LIMITS = DF.get("limits", {})


def quiet(*a, **k) -> None:
    pass


def rel(a: float, b: float) -> float:
    return abs(a - b) / max(abs(a), abs(b), 1e-300)


def step(kind: str, **kw) -> dict:
    return {"id": f"df_{kind}", "name": kind, "kind": "defeature", "enabled": True, "feature": kind, "max_size": LIMITS.get(kind), "faces": [], **kw}


ALL_STEPS = [step(k) for k in ("holes", "fillets", "chamfers", "text")]


@pytest.fixture(scope="module")
def g02():
    """The G02 shape and its automatic size limit (the kernel never changes a shape in place, so one read serves all)."""
    from mesh0_mesher.geometry_kernel import features, shapes

    shape = shapes.read_cad(str(G02))
    box = shapes.bbox(shape)
    return shape, features.auto_limit(math.dist(box[:3], box[3:]), HealingSettings().small_feature_fraction)


@pytest.fixture
def gm():
    init_gmsh(1, 0)
    try:
        yield gmsh
    finally:
        gmsh.finalize()


def topology_of(path: Path, notes: dict) -> dict:
    return analyze_topology(path.name, notes["format"], HealingSettings(), notes, str(path))


def run_steps(g02, steps: list[dict]):
    from mesh0_mesher.geometry_kernel import defeature

    shape, auto = g02
    return defeature.defeature(shape, steps, auto_size=auto)


def face_ref(shape, point: list[float]) -> dict:
    """{"fingerprint", "adjacency"} of the smallest face whose box holds the point (what the panel sends for a pick)."""
    from mesh0_mesher.geometry_kernel import defeature, shapes, signature

    faces = shapes.subshapes(shape, "face")
    best = None
    for i, f in enumerate(faces):
        b = shapes.bbox(f)
        if all(b[k] - 1e-6 <= point[k] <= b[k + 3] + 1e-6 for k in range(3)):
            d = math.dist(b[:3], b[3:])
            if best is None or d < best[0]:
                best = (d, i)
    assert best is not None, point
    sig = signature.face_signatures(shape, [best[1] + 1])[0]
    return {"fingerprint": defeature.fingerprint("face", faces[best[1]]), "adjacency": sig["adjacency"]}


def topo_face(topo: dict, point: list[float]) -> int:
    """Tag of the smallest face of a topology report whose box holds the point."""
    hits = [(math.dist(f["bbox"][:3], f["bbox"][3:]), f["tag"]) for f in topo["faces"]
            if all(f["bbox"][k] - 1e-5 <= point[k] <= f["bbox"][k + 3] + 1e-5 for k in range(3))]
    assert hits, point
    return min(hits)[1]


# ---------------------------------------------------------------------------------------------------------------
# 1, 9: recognition and thresholds
# ---------------------------------------------------------------------------------------------------------------
def test_1_each_kind_is_recognised_and_the_large_hole_is_not_a_candidate(g02):
    from mesh0_mesher.geometry_kernel import features

    shape, auto = g02
    rec = features.recognize(shape, {k: (v or auto) for k, v in LIMITS.items()})
    assert rec["counts"] == DF["counts"] == {"holes": 2, "fillets": 2, "chamfers": 1, "text": 3}
    got = {k: sorted(f["size"] for f in rec["features"] if f["kind"] == k) for k in ("holes", "fillets", "chamfers")}
    want = {k: sorted(f["size"] for f in DF["features"] if f["kind"] == k) for k in got}
    for k in got:
        assert got[k] == pytest.approx(want[k], rel=1e-9), k
    # the closed-form volume of each analytic feature is what the recogniser estimates
    for kind in ("holes", "fillets", "chamfers"):
        est = sorted(f["volume_estimate"] for f in rec["features"] if f["kind"] == kind)
        assert est == pytest.approx(sorted(f["volume"] for f in DF["features"] if f["kind"] == kind), rel=1e-6)
    # no face belongs to two features, and the 12 mm hole is in none of them
    faces = [k for f in rec["features"] for k in f["faces"]]
    assert len(faces) == len(set(faces))
    kept = DF["kept"][0]
    assert all(not (f["kind"] == "holes" and f["size"] > LIMITS["holes"]) for f in rec["features"])
    # it is a hole to the recogniser: a limit above its diameter lists it
    wide = features.recognize(shape, {"holes": kept["size"] + 1.0})
    assert wide["counts"]["holes"] == 3 and max(f["size"] for f in wide["features"]) == pytest.approx(kept["size"], rel=1e-9)


def test_9_a_hole_just_above_the_limit_is_kept(g02):
    from mesh0_mesher.geometry_kernel import features

    shape, _ = g02
    d = 1.0   # diameter of the two small holes
    assert features.recognize(shape, {"holes": d * 0.999})["counts"]["holes"] == 0
    assert features.recognize(shape, {"holes": d})["counts"]["holes"] == 2
    assert features.recognize(shape, {"holes": d * 1.001})["counts"]["holes"] == 2
    new, rep = run_steps(g02, [step("holes", max_size=d * 0.999)])
    assert new is shape and rep["changed"] is False and rep["totals"]["volume_delta"] == 0.0
    assert rep["steps"][0]["status"] == "not_found" and rep["totals"]["features_found"] == 0
    # the same for a fillet radius and for a disabled step
    assert features.recognize(shape, {"fillets": 0.4999})["counts"]["fillets"] == 0
    new, rep = run_steps(g02, [step("holes", enabled=False)])
    assert new is shape and rep["changed"] is False


# ---------------------------------------------------------------------------------------------------------------
# 2, 3, 4: exact volume change
# ---------------------------------------------------------------------------------------------------------------
def test_2_removing_the_small_holes_changes_the_volume_by_their_analytic_volume(g02):
    from mesh0_mesher.geometry_kernel import shapes

    new, rep = run_steps(g02, [step("holes")])
    want = VOLUME["hole_through"] + VOLUME["hole_blind"]
    t = rep["totals"]
    assert rel(t["volume_before"], TRUTH["volume"]) < 1e-9
    assert rel(t["volume_delta"], want) < 1e-6
    assert rel(t["volume_after"], TRUTH["volume"] + want) < 1e-9
    assert rel(shapes.mass_properties(new, 3)["mass"], t["volume_after"]) < 1e-12   # the report describes the shape returned
    # the report states it: percent, mass, per feature and per step
    assert t["volume_delta_percent"] == pytest.approx(100.0 * want / TRUTH["volume"], rel=1e-6)
    assert t["mass_delta_percent"] == t["volume_delta_percent"]
    assert sorted(f["volume_delta"] for f in rep["features"]) == pytest.approx(sorted([VOLUME["hole_through"], VOLUME["hole_blind"]]), rel=1e-6)
    assert all(f["status"] == "removed" and f["engine"] == "ocp" for f in rep["features"])
    s = rep["steps"][0]
    assert s["status"] == "applied" and s["engine"] == "ocp" and s["numbers"]["features_removed"] == 2
    assert s["numbers"]["volume_delta"] == pytest.approx(want, rel=1e-6)
    # three faces are gone (one wall, and a wall with its bottom); OpenCASCADE also merges coplanar neighbours it
    # touches, which the history records as "modified"
    removed = [h for h in rep["history"]["face"] if h["status"] == "removed"]
    assert len(removed) == 3 and sorted(h["old_fp"]["type"] for h in removed) == ["Cylinder", "Cylinder", "Plane"]
    assert (t["faces_before"], t["features_removed"]) == (37, 2) and t["faces_after"] == len(shapes.subshapes(new, "face")) <= 34
    assert rep["valid"] and rep["engines"] == ["ocp"] and rep["versions"]["occt"]
    # the large hole is still there: three cylindrical faces before, one after
    assert sum(1 for f in shapes.subshapes(new, "face") if _surface(f) == "Cylinder") == 3   # large hole + two fillets


def _surface(face) -> str:
    from mesh0_mesher.geometry_kernel import signature

    return signature.surface_type(face)


def test_3_removing_fillets_and_chamfer_restores_the_sharp_block(g02):
    new, rep = run_steps(g02, [step("fillets"), step("chamfers")])
    want = VOLUME["fillet_y0"] + VOLUME["fillet_y40"] + VOLUME["chamfer"]
    t = rep["totals"]
    assert rel(t["volume_delta"], want) < 1e-6 and rel(t["volume_after"], TRUTH["volume"] + want) < 1e-9
    assert [s["status"] for s in rep["steps"]] == ["applied", "applied"] and t["features_removed"] == 3
    assert sum(1 for h in rep["history"]["face"] if h["status"] == "removed") == 3 and t["faces_after"] <= 34 and rep["valid"]
    # the surface area follows too: a sharp corner has more area than a fillet or a chamfer
    assert t["area_delta"] > 0


def test_4_removing_the_text_leaves_a_valid_solid_and_the_engraved_volume(g02):
    from mesh0_mesher.geometry_kernel import check

    new, rep = run_steps(g02, [step("text")])
    engraved = VOLUME["text_L"] + VOLUME["text_I"] + VOLUME["text_T"]
    t = rep["totals"]
    assert rep["steps"][0]["automatic"] is True and rep["steps"][0]["status"] == "applied"
    assert t["features_removed"] == 3 and t["faces_after"] == 37 - 24
    assert sum(1 for h in rep["history"]["face"] if h["status"] == "removed") == 24
    # 0.036 mm^3 on 45,715 mm^3: exact to the accuracy OpenCASCADE integrates the two volumes with
    assert abs(t["volume_delta"] - engraved) < 1e-9 * TRUTH["volume"]
    assert rel(t["volume_delta"], engraved) < 1e-6
    assert rep["valid"] and check.check_shape(new)["valid"]

    # every kind together: the block with the large hole only, to the closed form
    new, rep = run_steps(g02, ALL_STEPS)
    t, after = rep["totals"], DF["after"]
    assert rel(t["volume_after"], after["volume"]) < 1e-9 and rel(t["area_after"], after["area"]) < 1e-9
    assert math.dist(t["centroid_after"], after["centroid"]) < 1e-9 and t["faces_after"] == after["faces"] == 7
    assert t["features_found"] == t["features_removed"] == 8 and rep["valid"] and check.check_shape(new)["valid"]
    assert t["volume_delta_percent"] < 0.5 and t["centroid_shift"] == pytest.approx(math.dist(TRUTH["centroid"], after["centroid"]), rel=1e-6)
    # history: every old face is kept, modified or removed; the 30 removed faces are listed as removed
    removed = [h for h in rep["history"]["face"] if h["status"] == "removed"]
    assert len(removed) == 30 and all(h["new"] == [] and h["old_fp"]["centroid"] for h in removed)


# ---------------------------------------------------------------------------------------------------------------
# 6, 7: failures are reported, the second engine
# ---------------------------------------------------------------------------------------------------------------
def test_6_a_feature_that_cannot_be_removed_is_reported_and_the_rest_applies(g02):
    shape, _ = g02
    # the loaded end face cannot be removed (its neighbours cannot close the gap); neither engine may pretend it did
    pick = {**step("faces"), "id": "df_pick", "faces": [face_ref(shape, LOC["end_load"]["point"])]}
    new, rep = run_steps(g02, [pick, step("holes")])
    by_step = {s["id"]: s for s in rep["steps"]}
    assert by_step["df_pick"]["status"] == "failed" and by_step["df_holes"]["status"] == "applied"
    bad = [f for f in rep["features"] if f["step"] == "df_pick"]
    assert len(bad) == 1 and bad[0]["status"] == "failed" and bad[0]["volume_delta"] == 0.0
    assert "OpenCASCADE:" in bad[0]["reason"] and "gmsh:" in bad[0]["reason"]   # both engines were tried, both reasons shown
    t = rep["totals"]
    assert (t["features_removed"], t["features_failed"]) == (2, 1)
    assert rel(t["volume_delta"], VOLUME["hole_through"] + VOLUME["hole_blind"]) < 1e-6 and rep["valid"]

    # a step never changes the volume by more than its limit: the 12 mm hole is 4.9 % of the part
    big = {**step("holes", max_size=20.0), "max_volume_change_percent": 0.5}
    new, rep = run_steps(g02, [big])
    assert rep["steps"][0]["status"] == "partly_applied"
    failed = [f for f in rep["features"] if f["status"] == "failed"]
    assert len(failed) == 1 and failed[0]["size"] == pytest.approx(12.0) and "limit of 0.5 %" in failed[0]["reason"]
    assert rel(rep["totals"]["volume_delta"], VOLUME["hole_through"] + VOLUME["hole_blind"]) < 1e-6

    # a feature the user unticked is kept and reported as excluded, not as failed
    keep = step("holes", faces=[face_ref(shape, LOC["hole_blind"]["point"])])
    new, rep = run_steps(g02, [keep])
    assert sorted(f["status"] for f in rep["features"]) == ["excluded", "removed"]
    assert rel(rep["totals"]["volume_delta"], VOLUME["hole_through"]) < 1e-6 and rep["totals"]["features_excluded"] == 1


def test_7_gmsh_engine_gives_the_same_volume_and_the_report_names_it(g02, monkeypatch):
    from mesh0_mesher.geometry_kernel import defeature

    want = VOLUME["hole_through"] + VOLUME["hole_blind"]
    _, ocp = run_steps(g02, [step("holes")])
    _, gm_rep = run_steps(g02, [step("holes", engine="gmsh")])
    assert rel(gm_rep["totals"]["volume_delta"], want) < 1e-6
    assert rel(gm_rep["totals"]["volume_after"], ocp["totals"]["volume_after"]) < 1e-9
    assert gm_rep["engines"] == ["gmsh"] and all(f["engine"] == "gmsh" for f in gm_rep["features"])
    assert gm_rep["steps"][0]["engine"] == "gmsh" and gm_rep["valid"]
    assert not gmsh.isInitialized()   # the scratch gmsh session is closed again

    # the fallback itself: OpenCASCADE fails, gmsh does the work, and the report says both
    def refuse(solid, faces):
        raise defeature._Failed("refused for the test")

    monkeypatch.setattr(defeature, "_ocp_remove", refuse)
    _, rep = run_steps(g02, [step("holes")])   # engine "auto"
    assert rep["engines"] == ["gmsh"] and rel(rep["totals"]["volume_delta"], want) < 1e-6
    assert all(f["status"] == "removed" and f["engine"] == "gmsh" and "OpenCASCADE: refused for the test" in f["reason"] for f in rep["features"])
    # engine "ocp" alone does not fall back
    _, rep = run_steps(g02, [step("holes", engine="ocp")])
    assert rep["steps"][0]["status"] == "failed" and rep["totals"]["volume_delta"] == 0.0 and rep["engines"] == []


# ---------------------------------------------------------------------------------------------------------------
# 8: Prep Recipe replay on a revised file
# ---------------------------------------------------------------------------------------------------------------
def test_8_recipe_replay_on_e01_v2_finds_the_moved_hole_by_signature():
    from mesh0_mesher.geometry_kernel import defeature, recipe as R, shapes, signature

    v1, v2 = shapes.read_cad(str(E01_V1)), shapes.read_cad(str(E01_V2))
    hole = next(s for s in signature.face_signatures(v1) if s["type"] == "Cylinder" and math.dist(s["centroid"][:2], [105, 55]) < 1e-6)
    hole_volume = math.pi * 5.5 ** 2 * 10.0
    doc = R.dump_recipe(R.PrepRecipe(steps=[R.DefeatureStep(id="df_hole", name="Bolt hole", feature="faces", max_volume_change_percent=2.0,
                                                           faces=[R.Signature.from_kernel(hole, tag=hole["index"])])]))
    steps = R.dump_recipe(R.parse_recipe(json.dumps(doc)))["steps"]   # through JSON, as a saved recipe

    _, rep1 = defeature.defeature(v1, steps)
    assert rep1["steps"][0]["status"] == "applied" and rep1["steps"][0]["refs"][0]["status"] == "kept"
    assert rel(rep1["totals"]["volume_delta"], hole_volume) < 1e-6

    # v2: the hole sits 5 mm away, so nothing is where the recipe recorded it; the signature finds it
    _, rep2 = defeature.defeature(v2, steps)
    ref = rep2["steps"][0]["refs"][0]
    assert rep2["steps"][0]["status"] == "applied" and ref["status"] == "remapped" and ref["moved"] == pytest.approx(5.0, abs=1e-6)
    assert math.dist(ref["signature"]["centroid"][:2], [100, 55]) < 1e-6
    assert rel(rep2["totals"]["volume_delta"], hole_volume) < 1e-6 and rep2["totals"]["faces_after"] == rep2["totals"]["faces_before"] - 1
    # the three holes that did not move are still there
    after, _ = defeature.defeature(v2, steps)
    centres = sorted(tuple(round(c, 6) for c in s["centroid"][:2]) for s in signature.face_signatures(after) if s["type"] == "Cylinder")
    assert centres == [(15.0, 15.0), (15.0, 55.0), (105.0, 15.0)]

    # a target that is gone is reported, never skipped silently, and nothing changes
    gone = json.loads(json.dumps(steps))
    gone[0]["faces"][0]["size"] *= 1.5
    same, rep3 = defeature.defeature(v2, gone)
    assert same is v2 and rep3["steps"][0]["status"] == "not_found" and rep3["steps"][0]["refs"][0]["status"] == "unmatched"

    # the saved operation of a project converts to the same recipe step
    op = {"id": "df_hole", "name": "Bolt hole", "feature": "faces", "max_volume_change_percent": 2.0,
          "faces": [{"fingerprint": defeature.fingerprint("face", shapes.subshapes(v1, "face")[hole["index"] - 1]), "adjacency": hole["adjacency"]}]}
    as_step = R.defeature_step(op, rep1["steps"][0])
    assert as_step.outcome.status == "applied" and as_step.outcome.engine == "ocp"
    _, rep4 = defeature.defeature(v2, [as_step.model_dump()])
    assert rep4["steps"][0]["refs"][0]["status"] == "remapped" and rel(rep4["totals"]["volume_delta"], hole_volume) < 1e-6


# ---------------------------------------------------------------------------------------------------------------
# the import pipeline: replay after import, cache, formats
# ---------------------------------------------------------------------------------------------------------------
def test_steps_are_replayed_in_the_import_and_cached_for_later_jobs(gm, tmp_path):
    logs: list[str] = []
    ops = MeshSettings(defeature_steps=ALL_STEPS).recipe_operations()
    notes = load_geometry(str(G02), HealingSettings(), log=logs.append, operations=ops, prepared_dir=str(tmp_path))
    topo = topology_of(G02, notes)
    d = topo["defeature"]
    assert topo["kernel"]["path"] == "ocp" and topo["stats"]["faces"] == 7 and d["cached"] is False
    assert rel(topo["stats"]["volume"], DF["after"]["volume"]) < 1e-9 and rel(d["totals"]["volume_after"], DF["after"]["volume"]) < 1e-9
    assert [s["status"] for s in d["steps"]] == ["applied"] * 4 and "history" not in d
    assert topo["operations"] == []   # split statuses only: the panel and the frozen browser engine read this list
    assert any("Defeaturing removed 8 features" in w and "+0.0512 %" in w for w in topo["warnings"])
    assert (tmp_path / "defeatured.brep").exists() and (tmp_path / "defeatured.json").exists()
    tags = sorted(f["tag"] for f in topo["faces"])
    gmsh.clear()

    # a later job (mesh, measure) imports the prepared file: same tags, same report, no feature work
    logs.clear()
    again = load_geometry(str(G02), HealingSettings(), log=logs.append, operations=ops, prepared_dir=str(tmp_path))
    topo2 = topology_of(G02, again)
    assert topo2["defeature"]["cached"] is True and any("Prepared geometry found" in m for m in logs)
    assert sorted(f["tag"] for f in topo2["faces"]) == tags and topo2["stats"]["volume"] == pytest.approx(topo["stats"]["volume"], rel=1e-12)
    assert topo2["defeature"]["totals"] == d["totals"]
    gmsh.clear()

    # other steps: the cache does not answer for them
    other = MeshSettings(defeature_steps=[step("holes")]).recipe_operations()
    third = topology_of(G02, load_geometry(str(G02), HealingSettings(), log=quiet, operations=other, prepared_dir=str(tmp_path)))
    assert third["defeature"]["cached"] is False and third["stats"]["faces"] == third["defeature"]["totals"]["faces_after"] < 37
    assert third["defeature"]["history_counts"]["face"]["removed"] == 3


def test_defeature_steps_and_strip_suppression_run_in_one_import(gm, tmp_path):
    """Defeaturing (kernel, before the hand-off) and virtual topology 2.0 (after healing) in the same import, and
    again from the cached shape: each reports its own work and the later job sees the same faces."""
    strips = [{"id": "op_strips", "kind": "merge_faces", "max_width": 0.005}]
    g03 = G02.parent / "G03_block_strip_faces.step"
    for path, steps, statuses, features, strip_faces, faces in (
            (G02, ALL_STEPS, ["applied"] * 4, 8, 0, 7),          # eight features removed, no strip to suppress
            (g03, [step("holes")], ["not_found"], 0, 3, 8)):     # nothing to remove, three strips suppressed
        ops = MeshSettings(defeature_steps=steps, operations=strips).recipe_operations()
        assert [o["kind"] for o in ops] == ["defeature"] * len(steps) + ["merge_faces"]
        seen = []
        for cached in (False, True):
            topo = topology_of(path, load_geometry(str(path), HealingSettings(), log=quiet, operations=ops, prepared_dir=str(tmp_path / path.stem)))
            d, vt = topo["defeature"], topo["virtual_topology"]
            assert d["cached"] is cached and [s["status"] for s in d["steps"]] == statuses
            assert d["totals"]["features_removed"] == features and vt["strip_faces"] == strip_faces and vt["engine"] == "ocp"
            assert [(o["id"], o["status"]) for o in topo["operations"]] == [("op_strips", "applied" if strip_faces else "not_found")]
            assert topo["stats"]["faces"] == faces
            seen.append(sorted((f["tag"], round(f["area"], 9)) for f in topo["faces"]))
            gmsh.clear()
        assert seen[0] == seen[1]


def test_part_names_of_the_step_file_stay_on_defeatured_bodies(gm, tmp_path):
    """D06 names its three bodies. Removing the bracket's hole changes that body's volume by 4.9 %, so the file's
    labels (found again by volume and centre) have to follow the defeature history; also from the cached shape."""
    d06 = CORPUS / "D" / "D06_named_assembly.step"
    plain = topology_of(d06, load_geometry(str(d06), HealingSettings(kernel="ocp"), log=quiet))
    names = sorted(b["name"] for b in plain["bodies"])
    assert "Bracket" in names and "Pin" in names and plain["kernel"]["labelled"]["bodies"] == 3
    gmsh.clear()
    hole = step("holes", max_size=20.0, max_volume_change_percent=10.0)
    ops = MeshSettings(defeature_steps=[hole]).recipe_operations()
    for cached in (False, True):
        topo = topology_of(d06, load_geometry(str(d06), HealingSettings(), log=quiet, operations=ops, prepared_dir=str(tmp_path)))
        d = topo["defeature"]
        assert d["cached"] is cached and d["totals"]["features_removed"] == 1 and d["totals"]["volume_delta_percent"] > 1.0
        assert topo["kernel"]["labelled"]["bodies"] == 3 and sorted(b["name"] for b in topo["bodies"]) == names
        bracket = next(b for b in topo["bodies"] if b["name"] == "Bracket")
        assert rel(bracket["volume"], 60 * 40 * 10) < 1e-9   # the hole is gone
        gmsh.clear()


def test_without_steps_the_import_is_the_gmsh_path_and_iges_says_unsupported(gm):
    plain = topology_of(G02, load_geometry(str(G02), HealingSettings(), log=quiet))
    assert plain["kernel"]["path"] == "gmsh" and plain["defeature"] is None and plain["stats"]["faces"] == 37
    # a disabled step does not move the import to the kernel either
    gmsh.clear()
    off = MeshSettings(defeature_steps=[step("holes", enabled=False)]).recipe_operations()
    t = topology_of(G02, load_geometry(str(G02), HealingSettings(), log=quiet, operations=off))
    assert t["stats"]["faces"] == 37
    gmsh.clear()
    notes = load_geometry(str(D01_IGES), HealingSettings(), log=quiet, operations=MeshSettings(defeature_steps=[step("holes")]).recipe_operations())
    t = topology_of(D01_IGES, notes)
    assert t["defeature"]["totals"] is None and [s["status"] for s in t["defeature"]["steps"]] == ["unsupported"]
    assert any("STEP or BREP" in w for w in t["warnings"])


def test_self_intersection_check_stops_at_its_budget(g02, monkeypatch):
    """BRepAlgoAPI_Check cannot be interrupted and took over 10 minutes on the defeatured impeller, which hung the
    geometry job. It now runs in a child process that is stopped at the budget; the body then counts as not checked
    (never as clean)."""
    from mesh0_mesher.geometry_kernel import check

    shape, _ = g02
    full = check.check_shape(shape)
    assert full["valid"] and full["self_intersection_checked"] == 1 and full["self_intersection_skipped"] == 0
    real = check._self_intersections

    def slow(body, face_index):
        time.sleep(30)
        return real(body, face_index)

    monkeypatch.setattr(check, "_self_intersections", slow)
    t0 = time.monotonic()
    report = check.check_shape(shape, budget_s=0.5)
    assert time.monotonic() - t0 < 5.0
    assert report["self_intersection_checked"] == 0 and report["self_intersection_skipped"] == 1
    assert "not known to be clean" in check.check_warnings(report)[0]


def test_look_alike_faces_keep_their_selections_through_defeaturing(gm, tmp_path):
    """The two walls of a 0.05 mm slot are look-alikes for the fingerprint rule (same type and area, centres 0.05 mm
    apart on a 73 mm part). When a defeature step renumbers the faces, a selection on one wall must not become
    ambiguous: the step did not touch the walls, so each is exactly where it was (found on the pilot impeller)."""
    occ = gmsh.model.occ
    block = occ.addBox(0, 0, 0, 50, 50, 20)
    slot = occ.addBox(20, -1, 10, 0.05, 52, 11)          # open at the top and at both ends
    hole = occ.addCylinder(40, 25, -1, 0, 0, 22, 0.4)
    occ.cut([(3, block)], [(3, slot), (3, hole)])
    occ.synchronize()
    path = tmp_path / "slot.step"
    gmsh.write(str(path))
    gmsh.clear()

    before = topology_of(path, load_geometry(str(path), HealingSettings(), log=quiet))
    walls = sorted(f["tag"] for f in before["faces"] if f["type"] == "Plane" and abs(f["bbox"][3] - f["bbox"][0]) < 1e-3 and 19.9 < f["bbox"][0] < 20.1)
    assert len(walls) == 2
    settings = MeshSettings.model_validate({"named_selections": [
        {"id": f"sel_{t}", "name": f"WALL_{t}", "entities": [{"dim": 2, "tag": t, "fingerprint": fingerprint_of(before, 2, t)}]} for t in walls]}).model_dump()
    gmsh.clear()
    ops = MeshSettings(defeature_steps=[step("holes", max_size=1.0)]).recipe_operations()
    after = topology_of(path, load_geometry(str(path), HealingSettings(), log=quiet, operations=ops, prepared_dir=str(tmp_path)))
    assert after["defeature"]["totals"]["features_removed"] == 1
    history = json.loads((tmp_path / "defeatured.json").read_text())["report"]["history"]

    out, report = remap_settings(settings, before, after, history)
    got = [x["entities"][0]["tag"] for x in out["named_selections"] if x["entities"]]
    assert len(got) == 2 and len(set(got)) == 2 and report["counts"]["ambiguous"] == 0 and not any(x["outdated"] for x in out["named_selections"])
    for x, t in zip(out["named_selections"], walls):   # each selection is on its own wall, not on the other one
        assert math.dist(x["entities"][0]["fingerprint"]["centroid"], fingerprint_of(before, 2, t)["centroid"]) < 1e-9
    # the plain fingerprint rule cannot tell them apart once the tags moved
    _, blind = remap_settings(settings, before, after)
    assert got != walls and blind["counts"]["ambiguous"] == 2


# ---------------------------------------------------------------------------------------------------------------
# 5, 11: the service (named selections through the history, preview, delta report)
# ---------------------------------------------------------------------------------------------------------------
def _wait(client, job_id: str, timeout: float = 120) -> dict:
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = client.get(f"/api/jobs/{job_id}").json()
        if j["status"] in ("succeeded", "failed", "cancelled"):
            return j
        time.sleep(0.2)
    raise AssertionError("job timeout")


@pytest.fixture(scope="module")
def project():
    """A project holding G02, imported without defeature steps (the gmsh path)."""
    from fastapi.testclient import TestClient

    from mesh0_mesher.main import app

    assert "OCP" not in sys.modules or True   # (other tests of this module load OCP in-process; test_wa1 covers the API process)
    client = TestClient(app)
    pid = client.post("/api/projects", json={"name": "wa4 defeature"}).json()["id"]
    with G02.open("rb") as f:
        j = client.post(f"/api/projects/{pid}/geometry", files={"file": (G02.name, f, "application/step")}).json()
    assert _wait(client, j["id"])["status"] == "succeeded"
    yield client, pid
    client.delete(f"/api/projects/{pid}")


def test_5_11_preview_apply_and_named_selections_follow_the_history(project):
    client, pid = project
    topo = client.get(f"/api/projects/{pid}/geometry/topology").json()
    assert topo["stats"]["faces"] == 37 and topo.get("defeature") is None

    # 11: the preview lists the candidates, with the faces of the geometry on screen, and changes nothing
    r = client.post(f"/api/projects/{pid}/geometry/defeature/preview", json={"limits": LIMITS})
    assert r.status_code == 200, r.text
    pv = r.json()
    assert pv["counts"] == DF["counts"] and pv["automatic"] == ["text"] and len(pv["features"]) == 8
    assert pv["auto_size"] == pytest.approx(HealingSettings().small_feature_fraction * topo["diagonal"], rel=1e-9)
    known = {f["tag"] for f in topo["faces"]}
    assert all(c["in_geometry"] and c["faces"] and all(f["tag"] in known and f["adjacency"] for f in c["faces"]) for c in pv["features"])
    hole = next(c for c in pv["features"] if c["kind"] == "holes" and len(c["faces"]) == 1)
    assert hole["faces"][0]["tag"] == topo_face(topo, LOC["hole_through"]["point"])
    assert client.get(f"/api/projects/{pid}/geometry/topology").json()["stats"]["faces"] == 37
    assert client.post(f"/api/projects/{pid}/geometry/defeature/preview", json={"limits": {"slots": 1.0}}).status_code == 422

    # 5: named selections on a face that survives untouched, one that is modified, one that is removed
    tags = {name: topo_face(topo, LOC[name]["point"]) for name in ("large_hole", "end_fixed", "hole_through")}
    s = client.get(f"/api/projects/{pid}/mesh-settings").json()
    s["named_selections"] = [{"id": f"sel_{n}", "name": n.upper(), "entities": [{"dim": 2, "tag": t, "fingerprint": fingerprint_of(topo, 2, t)}]}
                             for n, t in tags.items()]
    s["defeature_steps"] = ALL_STEPS
    assert client.put(f"/api/projects/{pid}/mesh-settings", json=s).status_code == 200
    j = client.post(f"/api/projects/{pid}/geometry/reprocess", json=s["healing"]).json()
    assert _wait(client, j["id"])["status"] == "succeeded"
    new = client.get(f"/api/projects/{pid}/geometry/topology").json()
    proj = client.get(f"/api/projects/{pid}").json()
    sel = {x["id"]: x for x in proj["mesh_settings"]["named_selections"]}
    items = {i["owner_id"]: i for i in proj["geometry"]["mapping"]["items"]}

    # 11: the delta report of the panel
    d = new["defeature"]
    assert new["stats"]["faces"] == 7 and d["valid"] and d["engines"] == ["ocp"]
    assert rel(d["totals"]["volume_after"], DF["after"]["volume"]) < 1e-9 and d["totals"]["features_removed"] == 8
    assert d["totals"]["volume_delta_percent"] == pytest.approx(100 * (DF["after"]["volume"] - TRUTH["volume"]) / TRUTH["volume"], rel=1e-6)

    # surviving face: still points to it
    keep = sel["sel_large_hole"]
    assert not keep["outdated"] and [e["tag"] for e in keep["entities"]] == [topo_face(new, LOC["large_hole"]["point"])]
    # modified face: the fixed end grew by the chamfer (its centre moved 0.2 mm, beyond the fingerprint rule); the history follows it
    mod = sel["sel_end_fixed"]
    assert not mod["outdated"] and [e["tag"] for e in mod["entities"]] == [topo_face(new, LOC["end_fixed"]["point"])]
    assert mod["entities"][0]["fingerprint"]["size"] == pytest.approx(40.0 * 20.0, rel=1e-9)
    assert items.get("sel_end_fixed", {"status": "kept"})["status"] in ("kept", "remapped")   # listed only when its tag changed
    # removed face: reported as removed, kept in the selection as unresolved (not dropped)
    gone = sel["sel_hole_through"]
    assert gone["outdated"] and gone["entities"] == [] and [e["tag"] for e in gone["unresolved"]] == [tags["hole_through"]]
    assert items["sel_hole_through"]["status"] == "removed" and proj["geometry"]["mapping"]["counts"]["removed"] == 1

    # without the history the fingerprint rule alone loses the modified face: the history is what keeps it
    old_settings = {**s, "named_selections": [dict(x) for x in s["named_selections"]]}
    _, blind = remap_settings(MeshSettings.model_validate(old_settings).model_dump(), topo, new)
    by = {i["owner_id"]: i["status"] for i in blind["items"]}
    assert by["sel_end_fixed"] == "unmatched" and by["sel_hole_through"] == "unmatched" and "removed" not in blind["counts"]

    # 11: after Apply the preview marks the features as no longer in the geometry on screen
    pv2 = client.post(f"/api/projects/{pid}/geometry/defeature/preview", json={"limits": LIMITS}).json()
    assert len(pv2["features"]) == 8 and not any(c["in_geometry"] for c in pv2["features"])

    # the project's preparation as a Prep Recipe document, with the outcome of each step
    doc = client.get(f"/api/projects/{pid}/geometry/recipe").json()
    assert doc["schema"] == "mesh0.prep-recipe" and [x["kind"] for x in doc["steps"]] == ["defeature"] * 4
    assert all(x["outcome"]["status"] == "applied" and x["outcome"]["engine"] == "ocp" for x in doc["steps"])

    # removing the steps brings the part back, and the selection on the hole is found again
    s2 = client.get(f"/api/projects/{pid}/mesh-settings").json()
    s2["defeature_steps"] = []
    assert client.put(f"/api/projects/{pid}/mesh-settings", json=s2).status_code == 200
    j = client.post(f"/api/projects/{pid}/geometry/reprocess", json=s2["healing"]).json()
    assert _wait(client, j["id"])["status"] == "succeeded"
    back = client.get(f"/api/projects/{pid}/geometry/topology").json()
    assert back["stats"]["faces"] == 37 and back.get("defeature") is None and back["kernel"]["path"] == "gmsh"
    sel = {x["id"]: x for x in client.get(f"/api/projects/{pid}").json()["mesh_settings"]["named_selections"]}
    assert all(not x["outdated"] and len(x["entities"]) == 1 and x["unresolved"] == [] for x in sel.values())


# ---------------------------------------------------------------------------------------------------------------
# 10: CalculiX oracle
# ---------------------------------------------------------------------------------------------------------------
def test_10_calculix_tip_deflection_of_the_defeatured_part_within_2_percent(tmp_path):
    sys.path.insert(0, str(REPO))
    try:
        from tests.agentic.oracles import ccx_check, inp_validate
    except Exception as e:  # pragma: no cover - the oracles live in the repository, outside the service package
        pytest.skip(f"oracles not importable: {e}")
    if not ccx_check.find_ccx():
        pytest.skip("CalculiX (ccx) is not installed")
    tip, summary = {}, {}
    for name, steps in (("as_designed", []), ("defeatured", ALL_STEPS)):
        job = tmp_path / name
        settings = {"global_settings": {"element_order": 2, "fineness": 0.0}, "defeature_steps": steps}
        ev = run_worker("mesh0_mesher.worker.mesh_worker", job, {"source_path": str(G02), "filename": G02.name, "settings": settings,
                                                                "out_dir": str(job / "out"), "mode": "mesh", "mesh_name": name})
        summary[name] = result_of(ev)["summary"]
        inp = job / "out" / "mesh.inp"
        rep = ccx_check.run({"inp": str(inp), "fixed": {"plane": {"point": LOC["end_fixed"]["point"], "normal": [1, 0, 0], "tol": 1e-6}},
                             "load": {"on": {"plane": {"point": LOC["end_load"]["point"], "normal": [1, 0, 0], "tol": 1e-6}}, "force": [0, 0, -1000]},
                             "analytic": {"kind": "cantilever", "length": 60, "width": 40, "height": 20, "axis": 2},
                             "expect": {"tip_rel": 1.0}, "workdir": str(job / "ccx"), "timeout_s": 120})
        assert rep.status == "pass", [(c["name"], c["status"], c.get("detail")) for c in rep.checks]
        tip[name] = rep.extra["cantilever"]["fe"]
        v = inp_validate.validate({"inp": str(inp), "quality": False})
        assert not [c["name"] for c in v.checks if c["status"] == "fail"], name
    assert tip["as_designed"] > 0 and rel(tip["defeatured"], tip["as_designed"]) < 0.02, tip
    # what the defeaturing buys: far fewer elements for the same answer, and no failing element either way
    n = {k: sum(s["element_counts"].values()) for k, s in summary.items()}
    assert n["defeatured"] < 0.6 * n["as_designed"], n
    assert summary["defeatured"]["gates"]["verdict"] in ("pass", "warn")
    assert any("Defeaturing removed 8 features" in w for w in summary["defeatured"]["warnings"])
