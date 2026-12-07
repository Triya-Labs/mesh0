"""Wave B, PR-B5: hex meshing in assemblies (worker/hex_sweep.py "Assemblies", worker/instancing.py, mesh_worker.py).

The six tests of docs/qa-audit/WAVE_B_PLAN.md section 5 (PR-B5), each proving its claim with an invariant, the corpus
manifest or the CalculiX solver:
  1. G01, an instanced import: every swept shape is swept once and copied; the element counts are the sums over the
     instances; turned copies keep positive Jacobians; "make unique" still gives a body a mesh of its own.
  2. C01 and D06: every body all hexahedra; touching bodies are joined by a *TIE; inp_validate passes; ccx solves.
  3. CalculiX oracle: the two-cantilever instance oracle of PR-A3 with swept C3D20R: both within 1.5 % of beam
     theory and equal to each other within 1e-6.
  4. C04, a swept body next to one that cannot be swept: each body with its method and the reason, the hex fraction
     reported, hexahedra tied to tetrahedra.
  5. A sweepable body set to tetrahedra stays so, also after a geometry change; a body set to swept in a tet job.
  6. The pilot's --try-hex row is graded per body (the pilot models themselves run in bench_wave_b.py and PR-B6).

A tie is proven by what it promises: every slave node moves exactly like the point of the master face under it (the
master face's own shape functions), which the nearest-node comparison of the solver oracle only approximates.

Run time: every worker job of this file runs once, four at a time, in the `runs` fixture.
"""
from __future__ import annotations

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pytest

from mesh0_mesher.models import MeshSettings
from mesh0_mesher.remap import remap_settings, with_fingerprints
from mesh0_mesher.worker import hex_sweep, quad_source
from test_wa2_assembly_instancing import G01, ON, geometry
from test_wa3_instanced_mesh import BAR, BLOCKS, BOLTS, MOVE, TURN, logs, mesh, per_body, placement, solve_bars, write_bars
from test_wb2_sweep_one_to_one import GATE_MEDIAN, GATE_MIN, GEOMS, built, corpus, wait, worker

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]
HEX = {"element_type": "hexahedral", "element_order": 2, "deterministic": True}
HEX_TYPES = {"C3D20R"}
TIE_WARNING = "they are not meshed as blocks of one mesh, so they share no nodes and each contact is joined by a tie (*TIE)"

pytestmark = pytest.mark.skipif(not GEOMS or not G01.exists(), reason="QA corpus not present")


def oracles():
    sys.path.insert(0, str(REPO))
    try:
        from tests.agentic.oracles import ccx_check, common, elements, inp_parse, inp_validate
    except Exception as e:  # pragma: no cover - the oracles live in the repository, outside the service package
        pytest.skip(f"oracles not importable: {e}")
    return ccx_check, common, elements, inp_parse, inp_validate


# ---- jobs --------------------------------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def runs(tmp_path_factory) -> dict:
    """Every worker job of this file: {"summary", "events", "out"} by name, the topologies of the two instanced
    imports, and what the service did in test 5."""
    base = tmp_path_factory.mktemp("wb5")
    bars = base / "bars.step"
    write_bars(bars)                       # gmsh in this process: before the threads start
    stepped, half = stepped_on_plate(base / "stepped_on_plate.brep"), built(base, "half_disc")

    def raw(name: str, gid: str | Path, gs: dict, env: dict | None = None, **settings) -> dict:
        rc, events, out = worker(base / name, gid if isinstance(gid, Path) else corpus(gid), {"global_settings": {**HEX, **gs}, **settings}, env=env)
        assert rc == 0, [e for e in events if e["event"] == "error"]
        return {"summary": next(e for e in events if e["event"] == "result")["summary"], "events": events, "out": out}

    # PR-B4 meshes touching sweepable bodies as blocks of one conformal mesh (tests/test_wb4_multizone.py). The ties of
    # this file are what such bodies get when they have no common lattice: the jobs that test them switch the blocks off
    tied = {hex_sweep.GROUPS_ENV: "0"}
    with ThreadPoolExecutor(4) as pool:
        geo = {"g01": pool.submit(geometry, base, G01, ON, "g01_geometry"), "bars": pool.submit(geometry, base, bars, ON, "bars_geometry")}
        jobs = {
            "c01": pool.submit(raw, "c01", "C01", {"size_mode": "manual", "max_size": 10.0}, env=tied),
            "d06": pool.submit(raw, "d06", "D06", {}),
            "c04": pool.submit(raw, "c04", "C04", {"size_mode": "manual", "max_size": 5.0}, env=tied),
            # a tet job in which one body (the pin of C05) is chosen to be swept
            "c05": pool.submit(raw, "c05", "C05", {"element_type": "tetrahedral"},
                               hex_methods=[{"id": "hxm_auto", "method": "auto", "bodies": [{"dim": 3, "tag": 2}]}]),
        }
        jobs["stepped"] = pool.submit(raw, "stepped", stepped, {"size_mode": "manual", "max_size": 2.5}, env=tied)
        # no time at all for the gmsh rungs: the half disc has no source by rule
        jobs["late"] = pool.submit(raw, "late", half, {"element_order": 1, "deterministic": False}, env={quad_source.JOB_BUDGET_ENV: "0"})
        jobs["service"] = pool.submit(service_flow)
        topo, _, prepared = geo["g01"].result()
        g01 = {"global_settings": {**HEX, "fineness": 0.4}}
        jobs["g01"] = pool.submit(mesh, base / "g01", G01, topo, prepared, g01)
        jobs["unique"] = pool.submit(mesh, base / "unique", G01, topo, prepared, {**g01, "instancing": {"unique": [{"dim": 3, "tag": 16}]}})
        bars_topo, _, bars_out = geo["bars"].result()
        jobs["bars"] = pool.submit(mesh, base / "bars", bars, bars_topo, bars_out, {"global_settings": {**HEX, "size_mode": "manual", "max_size": 8.0}},
                                   body_names={"1": "bar", "2": "bar turned"})
        return {"topo": topo, "bars_topo": bars_topo, "base": base, **{k: f.result() for k, f in jobs.items()}}


