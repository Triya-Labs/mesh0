"""Wave A, PR-A3: instanced meshing. On an instanced import every repeated body is meshed once and the mesh is copied
onto the other bodies of its shape (worker/instancing.py).

The five tests of docs/qa-audit/WAVE_A_PLAN.md section 5 (PR-A3), each proving its claim with an invariant, the
closed-form truth of the corpus manifest or the CalculiX solver:
  1. G01 instanced deck: element and node counts are the sums over the instances, the element volumes add up to the
     CAD volume, and the deck passes every inp_validate check.
  2. CalculiX oracle: two instances of one cantilever (one turned 90 degrees and moved), each clamped and tip-loaded:
     both tip deflections equal the bar meshed alone within 1e-6 and beam theory within the A06 tolerance.
  3. Rotated instances keep positive Jacobians (a mirrored placement is refused), and the quality arrays of every
     copy equal those of the body it copies.
  4. "Make unique" on one bolt gives that bolt its own mesh and leaves 11 instances.
  5. The per-part cap is checked on the body that is meshed and its message counts the instances.
Then what the design rests on: who is meshed and who is copied (controls, bodies left out, refinement regions,
prism layers, placements that cannot be proven), local sizes that stay on their own bodies, the estimate, bodies whose
surface mesh crosses itself, the .msh master, the settings model, and the service.
"""
from __future__ import annotations

import json
import math
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import gmsh
import numpy as np
import pytest

from mesh0_mesher.models import HealingSettings, MeshSettings
from mesh0_mesher.remap import geometry_hash, remap_settings, with_fingerprints
from mesh0_mesher.worker import instancing, part_cap
from mesh0_mesher.worker import mesh_worker as mw
from mesh0_mesher.worker.binary import unpack
from mesh0_mesher.worker.geometry_io import init_gmsh, load_geometry, model_bbox
from test_pipeline import result_of, run_worker
from test_wa2_assembly_instancing import G01, ON, geometry

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]
CORPUS = REPO / "tests" / "corpus"
QUADRATIC = {"element_order": 2, "fineness": 0.4, "deterministic": True}
BOLTS = list(range(2, 14))       # G01: body 2 is the bolt the file places 12 times (bodies 2..13)
BLOCKS = [14, 15, 16, 17]        # four identical blocks written as four solids

pytestmark = pytest.mark.skipif(not G01.exists(), reason="QA corpus not present")


def mesh_payload(job: Path, src: Path, topo: dict, prepared: Path, settings: dict, **extra) -> dict:
    s = {**settings, "healing": {**ON, **settings.get("healing", {})}}
    return {"source_path": str(src), "filename": src.name, "settings": s, "out_dir": str(job / "out"), "mode": "mesh",
            "body_names": {str(b["tag"]): b["name"] for b in topo["bodies"]}, "mesh_name": "t", "route": topo["kernel"],
            "prepared_dir": str(prepared), **extra}


def mesh(job: Path, src: Path, topo: dict, prepared: Path, settings: dict, **extra) -> dict:
    """One mesh job on an instanced import. Returns {"summary", "events", "out"}."""
    ev = run_worker("mesh0_mesher.worker.mesh_worker", job, mesh_payload(job, src, topo, prepared, settings, **extra))
    return {"summary": result_of(ev)["summary"], "events": ev, "out": job / "out"}


def failed(job: Path, payload: dict) -> tuple[int, list[dict]]:
    job.mkdir(parents=True, exist_ok=True)
    (job / "input.json").write_text(json.dumps(payload))
    p = subprocess.run([sys.executable, "-m", "mesh0_mesher.worker.mesh_worker", str(job)], cwd=ROOT, capture_output=True, text=True)
    return p.returncode, [json.loads(line) for line in p.stdout.splitlines() if line.startswith("{")]


def logs(run: dict) -> list[str]:
    return [e["text"] for e in run["events"] if e["event"] == "log"]


def per_body(summary: dict) -> dict[int, dict]:
    return {b["tag"]: b for b in summary["per_body"]}


def oracles():
    sys.path.insert(0, str(REPO))
    try:
        from tests.agentic.oracles import ccx_check, elements, inp_parse, inp_validate
    except Exception as e:  # pragma: no cover - the oracles live in the repository, outside the service package
        pytest.skip(f"oracles not importable: {e}")
    return ccx_check, elements, inp_parse, inp_validate


def deck_bodies(inp: Path, topo: dict) -> tuple[object, dict[int, np.ndarray]]:
    """The parsed deck and, per body tag, the node coordinates of its elements in element-set order: (elements, nodes
    per element, 3)."""
    _, _, inp_parse, _ = oracles()
    deck = inp_parse.parse(inp)
    (block,) = deck.blocks
    index = {int(v): i for i, v in enumerate(deck.node_ids)}
    conn = np.vectorize(index.__getitem__)(block.conn)
    row = {int(e): i for i, e in enumerate(block.ids)}
    names = [k for k in deck.elsets if k.startswith("BODY_")]
    assert len(names) == len(topo["bodies"])       # element sets are written in body order
    return deck, {b["tag"]: deck.coords[conn[[row[int(e)] for e in deck.elsets[n]]]] for b, n in zip(topo["bodies"], names)}


def tet_volumes(xyz: np.ndarray) -> np.ndarray:
    """Signed volumes of the corner tetrahedra (Abaqus node order: positive for a valid element)."""
    return np.einsum("ij,ij->i", np.cross(xyz[:, 1] - xyz[:, 0], xyz[:, 2] - xyz[:, 0]), xyz[:, 3] - xyz[:, 0]) / 6.0


def placement(topo: dict, tag: int) -> np.ndarray:
    return np.array(topo["bodies"][tag - 1]["transform"], dtype=float).reshape(3, 4)


@pytest.fixture(scope="module")
def truth() -> dict:
    manifest = json.loads((CORPUS / "manifest.json").read_text())
    return next(g for g in manifest["geometries"] if g["id"] == "G01")["truth"]


