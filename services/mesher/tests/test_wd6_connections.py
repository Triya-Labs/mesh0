"""Wave D, PR-D6: the connection manager and its deck (worker/connections.py; docs/qa-audit/WAVE_D_PLAN.md, gate
D-CONN, deck rows).

The tests of the PR-D6 brief, each against the manifest's truth, a closed form or the solver:
  1. J07 (bolted flange pair) with its nine joints accepted: 9 beam bolts, 18 couplings, 9 pre-tension nodes, and
     the 34 fastener bodies of `truth.fasteners` left out of the mesh by name; the deck says what was taken out; the
     placeholder material and the preload of every bolt (the rule, or the user's number) are written and reported.
  2. The deck validator (tests/agentic/oracles/inp_validate.py): every connection row passes on that deck, and each
     of the four ways the brief names of getting a deck wrong (a beam without a section or with one node twice, a
     coupling on a missing or empty surface, a pre-tension node used twice, a contact pair on one surface) fails the
     row that names it.
  3. CalculiX (skipped without ccx): the preload step then the locked step solve on the J07 deck; the force in every
     bolt is its preload within 1 % in both steps, and no singular matrix or zero pivot is reported. The gate reading
     with the flanges in contact (4 min 40 s) is a row of tests/agentic/pilot/bench_wave_d.py, not of this file.
  4. C01 (two stacked blocks that keep their own faces) with contact chosen: one *CONTACT PAIR with the named
     *SURFACE INTERACTION and its friction, the validator passes, and the deck solves under pressure and shear. On
     the conformal import the two blocks are one mesh: the choice is named as not applied and the deck has no pair.
  5. Replay on revised CAD: with one bolt of J07 moved, every accepted bolt is found again (the moved one as the
     nearest bolt of its size among the fastener groups of the new import) and the mapping report says so; a body
     that is gone is kept as unresolved. The Prep Recipe step `connections` names each bolt by signature, parses
     back to itself, and is written by the recipe route with the outcome of the latest mesh.
  6. Nothing changes by default: with nothing accepted the job is the job without the setting (same deck bytes, no
     report, no payload entry); the decks of G01 and C04 against `main` are the pins of test_wd1_midsurface.py
     (test 7, DECKS_OF_MAIN), which this PR leaves as they are. The preload rule of the page is the worker's.
The two geometry imports and their mesh jobs run side by side, once for the module.
"""
from __future__ import annotations

import copy
import json
import math
import re
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pytest

from mesh0_mesher.geometry_kernel import recipe as R
from mesh0_mesher.models import ConnectionSettings, MeshSettings, MeshSummary
from mesh0_mesher.remap import remap_settings, with_fingerprints
from mesh0_mesher.worker import connections
from test_pipeline import result_of, run_worker

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]
CORPUS = REPO / "tests" / "corpus"
FIXTURES = ROOT / "tests" / "fixtures" / "recipes"
MANIFEST = json.loads((CORPUS / "manifest.json").read_text()) if (CORPUS / "manifest.json").exists() else {"geometries": []}
GEOMS = {g["id"]: g for g in MANIFEST["geometries"]}
sys.path.insert(0, str(REPO))

pytestmark = pytest.mark.skipif("J07" not in GEOMS or "C01" not in GEOMS, reason="QA corpus not present")

LINEAR = {"element_order": 1, "deterministic": True}
USER_PRELOAD = 20000.0


def corpus(gid: str) -> Path:
    return CORPUS / GEOMS[gid]["files"]["step"]["path"]


def geometry_job(job: Path, path: Path, healing: dict | None = None) -> dict:
    run_worker("mesh0_mesher.worker.geometry_worker", job, {"source_path": str(path), "filename": path.name, "healing": healing or {}, "out_dir": str(job / "out")})
    return json.loads((job / "out" / "topology.json").read_text())


def mesh_job(job: Path, path: Path, topo: dict | None, settings: dict, context: dict | None = None) -> dict:
    payload = {"source_path": str(path), "filename": path.name, "out_dir": str(job / "out"), "mode": "mesh", "settings": settings, "mesh_name": "t",
               "body_names": {str(b["tag"]): b["name"] for b in (topo or {}).get("bodies", [])}}
    if topo is not None or context is not None:
        payload["connections"] = context if context is not None else {"fasteners": topo.get("fasteners"), "interfaces": topo.get("interfaces") or []}
    events = run_worker("mesh0_mesher.worker.mesh_worker", job, payload)
    return {"summary": result_of(events)["summary"], "inp": job / "out" / "mesh.inp",
            "log": [e.get("text") or "" for e in events if e["event"] == "log"]}