def stepped_on_plate(path: Path) -> Path:
    """A plate 20 x 20 x 5 under a stepped block (20 x 20 x 5 with a 10 x 10 x 10 boss on it): two bodies of one file
    that share the plate's top face. No corpus file has a stacked body in contact with another body."""
    import gmsh

    from mesh0_mesher.worker.geometry_io import init_gmsh

    init_gmsh(1, 0)
    try:
        occ = gmsh.model.occ
        occ.addBox(0, 0, 0, 20, 20, 5)
        occ.fuse([(3, occ.addBox(0, 0, 5, 20, 20, 5))], [(3, occ.addBox(5, 5, 10, 10, 10, 10))])
        occ.synchronize()
        assert len(gmsh.model.getEntities(3)) == 2
        gmsh.write(str(path))
    finally:
        gmsh.finalize()
    return path


def service_flow() -> dict:
    """C05 through the service: tetrahedra chosen for its pin, the recipe, a rebuild of the geometry, a hex job. Returns
    what test 5 reads."""
    from fastapi.testclient import TestClient

    from mesh0_mesher.main import app

    client = TestClient(app)
    pid = client.post("/api/projects", json={"name": "wb5"}).json()["id"]
    f: dict = {}
    try:
        path = corpus("C05")
        with path.open("rb") as fh:
            j = client.post(f"/api/projects/{pid}/geometry", files={"file": (path.name, fh, "application/step")}).json()
        assert wait(client, j["id"])["status"] == "succeeded"
        topo = client.get(f"/api/projects/{pid}/geometry/topology").json()
        f["pin"] = min(topo["bodies"], key=lambda b: b["volume"])
        s = client.get(f"/api/projects/{pid}/mesh-settings").json()
        f["empty"] = s["hex_methods"]
        s["global_settings"].update(HEX)
        s["hex_methods"] = [{"id": "hxm_tet", "method": "tet", "bodies": [{"dim": 3, "tag": f["pin"]["tag"]}]}]
        assert client.put(f"/api/projects/{pid}/mesh-settings", json=s).status_code == 200
        f["saved"] = client.get(f"/api/projects/{pid}/mesh-settings").json()["hex_methods"][0]
        f["steps"] = client.get(f"/api/projects/{pid}/geometry/recipe").json()["steps"]
        before = client.get(f"/api/projects/{pid}").json()["geometry"]["hash"]
        healing = {**s["healing"], "body_groups": [{"id": f"grp_{b['tag']}", "name": b["name"], "bodies": [{"dim": 3, "tag": b["tag"]}]} for b in topo["bodies"]]}
        j = client.post(f"/api/projects/{pid}/geometry/reprocess", json=healing).json()
        assert wait(client, j["id"])["status"] == "succeeded"
        proj = client.get(f"/api/projects/{pid}").json()
        f["hash"] = (before, proj["geometry"]["hash"])
        f["kept"] = proj["mesh_settings"]["hex_methods"][0]
        f["new_pin"] = min(client.get(f"/api/projects/{pid}/geometry/topology").json()["bodies"], key=lambda b: b["volume"])
        j = client.post(f"/api/projects/{pid}/meshes", json={"name": "wb5", "settings": proj["mesh_settings"]}).json()
        f["job"] = wait(client, j["id"])
        f["mesh"] = client.get(f"/api/projects/{pid}/meshes/{f['job']['result']['mesh_id']}").json() if f["job"]["status"] == "succeeded" else None
    finally:
        client.delete(f"/api/projects/{pid}")
    return f


def deck_of(out: Path):
    """(deck, row of every node id, {element id: (type, node rows)})."""
    _, _, _, inp_parse, _ = oracles()
    d = inp_parse.parse(out / "mesh.inp")
    index = np.full(int(d.node_ids.max()) + 1, -1, dtype=np.int64)
    index[d.node_ids] = np.arange(len(d.node_ids))
    return d, index, {int(e): (b.type, index[c]) for b in d.blocks for e, c in zip(b.ids, b.conn)}


def body_sets(d, names: list[str] | None = None) -> list[str]:
    sets = [k for k in d.elsets if k.startswith("BODY_")]
    assert names is None or len(sets) == len(names)
    return sets


def scaled_jacobians(d, elements: dict, elset: str) -> np.ndarray:
    """Smallest corner scaled Jacobian of each hexahedron of an element set, by the audit oracle."""
    _, common, _, _, _ = oracles()
    conn = np.array([elements[int(e)][1][:8] for e in d.elsets[elset]])
    return common.corner_jacobians("hex", np.asarray(d.coords, dtype=float)[conn]).min(axis=1)


