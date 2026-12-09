"""Shell decks in the oracles (Wave D PR-D3): hand-written plates of S4 / S8R with known answers, and the same decks
broken on purpose. The decks of the service's own shell mesher are checked in services/mesher/tests/test_wd3_shell_deck.py."""
from __future__ import annotations

import numpy as np
import pytest

from conftest import checks, run_oracle
import decks

from tests.agentic.oracles.ccx_check import find_ccx, fit_at
from tests.agentic.oracles.inp_parse import nodal_thickness, parse, shell_sections

needs_ccx = pytest.mark.skipif(find_ccx() is None, reason="CalculiX (ccx) is not installed")
L, W, T = 100.0, 20.0, 2.0
SECTION = "*SHELL SECTION, ELSET=PLATE, MATERIAL=STEEL\n2.0\n"


def plate(nx: int, ny: int, etype: str = "S8R") -> tuple[np.ndarray, list[list[int]]]:
    """[0, L] x [0, W] in the plane z = 0, normals along +z; corners first, then the mid-side nodes 1-2, 2-3, 3-4, 4-1."""
    nid: dict[tuple, int] = {}
    coords: list[np.ndarray] = []

    def node(p: np.ndarray) -> int:
        key = tuple(np.round(p, 9))
        if key not in nid:
            nid[key] = len(coords) + 1
            coords.append(p)
        return nid[key]

    rows = []
    for i in range(nx):
        for j in range(ny):
            c = [np.array([L * (i + a) / nx, W * (j + b) / ny, 0.0]) for a, b in ((0, 0), (1, 0), (1, 1), (0, 1))]
            row = [node(p) for p in c]
            if etype.startswith("S8"):
                row += [node(0.5 * (c[k] + c[(k + 1) % 4])) for k in range(4)]
            rows.append(row)
    return np.asarray(coords), rows


def deck(tmp_path, name: str, nx: int = 10, ny: int = 2, etype: str = "S8R", section: str = SECTION, extra: str = "", rows_fix=None):
    c, rows = plate(nx, ny, etype)
    if rows_fix:
        rows_fix(rows)
    n = len(rows)
    # the tip edge x = L: edge 2 (nodes 2-3) of the last column of elements is face S4 of a shell
    tip = "".join(f"{e}, S4\n" for e in range(n - ny + 1, n + 1))
    sets = f"*ELSET, ELSET=PLATE, GENERATE\n1, {n}, 1\n*ELSET, ELSET=BODY_MAIN, GENERATE\n1, {n}, 1\n*SURFACE, NAME=TIP, TYPE=ELEMENT\n{tip}"
    return decks.write_deck(tmp_path / name, c, [(etype, rows, "ALL_" + etype)], extra=sets + section + extra)


@pytest.mark.parametrize("etype,order", [("S8R", 2), ("S4", 1)])
def test_good_shell_decks_pass(tmp_path, etype, order):
    p = deck(tmp_path, f"{etype}.inp", etype=etype)
    out, code = run_oracle("inp_validate", {"inp": str(p), "expect": {"order": order, "shell_area": L * W, "min_quad_fraction": 0.9}})
    ck = checks(out)
    assert out["status"] == "pass" and code == 0, [c for c in out["checks"] if c["status"] == "fail"]
    for name in ("shell_section_sets_exist", "shell_elements_in_one_section", "shell_section_material", "shell_thickness_positive",
                 "shell_elements_not_inverted", "shell_normals_consistent", "shell_thickness_vs_curvature", "body_elsets_cover_shells",
                 "shell_area_vs_truth", "shell_quad_fraction"):
        assert ck[name]["status"] == "pass", name
    st = out["stats"]["shell"]
    assert st["elements"] == 20 and st["quad_fraction"] == 1.0 and st["sections"] == 1 and st["junction_edges"] == 0
    assert st["area"] == pytest.approx(L * W) and st["volume"] == pytest.approx(L * W * T)
    sec = shell_sections(parse(p))
    assert len(sec) == 1 and (sec[0]["elset"], sec[0]["material"], sec[0]["thickness"], sec[0]["nodal"]) == ("PLATE", "STEEL", 2.0, False)