@pytest.fixture(scope="module")
def g01(tmp_path_factory) -> dict:
    """The G01 geometry and the worker runs the tests below read."""
    base = tmp_path_factory.mktemp("wa3")
    topo, _, out = geometry(base, G01, ON, "geometry")
    tips = next(s for s in topo["cad_named_selections"] if s["name"] == "bolt_tips")["tags"]
    head = topo["bodies"][4]["face_tags"][0]      # a face of bolt (4), a copy
    sel = [{"name": "TIPS", "entities": [{"dim": 2, "tag": t} for t in tips]},
           {"name": "BLOCK3", "entities": [{"dim": 3, "tag": 16}]}]
    jobs = {
        "base": {"global_settings": QUADRATIC, "named_selections": sel},
        "off": {"global_settings": QUADRATIC, "named_selections": sel, "instancing": {"mode": "off"}},
        # bolt (2) made unique, and a face size set on a face of bolt (4): it acts on the bolts that share a mesh
        "unique": {"global_settings": QUADRATIC, "instancing": {"unique": [{"dim": 3, "tag": 3}]},
                   "sizing_controls": [{"kind": "face", "entities": [{"dim": 2, "tag": head}], "element_size": 0.5}]},
    }
    with ThreadPoolExecutor(len(jobs)) as pool:     # three worker processes, one thread each (deterministic runs)
        done = {k: pool.submit(mesh, base / k, G01, topo, out, v) for k, v in jobs.items()}
        runs = {k: f.result() for k, f in done.items()}
    return {"topo": topo, "prepared": out, "base": base, "tips": tips, "head": head, **runs}


@pytest.fixture
def model(g01):
    """The prepared G01 model in gmsh, as a mesh job loads it. Yields (notes, model diagonal)."""
    init_gmsh(1, 0)
    try:
        gmsh.model.add("wa3")
        notes = load_geometry(str(G01), HealingSettings(**ON), log=lambda *a, **k: None, route=g01["topo"]["kernel"],
                              prepared_dir=str(g01["prepared"]))
        yield notes, model_bbox()[1]
    finally:
        gmsh.finalize()


# ---- 1. the instanced deck holds every instance --------------------------------------------------------------------
def test_1_g01_deck_counts_volume_and_validation(g01, truth):
    _, _, _, inp_validate = oracles()
    s, topo = g01["base"]["summary"], g01["topo"]
    inst = s["instancing"]
    assert inst["enabled"] and (inst["bodies"], inst["meshed_bodies"], inst["copied_bodies"], inst["families"]) == (19, 5, 14, 2)
    assert inst["largest_family"] == 12 and inst["detached"] == []
    rows = per_body(s)
    assert sorted(rows) == list(range(1, 20))
    # every copy has the element count of the body it copies; the totals are the sums over all 19 bodies
    assert {rows[b].get("mesh_of") for b in BOLTS[1:]} == {2} and {rows[b].get("mesh_of") for b in BLOCKS[1:]} == {14}
    assert all("mesh_of" not in rows[b] for b in (1, 2, 14, 18, 19))
    assert len({rows[b]["elements"] for b in BOLTS}) == 1 and len({rows[b]["elements"] for b in BLOCKS}) == 1
    assert s["num_elements"] == sum(r["elements"] for r in rows.values()) == s["element_counts"]["C3D10"]
    deck, bodies = deck_bodies(g01["base"]["out"] / "mesh.inp", topo)
    assert sum(len(x) for x in bodies.values()) == s["num_elements"]
    # bodies share no node, so the node count is the sum over the bodies too, and equal inside a family
    (block,) = deck.blocks
    row = {int(e): i for i, e in enumerate(block.ids)}
    names = [k for k in deck.elsets if k.startswith("BODY_")]
    used = [np.unique(block.conn[[row[int(e)] for e in deck.elsets[n]]]) for n in names]
    assert sum(len(u) for u in used) == len(np.unique(np.concatenate(used))) == s["num_nodes"] == len(deck.node_ids)
    assert len({len(used[b - 1]) for b in BOLTS}) == 1 and len({len(used[b - 1]) for b in BLOCKS}) == 1
    assert inst["copied_nodes"] == 11 * len(used[1]) + 3 * len(used[13])
    # the deck: every inp_validate check passes, with the CAD volume of the manifest as the truth
    rep = inp_validate.validate({"inp": str(g01["base"]["out"] / "mesh.inp"), "summary": s,
                                 "expect": {"order": 2, "volume": truth["volume"]}})
    status = {c["name"]: c["status"] for c in rep.checks}
    assert [n for n, st in status.items() if st == "fail"] == []
    assert sum(st == "pass" for st in status.values()) >= 27
    for name in ("winding_positive_jacobian", "mesh_volume_vs_truth", "body_elsets_disjoint", "body_elsets_cover_solids",
                 "surface_faces_on_boundary", "element_count_vs_summary", "node_count_vs_summary", "line_length"):
        assert status[name] == "pass", name
    # per body: the curved-element volumes of every bolt and block equal the manifest's closed forms
    vols = rep.extra["stats"]["body_volumes"]
    bolt, block_v = truth["body_list"][1]["volume"], next(b for b in truth["body_list"] if b["name"] == "Block")["volume"]
    for b, n in zip(topo["bodies"], names):
        if b["tag"] in BOLTS:
            assert vols[n] == pytest.approx(bolt, rel=5e-3)
        if b["tag"] in BLOCKS:
            assert vols[n] == pytest.approx(block_v, rel=1e-9)
    assert "Instanced mesh: 14 bodies carry a copy" in (g01["base"]["out"] / "mesh.inp").read_text()[:600]
    # the copies are in the log, not silent
    assert any(t.startswith("Instanced meshing: 5 of 19 bodies are meshed, 14 receive a copy") for t in logs(g01["base"]))
    assert any(t.startswith("Instanced meshing: 2 meshed bodies copied onto 14 bodies") for t in logs(g01["base"]))