def validated(run: dict, expect: dict) -> dict:
    """Every inp_validate check of the deck: none fails. Returns {check: status}."""
    _, _, _, _, inp_validate = oracles()
    rep = inp_validate.validate({"inp": str(run["out"] / "mesh.inp"), "summary": run["summary"], "expect": expect})
    status = {c["name"]: c["status"] for c in rep.checks}
    assert [n for n, st in status.items() if st == "fail"] == [], [c for c in rep.checks if c["status"] == "fail"]
    return status


def solved(run: dict, work: Path, fixed: dict, load: dict) -> tuple[object, dict]:
    """The deck through CalculiX (solver oracle): (report, displacement by node id)."""
    ccx_check, _, _, _, _ = oracles()
    if not ccx_check.find_ccx():
        pytest.skip("CalculiX (ccx) is not installed")
    rep = ccx_check.run({"inp": str(run["out"] / "mesh.inp"), "fixed": fixed, "load": load, "timeout_s": 120, "workdir": str(work)})
    (frd,) = list(work.glob("*.frd"))
    return rep, ccx_check.parse_frd_disp(frd)


def tie_jumps(out: Path, disp: dict) -> dict[str, tuple[int, float]]:
    """What a tie promises, per tie of the deck: (slave nodes, largest |u_slave - u_master at that point| over the
    largest slave displacement), the master value interpolated with the master face's own shape functions."""
    ccx_check, _, elements, inp_parse, _ = oracles()
    d = inp_parse.parse(out / "mesh.inp")
    t = elements.build(d)
    index = {int(v): i for i, v in enumerate(d.node_ids)}
    xyz = np.asarray(d.coords, dtype=float)
    u = lambda rows: np.array([disp[int(d.node_ids[r])] for r in rows])   # noqa: E731
    found = {}
    for tie in d.ties:
        master = ccx_check.select_faces(d, t, {"surface": tie["master"]}, {})
        slave = np.unique(np.concatenate(ccx_check.select_faces(d, t, {"surface": tie["slave"]}, {})))
        centres = np.array([xyz[f].mean(axis=0) for f in master])
        worst = 0.0
        for row in slave:
            x, value = xyz[row], None
            for j in np.argsort(((centres - x) ** 2).sum(axis=1))[:12]:
                face = xyz[master[j]]
                n = len(face)
                tri = n in (3, 6)
                xi = np.array([1 / 3, 1 / 3]) if tri else np.zeros(2)
                for _ in range(30):        # the point of the face nearest to the slave node (Newton on its shape functions)
                    shape, dshape = ccx_check._shape(n, *xi)
                    step = np.linalg.lstsq((dshape.T @ face).T, x - shape @ face, rcond=None)[0]
                    xi = xi + step
                    if np.abs(step).max() < 1e-13:
                        break
                shape, _ = ccx_check._shape(n, *xi)
                inside = (xi.min() >= -1e-6 and xi.sum() <= 1 + 1e-6) if tri else np.abs(xi).max() <= 1 + 1e-6
                if inside and np.linalg.norm(shape @ face - x) < 1e-6:
                    value = shape @ u(master[j])
                    break
            assert value is not None, f"slave node {int(d.node_ids[row])} of {tie['name']} lies on no master face"
            worst = max(worst, float(np.linalg.norm(u([row])[0] - value)))
        found[tie["name"]] = (len(slave), worst / float(np.abs(u(slave)).max()))
    assert index and len(found) == len(d.ties)
    return found


