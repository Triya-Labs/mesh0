"""inp_validate on hand-written decks (good and deliberately broken) and on decks from the service's mesh worker."""
from __future__ import annotations

import re

import numpy as np
import pytest

from conftest import checks, needs_service, run_oracle
import decks


def validate(path, **kw):
    out, code = run_oracle("inp_validate", {"inp": str(path), **kw})
    assert out["status"] != "error", out.get("traceback")
    return out, code


@pytest.fixture
def good_hex(tmp_path):
    c, rows = decks.brick(4, 2, 2, 4, 2, 2, "C3D8")
    return decks.write_deck(tmp_path / "hex.inp", c, [("C3D8", rows, "ALL_C3D8")],
                            extra="*ELSET, ELSET=BODY_MAIN, GENERATE\n1, 16, 1\n")


@pytest.fixture
def good_hex20(tmp_path):
    c, rows = decks.brick(4, 2, 2, 2, 1, 1, "C3D20R")
    return decks.write_deck(tmp_path / "hex20.inp", c, [("C3D20R", rows, "ALL")])


def test_good_structured_decks_pass(good_hex, good_hex20, tmp_path):
    out, code = validate(good_hex, expect={"volume": 16.0, "body_volumes": {"BODY_MAIN": 16.0}, "order": 1})
    assert out["status"] == "pass" and code == 0, [c for c in out["checks"] if c["status"] == "fail"]
    out, _ = validate(good_hex20, expect={"volume": 16.0, "order": 2})
    assert out["status"] == "pass", [c for c in out["checks"] if c["status"] == "fail"]
    c, rows = decks.cube_tets()
    p = decks.write_deck(tmp_path / "tets.inp", c, [("C3D4", rows, "ALL")])
    out, _ = validate(p, expect={"volume": 1.0})
    assert out["status"] == "pass", [c for c in out["checks"] if c["status"] == "fail"]


def test_inverted_element_is_caught(tmp_path):
    c, rows = decks.cube_tets()
    rows[2] = [rows[2][0], rows[2][2], rows[2][1], rows[2][3]]   # swap two corners: negative volume
    out, code = validate(decks.write_deck(tmp_path / "inv.inp", c, [("C3D4", rows, "ALL")]))
    ck = checks(out)
    assert out["status"] == "fail" and code == 1
    assert ck["winding_positive_jacobian"]["status"] == "fail" and ck["winding_positive_jacobian"]["actual"] == 1
    assert "3" in ck["winding_positive_jacobian"]["detail"]
    # the recomputed gate marks it inverted, so a deck without QUALITY_FAIL disagrees
    assert ck["quality_fail_set"]["status"] == "fail" and ck["quality_fail_set"]["expected"] == 1


def test_missing_node_and_wrong_node_count(tmp_path):
    c, rows = decks.cube_tets()
    rows[0] = [rows[0][0], rows[0][1], rows[0][2], 99]
    out, _ = validate(decks.write_deck(tmp_path / "miss.inp", c, [("C3D4", rows, "ALL")]))
    assert checks(out)["connectivity_refs"]["status"] == "fail"
    assert "99" in checks(out)["connectivity_refs"]["detail"]
    text = decks.write_deck(tmp_path / "count.inp", *decks.cube_tets()[:1], [("C3D4", decks.cube_tets()[1], "ALL")]).read_text()
    (tmp_path / "count.inp").write_text(text.replace("1, 1, 2, 3, 7\n", "1, 1, 2, 3\n", 1))
    out, _ = validate(tmp_path / "count.inp")
    assert checks(out)["node_count_per_type"]["status"] == "fail"


def test_duplicate_ids_and_free_nodes(tmp_path):
    c, rows = decks.cube_tets()
    c = np.vstack([c, [[5.0, 5.0, 5.0]]])  # a node no element uses
    p = decks.write_deck(tmp_path / "dup.inp", c, [("C3D4", rows, "ALL")])
    p.write_text(p.read_text().replace("2, 1, 0, 0\n", "2, 1, 0, 0\n2, 1, 0, 0\n", 1))
    ck = checks(validate(p)[0])
    assert ck["node_ids_unique"]["status"] == "fail"
    assert ck["free_nodes"]["status"] == "fail" and ck["free_nodes"]["actual"] == 2  # the extra node and the shadowed copy of node 2


