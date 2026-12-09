"""Wave D, PR-D4: mixed models. Bodies set to "Shell" are meshed on their mid-surfaces beside the bodies that stay
solids, in one deck; where a shell touched another body the deck gets a *TIE with the shell as the slave (its edge
faces S3 to S6 on a solid face, its side S1 / S2 on a solid face, its edge on another shell's side). Two shells face
on face or edge to edge are not tied, and the job says why. In an instanced import a shape set to "Shell" on every
body is meshed once and copied. A failed volume mesh of thin bodies offers shells, not the wrap (finding C8-6).

  1. J06 (a 3 mm plate welded to a frame, a boss on it) with the plate a shell: C3D10 + S8R, two ties (edge on the
     frame, side under the boss), CalculiX solves it, every tie is continuous (the tie oracle of ccx_check), and the
     probes and gauges are within 2 % of the all-solid reference (structured C3D20R, converged within 0.5 %:
     fixtures/wd4_mixed_reference.json, written by bench_wave_d.py shell --only J06 --write-mixed-reference). The
     pilot's quick CalculiX check solves the mixed deck. The estimate counts the shell elements with the solids.
  2. C04 (a base and two blocks in one conformal assembly) with the base set to "Shell": the base is too thick for a
     shell, so it stays a solid with the reason, and the deck is bit for bit the deck without the choice.
  3. A plate placed four times (an instanced assembly) set to "Shell": meshed once, three copies; every copy's nodes
     are the meshed plate's nodes moved by its placement. Set on one of the four only: that one a shell, the
     family meshed body by body.
  4. Two shell bodies: an upright on a base plate (T) is tied rim on side and solves with a continuous tie; two plates
     face on face are not tied, and the warning gives the reason.
  5. The offer on a failed volume mesh: shells for the thin bodies the job meshed as solids, and then no wrap.
Every worker job and CalculiX run is started by one fixture, four at a time (time budget of the file: 15 s).
"""
from __future__ import annotations

import json
import math
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pytest

from mesh0_mesher import jobs
from test_wd3_shell_deck import oracles, worker, write_step

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]
CORPUS = REPO / "tests" / "corpus"
MANIFEST = json.loads((CORPUS / "manifest.json").read_text()) if (CORPUS / "manifest.json").exists() else {"geometries": []}
GEOMS = {g["id"]: g for g in MANIFEST["geometries"]}
REFERENCE = json.loads((Path(__file__).resolve().parent / "fixtures" / "wd4_mixed_reference.json").read_text())["parts"]["J06"]
PLATE = (0.0, 0.0, 0.0, 100.0, 40.0, 2.0)

pytestmark = pytest.mark.skipif("J06" not in GEOMS, reason="QA corpus (tier J, J06) not present")


def corpus(gid: str) -> Path:
    return CORPUS / GEOMS[gid]["files"]["step"]["path"]


def model_tags(path: Path, points: dict[str, list[float]], healing: dict | None = None) -> dict[str, int]:
    """Face tags of a file as the mesh worker reads it (conformal import: fragmented faces have tags of their own),
    at points on the faces: the face whose closest point is the point and lies inside the face."""
    import gmsh

    from mesh0_mesher.models import HealingSettings
    from mesh0_mesher.worker.geometry_io import load_geometry

    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("tags")
        load_geometry(str(path), HealingSettings.model_validate(healing or {}))
        out = {}
        for name, p in points.items():
            rows = []
            for _, f in gmsh.model.getEntities(2):
                cp, uv = gmsh.model.getClosestPoint(2, f, p)
                rows.append((math.dist(cp, p) + (0.0 if gmsh.model.isInside(2, f, list(uv), parametric=True) else 1e9), f))
            out[name] = min(rows)[1]
        return out
    finally:
        gmsh.finalize()


def plates_assembly(path: Path, scratch: Path) -> Path:
    """One plate part placed four times (the last turned a quarter about z) and a block once, as a STEP assembly."""
    import gmsh

    from mesh0_mesher.geometry_kernel import assembly

    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        for name, box in (("plate", PLATE), ("block", (-20.0, -10.0, -10.0, 20.0, 200.0, 22.0))):
            gmsh.model.add(name)
            gmsh.model.occ.addBox(*box)
            gmsh.model.occ.synchronize()
            gmsh.write(str(scratch / f"{name}.brep"))
            gmsh.model.remove()
    finally:
        gmsh.finalize()
    move = [[1, 0, 0, 0, 0, 1, 0, dy, 0, 0, 1, 0] for dy in (0.0, 50.0, 100.0)] + [[0, -1, 0, 300.0, 1, 0, 0, 0, 0, 0, 1, 0]]
    parts = [{"name": "plate", "brep": str(scratch / "plate.brep"), "color": None, "faces": []},
             {"name": "block", "brep": str(scratch / "block.brep"), "color": None, "faces": []}]
    assembly.write_step_assembly(str(path), "plates", parts, [{"part": 0, "matrix": m} for m in move] + [{"part": 1, "matrix": None}])
    return path