def test_1b_named_selections_reach_every_instance(g01):
    """A selection of the 12 bolt tips (11 of them on copies): one *SURFACE and node set over all of them, with the
    area of 12 tip faces; a body selection of a copied block is that block's element set."""
    ccx_check, elements, inp_parse, _ = oracles()
    deck = inp_parse.parse(g01["base"]["out"] / "mesh.inp")
    t = elements.build(deck)
    faces = ccx_check.select_faces(deck, t, {"surface": "TIPS"}, {})
    area = sum(float(ccx_check.face_weights(deck.coords[f]).sum()) for f in faces)
    tip = next(f for f in g01["topo"]["faces"] if f["tag"] == g01["tips"][0])["area"]
    assert area == pytest.approx(12 * tip, rel=2e-3)
    per_face = len(faces) / 12
    assert per_face == int(per_face) and per_face >= 4
    assert len(deck.nsets["TIPS"]) == 12 * len(deck.nsets["TIPS"]) // 12 and len(deck.nsets["TIPS"]) % 12 == 0
    names = [k for k in deck.elsets if k.startswith("BODY_")]
    assert np.array_equal(np.sort(deck.elsets["BLOCK3"]), np.sort(deck.elsets[names[15]]))


# ---- 2. CalculiX oracle: two instances of one cantilever -----------------------------------------------------------
BAR = (200.0, 20.0, 20.0)
TURN = np.array([[0.0, 0.0, 1.0], [0.0, 1.0, 0.0], [-1.0, 0.0, 0.0]])   # 90 degrees about y: x -> -z, z -> x
MOVE = np.array([60.0, 80.0, 300.0])


def write_bars(path: Path) -> None:
    """Bar A (200 x 20 x 20 along x) and bar B = A turned 90 degrees about y and moved (it stands along -z)."""
    init_gmsh(1, 0)
    try:
        gmsh.model.add("bars")
        occ = gmsh.model.occ
        occ.addBox(0, 0, 0, *BAR)
        b = occ.addBox(0, 0, 0, *BAR)
        occ.rotate([(3, b)], 0, 0, 0, 0, 1, 0, math.pi / 2)
        occ.translate([(3, b)], *MOVE)
        occ.synchronize()
        gmsh.write(str(path))
    finally:
        gmsh.finalize()


def solve_bars(inp: Path, work: Path, bars: list[tuple[str, np.ndarray, np.ndarray]], force: float = 1000.0) -> list[float]:
    """Clamp the x = 0 end and load the x = 200 end of each bar with `force` along its own -z, all in one CalculiX
    run. bars: (element set, rotation, translation) of each bar. Returns the mean tip deflection of each bar along its
    load, positive."""
    ccx_check, elements, inp_parse, _ = oracles()
    deck = inp_parse.parse(inp)
    t = elements.build(deck)
    cache: dict = {}
    fixed, loads, tips = [], [], []
    for elset, r, tr in bars:
        axis, down = r @ np.array([1.0, 0.0, 0.0]), r @ np.array([0.0, 0.0, -1.0])
        clamp = ccx_check.select_faces(deck, t, {"plane": {"point": tr.tolist(), "normal": axis.tolist(), "tol": 1e-6}, "elset": elset}, cache)
        tip = ccx_check.select_faces(deck, t, {"plane": {"point": (tr + BAR[0] * axis).tolist(), "normal": axis.tolist(), "tol": 1e-6}, "elset": elset}, cache)
        assert clamp and tip
        fixed.append(np.unique(np.concatenate(clamp)))
        weights: dict[int, float] = {}
        for nodes in tip:
            for n, w in zip(nodes.tolist(), ccx_check.face_weights(deck.coords[nodes]).tolist()):
                weights[n] = weights.get(n, 0.0) + w
        area = sum(weights.values())
        assert area == pytest.approx(BAR[1] * BAR[2], rel=1e-9)
        loads += [f"{int(deck.node_ids[n])}, {dof + 1}, {force / area * w * down[dof]:.12g}"
                  for n, w in sorted(weights.items()) for dof in range(3) if abs(down[dof]) > 1e-12]
        tips.append((np.array(sorted(weights)), down))
    ids = deck.node_ids[np.concatenate(fixed)]
    rows = "\n".join(", ".join(str(int(v)) for v in ids[i:i + 16]) for i in range(0, len(ids), 16))
    text = inp.read_text().rstrip() + (
        f"\n*NSET, NSET=WA3_FIX\n{rows}\n*MATERIAL, NAME=STEEL\n*ELASTIC\n210000., 0.3\n"
        "*SOLID SECTION, ELSET=EALL, MATERIAL=STEEL\n*BOUNDARY\nWA3_FIX, 1, 3, 0.\n*STEP\n*STATIC\n*CLOAD\n"
        + "\n".join(loads) + "\n*NODE FILE\nU\n*END STEP\n")
    work.mkdir(parents=True, exist_ok=True)
    (work / "job.inp").write_text(text)
    p = subprocess.run([ccx_check.find_ccx(), "-i", "job"], cwd=work, capture_output=True, text=True, timeout=180)
    assert p.returncode == 0 and "*ERROR" not in p.stdout + p.stderr, (p.stdout + p.stderr)[-1500:]
    disp = ccx_check.parse_frd_disp(work / "job.frd")
    assert disp and all(np.isfinite(u).all() for u in disp.values())
    return [float(np.mean([np.dot(disp[int(deck.node_ids[n])], down) for n in nodes])) for nodes, down in tips]