def test_wrong_hex_type_against_formulation(good_hex, tmp_path):
    p = tmp_path / "c3d8i.inp"
    p.write_text(good_hex.read_text().replace("TYPE=C3D8,", "TYPE=C3D8I,"))
    ck = checks(validate(p)[0])
    assert ck["hex_element_type"]["status"] == "fail" and ck["hex_element_type"]["expected"] == "C3D8"
    ck = checks(validate(p, expect={"hex_formulation": "incompatible"})[0])
    assert ck["hex_element_type"]["status"] == "pass"
    ck = checks(validate(good_hex, expect={"hex_formulation": "reduced"})[0])
    assert ck["hex_element_type"]["expected"] == "C3D8R" and ck["hex_element_type"]["status"] == "fail"


def test_midside_permutation_is_caught(good_hex20, tmp_path):
    lines = good_hex20.read_text().splitlines(keepends=True)
    # swap the 9th and 11th node of element 1 (two mid-side nodes on different edges)
    i = next(k for k, l in enumerate(lines) if l.startswith("1, ") and "*ELEMENT" in lines[k - 1])
    tok = lines[i].rstrip(",\n").split(", ")
    tok[9], tok[11] = tok[11], tok[9]
    lines[i] = ", ".join(tok) + ",\n"
    p = tmp_path / "perm.inp"
    p.write_text("".join(lines))
    ck = checks(validate(p)[0])
    assert ck["midside_nodes_on_edges"]["status"] == "fail" and ck["midside_nodes_on_edges"]["actual"] == 1


def test_tie_checks(tmp_path):
    coords, blocks, extra = decks.two_blocks_tied("C3D8", 2)
    good = decks.write_deck(tmp_path / "tied.inp", coords, blocks, extra)
    out, _ = validate(good, expect={"ties": 1, "body_volumes": {"BODY_BASE": 1000, "BODY_TOP": 1000}})
    assert out["status"] == "pass", [c for c in out["checks"] if c["status"] == "fail"]
    assert checks(out)["coincident_nodes"]["status"] == "pass"       # tied faces are intentionally separate nodes
    assert out["stats"]["coincident_nodes_on_ties"] == 9
    # empty slave surface
    empty = re.sub(r"(\*SURFACE, NAME=TIE1_SLAVE, TYPE=ELEMENT\n)(?:\d+, S1\n)+", r"\1", extra)
    out, _ = validate(decks.write_deck(tmp_path / "empty.inp", coords, blocks, empty), expect={"ties": 1})
    assert checks(out)["tie[TIE1].non_empty"]["status"] == "fail"
    # surface that does not exist
    out, _ = validate(decks.write_deck(tmp_path / "unknown.inp", coords, blocks, extra.replace("TIE1_SLAVE, TIE1_MASTER", "TIE1_SLAVE, NOPE")))
    assert checks(out)["tie[TIE1].surfaces_exist"]["status"] == "fail"
    # master face moved away: not coincident
    shifted = extra.replace("*SURFACE, NAME=TIE1_MASTER, TYPE=ELEMENT\n", "*SURFACE, NAME=TIE1_MASTER, TYPE=ELEMENT\n").replace(", S2\n", ", S1\n")
    out, _ = validate(decks.write_deck(tmp_path / "far.inp", coords, blocks, shifted))
    assert checks(out)["tie[TIE1].coincident"]["status"] == "fail"
    # an interior face is not a valid surface face
    interior = extra.replace("*TIE, NAME=TIE1", "*SURFACE, NAME=BAD, TYPE=ELEMENT\n1, S4\n*TIE, NAME=TIE1")
    out, _ = validate(decks.write_deck(tmp_path / "interior.inp", coords, blocks, interior))
    assert checks(out)["surface_faces_on_boundary"]["status"] == "fail"