def test_shell_faults_are_caught(tmp_path):
    def flip(rows):          # one element turned over: its normal points the other way
        r = rows[5]
        rows[5] = [r[0], r[3], r[2], r[1], r[7], r[6], r[5], r[4]]

    out, code = run_oracle("inp_validate", {"inp": str(deck(tmp_path, "flip.inp", rows_fix=flip))})
    ck = checks(out)
    assert out["status"] == "fail" and code == 1
    assert ck["shell_normals_consistent"]["status"] == "fail" and ck["shell_normals_consistent"]["actual"] >= 2
    assert ck["shell_elements_in_one_section"]["status"] == "pass"

    def bowtie(rows):        # two corners swapped: the element crosses itself
        r = rows[5]
        rows[5] = [r[0], r[2], r[1], r[3]]

    out, _ = run_oracle("inp_validate", {"inp": str(deck(tmp_path, "bowtie.inp", etype="S4", rows_fix=bowtie))})
    assert checks(out)["shell_elements_not_inverted"]["status"] == "fail"

    half = "*ELSET, ELSET=HALF, GENERATE\n1, 10, 1\n*SHELL SECTION, ELSET=HALF, MATERIAL=STEEL\n2.0\n"
    out, _ = run_oracle("inp_validate", {"inp": str(deck(tmp_path, "half.inp", section=half))})
    ck = checks(out)
    assert ck["shell_elements_in_one_section"]["status"] == "fail" and ck["shell_elements_in_one_section"]["actual"] == 10

    out, _ = run_oracle("inp_validate", {"inp": str(deck(tmp_path, "twice.inp", extra=SECTION))})
    assert checks(out)["shell_elements_in_one_section"]["status"] == "fail"

    out, _ = run_oracle("inp_validate", {"inp": str(deck(tmp_path, "zero.inp", section="*SHELL SECTION, ELSET=PLATE, MATERIAL=STEEL\n0.0\n"))})
    assert checks(out)["shell_thickness_positive"]["status"] == "fail"

    out, _ = run_oracle("inp_validate", {"inp": str(deck(tmp_path, "nomat.inp", section="*SHELL SECTION, ELSET=PLATE\n2.0\n"))})
    assert checks(out)["shell_section_material"]["status"] == "fail"

    out, _ = run_oracle("inp_validate", {"inp": str(deck(tmp_path, "noset.inp", section=SECTION + "*SHELL SECTION, ELSET=NOWHERE, MATERIAL=STEEL\n2.0\n"))})
    assert checks(out)["shell_section_sets_exist"]["status"] == "fail"

    out, _ = run_oracle("inp_validate", {"inp": str(deck(tmp_path, "area.inp")), "expect": {"shell_area": 1.02 * L * W}})
    assert checks(out)["shell_area_vs_truth"]["status"] == "fail"


def test_nodal_thickness_is_read_and_checked(tmp_path):
    c, rows = plate(10, 2)
    nodal = "*NODAL THICKNESS\n" + "".join(f"{i + 1}, {1.0 + xyz[0] / L:.6g}\n" for i, xyz in enumerate(c))
    section = "*SHELL SECTION, ELSET=PLATE, MATERIAL=STEEL, NODAL THICKNESS\n2.0\n"
    p = deck(tmp_path, "taper.inp", section=section, extra=nodal)
    d = parse(p)
    got = nodal_thickness(d)
    assert len(got) == len(c) and min(got.values()) == pytest.approx(1.0) and max(got.values()) == pytest.approx(2.0)
    assert shell_sections(d)[0]["nodal"] is True
    out, _ = run_oracle("inp_validate", {"inp": str(p)})
    assert out["status"] == "pass", [k for k in out["checks"] if k["status"] == "fail"]
    assert out["stats"]["shell"]["nodal_thickness_nodes"] == len(c)
    # a node of the section without its thickness
    short = "*NODAL THICKNESS\n" + "".join(f"{i + 1}, {1.0 + xyz[0] / L:.6g}\n" for i, xyz in enumerate(c[:-3]))
    out, _ = run_oracle("inp_validate", {"inp": str(deck(tmp_path, "short.inp", section=section, extra=short))})
    assert checks(out)["shell_thickness_positive"]["status"] == "fail"