@pytest.fixture(scope="module")
def runs(tmp_path_factory) -> dict:
    root = tmp_path_factory.mktemp("wd6")

    def j07() -> dict:
        topo = geometry_job(root / "j07_geo", corpus("J07"))
        groups = topo["fasteners"]["groups"]
        bolts = [{"dim": 3, "tag": g["bolt"]} for g in groups if g["kind"] == "bolt_nut"]
        studs = [{"dim": 3, "tag": g["bolt"]} for g in groups if g["kind"] == "stud_nut"]
        settings = {"global_settings": {**LINEAR, "fineness": 0.0}, "connections": {"fasteners": [{"id": "fst_bolts", "name": "M10 bolts", "bolts": bolts},
                                                                             {"id": "fst_studs", "name": "M10 studs", "bolts": studs, "preload": USER_PRELOAD}]}}
        return {"topo": topo, "settings": settings, **mesh_job(root / "j07_mesh", corpus("J07"), topo, settings)}

    def c01() -> dict:
        path = corpus("C01")
        topo = geometry_job(root / "c01_geo", path, {"conformal_assembly": False})
        gs = {**LINEAR, "fineness": 0.0}
        pair = {"body_a": {"dim": 3, "tag": 1}, "body_b": {"dim": 3, "tag": 2}, "kind": "contact", "friction": 0.2}
        contact = mesh_job(root / "c01_contact", path, topo, {"healing": {"conformal_assembly": False}, "global_settings": gs, "connections": {"interfaces": [pair]}})
        # the conformal import of the same file: the two blocks share the face between them (given here as the report of
        # that import words it), so there is nothing to put in contact
        shared = {"fasteners": None, "interfaces": [{"id": "contact-1-2", "kind": "contact", "body_a": 1, "body_b": 2, "face_tags": [6], "area": 2500.0}]}
        merged = mesh_job(root / "c01_merged", path, None, {"global_settings": gs, "connections": {"interfaces": [pair]}}, shared)
        plain = mesh_job(root / "c01_plain", path, None, {"global_settings": gs})
        empty = mesh_job(root / "c01_empty", path, topo, {"global_settings": gs, "connections": {"fasteners": [], "interfaces": []}})
        off = mesh_job(root / "c01_off", path, topo, {"global_settings": gs, "connections": {"fasteners": [{"bolts": [{"dim": 3, "tag": 1}], "enabled": False}],
                                                                                              "interfaces": [{**pair, "enabled": False}]}})
        # a job with bodies set to "Shell" (PR-D3): connections are for solids, shells beside solids are PR-D4
        shell = mesh_job(root / "c01_shell", path, topo, {"global_settings": gs, "connections": {"interfaces": [pair]},
                                                          "body_methods": [{"method": "shell", "bodies": [{"dim": 3, "tag": 1}, {"dim": 3, "tag": 2}]}]})
        return {"topo": topo, "contact": contact, "merged": merged, "plain": plain, "empty": empty, "off": off, "shell": shell}

    with ThreadPoolExecutor(2) as pool:
        a, b = pool.submit(j07), pool.submit(c01)
        return {"j07": a.result(), "c01": b.result(), "root": root}


def validate(inp: Path, summary: dict | None = None, expect: dict | None = None) -> dict:
    from tests.agentic.oracles import inp_validate

    r = inp_validate.validate({"inp": str(inp), "summary": summary, "expect": expect or {}})
    return {"status": r.status, "rows": {c["name"]: c for c in r.checks}, "failed": sorted(c["name"] for c in r.checks if c["status"] == "fail")}