# ---- 1. swept shapes are swept once and copied ---------------------------------------------------------------------------
def test_1_g01_swept_once_per_shape_and_copied(runs):
    s, topo = runs["g01"]["summary"], runs["topo"]
    rows = per_body(s)
    assert sorted(rows) == list(range(1, 20)) and s["instancing"]["enabled"]
    # the block is swept once (body 14) and the three other blocks carry that mesh; the plate is swept on its own
    assert rows[14]["method"] == "sweep" and "mesh_of" not in rows[14] and rows[1]["method"] == "sweep" and rows[1]["source_rung"] == "grid"
    for b in BLOCKS[1:]:
        assert rows[b]["mesh_of"] == 14 and rows[b]["method"] == "sweep" and rows[b]["hex_fraction"] == 1.0
        for key in ("elements", "source_rung", "source_quads", "layers", "length"):
            assert rows[b][key] == rows[14][key], (b, key)
        assert rows[b]["scaled_jacobian"] == pytest.approx(rows[14]["scaled_jacobian"], abs=1e-9)   # measured on the copy, at its place
    # a copy's sweep direction and end faces are its own: the block's, turned with the body
    for b in BLOCKS[1:]:
        m = placement(topo, b)
        assert np.allclose(rows[b]["axis"], m[:, :3] @ np.array(rows[14]["axis"]), atol=1e-9)
        assert set(rows[b]["source_faces"]) | set(rows[b]["target_faces"]) <= set(topo["bodies"][b - 1]["face_tags"])
        assert not set(rows[b]["source_faces"]) & set(rows[14]["source_faces"])
    # the bolts are one family too, swept as a stack of prisms (PR-B3) once and copied; so is every other body
    assert rows[2]["method"] == "sweep" and rows[2]["class"] == "stacked" and "mesh_of" not in rows[2]
    for b in BOLTS[1:]:
        assert rows[b]["mesh_of"] == 2 and rows[b]["method"] == "sweep" and rows[b]["class"] == "stacked"
        assert rows[b]["elements"] == rows[2]["elements"] and rows[b]["layers_per_interval"] == rows[2]["layers_per_interval"]
        assert np.allclose(rows[b]["axis"], placement(topo, b)[:, :3] @ np.array(rows[2]["axis"]), atol=1e-9)
    assert all(r["method"] == "sweep" for r in rows.values()) and s["hex"]["hex_fraction"] == 1.0
    # counts: the sums over all 19 bodies, hexahedra and tetrahedra apart
    swept = [b for b in rows if rows[b]["method"] == "sweep"]
    hexes = sum(rows[b]["elements"] for b in swept)
    assert s["num_elements"] == sum(r["elements"] for r in rows.values())
    assert s["element_counts"].get("C3D20R") == hexes == s["hex"]["swept_elements"] and hexes >= 4 * rows[14]["elements"] + rows[1]["elements"]
    assert s["element_counts"].get("C3D10", 0) == s["num_elements"] - hexes and set(s["element_counts"]) <= {"C3D10", "C3D20R"}
    h = s["hex"]
    assert h["swept_bodies"] == len(swept) and h["tet_bodies"] == 19 - len(swept) and h["hex_fraction"] == pytest.approx(hexes / s["num_elements"])
    assert h["meshed_swept_bodies"] == len([b for b in swept if "mesh_of" not in rows[b]]) and "ties" not in h   # placed bodies share nothing
    # the deck: each swept body's element set is all hexahedra with positive Jacobians, the copies' equal to the source's
    d, _, elements = deck_of(runs["g01"]["out"])
    sets = body_sets(d, topo["bodies"])
    for b in swept:
        assert {elements[int(e)][0] for e in d.elsets[sets[b - 1]]} == HEX_TYPES and len(d.elsets[sets[b - 1]]) == rows[b]["elements"]
    sj = {b: scaled_jacobians(d, elements, sets[b - 1]) for b in BLOCKS}
    turned = 0
    for b in BLOCKS[1:]:
        turned += int(not np.allclose(placement(topo, b)[:, :3], np.eye(3), atol=1e-6))
        assert sj[b].min() > 0 and np.allclose(sj[b], sj[14], atol=1e-9)
        assert sj[b].min() >= GATE_MIN and np.median(sj[b]) >= GATE_MEDIAN
    assert turned == 3                      # 90, 180 and 37 degrees about z
    truth = GEOMS["G01"]["truth"]
    status = validated(runs["g01"], {"order": 2, "volume": truth["volume"]})
    for name in ("winding_positive_jacobian", "mesh_volume_vs_truth", "body_elsets_disjoint", "body_elsets_cover_solids", "element_count_vs_summary"):
        assert status[name] == "pass", name
    assert any(t.startswith("Swept meshing: ") for t in logs(runs["g01"]))


def test_1_make_unique_gives_a_swept_copy_its_own_mesh(runs):
    base, uniq = per_body(runs["g01"]["summary"]), per_body(runs["unique"]["summary"])
    # block (3) = body 16 is taken out of its family: swept itself, at its own place, with the same counts
    assert "mesh_of" not in uniq[16] and uniq[16]["method"] == "sweep" and uniq[16]["elements"] == base[14]["elements"]
    assert [uniq[b].get("mesh_of") for b in BLOCKS] == [None, 14, None, 14]
    h0, h1 = runs["g01"]["summary"]["hex"], runs["unique"]["summary"]["hex"]
    assert h1["meshed_swept_bodies"] == h0["meshed_swept_bodies"] + 1 and h1["swept_bodies"] == h0["swept_bodies"]
    assert runs["unique"]["summary"]["num_elements"] == runs["g01"]["summary"]["num_elements"]
    assert np.allclose(uniq[16]["axis"], base[16]["axis"], atol=1e-9)


# ---- 2. every body hexahedra, touching bodies tied -------------------------------------------------------------------------
def test_2_c01_two_swept_bodies_are_tied_and_solve(runs, tmp_path):
    run = runs["c01"]
    s = run["summary"]
    assert s["element_counts"] == {"C3D20R": s["num_elements"]} and s["hex"]["hex_fraction"] == 1.0 and s["hex"]["tet_bodies"] == 0
    assert [(b["method"], b["source_rung"]) for b in s["per_body"]] == [("sweep", "mapped")] * 2
    # the two boxes share their contact face in the CAD model; each keeps its own nodes on it and one tie joins them
    assert s["hex"]["ties"] == 1
    assert any(w.startswith("2 swept bodies touch each other: " + TIE_WARNING) and "Body 1 to Body 2" in w for w in s["warnings"])
    d, _, elements = deck_of(run["out"])
    assert [t["name"] for t in d.ties] == ["TIE1"]
    lower, upper = ({int(n) for e in d.elsets[k] for n in elements[int(e)][1]} for k in body_sets(d, [1, 2]))
    assert not lower & upper                         # no node belongs to both bodies: no pyramids, no mixed faces
    status = validated(run, {"order": 2, "volume": GEOMS["C01"]["truth"]["volume"]})
    for name in ("tie[TIE1].coincident", "tie[TIE1].no_shared_nodes", "coincident_nodes", "surface_faces_on_boundary"):
        assert status[name] == "pass", name
    # ccx: clamped under the lower box, pushed and sheared on top of the upper one: the load passes through the tie
    plane = lambda z: {"plane": {"point": [0, 0, z], "normal": [0, 0, 1], "tol": 1e-6}}   # noqa: E731
    rep, disp = solved(run, tmp_path, plane(0), {"on": plane(100), "force": [300, 0, -1000]})
    assert rep.status == "pass", rep.to_json()
    ((n, jump),) = tie_jumps(run["out"], disp).values()
    assert n >= 96 and jump <= 1e-5, (n, jump)