def j06_spec() -> dict:
    case = REFERENCE["case"]
    return {"fixed": {"surface": "fixed"}, "load": {"on": {"surface": "load"}, "force": case["force"]}, "expect": {"max_displacement": 1e6},
            "probes": [{"name": k, "point": p} for k, p in case["probes"].items()],
            "gauges": [{"name": k, "point": p, "radius": r} for k, (p, r) in case["gauges"].items()],
            "reference": {"probes": {k: REFERENCE["values"][k] for k in case["probes"]},
                          "gauges": {k: REFERENCE["values"][k] for k in case["gauges"]}, "rel": 0.02}}


def shells(*bodies: int, **gs) -> dict:
    return {"body_methods": [{"method": "shell", "bodies": [{"dim": 3, "tag": b} for b in bodies]}], "global_settings": gs}


@pytest.fixture(scope="module")
def runs(tmp_path_factory) -> dict:
    """Every process of this file, started four at a time."""
    from test_wa2_assembly_instancing import ON, geometry

    tmp = tmp_path_factory.mktemp("wd4")
    loc = GEOMS["J06"]["locators"]
    j06 = corpus("J06")
    t = model_tags(j06, {"fixed": loc["frame_back"]["point"], "load": loc["boss_top"]["point"]})
    j06_settings = {**shells(2, deterministic=True), "named_selections": [{"name": n, "entities": [{"dim": 2, "tag": v}]} for n, v in t.items()]}
    tee = write_step(tmp / "tee.step", [(0, 0, 0, 120, 60, 3), (80, 0, 3, 2, 60, 80)])
    tt = model_tags(tee, {"fixed": [0, 30, 1.5], "load": [81, 30, 83]})
    stack = write_step(tmp / "stack.step", [PLATE, (0, 0, 2, 100, 40, 2)])
    c04 = {"global_settings": {"deterministic": True}}
    (tmp / "asm").mkdir()
    plates = plates_assembly(tmp / "plates.step", tmp / "asm")

    def solve(run: dict, spec: dict) -> dict | None:
        ccx_check, _, _ = oracles()
        if not ccx_check.find_ccx():
            return None
        rep = ccx_check.run({"inp": str(run["out"] / "mesh.inp"), "workdir": str(run["out"] / "ccx"), "timeout_s": 120, **spec})
        return {"status": rep.status, "failed": [c["name"] for c in rep.checks if c["status"] == "fail"],
                "ties": {c["name"]: c["status"] for c in rep.checks if c["name"].startswith("tie[")}, "extra": rep.extra}

    def job(key, source, settings, spec=None, **kw):
        def go():
            run = worker(tmp / key.replace(" ", "_"), source, settings, **kw)
            if spec is not None:
                run["ccx"] = solve(run, spec)
            return run
        return key, go

    def instanced(key, chosen):
        def go():
            from test_wa3_instanced_mesh import mesh

            topo, _, out = geometry(tmp / key, plates, ON, "geometry")
            run = mesh(tmp / key / "mesh", plates, topo, out, {"global_settings": {"deterministic": True}, **shells(*chosen)})
            return {**run, "topo": topo}
        return key, go

    todo = [
        job("J06", j06, j06_settings, spec=j06_spec()),
        job("J06 estimate", j06, j06_settings, mode="estimate"),
        job("C04", corpus("C04"), c04),
        job("C04 base shell", corpus("C04"), {**c04, "body_methods": shells(1)["body_methods"]}),
        instanced("plates all", (1, 2, 3, 4)),
        instanced("plates one", (2,)),
        job("tee", tee, {**shells(1, 2, deterministic=True), "named_selections": [{"name": n, "entities": [{"dim": 2, "tag": v}]} for n, v in tt.items()]},
            spec={"fixed": {"surface": "fixed"}, "load": {"on": {"surface": "load"}, "force": [-100.0, 0.0, 0.0]}, "expect": {"max_displacement": 1e6}}),
        job("stack", stack, shells(1, 2, deterministic=True)),
    ]
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {key: pool.submit(fn) for key, fn in todo}
        return {key: f.result() for key, f in futures.items()}