def test_a_probe_reads_a_fit_through_its_neighbours():
    rng = np.random.default_rng(3)
    X = rng.uniform(0, 10, (400, 3))
    V = np.stack([2.0 + 0.3 * X[:, 0] - 0.1 * X[:, 2], 1.0 * X[:, 1]], axis=1)       # two linear fields
    point = np.array([4.2, 5.1, 6.3])
    value, n, dist = fit_at(X, V, point)
    assert n == 16 and dist > 0
    assert value == pytest.approx([2.0 + 0.3 * 4.2 - 0.1 * 6.3, 5.1], abs=1e-9)        # exact, wherever the nodes are
    nearest = V[np.argmin(np.linalg.norm(X - point, axis=1))]
    assert abs(nearest[1] - 5.1) > 1e-3                                                # the nearest node alone is not
    value, n, _ = fit_at(X, V, point, radius=3.0)
    assert n > 16 and value == pytest.approx([2.0 + 0.3 * 4.2 - 0.1 * 6.3, 5.1], abs=1e-9)
    value, n, dist = fit_at(X, V, X[7])
    assert n == 1 and dist == 0 and value == pytest.approx(V[7])                       # a node at the point is read directly


@needs_ccx
def test_shell_cantilever_matches_beam_theory(tmp_path):
    """An S8R strip held at x = 0 with a force on its tip edge (shell edge faces S4 of the surface TIP): tip deflection
    against beam theory, and the probe against a reference."""
    p = deck(tmp_path, "strip.inp", nx=20, ny=4)
    force = 10.0
    theory = force * L ** 3 / (3 * 210000.0 * W * T ** 3 / 12)
    spec = {"inp": str(p), "material": {"E": 210000.0, "nu": 0.0}, "fixed": {"plane": {"point": [0, 0, 0], "normal": [1, 0, 0]}},
            "load": {"on": {"surface": "TIP"}, "force": [0, 0, -force]},
            "analytic": {"kind": "cantilever", "length": L, "width": W, "height": T}, "expect": {"tip_rel": 0.015},
            "probes": [{"name": "tip", "point": [L, W / 2, 0]}, {"name": "half", "point": [L / 2, W / 2, 0]}],
            "gauges": [{"name": "root", "point": [L / 4, W / 2, T / 2], "radius": 4.0}],
            "reference": {"probes": {"tip": theory, "half": theory * 5 / 16}, "rel": 0.015}, "workdir": str(tmp_path / "run")}
    out, code = run_oracle("ccx_check", spec)
    ck = checks(out)
    assert out["status"] == "pass" and code == 0, [c for c in out["checks"] if c["status"] != "pass"]
    assert ck["reaction_balance"]["status"] == "pass" and ck["probe[tip]"]["status"] == "pass" and ck["probe[half]"]["status"] == "pass"
    # the gauge reads the bending stress on the surface of the wall: M c / I at a quarter of the length
    sigma = force * (L - L / 4) * (T / 2) / (W * T ** 3 / 12)
    assert out["gauges"]["root"]["mises"] == pytest.approx(sigma, rel=0.03)
    # a reference the shell does not meet fails its check
    spec["reference"] = {"probes": {"tip": 1.05 * theory}, "rel": 0.015}
    spec["workdir"] = str(tmp_path / "run2")
    out, code = run_oracle("ccx_check", spec)
    assert out["status"] == "fail" and checks(out)["probe[tip]"]["status"] == "fail"


def test_mesh_only_surface_deck_is_not_graded_as_a_shell_deck(tmp_path):
    """A surface mesh exported as it always was (S3 / S6 / S4 / S8 with no *SHELL SECTION and no material) is not a
    shell deck: the shell checks are skipped, as before Wave D (gate run PR-D8, audit row quality_export/D04)."""
    p = deck(tmp_path, "surface.inp", etype="S8R", section="")
    out, code = run_oracle("inp_validate", {"inp": str(p)})
    ck = checks(out)
    assert out["status"] == "pass" and code == 0, [c for c in out["checks"] if c["status"] == "fail"]
    assert "shell_elements_in_one_section" not in ck and ck["shell_sections"]["status"] == "skip"