def test_2_a_stacked_body_is_tied_to_the_body_it_stands_on(runs, tmp_path):
    run = runs["stepped"]
    s = run["summary"]
    rows = per_body(s)
    assert {r["class"] for r in rows.values()} == {"one_to_one", "stacked"} and all(r["method"] == "sweep" for r in rows.values())
    assert s["element_counts"] == {"C3D20R": s["num_elements"]} and s["hex"]["ties"] == 1 and s["gates"]["verdict"] == "pass"
    block = next(r for r in rows.values() if r["class"] == "stacked")
    assert block["cap_levels"] == 3 and len(block["layers_per_interval"]) == 2
    for r in rows.values():
        assert r["scaled_jacobian"]["min"] >= GATE_MIN and r["scaled_jacobian"]["median"] >= GATE_MEDIAN
    d, _, elements = deck_of(run["out"])
    assert [t["name"] for t in d.ties] == ["TIE1"]
    plate, upper = ({int(n) for e in d.elsets[k] for n in elements[int(e)][1]} for k in body_sets(d, [1, 2]))
    assert not plate & upper
    status = validated(run, {"order": 2, "volume": 20 * 20 * 10 + 10 * 10 * 10})
    for name in ("tie[TIE1].coincident", "tie[TIE1].no_shared_nodes", "coincident_nodes", "surface_faces_on_boundary"):
        assert status[name] == "pass", name
    # ccx: clamped under the plate, pushed and sheared on top of the boss: the load passes through the tie
    plane = lambda z: {"plane": {"point": [0, 0, z], "normal": [0, 0, 1], "tol": 1e-6}}   # noqa: E731
    rep, disp = solved(run, tmp_path, plane(0), {"on": plane(20), "force": [300, 0, -1000]})
    assert rep.status == "pass", rep.to_json()
    ((n, jump),) = tie_jumps(run["out"], disp).values()
    assert n >= 64 and jump <= 1e-5, (n, jump)


def test_2_d06_every_body_is_swept_and_the_deck_solves(runs, tmp_path):
    run = runs["d06"]
    s = run["summary"]
    assert s["element_counts"] == {"C3D20R": s["num_elements"]} and s["hex"]["hex_fraction"] == 1.0
    assert [(b["method"], b["source_rung"]) for b in s["per_body"]] == [("sweep", "grid"), ("sweep", "disc"), ("sweep", "mapped")]
    assert all(b["scaled_jacobian"]["min"] >= GATE_MIN and b["scaled_jacobian"]["median"] >= GATE_MEDIAN for b in s["per_body"])
    assert "ties" not in s["hex"] and deck_of(run["out"])[0].ties == []     # its bodies do not touch: nothing to tie
    assert not any("*TIE" in w for w in s["warnings"])
    validated(run, {"order": 2, "volume": GEOMS["D06"]["truth"]["volume"]})
    plane = lambda z: {"plane": {"point": [0, 0, z], "normal": [0, 0, 1], "tol": 1e-6}}   # noqa: E731
    rep, _ = solved(run, tmp_path, plane(0), {"on": plane(30), "force": [50, 0, -500]})   # all three stand on z = 0; the pin is loaded
    assert rep.status == "pass", rep.to_json()


# ---- 3. CalculiX oracle: two instances of one cantilever, swept ------------------------------------------------------------
def test_3_two_swept_cantilevers_match_beam_theory_and_each_other(runs):
    ccx_check, _, _, _, _ = oracles()
    if not ccx_check.find_ccx():
        pytest.skip("CalculiX (ccx) is not installed")
    run, topo = runs["bars"], runs["bars_topo"]
    s = run["summary"]
    rows = per_body(s)
    assert rows[2]["mesh_of"] == 1 and rows[1]["method"] == rows[2]["method"] == "sweep"
    assert s["element_counts"] == {"C3D20R": 2 * rows[1]["elements"]} and s["hex"]["meshed_swept_bodies"] == 1
    assert np.allclose(placement(topo, 2)[:, :3], TURN, atol=1e-9)
    validated(run, {"order": 2, "volume": 2 * BAR[0] * BAR[1] * BAR[2]})
    tip_a, tip_b = solve_bars(run["out"] / "mesh.inp", runs["base"] / "ccx_bars", [("BODY_BAR", np.eye(3), np.zeros(3)), ("BODY_BAR_TURNED", TURN, MOVE)])
    ref = ccx_check.cantilever_deflection({"length": BAR[0], "width": BAR[1], "height": BAR[2]}, ccx_check.STEEL, 1000.0)["total"]
    assert ref == pytest.approx(0.95967, abs=1e-5)
    # gate B-ORACLE "instances": both within 1.5 % of Timoshenko, equal to each other within 1e-6 relative
    assert abs(tip_a - ref) <= 0.015 * ref and abs(tip_b - ref) <= 0.015 * ref, (tip_a, tip_b, ref)
    assert abs(tip_b - tip_a) <= 1e-6 * tip_a, (tip_a, tip_b)