def test_2_calculix_two_cantilevers_deflect_like_the_single_bar(tmp_path):
    ccx_check, _, _, inp_validate = oracles()
    if not ccx_check.find_ccx():
        pytest.skip("CalculiX (ccx) is not installed")
    path = tmp_path / "bars.step"
    write_bars(path)
    topo, _, out = geometry(tmp_path, path, ON, "geometry")
    a, b = topo["bodies"]
    assert (a["instance"], b["instance"], b["prototype"]) == ("prototype", "geometric", 1)
    m = placement(topo, 2)
    assert np.allclose(m[:, :3], TURN, atol=1e-9) and np.allclose(m[:, 3], MOVE, atol=1e-6)
    gs = {"element_order": 2, "size_mode": "manual", "max_size": 8.0, "deterministic": True}
    names = {"1": "bar", "2": "bar turned"}
    both = mesh(tmp_path / "both", path, topo, out, {"global_settings": gs}, body_names=names)
    # the single-bar result: the same job with instancing off, where gmsh meshes each bar itself. (Meshing body 1 in a
    # model without body 2 is no reference: gmsh's point perturbation scales with the model box, 3,582 vs 3,577 tets.)
    alone = mesh(tmp_path / "alone", path, topo, out, {"global_settings": gs, "instancing": {"mode": "off"}}, body_names=names)
    assert alone["summary"]["instancing"]["enabled"] is False
    s = both["summary"]
    assert s["instancing"]["copied_bodies"] == 1 and per_body(s)[2]["mesh_of"] == 1
    single = per_body(alone["summary"])
    assert per_body(s)[1]["elements"] == per_body(s)[2]["elements"] == single[1]["elements"]
    assert s["num_elements"] == 2 * single[1]["elements"] and s["num_nodes"] % 2 == 0
    rep = inp_validate.validate({"inp": str(both["out"] / "mesh.inp"), "summary": s, "expect": {"order": 2, "volume": 2 * BAR[0] * BAR[1] * BAR[2]}})
    assert [c["name"] for c in rep.checks if c["status"] == "fail"] == []
    eye, zero = np.eye(3), np.zeros(3)
    tip_a, tip_b = solve_bars(both["out"] / "mesh.inp", tmp_path / "ccx_both", [("BODY_BAR", eye, zero), ("BODY_BAR_TURNED", TURN, MOVE)])
    tip_alone, tip_own = solve_bars(alone["out"] / "mesh.inp", tmp_path / "ccx_alone", [("BODY_BAR", eye, zero), ("BODY_BAR_TURNED", TURN, MOVE)])
    # the copy, loaded along its own turned axis, deflects exactly like the bar it copies and like the bar meshed by
    # gmsh without instancing
    assert tip_a > 0 and abs(tip_b - tip_a) <= 1e-6 * tip_a, (tip_a, tip_b)
    assert abs(tip_a - tip_alone) <= 1e-6 * tip_alone and abs(tip_b - tip_alone) <= 1e-6 * tip_alone, (tip_a, tip_b, tip_alone)
    # and all three are the beam: PL^3/3EI + shear, within the C3D10 tolerance of corpus part A06
    manifest = json.loads((CORPUS / "manifest.json").read_text())
    tol = next(g for g in manifest["geometries"] if g["id"] == "A06")["truth"]["solver"]["tolerance_rel"]["C3D10"]
    ref = ccx_check.cantilever_deflection({"length": BAR[0], "width": BAR[1], "height": BAR[2]}, ccx_check.STEEL, 1000.0)["total"]
    for tip in (tip_a, tip_b, tip_alone, tip_own):
        assert abs(tip - ref) <= tol * ref, (tip, ref)
    # the turned bar with a mesh of its own (instancing off) is a different mesh: close, not equal
    assert 0 < abs(tip_own - tip_alone) <= 1e-2 * tip_alone


# ---- 3. rotated instances: positive Jacobians, identical quality ---------------------------------------------------
def test_3_copies_are_the_source_mesh_moved_with_positive_jacobians(g01):
    s, topo = g01["base"]["summary"], g01["topo"]
    _, bodies = deck_bodies(g01["base"]["out"] / "mesh.inp", topo)
    turned = 0
    for src, copies in ((2, BOLTS[1:]), (14, BLOCKS[1:])):
        v_src = tet_volumes(bodies[src])
        assert (v_src > 0).all()
        for b in copies:
            m = placement(topo, b)
            assert instancing.is_rigid(m)
            turned += int(not np.allclose(m[:, :3], np.eye(3), atol=1e-6))
            # element for element, node for node: the copy is the source moved by the body's placement
            assert bodies[b].shape == bodies[src].shape
            assert np.abs(bodies[b] - instancing.moved(bodies[src], m)).max() <= 1e-7
            v = tet_volumes(bodies[b])
            assert (v > 0).all() and np.allclose(v, v_src, rtol=1e-5, atol=0)
    assert turned >= 12      # G01 turns its bolts and blocks by many angles, two bolts upside down
    # quality as the mesher measured it on the copied elements themselves
    buffers, meta = unpack((g01["base"]["out"] / "mesh.m0b").read_bytes())
    order = [b["tag"] for b in meta["bodies"]]
    body = np.array(order)[buffers["elemBody"]]
    keys = [k for k in buffers if k.startswith("q_")]
    assert {"q_sicn", "q_jacobian", "q_element_quality", "q_aspect", "q_gate"} <= set(keys)
    for src, copies in ((2, BOLTS[1:]), (14, BLOCKS[1:])):
        for b in copies:
            for k in keys:
                assert np.allclose(buffers[k][body == b], buffers[k][body == src], rtol=1e-5, atol=1e-6, equal_nan=True), (b, k)
    assert (buffers["q_sicn"] > 0).all() and (buffers["q_jacobian"] > 0).all()
    rules = {r["id"]: r for r in s["gates"]["rules"]}
    assert s["gates"]["failed_elements"] == 0 and not rules.get("inverted", {}).get("count")