# ---- 1. J06 ---------------------------------------------------------------------------------------------------------
def test_1_j06_plate_tied_to_frame_and_boss(runs):
    s = runs["J06"]["summary"]
    sh = s["shell"]
    assert set(s["element_counts"]) == {"C3D10", "S8R"} and sh["mixed"] is True and sh["solid_bodies"] == 2 and sh["ties"] == 2
    rows = {r["kind"]: r for r in sh["interfaces"]}
    assert sorted(rows) == ["edge_to_solid", "face_to_solid"] and all(r["tied"] and r["shell"] == 2 for r in rows.values())
    assert rows["edge_to_solid"]["other"] == 1 and rows["face_to_solid"]["other"] == 3
    assert not [w for w in runs["J06"]["warnings"] if "not tied" in w or "\"Shell\"" in w]
    # the bodies in the deck: the solids first, then the shell
    assert [(b["tag"], b.get("method", "solid")) for b in s["per_body"]] == [(1, "solid"), (3, "solid"), (2, "shell")]
    _, _, inp_validate = oracles()
    rep = inp_validate.validate({"inp": str(runs["J06"]["out"] / "mesh.inp"), "summary": s, "expect": {}})
    assert rep.status == "pass", [c for c in rep.checks if c["status"] == "fail"]


def test_1_j06_within_two_percent_of_the_all_solid_reference_with_continuous_ties(runs):
    assert REFERENCE["converged"] is True and all(abs(v) <= 0.005 for v in REFERENCE["change"].values())
    sol = runs["J06"]["ccx"]
    if sol is None:
        pytest.skip("CalculiX (ccx) is not installed")
    assert sol["status"] == "pass", sol["failed"]
    assert sol["ties"] and all(v == "pass" for v in sol["ties"].values()) and len(sol["ties"]) >= 2, sol["ties"]
    got = {**{k: v["u"] for k, v in sol["extra"]["probes"].items()}, **{k: v["mises"] for k, v in sol["extra"]["gauges"].items()}}
    for k, want in REFERENCE["values"].items():
        assert abs(got[k] / want - 1.0) <= 0.02, (k, got[k], want)


def test_1_the_pilot_quick_check_solves_a_mixed_deck(runs, tmp_path):
    from tests.agentic.oracles.ccx_check import find_ccx

    if not find_ccx():
        pytest.skip("CalculiX (ccx) is not installed")
    sys.path.insert(0, str(REPO / "tests" / "agentic" / "pilot"))
    import run_pilot

    s = runs["J06"]["summary"]
    r = run_pilot.ccx_quick({"id": "j06", "mesh": {"deck": str(runs["J06"]["out"] / "mesh.inp"), "nodes": s["num_nodes"]}}, tmp_path, 120.0, 400_000)
    assert r["status"] in ("pass", "warn") and not r["errors"] and not r["findings"] and r["max_displacement"] > 0, r


def test_1_the_estimate_counts_shells_beside_solids(runs):
    est, s = runs["J06 estimate"]["estimate"], runs["J06"]["summary"]
    assert est["shell"]["bodies"] == 1 and est["shell"]["mixed"] is True
    # the shells are counted on their own surface mesh, the solids by the tetrahedral estimate (which is itself about a
    # third low on J06 as an all-solid part): the sum within a third of the job's count
    assert 0.65 <= est["elements"] / s["num_elements"] <= 1.35, (est["elements"], s["num_elements"])
    assert est["surface_elements"] >= s["element_counts"]["S8R"]


# ---- 2. C04 ---------------------------------------------------------------------------------------------------------
def test_2_c04_a_body_too_thick_for_a_shell_stays_solid_and_the_deck_is_unchanged(runs):
    plain, chosen = runs["C04"], runs["C04 base shell"]
    assert chosen["sha256"] == plain["sha256"] and chosen["summary"].get("shell") is None
    said = [w for w in chosen["warnings"] if "\"Shell\"" in w]
    assert len(said) == 1 and "stays a solid" in said[0], chosen["warnings"]


# ---- 3. instanced plates ----------------------------------------------------------------------------------------------
def deck_nodes_by_body(run: dict) -> dict[str, np.ndarray]:
    _, inp_parse, _ = oracles()
    d = inp_parse.parse(str(run["out"] / "mesh.inp"))
    index = d.node_index()
    out = {}
    for name, ids in d.elsets.items():
        if not name.startswith("BODY_"):
            continue
        rows = [d.element_lookup()[int(e)] for e in ids]
        nodes = np.unique(np.concatenate([d.blocks[bi].conn[r] for bi, r in rows]))
        out[name] = d.coords[[index[int(n)] for n in nodes]]
    return out