# ---- 1. J07 idealised ---------------------------------------------------------------------------------------------------
def test_1_j07_nine_beam_bolts_and_the_fastener_bodies_left_out_by_name(runs):
    run, truth = runs["j07"], GEOMS["J07"]["truth"]["fasteners"]
    s = run["summary"]["connections"]
    assert s["summary"] == {**s["summary"], "bolts": 9, "couplings": 18, "pretension_nodes": 9, "bodies_left_out": 34, "left_out_only": 0,
                            "contact_pairs": 0, "not_idealised": 0}
    names = {b["tag"]: b["name"] for b in run["topo"]["bodies"]}
    groups = run["topo"]["fasteners"]["groups"]
    assert sorted(r["tag"] for r in s["left_out"]) == sorted(b for g in groups for b in g["bodies"]) and len(s["left_out"]) == truth["counts"]["fastener_bodies"] == 34
    assert all(r["name"] == names[r["tag"]] for r in s["left_out"])
    assert sorted({re.sub(r" \(\d+\)$", "", r["name"]) for r in s["left_out"]}) == ["Hex_bolt_M10x40", "Hex_nut_M10", "Stud_M10x33", "Washer_M10"]
    # what the idealisation took out is a number of the report: the volume of the 34 bodies
    volume = {b["tag"]: b["volume"] for b in run["topo"]["bodies"]}
    assert s["summary"]["removed_volume"] == pytest.approx(sum(volume[r["tag"]] for r in s["left_out"]), rel=1e-6)
    per_body = {r["name"]: r["elements"] for r in run["summary"]["per_body"]}
    assert set(per_body) == {"Flange_A", "Flange_B"} and all(n > 0 for n in per_body.values())
    # every bolt: its group, the rule's preload or the user's, the shank between the two bearing faces, two ends
    by_group = {g["id"]: g for g in groups}
    assert [b["id"] for b in s["bolts"]] == list(range(1, 10))
    for b in s["bolts"]:
        g = by_group[b["group"]]
        assert b["body"] == g["bolt"] and b["name"] == names[g["bolt"]] and b["diameter"] == pytest.approx(10.0)
        assert sorted(r["tag"] for r in b["removed"]) == sorted(g["bodies"])
        stud = g["kind"] == "stud_nut"
        assert (b["preload"], b["preload_source"]) == ((USER_PRELOAD, "user") if stud else (25200.0, "rule"))
        assert [e["side"] for e in b["ends"]] == [x["side"] for x in g["bearing"]] == (["nut", "thread"] if stud else ["head", "nut"])
        assert all(e["method"] == "faces" and e["faces"] > 0 and e["dropped"] == 0 for e in b["ends"])   # washer footprints: faces of their own
        assert b["length"] == pytest.approx(17.0 if stud else g["grip_length"], rel=1e-6)                 # stud: nut face to mid thread (12 + 10 / 2)
        assert b["stiffness"]["axial"] == pytest.approx(210000.0 * math.pi * 25.0 / b["length"], rel=1e-9)
        assert abs(np.dot(b["axis"], g["axis"]["direction"])) == pytest.approx(1.0)
        assert len(set(b["nodes"].values())) == 4 and min(b["nodes"].values()) > run["summary"]["num_nodes"]
    assert s["summary"]["preload_total"] == 8 * 25200.0 + USER_PRELOAD
    assert s["material"] == {"name": "MESH0_FASTENER_STEEL", "elastic": [210000.0, 0.3], "placeholder": True}
    # the deck: keywords, names, and what it says in words
    text = run["inp"].read_text()
    count = lambda kw: len(re.findall(rf"^\*{re.escape(kw)}\b", text, re.M))   # noqa: E731
    assert (count("PRE-TENSION SECTION"), count("COUPLING"), count("KINEMATIC"), count("BEAM SECTION"), count("EQUATION")) == (9, 18, 18, 9, 18)
    assert len(re.findall(r"^\*SPRING, ELSET=BOLT\d_(AXIAL|SHEAR[12]), ORIENTATION=BOLT\d_AXIS$", text, re.M)) == 27
    assert len(re.findall(r"^\*ELEMENT, TYPE=B31, ELSET=BOLT\d$", text, re.M)) == 9 and len(re.findall(r"^\*ELEMENT, TYPE=SPRING2", text, re.M)) == 27
    assert text.count("*MATERIAL, NAME=MESH0_FASTENER_STEEL") == 1
    assert "** Placeholder material and sections of the fasteners" in "\n".join(text.split("*MATERIAL, NAME=MESH0_FASTENER_STEEL")[0].splitlines()[-2:])
    assert sorted(re.findall(r"^\*ELSET, ELSET=(BODY_\w+)", text, re.M)) == ["BODY_FLANGE_A", "BODY_FLANGE_B"]
    head = text[: text.index("*NODE")]
    assert "** Connections: 9 fastener(s) idealised as beam bolts" in head and "34 fastener bodies are left out of the mesh" in head
    assert "Hex_bolt_M10x40 x 8" in head.replace("\n** ", " ") and f"{s['summary']['removed_volume']:.6g}"[:5] in head
    assert "preload 25200 N (75 % of the proof load of property class 8.8" in text.replace("\n** ", " ")
    assert "preload 20000 N (set by the user)" in text.replace("\n** ", " ")
    assert "NLGEOM" in text and not re.search(r"^\*(STEP|CLOAD|BOUNDARY)", text, re.M) and max(len(line) for line in text.splitlines()) <= 132
    assert not any("not idealised" in w.lower() for w in run["summary"]["warnings"])
    assert any("9 fastener(s) become beam bolts; 34 bodies leave the mesh" in line for line in run["log"])
    assert "connections" in MeshSummary.model_fields and json.loads(json.dumps(s)) == s      # the report is plain data of the summary