# ---- 4. a swept body next to one that is not -------------------------------------------------------------------------------
def test_4_c04_hexahedra_tied_to_tetrahedra_with_the_method_of_each_body(runs, tmp_path):
    run = runs["c04"]
    s = run["summary"]
    base, block1, block2 = s["per_body"]
    # the blocks stand on the base: their contact divides the base's top face, so the base cannot be swept and says so
    assert base["method"] == "tet" and base["hex_fraction"] == 0.0 and base["reason"]["code"] in ("wall_imprint", "wall_split", "ends_differ")
    assert "share-topology groups" in base["reason"]["text"] and base["divided_by"] in (2, 3)
    assert block1["method"] == block2["method"] == "sweep" and block1["hex_fraction"] == 1.0 and block1["scaled_jacobian"]["min"] >= GATE_MIN
    # a body is all hexahedra or all tetrahedra, and the fraction is reported
    d, _, elements = deck_of(run["out"])
    kinds = [{elements[int(e)][0] for e in d.elsets[k]} for k in body_sets(d, [1, 2, 3])]
    assert kinds == [{"C3D10"}, HEX_TYPES, HEX_TYPES] and set(s["element_counts"]) == {"C3D10", "C3D20R"}
    hexes = block1["elements"] + block2["elements"]
    assert s["element_counts"]["C3D20R"] == hexes and s["hex"]["hex_fraction"] == pytest.approx(hexes / s["num_elements"])
    assert (s["hex"]["swept_bodies"], s["hex"]["tet_bodies"], s["hex"]["ties"]) == (2, 1, 2)
    # no silent fallback and no silent tie
    assert any(w.startswith("Body 1 is meshed with tetrahedra, not swept hexahedra.") for w in s["warnings"])
    assert any(w.startswith("2 swept bodies touch 1 other body: " + TIE_WARNING) for w in s["warnings"])
    status = validated(run, {"order": 2, "volume": GEOMS["C04"]["truth"]["volume"]})
    assert all(status[f"tie[TIE{k}].{c}"] == "pass" for k in (1, 2) for c in ("coincident", "no_shared_nodes", "non_empty")) and status["coincident_nodes"] == "pass"
    # the manifest's scenario: the base clamped underneath, 1 kN up on each block; the load reaches it only through the ties
    sol = GEOMS["C04"]["truth"]["solver"]
    plane = lambda z: {"plane": {"point": [0, 0, z], "normal": [0, 0, 1], "tol": 1e-6}}   # noqa: E731
    rep, disp = solved(run, tmp_path, plane(0), {"on": plane(30), "force": [0, 0, 2000]})
    assert rep.status == "pass", rep.to_json()
    balance = next(c for c in rep.checks if c["name"] == "reaction_balance")
    assert balance["actual"][2] == pytest.approx(sol["expect"]["reaction_z"], rel=sol["expect"]["tolerance_rel"])
    jumps = tie_jumps(run["out"], disp)
    assert len(jumps) == 2 and all(n >= 30 and jump <= 1e-5 for n, jump in jumps.values()), jumps


def test_4_a_bare_edge_contact_keeps_tetrahedra(tmp_path):
    """Two boxes that meet along one edge: no tie can join nodes there, so both keep tetrahedra, which share them."""
    import gmsh

    from mesh0_mesher.worker.geometry_io import init_gmsh

    init_gmsh(1, 0)
    try:
        gmsh.model.add("edge")
        gmsh.model.occ.addBox(0, 0, 0, 10, 10, 10)
        gmsh.model.occ.addBox(10, 10, 0, 10, 10, 10)
        gmsh.model.occ.fragment([(3, 1)], [(3, 2)])
        gmsh.model.occ.synchronize()
        owners = hex_sweep.Owners([1, 2])
        assert owners.loose_contact(1) == 2 and owners.loose_contact(2) == 1 and owners.dividing_contact(1) is None
        assert [d for d, _ in owners.shared(1)] == [1, 0, 0]          # the edge and its two ends, no face
        gmsh.model.remove()
        gmsh.model.add("stack")                # a common face covers its own edges: nothing loose
        gmsh.model.occ.addBox(0, 0, 0, 10, 10, 10)
        gmsh.model.occ.addBox(0, 0, 10, 10, 10, 10)
        gmsh.model.occ.fragment([(3, 1)], [(3, 2)])
        gmsh.model.occ.synchronize()
        owners = hex_sweep.Owners([1, 2])
        assert owners.loose_contact(1) is None and owners.loose_contact(2) is None and [d for d, _ in owners.shared(1)].count(2) == 1
    finally:
        gmsh.finalize()
    assert "edge_contact" in hex_sweep.REASON_TEXT and "instanced" not in hex_sweep.REASON_TEXT and "shared" not in hex_sweep.REASON_TEXT


