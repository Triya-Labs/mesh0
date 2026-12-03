"""ccx_check: cantilever tip deflection against PL^3/3EI + shear, reaction balance and load transfer through *TIE."""
from __future__ import annotations

import pytest

from conftest import checks, needs_service, run_oracle
import decks
import service

from tests.agentic.oracles.ccx_check import cantilever_deflection, face_weights, find_ccx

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