# ---- 2. the validator ---------------------------------------------------------------------------------------------------
def test_2_the_deck_validates_and_every_named_mistake_fails_its_row(runs, tmp_path):
    run = runs["j07"]
    expect = {"connections": {"bolts": 9, "couplings": 18, "contact_pairs": 0}}
    ok = validate(run["inp"], run["summary"], expect)
    assert ok["status"] == "pass", ok["failed"]
    rows = [n for n in ok["rows"] if n.startswith("connections.")]
    assert sorted(rows) == sorted(f"connections.{n}" for n in ("element_ids", "node_refs", "beams", "beam_material", "springs", "couplings", "dependent_once",
                                                                 "pretension", "contact_pairs", "counts"))
    assert all(ok["rows"][n]["status"] == "pass" for n in rows)
    text = run["inp"].read_text()
    bolt = run["summary"]["connections"]["bolts"][0]
    a, b, p = bolt["nodes"]["cut"], bolt["nodes"]["end"], bolt["nodes"]["pretension"]
    p2 = run["summary"]["connections"]["bolts"][1]["nodes"]["pretension"]
    beam = re.search(rf"^{bolt['element']}, (\d+), (\d+)$", text, re.M)
    assert beam and {int(beam.group(1)), int(beam.group(2))} == {a, b}

    from tests.agentic.oracles import elements as E, inp_parse, inp_validate
    from tests.agentic.oracles.common import Report

    def connection_rows(deck_text: str) -> list[str]:
        """The connection rows that fail on this deck (the rows of the mesh itself are those of the deck above)."""
        f = tmp_path / "deck.inp"
        f.write_text(deck_text)
        d = inp_parse.parse(f)
        r = Report("inp_validate")
        inp_validate.check_connections(r, d, E.build(d), expect)
        return sorted(c["name"] for c in r.checks if c["status"] == "fail")

    assert connection_rows(text) == []

    def broken(name: str, new: str, row: str) -> None:
        assert new != text, name
        got = connection_rows(new)
        assert row in got, (name, got)

    # a beam without a section; a beam whose two nodes are one
    section = re.search(r"^\*BEAM SECTION[^\n]*\n[^\n]*\n[^\n]*\n", text, re.M).group(0)
    broken("no_section", text.replace(section, ""), "connections.beams")
    broken("one_node", text.replace(beam.group(0), f"{bolt['element']}, {beam.group(1)}, {beam.group(1)}"), "connections.beams")
    # a coupling on a surface that is not there, and on one that is empty
    broken("no_surface", text.replace("SURFACE=BOLT1_HEAD", "SURFACE=BOLT1_GONE"), "connections.couplings")
    head = re.search(r"^\*SURFACE, NAME=BOLT1_HEAD, TYPE=ELEMENT\n((?:\d+, S\d\n)+)", text, re.M)
    broken("empty_surface", text.replace(head.group(0), "*SURFACE, NAME=BOLT1_HEAD, TYPE=ELEMENT\n"), "connections.couplings")
    # a pre-tension node used by two sections
    broken("node_twice", text.replace(f"NODE={p2}", f"NODE={p}"), "connections.pretension")
    # a contact pair that names one surface twice
    pair = "*SURFACE INTERACTION, NAME=X\n*SURFACE BEHAVIOR, PRESSURE-OVERCLOSURE=LINEAR\n1e7\n*CONTACT PAIR, INTERACTION=X, TYPE=SURFACE TO SURFACE\nBOLT1_HEAD, BOLT1_HEAD\n"
    broken("one_surface", text.replace("** End of mesh.", pair + "** End of mesh."), "connections.contact_pairs")


# ---- 3. CalculiX: preload step, then the bolts locked -------------------------------------------------------------------
@pytest.mark.skipif(shutil.which("ccx") is None, reason="CalculiX (ccx) not installed")
def test_3_the_preload_step_and_the_locked_step_solve_with_every_bolt_at_its_preload(runs):
    from tests.agentic.oracles import bolt_check

    run = runs["j07"]
    r = bolt_check.run({"inp": str(run["inp"]), "bolts": run["summary"]["connections"]["bolts"], "threads": 2, "timeout_s": 120,
                        "fixed": {"plane": {"point": [0, 0, -32], "normal": [0, 0, 1], "tol": 1e-6}}})
    rows = {c["name"]: c for c in r.checks}
    assert r.status == "pass", [c for c in r.checks if c["status"] == "fail"]
    assert rows["no_singular_matrix"]["status"] == "pass" and rows["solver_accepted"]["status"] == "pass"
    for k in range(1, 10):
        want = USER_PRELOAD if k == 9 else 25200.0
        assert rows[f"bolt[{k}].preload"]["actual"] == pytest.approx(want, rel=0.01) and rows[f"bolt[{k}].locked"]["actual"] == pytest.approx(want, rel=0.01)
    assert r.extra["nlgeom"] is True      # no contact in this deck: the locked step must be a nonlinear one (the deck says so)