# ---- 5. the method of single bodies ------------------------------------------------------------------------------------------
def test_5_one_body_swept_in_a_tet_job(runs):
    s = runs["c05"]["summary"]
    plate, pin, third = s["per_body"]
    assert pin["method"] == "sweep" and pin["method_chosen"] == "auto" and pin["source_rung"] == "disc"
    assert plate["method"] == third["method"] == "tet" and plate["reason"]["code"] == "not_asked" and "method_chosen" not in plate
    assert s["hex"]["by_choice"] is True and (s["hex"]["swept_bodies"], s["hex"]["tet_bodies"]) == (1, 2)
    assert s["element_counts"]["C3D20R"] == pin["elements"] and s["element_counts"]["C3D10"] == plate["elements"] + third["elements"]
    # nobody asked for hexahedra on the other two: no "not swept" warning for them
    assert not any("not swept hexahedra" in w for w in s["warnings"])
    validated(runs["c05"], {"order": 2, "volume": GEOMS["C05"]["truth"]["volume"]})


def test_5_tetrahedra_chosen_for_a_body_survive_a_geometry_change(runs):
    """Through the service: the choice is stored, written into the Prep Recipe with the body's signature, follows the
    body through a rebuild of the geometry, and the hex job honours it."""
    f = runs["service"]
    pin, new_pin = f["pin"], f["new_pin"]
    assert f["empty"] == [] and (f["saved"]["id"], f["saved"]["method"], f["saved"]["enabled"], f["saved"]["outdated"]) == ("hxm_tet", "tet", True, False)
    # the recipe names the body by its signature
    (step,) = [x for x in f["steps"] if x["kind"] == "hex_method"]
    assert step["method"] == "tet" and step["bodies"][0]["size"] == pytest.approx(pin["volume"]) and step["bodies"][0]["kind"] == "body"
    # after the rebuild (every body in a share-topology group of its own) the entry still names the pin
    kept = f["kept"]
    assert f["hash"][0] != f["hash"][1]
    assert not kept["outdated"] and kept["unresolved"] == [] and [e["tag"] for e in kept["bodies"]] == [new_pin["tag"]]
    assert kept["bodies"][0]["fingerprint"]["size"] == pytest.approx(pin["volume"])
    assert f["job"]["status"] == "succeeded", f["job"]
    m = f["mesh"]
    rows = {b["tag"]: b for b in m["per_body"]}
    assert rows[new_pin["tag"]]["method"] == "tet" and rows[new_pin["tag"]]["reason"]["code"] == "chosen" and rows[new_pin["tag"]]["method_chosen"] == "tet"
    assert all(r["method"] == "sweep" for t, r in rows.items() if t != new_pin["tag"])
    assert m["hex"]["chosen_tet_bodies"] == 1 and (m["hex"]["swept_bodies"], m["hex"]["tet_bodies"]) == (2, 1)
    # chosen, not fallen back: no warning calls it a fallback
    assert not any("not swept hexahedra" in w for w in m["warnings"])


def test_5_the_choice_follows_renumbered_bodies_and_the_later_entry_wins(runs):
    topo = runs["topo"]
    s = MeshSettings.model_validate({"hex_methods": [{"method": "tet", "bodies": [{"dim": 3, "tag": 1}, {"dim": 3, "tag": 15}]},
                                                     {"method": "auto", "bodies": [{"dim": 3, "tag": 1}]},
                                                     {"method": "tet", "enabled": False, "bodies": [{"dim": 3, "tag": 14}]}]})
    assert s.hex_methods[0].id.startswith("hxm_")
    with pytest.raises(Exception):
        MeshSettings.model_validate({"hex_methods": [{"method": "blocks", "bodies": []}]})
    # a hex job: body 15 gets tetrahedra; body 1 was set back to automatic by the later entry; the disabled entry is ignored
    want, chosen = hex_sweep.wanted(s, True, list(range(1, 20)))
    assert chosen == {15: "tet", 1: "auto"} and want == set(range(1, 20)) - {15}
    # a tet job: only the bodies set to "auto" are swept
    want, chosen = hex_sweep.wanted(s, False, list(range(1, 20)))
    assert want == {1} and chosen == {15: "tet", 1: "auto"}
    # on an instanced import a choice on a copy acts on the body that is meshed (PR-A3's rule for every control)
    want, chosen = hex_sweep.wanted(s, True, list(range(1, 20)), lambda b: [14] if b in BLOCKS else [b])
    assert chosen == {14: "tet", 1: "auto"} and 14 not in want
    d = with_fingerprints(s.model_dump(), topo)
    renumbered = json.loads(json.dumps(topo))
    for b in renumbered["bodies"]:
        b["tag"] = 20 - b["tag"]
    new, report = remap_settings(d, topo, renumbered)
    assert [[r["tag"] for r in h["bodies"]] for h in new["hex_methods"]] == [[19, 5], [19], [6]] and not any(h["outdated"] for h in new["hex_methods"])
    assert any(i["owner_kind"] == "hex_method" and i["new_tag"] == 5 for i in report["items"])
    # a body that is gone is kept as unresolved and the entry is marked
    gone = json.loads(json.dumps(topo))
    gone["bodies"] = [b for b in gone["bodies"] if b["tag"] != 15]
    new, _ = remap_settings(d, topo, gone)
    assert new["hex_methods"][0]["outdated"] and [r["tag"] for r in new["hex_methods"][0]["unresolved"]] == [15]


