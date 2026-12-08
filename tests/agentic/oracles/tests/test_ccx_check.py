"""ccx_check: cantilever tip deflection against PL^3/3EI + shear, reaction balance and load transfer through *TIE."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from conftest import checks, needs_service, run_oracle
import decks
import service

from tests.agentic.oracles.ccx_check import (ITERATIVE_ABOVE_NODES, cantilever_deflection, face_weights, find_ccx, interpolate_on_faces,
                                              parse_frd_disp, solver_for)
from tests.agentic.oracles.inp_parse import parse

needs_ccx = pytest.mark.skipif(find_ccx() is None, reason="CalculiX (ccx) is not installed")
CANTILEVER = {"fixed": {"plane": {"point": [0, 0, 0], "normal": [1, 0, 0]}},
              "load": {"on": {"plane": {"point": [200, 0, 0], "normal": [1, 0, 0]}}, "force": [0, 0, -1000]},
              "analytic": {"kind": "cantilever", "length": 200, "width": 20, "height": 20}}


def test_consistent_face_loads():
    import numpy as np
    quad = np.array([[0, 0, 0], [2, 0, 0], [2, 2, 0], [0, 2, 0]], float)
    assert np.allclose(face_weights(quad), 1.0)
    q8 = np.vstack([quad, [[1, 0, 0], [2, 1, 0], [1, 2, 0], [0, 1, 0]]])
    assert np.allclose(face_weights(q8), [-1 / 3] * 4 + [4 / 3] * 4)
    t6 = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [.5, 0, 0], [.5, .5, 0], [0, .5, 0]], float)
    assert np.allclose(face_weights(t6), [0, 0, 0, 1 / 6, 1 / 6, 1 / 6], atol=1e-12)


def test_cantilever_formula():
    ref = cantilever_deflection({"length": 200, "width": 20, "height": 20}, {"E": 210000, "nu": 0.3}, 1000)
    assert ref["bending"] == pytest.approx(1000 * 200 ** 3 / (3 * 210000 * 20 ** 4 / 12))
    assert 0 < ref["shear"] < 0.01 * ref["bending"]


def test_skip_without_ccx(monkeypatch, tmp_path):
    import tests.agentic.oracles.ccx_check as cc
    monkeypatch.setattr(cc, "find_ccx", lambda: None)
    rep = cc.run({"inp": str(tmp_path / "missing.inp")})
    assert rep.status == "skip"


@needs_ccx
@pytest.mark.parametrize("etype,n,tol", [("C3D8I", (20, 2, 2), 0.03), ("C3D20R", (10, 1, 1), 0.03)])
def test_structured_cantilever_matches_beam_theory(tmp_path, etype, n, tol):
    c, rows = decks.brick(200, 20, 20, *n, etype)
    p = decks.write_deck(tmp_path / f"{etype}.inp", c, [(etype, rows, "ALL")])
    out, code = run_oracle("ccx_check", {"inp": str(p), **CANTILEVER, "expect": {"tip_rel": tol}, "workdir": str(tmp_path / "run")})
    assert out["status"] == "pass" and code == 0, [c for c in out["checks"] if c["status"] != "pass"]
    assert checks(out)["reaction_balance"]["status"] == "pass"


@needs_ccx
def test_full_integration_linear_brick_locks(tmp_path):
    """C3D8 (full integration) shear-locks in bending: the oracle must report it as too stiff, not pass it."""
    c, rows = decks.brick(200, 20, 20, 20, 2, 2, "C3D8")
    p = decks.write_deck(tmp_path / "c3d8.inp", c, [("C3D8", rows, "ALL")])
    out, _ = run_oracle("ccx_check", {"inp": str(p), **CANTILEVER})
    assert checks(out)["cantilever_tip_deflection"]["status"] == "fail"
    assert out["cantilever"]["ratio"] < 0.9


@needs_ccx
def test_tied_blocks_carry_load_and_untied_do_not(tmp_path):
    coords, blocks, extra = decks.two_blocks_tied("C3D8I", 2)
    load = {"fixed": {"plane": {"point": [0, 0, 0], "normal": [0, 0, 1]}},
            "load": {"on": {"plane": {"point": [0, 0, 20], "normal": [0, 0, 1]}}, "force": [0, 0, 1000]}}
    good = decks.write_deck(tmp_path / "tied.inp", coords, blocks, extra)
    out, _ = run_oracle("ccx_check", {"inp": str(good), **load, "expect": {"max_displacement": 1e-3}})
    ck = checks(out)
    assert out["status"] == "pass", [c for c in out["checks"] if c["status"] != "pass"]
    assert ck["tie[TIE1].continuity"]["status"] == "pass"
    untied = decks.write_deck(tmp_path / "untied.inp", coords, blocks, extra.replace("*TIE, NAME=TIE1\nTIE1_SLAVE, TIE1_MASTER\n", ""))
    out, code = run_oracle("ccx_check", {"inp": str(untied), **load, "expect": {"max_displacement": 1e-3}})
    assert out["status"] == "fail" and code == 1   # the top block floats: singular system or unbounded motion


@needs_ccx
@needs_service
def test_service_tet10_cantilever(tmp_path):
    bar = service.box_step(tmp_path / "bar.step", 200, 20, 20)
    _, out = service.mesh(tmp_path / "m", bar, {"global_settings": {"element_order": 2, "size_mode": "manual", "max_size": 5}})
    res, _ = run_oracle("ccx_check", {"inp": str(out / "mesh.inp"), **CANTILEVER, "expect": {"tip_rel": 0.03}})
    assert res["status"] == "pass", [c for c in res["checks"] if c["status"] != "pass"]


@needs_ccx
@pytest.mark.parametrize("etype", ["C3D8I", "C3D20R"])
def test_a_tie_of_two_hex_meshes_that_do_not_match_reads_its_true_jump(tmp_path, etype):
    """Finding B6-8: 2 x 2 hexahedra under 3 x 3, the upper block pushed sideways so the interface bends. CalculiX ties
    every slave node to the point of the master face under it, so the jump there is rounding (1e-7 of the largest
    displacement); the nearest master NODE is up to 2.4 mm away and moves differently (0.04 here, 0.072 on corpus C04,
    over the 0.05 limit), which is what the check compared with before."""
    coords, blocks, extra = decks.two_blocks_tied(etype, 2, 3)
    load = {"fixed": {"plane": {"point": [0, 0, 0], "normal": [0, 0, 1]}},
            "load": {"on": {"plane": {"point": [0, 0, 20], "normal": [0, 0, 1]}}, "force": [1000, 0, 0]},
            "workdir": str(tmp_path / "run")}
    deck = decks.write_deck(tmp_path / "tied.inp", coords, blocks, extra)
    out, _ = run_oracle("ccx_check", {"inp": str(deck), **load, "expect": {"max_displacement": 1.0}})
    ck = checks(out)
    assert ck["tie[TIE1].continuity"]["status"] == "pass", ck["tie[TIE1].continuity"]
    jump = out["tie_jump"]["TIE1"]
    assert jump["max"] < 1e-4 and jump["largest_distance"] < 1e-6, jump
    # the measure the check used before, from the same result: the nearest master node
    d = parse(str(deck))
    U = parse_frd_disp(next((tmp_path / "run").glob("*.frd")))
    u = np.array([U[int(i)] for i in d.node_ids])
    z, n_low = d.coords[:, 2], len(decks.brick(10, 10, 10, 2, 2, 2, etype)[0])
    master = [i for i in range(n_low) if abs(z[i] - 10) < 1e-9]
    slave = [i for i in range(n_low, len(z)) if abs(z[i] - 10) < 1e-9]
    scale = np.linalg.norm(u, axis=1).max()
    nearest = [np.linalg.norm(u[i] - u[master[int(np.argmin(np.linalg.norm(d.coords[master] - d.coords[i], axis=1)))]]) for i in slave]
    assert jump["mean"] < 1e-4 and np.mean(nearest) / scale > 0.02, (np.mean(nearest) / scale, jump)


def test_interpolation_on_a_face_is_exact_for_a_linear_field():
    """The closest point of quad4, quad8, tri3 and tri6 faces and the field there: a linear field comes back exactly,
    at a point that is no node; a point off the face reports its distance."""
    def field(x):
        return np.stack([2 * x[:, 0] - x[:, 1] + 1, 0.5 * x[:, 1], x[:, 0] + x[:, 1]], axis=1)

    q4 = np.array([[0, 0, 0], [2, 0, 0], [2, 1, 0], [0, 1, 0]], dtype=float)
    q8 = np.vstack([q4, (q4 + np.roll(q4, -1, axis=0)) / 2])
    t3 = np.array([[2, 0, 0], [4, 0, 0], [2, 1, 0]], dtype=float)
    t6 = np.vstack([t3, (t3 + np.roll(t3, -1, axis=0)) / 2])
    pts = np.array([[0.3, 0.7, 0.0], [1.9, 0.1, 0.0], [2.5, 0.2, 0.0], [1.1, 0.45, 0.25]])
    for faces in ([q4, t3], [q8, t6]):
        got, dist = interpolate_on_faces(pts, faces, [field(f) for f in faces])
        assert np.allclose(got, field(pts * [1, 1, 0]), atol=1e-9), (got, field(pts))
        assert np.allclose(dist, [0, 0, 0, 0.25], atol=1e-9), dist


def test_the_solver_is_chosen_by_the_size_of_the_deck():
    """Wave C decision D4 (b): CalculiX's iterative solver above 150,000 nodes, its default direct solver up to there,
    the caller's own choice first; the rule used is part of the answer."""
    assert ITERATIVE_ABOVE_NODES == 150_000
    assert solver_for(150_000)[0] is None and "direct" in solver_for(150_000)[1]
    assert solver_for(150_001)[0] == "ITERATIVE CHOLESKY" and "150,001 nodes" in solver_for(150_001)[1]
    assert solver_for(227_180)[0] == "ITERATIVE CHOLESKY"            # B04 after its recipe, quadratic
    assert solver_for(10, "ITERATIVE CHOLESKY") == ("ITERATIVE CHOLESKY", "as asked")
    assert solver_for(10**6, "direct")[0] is None
    # the pilot's quick check has its own copy of the threshold (run_pilot.solver_for, PR-C5: it also tries the other
    # solver when the first gives no answer): the two must not drift apart
    pilot = (Path(__file__).resolve().parents[2] / "pilot" / "run_pilot.py").read_text()
    assert f"ITERATIVE_ABOVE_NODES = {ITERATIVE_ABOVE_NODES:_}" in pilot


@needs_ccx
@needs_service
def test_service_tied_housing_transfers_load(housing_tied):
    summary, out, topo = housing_tied
    zmin = min(b["bbox"][2] for b in topo["bodies"])
    zmax = max(b["bbox"][5] for b in topo["bodies"])
    res, _ = run_oracle("ccx_check", {"inp": str(out / "mesh.inp"),
                                      "fixed": {"plane": {"point": [0, 0, zmin], "normal": [0, 0, 1]}},
                                      "load": {"on": {"plane": {"point": [0, 0, zmax], "normal": [0, 0, 1]}}, "force": [0, 0, 500]}})
    ck = checks(res)
    assert ck["solver_accepted"]["status"] == "pass", ck["solver_accepted"]
    assert ck["reaction_balance"]["status"] == "pass"
    assert ck["tie[TIE1].continuity"]["status"] == "pass"