# ---- 4. contact ---------------------------------------------------------------------------------------------------------
def test_4_c01_with_contact_chosen(runs):
    c = runs["c01"]
    s = c["contact"]["summary"]["connections"]
    assert s["summary"]["contact_pairs"] == 1 and s["summary"]["bolts"] == 0 and s["summary"]["bodies_left_out"] == 0
    assert s["interfaces"] == [{"a": 1, "b": 2, "kind": "contact", "was": "none", "friction": 0.2, "chosen": True, "written": True, "names": s["interfaces"][0]["names"]}]
    text = c["contact"]["inp"].read_text()
    block = text[text.index("*SURFACE INTERACTION"):]
    lines = block.splitlines()
    assert lines[0] == "*SURFACE INTERACTION, NAME=MESH0_CONTACT_MU200" and lines[1] == "*SURFACE BEHAVIOR, PRESSURE-OVERCLOSURE=LINEAR"
    assert float(lines[2]) == connections.PENALTY_N_PER_MM3 and lines[3] == "*FRICTION"
    assert [float(x) for x in lines[4].split(",")] == [0.2, connections.STICK_RATIO * connections.PENALTY_N_PER_MM3]
    assert "*CONTACT PAIR, INTERACTION=MESH0_CONTACT_MU200, TYPE=SURFACE TO SURFACE\nCONTACT1_SLAVE, CONTACT1_MASTER\n" in block
    assert "*SURFACE, NAME=CONTACT1_SLAVE, TYPE=ELEMENT" in text and "*TIE" not in text
    got = validate(c["contact"]["inp"], c["contact"]["summary"], {"connections": {"bolts": 0, "couplings": 0, "contact_pairs": 1}})
    assert got["status"] == "pass", got["failed"]
    # the conformal import: one mesh, the choice is named as not applied, the deck has no pair and no report of one
    m = c["merged"]["summary"]
    assert m["connections"]["summary"]["contact_pairs"] == 0 and "*CONTACT PAIR" not in c["merged"]["inp"].read_text()
    assert any("share their nodes" in w and '"contact" was chosen' in w for w in m["warnings"]) and m["connections"]["not_applied"]


@pytest.mark.skipif(shutil.which("ccx") is None, reason="CalculiX (ccx) not installed")
def test_4_c01_in_contact_solves_under_pressure_and_shear(runs):
    from tests.agentic.oracles import ccx_check

    c = runs["c01"]["contact"]
    # 1 kN down on the upper block and 100 N along x: friction 0.2 carries the shear (the interface sticks)
    r = ccx_check.run({"inp": str(c["inp"]), "fixed": {"plane": {"point": [0, 0, 0], "normal": [0, 0, 1], "tol": 1e-6}}, "timeout_s": 120,
                       "load": {"on": {"plane": {"point": [0, 0, 100], "normal": [0, 0, 1], "tol": 1e-6}}, "force": [100.0, 0.0, -1000.0]}})
    assert r.status == "pass", [x for x in r.checks if x["status"] == "fail"]
    balance = next(x for x in r.checks if x["name"] == "reaction_balance")
    assert balance["actual"] == pytest.approx([-100.0, 0.0, 1000.0], abs=1e-3)


# ---- 5. replay on revised CAD and the recipe -----------------------------------------------------------------------------
def moved(topo: dict, body: int, by: tuple[float, float, float]) -> dict:
    """The report with one body somewhere else (its centroid and box, and those of its faces)."""
    new = copy.deepcopy(topo)
    d = np.array(by)
    for key, own in (("bodies", lambda e: e["tag"] == body), ("faces", lambda e: e.get("body_tags") == [body])):
        for e in new[key]:
            if own(e):
                e["centroid"] = (np.array(e["centroid"]) + d).tolist()
                e["bbox"] = (np.array(e["bbox"]) + np.concatenate([d, d])).tolist()
    return new