def test_syntax_and_layout_problems(good_hex, tmp_path):
    text = good_hex.read_text()
    p = tmp_path / "bad.inp"
    p.write_text(text.replace("*ELSET, ELSET=EALL", "*ELSTE, ELSET=EALL") + "x" * 140 + "\n")
    ck = checks(validate(p)[0])
    assert ck["syntax"]["status"] == "fail" and ck["line_length"]["status"] == "fail"
    p.write_text(text + "*STEP\n*STATIC\n*END STEP\n")
    assert checks(validate(p)[0])["keyword_order"]["status"] == "fail"
    assert checks(validate(p, expect={"mesh_only": False})[0])["keyword_order"]["status"] == "pass"


@needs_service
def test_service_tet10_deck_matches_its_summary(bracket_tet10, bracket_topology):
    summary, out = bracket_tet10
    topo, _ = bracket_topology
    res, code = validate(out / "mesh.inp", summary=str(out / "summary.json"),
                         expect={"order": 2, "volume": topo["bodies"][0]["volume"], "volume_rel": 0.005})
    assert res["status"] == "pass" and code == 0, [c for c in res["checks"] if c["status"] == "fail"]
    ck = checks(res)
    assert ck["quality_warn_set"]["actual"] == summary["gates"]["warned_elements"]
    assert ck["mesh_volume_vs_truth"]["status"] == "pass"


@needs_service
def test_service_hex_deck_and_tampered_quality_set(bracket_hex8, tmp_path):
    summary, out = bracket_hex8
    res, _ = validate(out / "mesh.inp", summary=str(out / "summary.json"), expect={"order": 1, "hex_formulation": "default"})
    ck = checks(res)
    assert ck["hex_element_type"]["status"] == "pass" and ck["hex_element_type"]["actual"] == ["C3D8"]
    assert ck["quality_warn_set"]["status"] == "pass" and ck["quality_fail_set"]["status"] == "pass"
    assert summary["gates"]["warned_elements"] > 0
    # drop one member of QUALITY_WARN: both the membership and the size-vs-summary checks must notice. The membership
    # check ignores elements within the gate's borderline band by design, so the dropped member is the first one the
    # check names as missing (the deck's first member can be borderline: it depends on the mesh).
    text = (out / "mesh.inp").read_text()
    head, rest = text.split("*ELSET, ELSET=QUALITY_WARN\n", 1)
    block, after = rest.split("*", 1)
    members = [m for m in re.split(r"[,\s]+", block) if m]
    p = tmp_path / "tampered.inp"
    for k, drop in enumerate(members[:20]):
        kept = members[:k] + members[k + 1:]
        lines = [", ".join(kept[i:i + 16]) + ("," if i + 16 < len(kept) else "") for i in range(0, len(kept), 16)]
        p.write_text(head + "*ELSET, ELSET=QUALITY_WARN\n" + "\n".join(lines) + "\n*" + after)
        ck = checks(validate(p, summary=str(out / "summary.json"))[0])
        assert ck["quality_warn_size_vs_summary"]["status"] == "fail", drop
        if re.search(rf"missing \[[^\]]*\b{drop}\b", ck["quality_warn_set"]["detail"]):
            assert ck["quality_warn_set"]["status"] == "fail"
            break
        assert "1 borderline differences ignored" in ck["quality_warn_set"]["detail"], ck["quality_warn_set"]["detail"]
    else:
        pytest.fail("the first 20 QUALITY_WARN members are all borderline")


@needs_service
def test_service_tied_housing_deck(housing_tied):
    summary, out, topo = housing_tied
    vols = {"BODY_" + b["name"].upper().replace(" ", "_"): b["volume"] for b in topo["bodies"]}
    res, _ = validate(out / "mesh.inp", expect={"ties": 1, "order": 2, "body_volumes": vols, "volume_rel": 0.005})
    ck = checks(res)
    for name in ("tie_count", "tie[TIE1].surfaces_exist", "tie[TIE1].non_empty", "tie[TIE1].no_shared_nodes", "tie[TIE1].coincident",
                 "surface_faces_on_boundary", "coincident_nodes", "body_elsets_disjoint", "body_elsets_cover_solids"):
        assert ck[name]["status"] == "pass", ck[name]
    for name in vols:
        assert ck[f"body_volume[{name}]"]["status"] == "pass", ck[f"body_volume[{name}]"]
    tie = res["stats"]["ties"][0]
    assert abs(tie["slave_area"] - 2200) < 1 and tie["max_distance"] < 1e-6