def test_3b_a_mirrored_or_misplaced_copy_is_meshed_on_its_own(model):
    """The plan proves every placement again in the loaded model: a matrix that mirrors, or that puts the body
    somewhere else, takes that body out of its family (named with the reason); nothing is copied onto it."""
    notes, diag = model
    table = notes["instances"]
    assert instancing.is_rigid(np.hstack([TURN, MOVE[:, None]]))
    assert not instancing.is_rigid(np.hstack([np.diag([1.0, 1.0, -1.0]), np.zeros((3, 1))]))    # a mirror image
    assert not instancing.is_rigid(np.hstack([1.001 * np.eye(3), np.zeros((3, 1))]))            # a scaling
    good = instancing.plan(table, diag)
    assert sorted(good.copies) == [2, 14] and good.copies[2] == BOLTS[1:] and good.copies[14] == BLOCKS[1:] and good.detached == []
    assert good.hidden == set(BOLTS[1:] + BLOCKS[1:]) and good.meshed() == [1, 2, 14, 18, 19]
    bad = {"prototype": list(table["prototype"]), "matrix": [list(m) for m in table["matrix"]]}
    mirror = instancing.as_matrix(bad["matrix"][3])
    mirror[:, :3] = mirror[:, :3] @ np.diag([1.0, 1.0, -1.0])
    bad["matrix"][3] = mirror.ravel().tolist()            # bolt (3), body 4: mirrored
    bad["matrix"][15][3] += 0.01                          # block (3), body 16: moved 0.01 mm
    p = instancing.plan(bad, diag)
    assert {(d["body"], d["reason"]) for d in p.detached} == {(4, instancing.REASON_PLACEMENT), (16, instancing.REASON_POSITION)}
    assert 4 not in p.copies[2] and 16 not in p.copies[14] and p.source[4] == 4 and p.source[16] == 16
    assert len(p.copies[2]) == 10 and len(p.copies[14]) == 2
    # a table that does not describe this model switches instancing off altogether
    assert instancing.plan({"prototype": table["prototype"][:-1], "matrix": table["matrix"][:-1]}, diag) is None


# ---- 4. make unique ------------------------------------------------------------------------------------------------
def test_4_make_unique_gives_one_bolt_its_own_mesh(g01):
    s, base = g01["unique"]["summary"], per_body(g01["base"]["summary"])
    rows = per_body(s)
    inst = s["instancing"]
    assert inst["detached"] == [{"body": 3, "reason": instancing.REASON_UNIQUE}]
    assert (inst["meshed_bodies"], inst["copied_bodies"], inst["largest_family"]) == (6, 13, 11)
    # 11 bolts still share one mesh: bolt 2 and its ten copies
    assert "mesh_of" not in rows[3] and [rows[b].get("mesh_of") for b in BOLTS] == [None, None] + [2] * 10
    # the face size set on bolt (4), a copy, refined the 11 bolts that share a mesh and not the bolt made unique
    assert len({rows[b]["elements"] for b in BOLTS if b != 3}) == 1
    assert rows[2]["elements"] > 2 * base[2]["elements"]
    assert rows[3]["elements"] < 1.3 * base[3]["elements"]
    # nor anything else: the plate under the bolts and the blocks are meshed as without the control
    assert rows[1]["elements"] == base[1]["elements"] and rows[14]["elements"] == base[14]["elements"]
    assert any("1 body is meshed on its own (made unique): 3" in t for t in logs(g01["unique"]))


# ---- 5. the part cap counts instances ------------------------------------------------------------------------------
def test_5_part_cap_is_per_meshed_body_and_counts_the_instances(g01, tmp_path):
    """A cap the bolt passes: the job stops on the bolt that is meshed (body 2), and the message says the part is
    placed 12 times and what that makes in all. The plate is exempted by leaving it out."""
    bodies = BOLTS + BLOCKS
    payload = mesh_payload(tmp_path / "cap", G01, g01["topo"], g01["prepared"],
                           {"global_settings": QUADRATIC, "bodies": bodies},
                           max_tets_per_part=200)
    rc, ev = failed(tmp_path / "cap", payload)
    err = next(e for e in ev if e["event"] == "error")
    assert rc == 2 and part_cap.is_cap_error(err["error"])
    row = err["part_cap"][0]
    assert row["body"] == 2 and row["instances"] == 12 and row["cap"] == 200
    msg = err["error"]
    assert "Body 'M5_bolt' (volume 2)" in msg
    assert f"This part is placed 12 times in the assembly and meshed once: {12 * row['elements']:,} tetrahedra" in msg
    assert "the cap applies to each placement" in msg and msg.endswith("No mesh was written.")
    assert part_cap.diagnostics(msg)["entities"] == [{"dim": 3, "tag": 2}]
    # no copy is ever counted or named on its own
    assert {r["body"] for r in err["part_cap"]} <= {2, 14}
    # a part placed once reads as before
    one = part_cap.message(part_cap.over_cap({7: 900}, 200, 2, "tetrahedral", 1.0, 0.1, {7: "x"}, placed={7: 1}), "mesh")
    assert "placed" not in one
    many = part_cap.over_cap({7: 900}, 200, 2, "tetrahedral", 1.0, 0.1, {7: "x"}, placed={7: 3})
    assert many[0]["instances"] == 3 and "placed 3 times" in part_cap.message(many, "estimate")


def test_5b_cap_helpers_leave_the_copies_hidden(model):
    """The fail-fast pre-check hides and shows bodies; with an instancing plan the copies stay hidden afterwards and
    are neither candidates nor counted."""
    notes, diag = model
    p = instancing.plan(notes["instances"], diag)
    instancing.hide(p)
    gmsh.option.setNumber("Mesh.MeshSizeMax", diag / 20)
    assert part_cap._volumes(p) == [1, 2, 14, 18, 19]
    counts = part_cap.precheck(10**7, 1, "tetrahedral", diag / 20, diag / 200, candidates=[1, 2], instances=p)
    assert sorted(counts) == [1, 2]
    assert gmsh.option.getNumber("Mesh.MeshOnlyVisible") == 1
    assert [b for b in range(1, 20) if not gmsh.model.getVisibility(3, b)] == sorted(p.hidden)
    gmsh.model.mesh.generate(2)
    est = part_cap.surface_estimates(instances=p)
    assert sorted(est) == [1, 2, 14, 18, 19] and all(n > 0 for n in est.values())
    # the copies carry no surface mesh: gmsh did not mesh what the plan hid
    assert all(len(gmsh.model.mesh.getElements(2, int(f))[0]) == 0 for b in p.hidden for f in p.entities[b][2])
    with pytest.raises(part_cap.PartCapError) as e:
        part_cap.check_surface(50, 1, "tetrahedral", diag / 20, diag / 200, {2: "M5_bolt"}, instances=p)
    assert {r["body"]: r.get("instances") for r in e.value.rows}[2] == 12