def test_5_one_bolt_moved_every_accepted_bolt_is_found_again(runs):
    topo, settings = runs["j07"]["topo"], runs["j07"]["settings"]
    d = with_fingerprints(MeshSettings.model_validate(settings).model_dump(), topo)
    assert all(b["fingerprint"] for f in d["connections"]["fasteners"] for b in f["bolts"])
    bolt = d["connections"]["fasteners"][0]["bolts"][0]["tag"]
    # unchanged geometry: every reference keeps its tag
    same, report = remap_settings(d, topo, copy.deepcopy(topo))
    assert same["connections"] == d["connections"] and not [i for i in report["items"] if i["owner_kind"] == "fastener"]
    # the bolt 4 mm along the flange (its hole moved with it in the revised CAD): no body is where its fingerprint says
    new_topo = moved(topo, bolt, (0.0, 4.0, 0.0))
    new, report = remap_settings(d, topo, new_topo)
    f = new["connections"]["fasteners"]
    assert sorted(b["tag"] for b in f[0]["bolts"]) == sorted(b["tag"] for b in d["connections"]["fasteners"][0]["bolts"])
    assert not f[0]["outdated"] and f[0]["unresolved"] == [] and [b["tag"] for b in f[1]["bolts"]] == [b["tag"] for b in d["connections"]["fasteners"][1]["bolts"]]
    items = [i for i in report["items"] if i["owner_kind"] == "fastener"]
    assert [(i["old_tag"], i["new_tag"], i["status"]) for i in items] == [(bolt, bolt, "remapped")]
    again = next(b for b in f[0]["bolts"] if b["tag"] == bolt)
    assert again["fingerprint"]["centroid"][1] == pytest.approx(next(b for b in topo["bodies"] if b["tag"] == bolt)["centroid"][1] + 4.0)
    # the job on that geometry idealises nine bolts again
    plan = connections.plan(MeshSettings.model_validate(new), {"fasteners": new_topo["fasteners"], "interfaces": []}, {}, [])
    assert len(plan.bolts) == 9 and len(plan.left_out) == 34 and not plan.not_idealised
    # the bolt is gone and no fastener group of the new import is free: kept as unresolved, the choice is marked
    gone = copy.deepcopy(topo)
    gone["bodies"] = [b for b in gone["bodies"] if b["tag"] != bolt]
    gone["fasteners"]["groups"] = [g for g in gone["fasteners"]["groups"] if g["bolt"] != bolt]
    new, report = remap_settings(d, topo, gone)
    f = new["connections"]["fasteners"][0]
    assert f["outdated"] and [r["tag"] for r in f["unresolved"]] == [bolt] and len(f["bolts"]) == 7
    assert any(i["owner_kind"] == "fastener" and i["old_tag"] == bolt and i["new_tag"] is None for i in report["items"])
    # an interface choice keeps the side it lost, and comes back when the body does
    pair = {"connections": {"interfaces": [{"id": "ifc_1", "body_a": {"dim": 3, "tag": 1}, "body_b": {"dim": 3, "tag": bolt}, "kind": "contact"}]}}
    di = with_fingerprints(MeshSettings.model_validate(pair).model_dump(), topo)
    lost, report = remap_settings(di, topo, gone)
    c = lost["connections"]["interfaces"][0]
    assert c["outdated"] and [r["tag"] for r in c["unresolved"]] == [bolt] and c["body_a"]["tag"] == 1
    assert any(i["owner_kind"] == "interface" and i["status"] == "unmatched" for i in report["items"])
    back, _ = remap_settings(lost, gone, topo)
    c = back["connections"]["interfaces"][0]
    assert not c["outdated"] and c["unresolved"] == [] and (c["body_a"]["tag"], c["body_b"]["tag"]) == (1, bolt)