def test_3_a_plate_placed_four_times_is_meshed_once(runs):
    run = runs["plates all"]
    s = run["summary"]
    sh = s["shell"]
    assert sh["copied"]["bodies"] == 3 and sh["mixed"] is True
    rows = {b["tag"]: b for b in s["per_body"]}
    counts = {t: rows[t]["elements"] for t in (1, 2, 3, 4)}
    assert len(set(counts.values())) == 1 and counts[1] > 0, counts
    assert s["element_counts"]["S8R"] == 4 * counts[1]
    assert [e for e in run["events"] if e["event"] == "log" and "meshed once for 4 bodies" in e["text"]]
    # each copy is the meshed plate moved by its placement: the node set of one body of the deck, for every placement
    sets = list(deck_nodes_by_body(run).values())
    placed = {b["tag"]: np.array(b["transform"], dtype=float).reshape(3, 4) for b in run["topo"]["bodies"]}

    def key(xyz: np.ndarray) -> list:
        return sorted(map(tuple, np.round(xyz, 6).tolist()))

    first = placed[1]
    source = next(x for x in sets if len(x) and np.allclose(x[:, 2], PLATE[5] / 2) and
                  np.allclose(np.sort(x[:, 0])[[0, -1]], [first[0, 3] + 0.0, first[0, 3] + PLATE[3]]) and np.allclose(np.sort(x[:, 1])[[0, -1]], [first[1, 3], first[1, 3] + PLATE[4]]))
    local = (source - first[:, 3]) @ first[:, :3]                 # the plate in its part's own frame
    for tag in (2, 3, 4):
        m = placed[tag]
        want = key(local @ m[:, :3].T + m[:, 3])
        assert any(len(x) == len(source) and key(x) == want for x in sets), tag


def test_3_shell_on_one_body_of_a_shape_takes_the_family_apart(runs):
    run = runs["plates one"]
    s = run["summary"]
    rows = {b["tag"]: b for b in s["per_body"]}
    assert rows[2].get("method") == "shell" and all(rows[t].get("method", "solid") == "solid" for t in (1, 3, 4, 5))
    assert s["shell"]["copied"]["bodies"] == 0
    assert [e for e in run["events"] if e["event"] == "log" and "meshed one by one" in e["text"]]


# ---- 4. two shells ----------------------------------------------------------------------------------------------------
def test_4_a_shell_rim_on_a_shell_side_is_tied_and_solves(runs):
    run = runs["tee"]
    sh = run["summary"]["shell"]
    assert sh["mixed"] is False and sh["ties"] == 1
    (row,) = sh["interfaces"]
    assert row["kind"] == "edge_to_face" and row["tied"] and row["shell"] == 2 and row["other"] == 1
    sol = run["ccx"]
    if sol is None:
        pytest.skip("CalculiX (ccx) is not installed")
    assert sol["status"] == "pass" and sol["ties"] and all(v == "pass" for v in sol["ties"].values()), sol


def test_4_two_shells_face_on_face_are_not_tied_and_the_job_says_why(runs):
    run = runs["stack"]
    sh = run["summary"]["shell"]
    assert sh["ties"] == 0
    (row,) = sh["interfaces"]
    assert row["kind"] == "face_to_face" and not row["tied"] and "CalculiX 2.21 gives no usable answer" in row["reason"]
    said = [w for w in run["warnings"] if "not tied" in w]
    assert len(said) == 1 and "face on face" in said[0]


# ---- 5. the offer on a failed volume mesh -------------------------------------------------------------------------------
def test_5_thin_bodies_are_offered_shells_not_the_wrap():
    payload = {"mode": "mesh", "settings": {"global_settings": {"element_type": "tetrahedral"}, "body_methods": [], "bodies": []},
               "body_names": {"1": "duct", "2": "frame", "3": "jacket"}, "shell_offered": [1, 3]}
    diag = {"category": "intersection"}
    offer = jobs.shell_offer("PLC Error: A segment and a facet intersect", diag, payload)
    assert offer["offered"] and offer["bodies"] == [1, 3] and offer["reason"] == "volume_mesh_failed"
    assert "'duct', 'jacket' are thin-walled" in offer["text"] and "A wrap is not offered" in offer["text"]
    assert jobs.wrap_offer("PLC Error", diag, payload) is None
    # bodies already set to "Shell", or left out of the job, are not offered again; with none left the wrap comes back
    done = {**payload, "settings": {**payload["settings"], "body_methods": [{"method": "shell", "bodies": [{"dim": 3, "tag": 1}]}], "bodies": [1, 2]}}
    assert jobs.shell_offer("PLC Error", diag, done) is None and jobs.wrap_offer("PLC Error", diag, done)["offered"]
    # no thin body: the wrap as before; a failure the wrap is not offered for: no shell offer either
    assert jobs.shell_offer("PLC Error", diag, {**payload, "shell_offered": []}) is None
    assert jobs.wrap_offer("PLC Error", diag, {**payload, "shell_offered": []})["reason"] == "volume_mesh_failed"
    assert jobs.shell_offer("curve mesh failed", {"category": "curve"}, payload) is None