# ---- who is meshed and who is copied -------------------------------------------------------------------------------
def test_controls_act_on_the_family_and_follow_bodies_left_out(model, g01):
    notes, diag = model
    topo = g01["topo"]
    face = lambda body, k: topo["bodies"][body - 1]["face_tags"][k]    # noqa: E731
    edge = lambda body, k: topo["bodies"][body - 1]["edge_tags"][k]    # noqa: E731
    p = instancing.plan(notes["instances"], diag, unique=[3])
    # a face, an edge or the body of a copy: the same entity of the body that is meshed
    assert p.targets(2, face(9, 4)) == [face(2, 4)] and p.targets(1, edge(13, 7)) == [edge(2, 7)] and p.targets(3, 17) == [14]
    # the body made unique keeps its controls; a body of no family and an unknown tag are left as they are
    assert p.targets(2, face(3, 4)) == [face(3, 4)] and p.targets(3, 3) == [3]
    assert p.targets(2, face(1, 0)) == [face(1, 0)] and p.targets(2, 99999) == [99999]
    s = MeshSettings(
        sizing_controls=[{"kind": "face", "entities": [{"dim": 2, "tag": face(9, 4)}, {"dim": 2, "tag": face(5, 4)}, {"dim": 2, "tag": face(1, 0)}]},
                         {"kind": "body", "entities": [{"dim": 3, "tag": 16}]}],
        inflation_controls=[{"method": "graded_refinement", "scope": "faces", "entities": [{"dim": 2, "tag": face(15, 1)}]}],
        virtual_topology=[{"dim": 2, "tags": [face(4, 0), face(4, 1)]}, {"dim": 2, "tags": [face(7, 1), face(7, 0)]}],
        named_selections=[{"name": "n", "entities": [{"dim": 2, "tag": face(9, 4)}]}])
    out = instancing.map_settings(s, p)
    assert [(e.dim, e.tag) for e in out.sizing_controls[0].entities] == [(2, face(2, 4)), (2, face(1, 0))]   # two copies, one target
    assert [(e.dim, e.tag) for e in out.sizing_controls[1].entities] == [(3, 14)]
    assert [(e.dim, e.tag) for e in out.inflation_controls[0].entities] == [(2, face(14, 1))]
    assert [vt.tags for vt in out.virtual_topology] == [[face(2, 0), face(2, 1)]]          # the same virtual face, once
    assert out.named_selections[0].entities[0].tag == face(9, 4)                           # selections stay where they are
    assert instancing.map_settings(MeshSettings(), p) is not None
    # bodies left out of the mesh (Bodies to mesh): the first body that is meshed carries the family, and a control
    # on a body left out acts on it
    q = instancing.plan(notes["instances"], diag, keep=[1, 4, 5, 9, 14])
    assert q.copies == {4: [5, 9]} and q.source == {1: 1, 4: 4, 5: 4, 9: 4, 14: 14}
    assert q.targets(3, 2) == [4] and q.targets(2, face(13, 3)) == [face(4, 3)] and q.targets(3, 16) == [14]
    # nothing repeated among the bodies that are meshed: no plan
    assert instancing.plan(notes["instances"], diag, keep=[1, 2, 14, 18]) is None


def test_regions_and_prism_layers_take_bodies_out_of_the_copying(model, g01):
    notes, diag = model
    topo = g01["topo"]
    c = topo["bodies"][3]["centroid"]            # bolt (3), body 4
    region = {"name": "R1", "box": [c[0] - 6, c[1] - 6, c[2] - 6, c[0] + 6, c[1] + 6, c[2] + 6]}
    p = instancing.plan(notes["instances"], diag, regions=[region], layered=[(2, topo["bodies"][15]["face_tags"][0])])
    # the bolt inside the region is meshed where it stands; the other 11 still share a mesh
    assert p.detached == [{"body": 4, "reason": "inside a refinement region ('R1')"}]
    assert p.source[4] == 4 and len(p.copies[2]) == 10 and p.targets(3, 4) == [4] and p.targets(3, 5) == [2]
    # the family of the layered face is meshed body by body, and a control on one block acts on all four
    assert p.one_by_one == {14} and 14 not in p.copies and all(p.source[b] == b for b in BLOCKS)
    assert p.targets(3, 16) == BLOCKS
    f = topo["bodies"][15]["face_tags"][2]
    assert p.targets(2, f) == [topo["bodies"][b - 1]["face_tags"][2] for b in BLOCKS]


def test_region_and_layers_through_the_worker(g01, tmp_path):
    topo = g01["topo"]
    c = topo["bodies"][3]["centroid"]
    run = mesh(tmp_path / "m", G01, topo, g01["prepared"], {
        "global_settings": {"element_order": 1, "fineness": 0.3, "deterministic": True},
        "refinement_regions": [{"name": "R1", "shape": "sphere", "center": c, "radius": 6, "element_size": 0.6, "transition_thickness": 1}],
        "inflation_controls": [{"scope": "body", "entities": [{"dim": 3, "tag": 15}], "first_layer_thickness": 0.1, "num_layers": 3}]})
    s = run["summary"]
    rows = per_body(s)
    assert s["instancing"]["detached"] == [{"body": 4, "reason": "inside a refinement region ('R1')"}]
    assert rows[4]["elements"] > 2 * rows[2]["elements"] and "mesh_of" not in rows[4]
    assert [rows[b].get("mesh_of") for b in BOLTS] == [None, 2, None] + [2] * 9
    # the four blocks each carry their own extruded layers (prisms), none is a copy
    assert s["element_counts"].get("C3D6", 0) > 0 and all("mesh_of" not in rows[b] for b in BLOCKS)
    assert any("4 bodies of 1 shape(s) carry prism inflation layers and are meshed one by one" in t for t in logs(run))