def test_5_the_recipe_step_names_every_bolt_by_signature(runs, monkeypatch, tmp_path):
    assert R.STEP_KINDS[10] == "connections" and R.STEP_KINDS[:10] == ("split", "defeature", "merge_faces", "collapse_edges", "instancing", "partition",
                                                                       "hex_method", "repair", "wrap", "midsurface") and R.RECIPE_VERSION == 1
    assert set(R.STEP_KINDS) == {s["properties"]["kind"]["const"] for s in R.recipe_json_schema()["$defs"].values()
                                 if "kind" in s.get("properties", {}) and "const" in s["properties"]["kind"]}
    # the committed document of the step parses back to itself; a document from before PR-D6 never has the kind
    doc = json.loads((FIXTURES / "wave_d_connections.json").read_text())
    assert [s["kind"] for s in doc["steps"]] == ["connections"] and R.dump_recipe(R.parse_recipe(doc)) == doc
    step = R.parse_recipe(doc).steps[0]
    assert len(step.fasteners) == 2 and step.fasteners[1].preload == USER_PRELOAD and step.interfaces[0].type == "contact"
    for bad, says in (({"fasteners": [{"id": "a", "bolts": []}]}, "bolts"), ({"friction": -1}, "friction"),
                      ({"interfaces": [{"id": "i", "body_a": doc["steps"][0]["fasteners"][0]["bolts"][0], "body_b": {"kind": "face", "size": 1, "centroid": [0, 0, 0]}}]}, "body_b"),
                      ({"fasteners": [doc["steps"][0]["fasteners"][0]] * 2}, "used twice")):
        with pytest.raises(R.RecipeError) as e:
            R.parse_recipe({"schema": "mesh0.prep-recipe", "version": 1, "steps": [{"kind": "connections", "id": "connections", **bad}]})
        assert says in str(e.value)
    # the route: the project's choices with each bolt by signature, and the outcome of the latest mesh made with them
    from fastapi.testclient import TestClient

    from mesh0_mesher import store
    from mesh0_mesher.config import settings as config
    from mesh0_mesher.main import app

    monkeypatch.setattr(config, "data_dir", tmp_path / "data")
    run = runs["j07"]
    with TestClient(app) as client:
        pid = client.post("/api/projects", json={"name": "wd6"}).json()["id"]
        store.geometry_dir(pid).mkdir(parents=True, exist_ok=True)
        (store.geometry_dir(pid) / "topology.json").write_text(json.dumps(run["topo"]))
        assert client.get(f"/api/projects/{pid}/geometry/recipe").json()["steps"] == []          # nothing chosen: no step
        s = client.get(f"/api/projects/{pid}/mesh-settings").json()
        assert s["connections"] == ConnectionSettings().model_dump()
        s["connections"] = {**run["settings"]["connections"], "interfaces": [{"id": "ifc_1", "body_a": {"dim": 3, "tag": 1}, "body_b": {"dim": 3, "tag": 2}, "kind": "contact"}],
                            "friction": 0.15}
        assert client.put(f"/api/projects/{pid}/mesh-settings", json=s).status_code == 200
        steps = client.get(f"/api/projects/{pid}/geometry/recipe").json()["steps"]
        assert [x["kind"] for x in steps] == ["connections"]
        step = steps[0]
        body = {b["tag"]: b for b in run["topo"]["bodies"]}
        assert [len(f["bolts"]) for f in step["fasteners"]] == [8, 1] and [f["preload"] for f in step["fasteners"]] == [None, USER_PRELOAD]
        for f in step["fasteners"]:
            for sig in f["bolts"]:
                assert sig["kind"] == "body" and sig["size"] == pytest.approx(body[sig["tag"]]["volume"]) and sig["centroid"] == pytest.approx(body[sig["tag"]]["centroid"])
        assert step["interfaces"][0]["type"] == "contact" and step["interfaces"][0]["body_a"]["tag"] == 1 and step["friction"] == 0.15
        # before a mesh: what the import recognises of what was asked
        assert step["outcome"]["status"] == "applied" and step["outcome"]["numbers"] == {"fasteners": 9.0, "recognised": 9.0}
        assert R.dump_recipe(R.parse_recipe({"schema": "mesh0.prep-recipe", "version": 1, "units": "mm", "steps": steps}))["steps"] == steps
    # with the report of a mesh job: its numbers
    done = R.connections_step(1.0, R.parse_recipe(doc).steps[0].fasteners, [], "as_imported", 0.0, run["topo"]["fasteners"], run["summary"]["connections"])
    assert done.outcome.status == "applied" and done.outcome.engine == "gmsh"
    assert {k: done.outcome.numbers[k] for k in ("bolts", "couplings", "pretension_nodes", "bodies_left_out")} == {"bolts": 9.0, "couplings": 18.0, "pretension_nodes": 9.0,
                                                                                                                     "bodies_left_out": 34.0}
    assert done.outcome.numbers["removed_volume"] == pytest.approx(run["summary"]["connections"]["summary"]["removed_volume"])


# ---- 6. nothing changes by default ----------------------------------------------------------------------------------------
def test_6_with_nothing_accepted_the_job_is_the_job_without_the_setting(runs):
    c = runs["c01"]
    plain = c["plain"]["inp"].read_bytes()
    assert c["empty"]["inp"].read_bytes() == plain and c["off"]["inp"].read_bytes() == plain     # an empty entry, and choices switched off
    for name in ("plain", "empty", "off"):
        assert c[name]["summary"].get("connections") is None and "Connections" not in c[name]["inp"].read_text()
    assert not ConnectionSettings().active() and MeshSettings().connections == ConnectionSettings()
    assert connections.plan(MeshSettings(), {"fasteners": runs["j07"]["topo"]["fasteners"], "interfaces": []}, {}, []) is None
    # the payload of a mesh job carries the fastener report only when something is chosen
    from mesh0_mesher.routers import meshes

    source = (ROOT / "mesh0_mesher" / "routers" / "meshes.py").read_text()
    assert 'if ms.connections.active():' in source and hasattr(meshes, "_payload")
    # the decks of G01 and C04 against main: the pins of PR-D1, which stay as they are
    import test_wd1_midsurface as wd1

    assert set(wd1.DECKS_OF_MAIN) >= {"G01", "C04"} and wd1.DECKS_OF_MAIN["C04"].startswith("d24ca2b0") and wd1.DECKS_OF_MAIN["G01"].startswith("32b5e0c7")
    # the API process still loads none of the heavy engines for this
    banned = ("OCP", "mmgpy", "scipy", "gmsh")
    src = (ROOT / "mesh0_mesher" / "geometry_kernel" / "recipe.py").read_text() + (ROOT / "mesh0_mesher" / "models.py").read_text()
    assert not any(re.search(rf"^\s*(import|from) {b}\b", src, re.M) for b in banned)
    assert not re.search(r"^\s*(import|from) (OCP|mmgpy|scipy|gmsh)\b", (ROOT / "mesh0_mesher" / "worker" / "connections.py").read_text(), re.M)