# ---- 6. the pilot grades a hex job per body ------------------------------------------------------------------------------------
def test_6_pilot_try_hex_rows_are_graded_per_body(runs):
    sys.path.insert(0, str(REPO / "tests" / "agentic" / "pilot"))
    import report as R

    def row(run: dict) -> dict:           # what pilot_session.ts stores for --try-hex (hexSummary, hexBodies)
        s = run["summary"]
        return {"mode": "hex", "status": "succeeded", "verdict": s["gates"]["verdict"], "elements": s["num_elements"], "hex": s["hex"], "hex_bodies": s["per_body"]}

    g = R.grade_hex(row(runs["c04"]))
    assert (g["grade"], g["bodies"], g["swept"], g["swept_low"], g["tet"], g["tet_chosen"], g["ties"]) == ("mixed", 3, 2, 0, 1, 0, 2)
    assert list(g["reasons"]) == [runs["c04"]["summary"]["per_body"][0]["reason"]["code"]] and g["hex_fraction"] == pytest.approx(runs["c04"]["summary"]["hex"]["hex_fraction"])
    g = R.grade_hex(row(runs["c01"]))
    assert (g["grade"], g["swept"], g["hex_fraction"], g["worst_sj_min"]) == ("hex", 2, 1.0, 1.0)
    g = R.grade_hex(row(runs["g01"]))
    rows = per_body(runs["g01"]["summary"])
    swept = [b for b in rows if rows[b]["method"] == "sweep"]
    assert g["swept"] == len(swept) and g["copies"] == len([b for b in swept if "mesh_of" in rows[b]]) >= 3 and g["swept_low"] == 0
    assert g["worst_sj_min"] >= GATE_MIN and g["worst_sj_median"] >= GATE_MEDIAN and (R.HEX_SJ_MIN, R.HEX_SJ_MEDIAN) == (GATE_MIN, GATE_MEDIAN)
    md = R.render(Path("/out"), {"title": "T", "options": {}, "models": [{"id": "c04", "file": "/x/c04.step", "bytes": 1, "notes": [], "complete": True,
                                                                         "import": {"status": "succeeded", "bodies": 3}, "mesh": {}, "stress": [row(runs["c04"])]}]})
    assert "## Hex per body" in md and "| c04 | mixed | 3 | 2 | 0 | 1 | 0 |" in md


# ---- 7. the gmsh source rungs of a job share one process that reads the geometry once ---------------------------------
def test_7_one_source_process_reads_the_geometry_once_for_all_bodies(tmp_path):
    """krc_actuator in hex gave no result in 25 minutes when every body's gmsh rung read the whole assembly again."""
    request = quad_source.child_request({"source_path": str(built(tmp_path, "half_disc"))}, quad_source.sweep_settings(MeshSettings()), 30.0)
    children = quad_source.Children(request, str(tmp_path))
    try:
        assert children.proc is None                      # nothing starts before the first request
        first = children.ask([1], "full_quad", 30.0)
        reader = children.proc.pid
        again = children.ask([1], "full_quad", 30.0)
        other = children.ask([3], "quasi_structured", 30.0)
        # each request is meshed in a process of its own, forked from the one that read the geometry
        assert first["reader"] == again["reader"] == other["reader"] == reader
        assert len({first["pid"], again["pid"], other["pid"], reader}) == 4 and first["threads"] == 1
        assert len(first["quads"]) and len(other["quads"]) and not first["triangles"]
        # ... from the model as it was read: the repeatable rung gives the same mesh again
        assert np.array_equal(first["quads"], again["quads"]) and np.array_equal(first["xyz"], again["xyz"])
        # a request over its budget is stopped and the geometry is not read again for the next one
        late = children.ask([1], "quasi_structured", 0.001)
        assert late == {"error": "no result within its 0.001 s budget", "timeout": True}
        after = children.ask([1], "full_quad", 30.0)
        assert after["reader"] == reader and np.array_equal(after["quads"], first["quads"])
        # a rung that fails says why and leaves the process running
        assert "periodic" in children.ask([2], "full_quad", 30.0)["error"] and children.proc.poll() is None
    finally:
        children.close()
    assert children.proc is None and not list(tmp_path.glob("mesh0_source_*"))
    # a geometry the process cannot read is every request's answer, not a crash of the job
    lost = quad_source.Children({**request, "source_path": str(tmp_path / "gone.step")}, str(tmp_path))
    try:
        assert "does not exist" in lost.ask([1], "full_quad", 30.0)["error"] and lost.ask([1], "full_quad", 30.0)["timeout"] is False
    finally:
        lost.close()


def test_7_the_gmsh_sources_of_a_job_have_one_time_budget_and_a_body_past_it_says_so(runs):
    s = runs["late"]["summary"]
    row = s["per_body"][0]
    assert row["method"] == "tet" and row["reason"]["code"] == "source_budget" and "0 s for a job" in row["reason"]["text"]
    rungs = {r["rung"]: r for r in row["rungs"]}
    assert all(rungs[r]["status"] == "skipped" and rungs[r]["job_budget"] is True for r in quad_source.CHILD_RUNGS)
    assert "source_process_read" not in s["hex"]["seconds"]          # no process was started for it
    assert any("time for quad meshes of source faces by gmsh was used up" in w for w in s["warnings"]), s["warnings"]
    assert s["hex"]["swept_bodies"] == 0 and set(s["element_counts"]) == {"C3D4"}
    assert quad_source.job_budget() == quad_source.JOB_BUDGET_S == 600.0