def test_instancing_off_meshes_every_body_and_the_meshed_bodies_keep_their_mesh(g01):
    """mode "off": no copies, said so in the summary. With instancing on, the bodies gmsh meshes get the mesh they get
    when every body is meshed: the same tets for the first bodies, within a tet or two for the later ones (gmsh's point
    insertion carries state from one volume to the next: Bracket_R 377 vs 378). Copying changes only the copies."""
    off, on = g01["off"]["summary"], g01["base"]["summary"]
    assert off["instancing"] == {"enabled": False, "reason": "instanced meshing is off in the settings"}
    rows_off, rows_on = per_body(off), per_body(on)
    assert all("mesh_of" not in r for r in rows_off.values())
    assert rows_on[1]["elements"] == rows_off[1]["elements"] and rows_on[2]["elements"] == rows_off[2]["elements"]
    for b in (14, 18, 19):
        assert abs(rows_on[b]["elements"] - rows_off[b]["elements"]) <= 0.01 * rows_off[b]["elements"], b
    # meshed one by one, the turned bolts come out with slightly different meshes; all are valid either way
    assert len({rows_off[b]["elements"] for b in BOLTS}) > 1
    assert abs(on["num_elements"] - off["num_elements"]) < 0.05 * off["num_elements"]
    assert on["gates"]["failed_elements"] == off["gates"]["failed_elements"] == 0


def test_estimate_counts_every_instance(g01, tmp_path):
    topo = g01["topo"]
    est = {}
    for name, extra in (("on", {}), ("off", {"instancing": {"mode": "off"}})):
        job = tmp_path / name
        ev = run_worker("mesh0_mesher.worker.mesh_worker", job,
                        {**mesh_payload(job, G01, topo, g01["prepared"], {"global_settings": QUADRATIC, **extra}), "mode": "estimate"})
        est[name] = result_of(ev)["estimate"]
    # triangles of a meshed body count once per body that carries its mesh: the estimate is that of the whole assembly
    assert est["on"]["surface_elements"] == pytest.approx(est["off"]["surface_elements"], rel=0.03)
    assert est["on"]["elements"] == pytest.approx(est["off"]["elements"], rel=0.05)
    assert est["on"]["elements"] == pytest.approx(g01["base"]["summary"]["num_elements"], rel=0.5)


def test_a_crossing_meshed_body_goes_with_its_copies(model, monkeypatch):
    notes, diag = model
    names = {b: f"b{b}" for b in range(1, 20)}
    p = instancing.plan(notes["instances"], diag)
    monkeypatch.setattr(mw.intersect, "crossing_bodies", lambda: {14: {"pairs": 2, "faces": [165, 166]}})
    monkeypatch.setattr(mw, "SKIP_LIMIT", 0.25)
    warnings: list[str] = []
    gone = mw._skip_crossing_bodies(names, warnings, lambda t, level="info": None, 0.5, p)
    # the block that is meshed and the three that would get its mesh
    assert gone == BLOCKS and 14 not in p.copies and not (set(BLOCKS) & p.hidden) and not (set(BLOCKS) & set(p.source))
    assert sorted(v for _, v in gmsh.model.getEntities(3)) == [b for b in range(1, 20) if b not in BLOCKS]
    assert warnings[0].startswith("4 bodies were left out of the volume mesh") and "'b14' (volume 14) with the 3 other bodies of its shape" in warnings[0]
    # above the limit the job stops, counting every body: 12 bolts of the 15 left
    monkeypatch.setattr(mw.intersect, "crossing_bodies", lambda: {2: {"pairs": 1, "faces": [20]}})
    with pytest.raises(mw.CrossingBodiesError) as e:
        mw._skip_crossing_bodies(names, warnings, lambda t, level="info": None, 0.5, p)
    assert str(e.value).startswith("12 of 15 bodies have a surface mesh that crosses itself")
    assert "'b2' (volume 2) with the 11 other bodies of its shape" in str(e.value)


def test_local_sizes_stay_on_their_own_bodies():
    """own_bodies_only: a face size on one of two touching boxes refines that box and leaves its neighbour as it is
    without the control; without the flag (every import that is not instanced) it grades into the neighbour as before."""
    from mesh0_mesher.worker.sizing import build_fields

    def tets(control: bool, own: bool) -> dict[int, int]:
        init_gmsh(1, 0)
        try:
            gmsh.model.add("t")
            gmsh.model.occ.addBox(0, 0, 0, 10, 10, 10)
            gmsh.model.occ.addBox(10, 0, 0, 10, 10, 10)
            gmsh.model.occ.synchronize()
            gmsh.option.setNumber("Mesh.MeshSizeMax", 2.5)
            gmsh.option.setNumber("Mesh.MeshSizeMin", 0.25)
            gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 0)
            gmsh.option.setNumber("Mesh.Algorithm3D", 1)
            touching = next(f for _, f in gmsh.model.getEntities(2)
                            if list(gmsh.model.getAdjacencies(2, f)[0]) == [1] and abs(gmsh.model.occ.getCenterOfMass(2, f)[0] - 10) < 1e-9)
            s = MeshSettings(sizing_controls=[{"kind": "face", "entities": [{"dim": 2, "tag": touching}], "element_size": 0.5}] if control else [])
            faces, edges, vols, pts = ({t for _, t in gmsh.model.getEntities(d)} for d in (2, 1, 3, 0))
            build_fields(s, 2.5, 0.25, faces, edges, vols, pts, own_bodies_only=own)
            gmsh.model.mesh.generate(3)
            return {v: sum(len(t) for t in gmsh.model.mesh.getElements(3, v)[1]) for v in (1, 2)}
        finally:
            gmsh.finalize()

    plain, own, spread = tets(False, False), tets(True, True), tets(True, False)
    # (not equal to the tet: gmsh's point insertion is not independent from one volume to the next, 512 vs 511 here)
    assert own[1] > 3 * plain[1] and abs(own[2] - plain[2]) <= 0.02 * plain[2]
    assert spread[1] > 3 * plain[1] and spread[2] > 1.5 * plain[2]