def test_6_a_job_with_shell_bodies_writes_no_connections_and_says_so(runs):
    shell = runs["c01"]["shell"]
    assert shell["summary"].get("connections") is None and "*CONTACT PAIR" not in shell["inp"].read_text()
    said = [w for w in shell["summary"]["warnings"] if w.startswith("Connections are not written in a job with bodies set to Shell")]
    assert len(said) == 1 and "the fasteners stay bodies of the mesh" in said[0]
    assert sorted(b["name"] for b in shell["summary"]["per_body"]) == sorted(b["name"] for b in runs["c01"]["plain"]["summary"]["per_body"])   # nothing left out


def test_6_a_fastener_that_cannot_be_idealised_is_named_and_stays(runs):
    topo = runs["j07"]["topo"]
    report = copy.deepcopy(topo["fasteners"])
    g = report["groups"][0]
    labels = {b["tag"]: b["name"] for b in topo["bodies"]}
    ask = lambda bolts, **kw: MeshSettings.model_validate({"connections": {"fasteners": [{"bolts": [{"dim": 3, "tag": t} for t in bolts], **kw}]}})   # noqa: E731
    # not the bolt of a group (a flange), and a geometry with no report
    warnings: list[str] = []
    plan = connections.plan(ask([1, g["bolt"]]), {"fasteners": report, "interfaces": []}, labels, warnings)
    assert len(plan.bolts) == 1 and [r["code"] for r in plan.not_idealised] == ["not_a_group"] and "Flange_A" in plan.not_idealised[0]["reason"]
    assert any(w.startswith("Fastener not idealised: Flange_A") and "meshed as the solid it is" in w for w in warnings)
    plan = connections.plan(ask([g["bolt"]]), {"fasteners": None, "interfaces": []}, labels, [])
    assert not plan.bolts and [r["code"] for r in plan.not_idealised] == ["no_report"] and not plan.left_out
    # a screw whose thread has no hole drawn: no face to couple the end to
    embedded = copy.deepcopy(report)
    embedded["groups"][0]["bearing"][-1]["kind"] = "embedded"
    plan = connections.plan(ask([g["bolt"]]), {"fasteners": embedded, "interfaces": []}, labels, [])
    assert [r["code"] for r in plan.not_idealised] == ["embedded"] and not plan.left_out
    # a screw that holds nothing is only left out: no beam, no preload
    seated = copy.deepcopy(report)
    seated["groups"][0].update(kind="seated_screw", joint=False)
    plan = connections.plan(ask([g["bolt"]]), {"fasteners": seated, "interfaces": []}, labels, [])
    assert not plan.bolts and not plan.not_idealised and sorted(r["tag"] for r in plan.left_out) == sorted(g["bodies"]) and len(plan.left_only) == 1
    # the preload: the user's number, else the rule of the size
    plan = connections.plan(ask([g["bolt"]], preload=1234.5), {"fasteners": report, "interfaces": []}, labels, [])
    assert (plan.bolts[0]["preload"], plan.bolts[0]["preload_source"]) == (1234.5, "user")


def test_6_the_preload_rule_and_the_page_show_the_same_numbers():
    # 75 % of the proof load of class 8.8 (ISO 898-1): 0.75 x 580 MPa x 58.0 mm2 at M10, to three figures
    assert connections.default_preload(10.0) == 25200.0 and connections.default_preload(0.010, "m") == 25200.0
    assert connections.default_preload(3.0) == 2190.0 and connections.default_preload(20.0) == 110000.0
    assert connections.default_preload(8.0) < connections.default_preload(9.0) < connections.default_preload(10.0)
    axial, shear = connections.shank_stiffness(5.0, 24.0)
    assert axial == pytest.approx(210000.0 * math.pi * 25.0 / 24.0) and 0 < shear < axial
    assert connections.shank_stiffness(0.005, 0.024, "m")[0] == pytest.approx(axial * 1000.0)
    # the page computes the number it shows next to "Preload per bolt" from the same table
    ts = (REPO / "apps" / "web" / "src" / "lib" / "connections.ts").read_text()
    table = {float(a): float(b) for a, b in re.findall(r"\[([\d.]+), ([\d.]+)\]", ts[ts.index("export const STRESS_AREA"): ts.index("export const PRELOAD_SHARE")])}
    assert table == connections.STRESS_AREA
    assert f"PRELOAD_SHARE = {connections.PRELOAD_SHARE}" in ts and "(d <= 16 ? 580 : 600)" in ts and connections.PROOF_MPA == ((16.0, 580.0), (math.inf, 600.0))
    assert connections.PRELOAD_RULE in ts