# ---- exports -------------------------------------------------------------------------------------------------------
def test_msh_master_and_derived_export_hold_every_instance(g01, tmp_path):
    s = g01["base"]["summary"]
    rows = per_body(s)
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(str(g01["base"]["out"] / "mesh.msh"))
        counts = {v: sum(len(t) for t in gmsh.model.mesh.getElements(3, v)[1]) for _, v in gmsh.model.getEntities(3)}
        assert counts == {b: r["elements"] for b, r in rows.items()}
        tags, xyz, _ = gmsh.model.mesh.getNodes()
        assert len(tags) == s["num_nodes"]
        # the .msh carries the node and element numbers of the deck (as it does when nothing is copied)
        _, _, inp_parse, _ = oracles()
        deck = inp_parse.parse(g01["base"]["out"] / "mesh.inp")
        o = np.argsort(tags)
        assert np.array_equal(np.asarray(tags)[o], np.sort(deck.node_ids))
        assert np.abs(xyz.reshape(-1, 3)[o] - deck.coords[np.argsort(deck.node_ids)]).max() < 1e-6
        vol = np.concatenate(gmsh.model.mesh.getElements(3)[1])
        assert vol.max() - vol.min() + 1 == len(vol) == s["num_elements"]
        # every tip face of the 12 bolts carries its own triangles
        tri = [sum(len(t) for t in gmsh.model.mesh.getElements(2, f)[1]) for f in g01["tips"]]
        assert len(set(tri)) == 1 and tri[0] > 0
    finally:
        gmsh.finalize()
    vtk = tmp_path / "mesh.vtk"
    p = subprocess.run([sys.executable, "-m", "mesh0_mesher.worker.export_worker", str(g01["base"]["out"] / "mesh.msh"), str(vtk)],
                       cwd=ROOT, capture_output=True, text=True)
    assert p.returncode == 0 and vtk.stat().st_size > 100_000, p.stderr[-500:]
    head = vtk.read_text(errors="replace")[:400]
    assert f"POINTS {s['num_nodes']} " in head


# ---- settings ------------------------------------------------------------------------------------------------------
def test_settings_model_and_references(g01):
    assert MeshSettings().instancing.mode == "auto" and MeshSettings().instancing.unique == []
    old = MeshSettings.model_validate({"global_settings": {"element_order": 2}})      # settings saved before PR-A3
    assert old.instancing.mode == "auto"
    s = MeshSettings.model_validate({"instancing": {"mode": "off", "unique": [{"dim": 3, "tag": 3}]}})
    assert s.instancing.mode == "off" and s.instancing.unique[0].tag == 3
    with pytest.raises(Exception):
        MeshSettings.model_validate({"instancing": {"mode": "sometimes"}})
    # instancing changes how the geometry is meshed, not the geometry: the hash does not move
    h = HealingSettings(**ON).model_dump()
    assert geometry_hash(b"x", h, []) == geometry_hash(b"x", h, None)
    # a body made unique carries a fingerprint and follows the geometry like any reference
    topo = g01["topo"]
    d = with_fingerprints(s.model_dump(), topo)
    assert d["instancing"]["unique"][0]["fingerprint"]["size"] == pytest.approx(topo["bodies"][2]["volume"])
    renumbered = json.loads(json.dumps(topo))
    for b in renumbered["bodies"]:
        b["tag"] = 20 - b["tag"]              # the same bodies under other tags
    new, report = remap_settings(d, topo, renumbered)
    assert [r["tag"] for r in new["instancing"]["unique"]] == [17] and not new["instancing"]["outdated"]
    assert any(i["owner_kind"] == "instancing" and i["new_tag"] == 17 for i in report["items"])


# ---- the service ---------------------------------------------------------------------------------------------------
def test_service_meshes_an_instanced_import_and_reports_it():
    from fastapi.testclient import TestClient

    from mesh0_mesher.main import app
    from test_api import wait_job

    client = TestClient(app)
    pid = client.post("/api/projects", json={"name": "wa3"}).json()["id"]
    try:
        s = client.get(f"/api/projects/{pid}/mesh-settings").json()
        assert s["instancing"] == {"mode": "auto", "unique": [], "outdated": False, "unresolved": []}
        client.put(f"/api/projects/{pid}/mesh-settings", json={"healing": ON})
        with G01.open("rb") as f:
            j = client.post(f"/api/projects/{pid}/geometry", files={"file": (G01.name, f, "application/step")}).json()
        assert wait_job(j["id"])["status"] == "succeeded"
        proj = client.get(f"/api/projects/{pid}").json()
        s = proj["mesh_settings"]
        s["global_settings"].update(element_order=1, fineness=0.2)
        s["instancing"]["unique"] = [{"dim": 3, "tag": 5}]
        m = client.post(f"/api/projects/{pid}/meshes", json={"name": "t", "settings": s}).json()
        j = wait_job(m["id"])
        assert j["status"] == "succeeded", j
        mesh_summary = next(x for x in client.get(f"/api/projects/{pid}/meshes").json() if x["name"] == "t")
        inst = mesh_summary["instancing"]
        assert inst["enabled"] and inst["copied_bodies"] == 13 and inst["detached"] == [{"body": 5, "reason": instancing.REASON_UNIQUE}]
        rows = per_body(mesh_summary)
        assert rows[3]["mesh_of"] == 2 and "mesh_of" not in rows[5] and mesh_summary["num_elements"] == sum(r["elements"] for r in rows.values())
        # the stored settings carry the fingerprint of the body made unique
        saved = client.get(f"/api/projects/{pid}/mesh-settings").json()["instancing"]["unique"]
        assert saved[0]["tag"] == 5
        assert client.get(f"/api/projects/{pid}/meshes/{mesh_summary['id']}/export/inp").status_code == 200
    finally:
        client.delete(f"/api/projects/{pid}")
