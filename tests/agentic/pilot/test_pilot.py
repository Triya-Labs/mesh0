"""Offline unit tests of the pilot tooling (no network, no browser):
    python3 -m pytest -q tests/agentic/pilot/test_pilot.py
"""
from __future__ import annotations

import io
import json
import sys
import zipfile
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import fetch_pilot_corpus as F  # noqa: E402
import report as R  # noqa: E402
import run_pilot as P  # noqa: E402

CC_BY = ("FreeCAD Parts Library -- asset license\n\nAll of it is licensed under the Creative Commons Attribution 3.0 Unported\nlicense (SPDX identifier: CC-BY-3.0), "
         "reproduced in full below.\n\nEach part is copyrighted by its own author.\n")
MIT = "MIT License\n\nCopyright (c) 2026 X\n\n" + F.MIT_GRANT + " ...\n\n" + F.MIT_WARRANTY + ", EXPRESS OR IMPLIED\n"
STEP = b"ISO-10303-21;\nHEADER;\nFILE_NAME('x');\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n"


def test_license_texts():
    assert F.check_license_text("LICENSE", MIT) is None
    assert F.check_license_text("LICENSE", "GNU GENERAL PUBLIC LICENSE Version 3") is not None
    assert F.check_license_text("LICENSE-APACHE", "Apache License\n Version 2.0, January 2004") is None
    assert F.check_license_text("LICENSE-APACHE", MIT) is not None


    bsd = ("BSD 3-Clause License\n\nCopyright (c) 2019, X\n\nRedistribution and use in source and binary forms, with or without\nmodification, are permitted ...\n"
           "3. Neither the name of the copyright holder nor the names of its\n   contributors may be used ...\n\n"
           'THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"\nAND ANY EXPRESS ...')
    assert F.check_license_text("LICENSE", bsd, "BSD-3-Clause") is None
    assert F.check_license_text("LICENSE", MIT, "BSD-3-Clause") is not None
    assert F.check_license_text("LICENSE", MIT, "Apache-2.0") is not None       # the kind decides, not the file name
    assert F.check_license_text("LICENSE-Assets", CC_BY, "CC-BY-3.0") is None
    # share-alike, non-commercial and other versions are not CC-BY 3.0
    for other in ("Attribution-ShareAlike 3.0 Unported license (SPDX identifier: CC-BY-SA-3.0)", "Attribution-NonCommercial 3.0 Unported license (SPDX identifier: CC-BY-NC-3.0)",
                  "Attribution 4.0 International license (SPDX identifier: CC-BY-4.0)"):
        assert F.check_license_text("LICENSE-Assets", CC_BY.replace("Attribution 3.0 Unported\nlicense (SPDX identifier: CC-BY-3.0)", other), "CC-BY-3.0") is not None
    assert F.check_license_text("LICENSE-Assets", "GNU GENERAL PUBLIC LICENSE Version 3", "CC-BY-3.0") is not None
    assert F.check_license_text("LICENSE", MIT, "WTFPL") is not None


OLD_8 = ["impeller_gmn50", "krc_actuator", "chess_clock", "knight", "foxtrot_abstract_pca", "foxtrot_cube_hole", "heatsink_w50_l100", "gt2_pulley_20t"]
# the eight parts that do not get through on main today (WAVE_C_PLAN.md section 3.5): the suite must hold them
NOT_THROUGH_TODAY = ["odri_foot_structure", "so101_motor_holder_base", "so101_wrist_roll_pitch", "so101_base", "so_4040_base_mount", "chess_bishop", "so101_handle",
                     "so101_moving_jaw"]


def test_items_are_pinned():
    assert len(F.ITEMS) == 62 and len({i.id for i in F.ITEMS}) == 62 and len({(i.repo, i.path) for i in F.ITEMS}) == 62
    assert len({i.sha256 for i in F.ITEMS}) == 62                      # no file twice under two names
    for i in F.ITEMS:
        assert len(F.REPOS[i.repo].sha) == 40 and len(i.sha256) == 64 and 0 < i.size <= F.MAX_BYTES
        assert i.category in F.CATEGORIES and i.why
    excluded = " ".join(F.EXCLUDED)
    for i in F.ITEMS:
        assert i.repo not in excluded or i.repo == "KoalbyMQP/Hardware-Parts"  # only the vendor assembly of that repo is excluded
    # the first pilot: the same 8 ids, in the same order, still fetched by fetch_mit_corpus.py
    assert [i.id for i in F.FIRST8] == OLD_8 and [i.id for i in F.ITEMS[:8]] == OLD_8
    assert all(F.REPOS[r].license_kinds and len(F.REPOS[r].license_kinds) == len(F.REPOS[r].licenses) for r in F.REPOS)


def test_suite_follows_its_rule():
    """Gate C-PILOT, row "suite": 30+ models, 3+ in each of the six categories, licence and source per file; and the
    rule of docs/qa-audit/PILOT_SUITE.md: caps, licence tiers, the vendor rule, nothing left out for failing."""
    assert len(F.ITEMS) >= F.MIN_MODELS
    per_cat = {c: sum(1 for i in F.ITEMS if i.category == c) for c in F.CATEGORIES}
    assert all(per_cat[c] >= F.MIN_PER_CATEGORY for c in F.MISSION_CATEGORIES), per_cat
    assert set(NOT_THROUGH_TODAY) <= {i.id for i in F.ITEMS}
    for name, repo in F.REPOS.items():
        mine = [i for i in F.ITEMS if i.repo == name]
        assert mine, f"{name} gives no model"
        assert repo.license_label.split()[0] in ("MIT", "Apache-2.0", "BSD-3-Clause", "CC-BY-3.0")
        if repo.tier == 1:
            assert len(mine) <= (F.CAP_GENERATED_CATALOGUE if name == "earthtojake/step.parts" else F.CAP_PER_SOURCE)
        else:
            assert repo.license_label == "CC-BY-3.0" and {i.category for i in mine} <= set(F.TIER2_FOLDERS)
            assert all(sum(1 for i in mine if i.category == c) <= F.CAP_TIER2_PER_CATEGORY for c in F.TIER2_FOLDERS)
    for i in F.ITEMS:
        assert F.suite_rule_reasons(i, F.REPOS[i.repo]) == [], i.id
        assert i.zip_member or i.step_parts_id or i.path in F.SOURCE_FILES[i.repo], f"{i.id}: not a file of the source's listing"
    # every STEP file of the sources' listings is a model or has its reason, and the reason is never a result
    taken = {(i.repo, i.path) for i in F.ITEMS}
    for repo, paths in F.SOURCE_FILES.items():
        for p in paths:
            if (repo, p) in taken or p.endswith(".zip"):
                continue
            e = F.exclusion_of(repo, p)
            assert e is not None, f"{repo}: {p} is neither in the suite nor excluded by the rule"
            assert e["kind"] in F.EXCLUSION_KINDS
    assert {e["kind"] for e in F.EXCLUDED_FILES} <= set(F.EXCLUSION_KINDS)
    # the cap of the one source that passes it is spent in the rule's order: the current arm and Optional, then nothing of SO100
    so = [i.path for i in F.ITEMS if i.repo == "TheRobotStudio/SO-ARM100"]
    assert len(so) == F.CAP_PER_SOURCE and not any(p.startswith("STEP/SO100/") for p in so)
    assert sorted(p for p in F.SOURCE_FILES["TheRobotStudio/SO-ARM100"] if not p.startswith("STEP/SO100/")) == sorted(so)
    # the CC-BY folders are taken whole, in path order, up to the cap
    fc = "FreeCAD/FreeCAD-library"
    for cat, folders in F.TIER2_FOLDERS.items():
        listed = sorted(p for p in F.SOURCE_FILES[fc] if p.startswith(folders))[:F.CAP_TIER2_PER_CATEGORY]
        assert sorted(i.path for i in F.ITEMS if i.repo == fc and i.category == cat) == listed, cat


def test_suite_doc_is_the_rule_of_the_data():
    assert F.SUITE_DOC.read_text() == F.suite_doc(), "run: python3 -I tests/agentic/pilot/fetch_pilot_corpus.py --write-doc"
    doc = F.suite_doc()
    assert all(f"`{i.id}`" in doc and i.sha256[:12] in doc for i in F.ITEMS)
    assert R.BENCH_CATEGORIES.keys() == F.CATEGORIES.keys() and R.MISSION_CATEGORIES == F.MISSION_CATEGORIES
    assert (R.GATE_MODELS, R.GATE_PER_CATEGORY) == (F.MIN_MODELS, F.MIN_PER_CATEGORY)


FREECAD_STEP = b"ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION(('FreeCAD Model'),'2;1');\nFILE_NAME('x.step','2016-12-05T14:33:15',('Author'),(''),\n'Open CASCADE STEP processor 6.8','FreeCAD','Unknown');\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n"


def test_vendor_and_licence_rules_skip_a_file(tmp_path, monkeypatch):
    import hashlib
    sha = lambda b: hashlib.sha256(b).hexdigest()   # noqa: E731
    duct = next(i for i in F.ITEMS if i.id == "fc_duct_circular_reduction")
    files = {"/LICENSE-Assets": CC_BY.encode(), "/LICENSE": MIT.encode()}
    monkeypatch.setattr(F, "get", fake_get(files))

    def fetch(item, data):
        files["/" + __import__("urllib.parse").parse.quote(item.path)] = data
        return F.fetch_item(F.Item(**{**item.__dict__, "sha256": sha(data), "size": len(data)}), tmp_path, {}, dry=False)

    assert fetch(duct, FREECAD_STEP)["status"] == "ok"
    # a CC-BY file whose header does not name FreeCAD as the originating system (a vendor's export) is not taken
    row = fetch(duct, FREECAD_STEP.replace(b"'FreeCAD','Unknown'", b"'SolidWorks 2016','Unknown'"))
    assert row["status"] == "skipped" and "originating system" in row["reason"]
    # CC-BY is used only for the listed categories and folders
    row = fetch(F.Item(**{**duct.__dict__, "category": "bracket"}), FREECAD_STEP)
    assert row["status"] == "skipped" and "licence rule" in row["reason"]
    row = fetch(F.Item(**{**duct.__dict__, "path": "Mechanical Parts/Fasteners/Bolts/x.step"}), FREECAD_STEP)
    assert row["status"] == "skipped" and "outside the folders" in row["reason"]
    # a path that names a bought-in component is never taken, whatever the repository's licence, and nothing is downloaded for it
    for path in ("STEP/SO100/STS3215_03a.step", "mechanics/actuator_module_v1/step_files/motor_antigravity_4004_custom_shaft.STEP",
                 "Electro-pneumatic/Cylinders/PM-16-100-CYLINDER.STEP", "Electro-pneumatic/Manifolds/FESTO/VALVULA.STEP"):
        knight = next(i for i in F.ITEMS if i.id == "knight")
        row = F.fetch_item(F.Item(**{**knight.__dict__, "path": path}), tmp_path, {}, dry=True)
        assert row["status"] == "skipped" and "vendor rule" in row["reason"], path
    # a licence file that is no longer CC-BY 3.0 skips every file of the repository
    files["/LICENSE-Assets"] = CC_BY.replace("Attribution 3.0 Unported", "Attribution-ShareAlike 3.0 Unported").encode()
    row = fetch(duct, FREECAD_STEP)
    assert row["status"] == "skipped" and "CC-BY 3.0" in row["reason"]


def test_sources_and_suite_json(tmp_path):
    rows = [{"id": i.id, "repo": i.repo, "path": i.path, "sha": F.REPOS[i.repo].sha, "license": F.REPOS[i.repo].license_label, "tier": F.REPOS[i.repo].tier,
             "category": i.category, "file": f"{i.id}.step", "size": i.size, "sha256": i.sha256, "why": i.why, "first8": i.first8, "status": "ok", "reason": ""} for i in F.ITEMS]
    md = F.sources_md(rows)
    assert "## Attribution (CC-BY 3.0)" in md and md.count("[authors](https://github.com/FreeCAD/FreeCAD-library/commits/") == 23
    assert "Creative Commons Attribution 3.0 Unported" in md and "so101_assembly.step" in md.split("Assemblies:")[1]
    suite = json.loads(F.suite_json(rows))["models"]
    assert [m["id"] for m in suite] == [i.id for i in F.ITEMS] and {m["category"] for m in suite} == set(F.CATEGORIES)
    (tmp_path / "suite.json").write_text(F.suite_json(rows))
    assert P.suite_table(tmp_path)["fc_kp08"]["category"] == "casting" and P.suite_table(tmp_path / "nowhere") == {}


def fake_get(files: dict[str, bytes]):
    def get(url: str, limit: int = F.MAX_BYTES, tries: int = 1) -> bytes:
        for k, v in files.items():
            if url.endswith(k):
                return v
        raise F.CheckFailed(f"404 {url}")
    return get


def step_parts_files(part: dict, review_ids: list[str], notes: str = "MIT License for original project material") -> dict[str, bytes]:
    csv = "id,name,sourceLicense\n" + "".join(f"{i},x,CC-BY-4.0\n" for i in review_ids)
    return {"/LICENSE": MIT.encode(), "/THIRD_PARTY_NOTICES.md": notes.encode(), "/catalog/parts.json": json.dumps([part]).encode(),
            "/catalog/new-parts-review.csv": csv.encode()}


@pytest.mark.parametrize("part,review,header,ok", [
    ({"id": "gt2_pulley_20t_bore5_w6"}, [], STEP, True),
    ({"id": "gt2_pulley_20t_bore5_w6", "stepSource": "https://vendor/x.step"}, [], STEP, False),
    ({"id": "gt2_pulley_20t_bore5_w6", "productPage": "https://vendor"}, [], STEP, False),
    ({"id": "gt2_pulley_20t_bore5_w6"}, ["gt2_pulley_20t_bore5_w6"], STEP, False),
    # a null stepSource alone is not enough: a KiCad marker in the STEP header makes it third-party
    ({"id": "gt2_pulley_20t_bore5_w6"}, [], STEP.replace(b"FILE_NAME('x')", b"FILE_NAME('KiCad electronic assembly')"), False),
])
def test_step_parts_mit_original_rule(tmp_path, monkeypatch, part, review, header, ok):
    item = next(i for i in F.ITEMS if i.id == "gt2_pulley_20t")
    item = F.Item(**{**item.__dict__, "sha256": __import__("hashlib").sha256(header).hexdigest()})
    files = step_parts_files(part, review)
    files["/" + item.path] = header
    monkeypatch.setattr(F, "get", fake_get(files))
    row = F.fetch_item(item, tmp_path, {}, dry=False)
    assert (row["status"] == "ok") is ok, row
    assert (tmp_path / "gt2_pulley_20t.step").exists() is ok


def test_bad_hash_and_not_step_are_skipped(tmp_path, monkeypatch):
    item = next(i for i in F.ITEMS if i.id == "foxtrot_cube_hole")
    files = {"/LICENSE-MIT": MIT.encode(), "/LICENSE-APACHE": b"Apache License\nVersion 2.0, January 2004", "/" + item.path: STEP}
    monkeypatch.setattr(F, "get", fake_get(files))
    row = F.fetch_item(item, tmp_path, {}, dry=False)
    assert row["status"] == "skipped" and "sha256" in row["reason"]
    bad = F.Item(**{**item.__dict__, "sha256": __import__("hashlib").sha256(b"solid x\n").hexdigest()})
    files["/" + item.path] = b"solid x\n"
    row = F.fetch_item(bad, tmp_path, {}, dry=False)
    assert row["status"] == "skipped" and "ISO-10303-21" in row["reason"]


def test_zip_member_by_exact_name_only(tmp_path, monkeypatch):
    import hashlib
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("../evil.step", STEP)
        z.writestr("KRC_Actuator.step", STEP)
    blob = buf.getvalue()
    item = next(i for i in F.ITEMS if i.id == "krc_actuator")
    item = F.Item(**{**item.__dict__, "sha256": hashlib.sha256(STEP).hexdigest(), "zip_sha256": hashlib.sha256(blob).hexdigest()})
    monkeypatch.setattr(F, "get", fake_get({"/LICENSE": MIT.encode(), "/" + item.path: blob}))
    row = F.fetch_item(item, tmp_path, {}, dry=False)
    assert row["status"] == "ok", row
    assert sorted(p.name for p in tmp_path.iterdir()) == ["krc_actuator.step"]
    assert not (tmp_path.parent / "evil.step").exists()


def model(mid: str, **kw) -> dict:
    base = {
        "id": mid, "file": f"/x/{mid}.step", "bytes": 1234, "notes": [], "complete": True,
        "import": {"status": "succeeded", "wall_seconds": 1.0, "units": "mm", "bodies": 1, "faces": 6, "edges": 12, "vertices": 8, "diagonal": 173.2,
                   "body_names": ["Part"], "ns_tags": [], "small_features": {"total": 0, "by_kind": {}}, "interfaces": {"contact": 0, "overlap": 0, "tied": 0},
                   "gaps": {"count": 0, "tolerance": 0.1}, "warnings": []},
        "mesh": {"status": "succeeded", "elements": 1000, "dof": 6000, "verdict": "pass", "worst": {"sicn": 0.3, "element_quality": 0.3}, "gate_rules": [],
                 "wall_seconds": 2.0, "peak_rss_mb": 100, "element_counts": {"C3D10": 1000}},
        "screenshots": {"input": {"path": f"/out/screenshots/{mid}_01_input.png", "variety": 0.5}, "output": {"path": f"/out/screenshots/{mid}_02_output.png", "variety": 0.5}},
        "inp_validate": {"status": "pass", "checks": 20}, "ccx": {"status": "pass", "seconds": 1.0},
    }
    for k, v in kw.items():
        base[k] = {**base.get(k, {}), **v} if isinstance(v, dict) and isinstance(base.get(k), dict) else v
    return base


def test_report_sections_gallery_and_friction():
    rows = [
        model("plain"),
        model("thin", mesh={"verdict": "fail", "gate_rules": [{"id": "aspect_hard", "level": "fail", "count": 12}]},
              **{"import": {"small_features": {"total": 3, "by_kind": {"sliver_face": 3}}}}),
        model("asm", **{"import": {"bodies": 3, "interfaces": {"contact": 0, "overlap": 2, "tied": 0}, "gaps": {"count": 1, "tolerance": 0.1, "min_distance": 0.05}}},
              ccx={"status": "fail", "findings": ["singular stiffness (unrestrained body?)"], "errors": []},
              stress=[{"mode": "inflation", "status": "timeout", "error": "budget"}]),
        model("broken", **{"import": {"status": "failed", "error": "OCC reader failed"}}, mesh={}, screenshots={}),
    ]
    rows[3]["mesh"] = {}
    md = R.render(Path("/out"), {"title": "T", "models": rows, "options": {}})
    for h in ["## Executive summary", "## Visual model gallery", "| Input (Imported CAD) | Output (Mesh & Quality) |", "## Stress modes",
              "## Friction log", "### Contacts/*TIE", "## Milestone 4 priority recommendation"]:
        assert h in md
    assert '<img src="screenshots/plain_01_input.png"' in md and '<img src="screenshots/plain_02_output.png"' in md
    assert R.overall(rows[0]) == "PASS" and R.overall(rows[1]) == "FAIL" and R.overall(rows[2]) == "WARN" and R.overall(rows[3]) == "IMPORT FAIL"
    items = R.friction(rows)
    cats = {(i["model"], i["category"]) for i in items}
    assert ("asm", "Contacts/*TIE") in cats and ("thin", "Quality Verdict") in cats and ("broken", "Import/Healing") in cats and ("asm", "Export/Solver") in cats
    top = R.m4_priority(items)[0]
    assert top[0] == "contact / inflation (PR-11 L)" and top[1] >= 4


def _hex_body(tag: int, method: str = "sweep", **kw) -> dict:
    row = {"tag": tag, "name": f"Body {tag}", "elements": 100, "method": method, "mesh_of": None, "source_rung": "mapped" if method == "sweep" else None,
           "layers": 4 if method == "sweep" else None, "scaled_jacobian": {"min": 0.9, "median": 0.99} if method == "sweep" else None, "straightened": 0, "reason": None}
    return {**row, **kw}


def test_try_hex_is_graded_per_body():
    """PR-B5: a hex job is graded body by body: swept inside the bar, swept under it, tetrahedra by choice, tetrahedra
    with the sweep's reason. The report lists the bodies and the friction log names the bodies the sweep refused."""
    stacked = {"code": "class_none", "text": "No sweep direction: a hole crosses its walls"}
    mixed = {"mode": "hex", "status": "succeeded", "verdict": "pass", "elements": 700, "hex": {"method": "auto", "ties": 2}, "hex_bodies": [
        _hex_body(1), _hex_body(2, mesh_of=1), _hex_body(3, "tet", elements=400, reason=stacked), _hex_body(4, "tet", reason={"code": "chosen", "text": "Tetrahedra were chosen for this body"})]}
    g = R.grade_hex(mixed)
    assert (g["grade"], g["bodies"], g["swept"], g["swept_low"], g["tet"], g["tet_chosen"], g["copies"], g["ties"]) == ("mixed", 4, 2, 0, 1, 1, 1, 2)
    assert g["hex_fraction"] == 200 / 700 and g["reasons"] == {"class_none": 1} and (g["worst_sj_min"], g["worst_sj_median"]) == (0.9, 0.99)
    assert [r["grade"] for r in g["rows"]] == ["swept", "swept", "tet", "tet_chosen"]
    assert R.hex_line(g) == "2 of 4 bodies swept (1 as copies), hex fraction 0.29; 1 keep tetrahedra: 1 class_none; 1 with tetrahedra by choice; 2 ties to neighbours"

    all_hex = {"mode": "hex", "status": "succeeded", "hex": {"method": "auto"}, "hex_bodies": [_hex_body(1), _hex_body(2)]}
    assert R.grade_hex(all_hex)["grade"] == "hex" and R.grade_hex(all_hex)["hex_fraction"] == 1.0
    # the bar is the plan's: min 0.35 and median 0.85, each on its own
    low = {"mode": "hex", "status": "succeeded", "hex": {"method": "auto"}, "hex_bodies": [_hex_body(1), _hex_body(2, scaled_jacobian={"min": 0.36, "median": 0.84})]}
    assert R.grade_hex(low)["grade"] == "low" and R.grade_hex(low)["swept_low"] == 1
    edge = {"mode": "hex", "status": "succeeded", "hex": {"method": "auto"}, "hex_bodies": [_hex_body(1, scaled_jacobian={"min": 0.35, "median": 0.85})]}
    assert R.grade_hex(edge)["grade"] == "hex"
    none = {"mode": "hex", "status": "succeeded", "hex": {"method": "auto"}, "hex_bodies": [_hex_body(1, "tet", reason={"code": "class_none", "text": "x"})]}
    assert R.grade_hex(none)["grade"] == "tet" and R.grade_hex(none)["hex_fraction"] == 0.0
    # no per-body data (older rows, a failed job, the legacy subdivision mesher): not graded, never guessed
    assert R.grade_hex({"mode": "hex", "status": "failed"}) is None
    assert R.grade_hex({"mode": "hex", "status": "succeeded", "hex": {"method": "subdivision"}, "hex_bodies": [_hex_body(1, "tet")]}) is None

    rows = [model("asm", stress=[mixed]), model("bar", stress=[all_hex]), model("bad", stress=[low]), model("old", stress=[{"mode": "hex", "status": "succeeded", "verdict": "fail"}])]
    md = R.render(Path("/out"), {"title": "T", "models": rows, "options": {}})
    assert "## Hex per body" in md
    assert "| asm | mixed | 4 | 2 (1 copies) | 0 | 1 | 1 | 0.29 | 0.9 / 0.99 | 2 | 1 class_none |" in md
    assert "| Body 2 | swept (copy of body 1) | 100 | mapped | 4 | 0.9 / 0.99 | – |" in md
    assert "| Body 3 | tetrahedra | 400 | – | – | – / – | No sweep direction: a hole crosses its walls |" in md
    assert "| bar | hex | 2 | 2 | 0 | 0 | 0 | 1.00 |" in md and "| old |" not in md.split("## Hex per body")[1].split("## Friction log")[0]
    items = {(i["model"], i["category"]): i for i in R.friction(rows)}
    assert items[("asm", "Meshing/Timeouts")]["text"].startswith("--try-hex: 2 of 4 bodies swept") and items[("asm", "Meshing/Timeouts")]["tracks"] == [list(R.TRACKS)[0]]
    assert "under the scaled Jacobian bar (worst min 0.36, median 0.84)" in items[("bad", "Quality Verdict")]["text"]
    assert not [k for k in items if k[0] == "bar"]


# ---- bench_krc.py (Wave A benchmark B-KRC): the gate table, offline ----------------------------------

import bench_krc as B  # noqa: E402


def _bench_run(ready: float, ok: bool = True, pss: float = 900.0) -> dict:
    raw = {"rc": 0 if ok else 2, "wall_s": ready + 100.0, "ready_wall_s": ready + 1.0, "error": None if ok else "HandoffMismatch: body 3",
           "ready": {"event": "ready", "seconds": ready, "stage_seconds": {"kernel": ready - 5.0, "tessellate": 5.0}, "stats": {"bodies": 1607}},
           "result": {"event": "result", "seconds": ready, "seconds_total": ready + 100.0, "interface_seconds": 100.0, "interface_status": "done",
                      "stage_seconds": {"kernel": ready - 5.0, "tessellate": 5.0, "interfaces": 90.0}, "instancing": {"prototypes": 313, "bodies": 1607}} if ok else None,
           "memory": {"tree_pss_mb": pss, "tree_rss_mb": pss * 2, "process_hwm_mb": pss - 100.0, "processes": 5}, "memory_at_ready": None}
    return B.summarise_run(raw)


def _bench_topo(volume: float = 533011.2886, area: float = 294704.0713, bodies: int = 1607, prototypes: int = 313) -> dict:
    return {"instancing": {"prototypes": prototypes, "bodies": bodies}, "stats": {"bodies": bodies, "faces": 27798, "volume": volume, "area": area}}


def _bench_verify(failed: int = 0, centroid: float = 3e-9, bodies: int = 1607) -> dict:
    return {"solids_in_file": 1607, "bodies_in_report": 1607, "bodies_checked": bodies, "faces_checked": 27798, "unpaired_solids": 1607 - bodies,
            "worst": {"volume_rel": 2e-12, "centroid_over_diag": 1e-12, "face_centroid_over_diag": centroid, "face_area_rel": 1e-10}, "failed": [], "failed_count": failed, "seconds": 30.0}


def test_bench_summary_separates_ready_from_the_follow_on_stage():
    r = _bench_run(41.0)
    assert r["ok"] and r["ready_s"] == 41.0 and r["interface_s"] == 100.0 and r["total_s"] == 141.0
    assert set(r["ready_stage_seconds"]) == {"kernel", "tessellate"} and "interfaces" in r["stage_seconds"]
    failed = _bench_run(41.0, ok=False)
    assert not failed["ok"] and failed["error"].startswith("HandoffMismatch")


def test_bench_gates_pass_on_the_plan_numbers():
    g = {x["gate"]: x for x in B.gates([_bench_run(t) for t in (39.6, 41.1, 44.9)], _bench_topo(), _bench_verify(), B.KRC)}
    assert all(x["pass"] for x in g.values()), g
    assert "median 41.1 s" in g["import time"]["measured"]
    assert g["memory"]["target_met"] is True


def test_bench_gates_fail_when_they_should():
    runs = [_bench_run(t) for t in (39.6, 41.1, 44.9)]
    gate = lambda **k: {x["gate"]: x for x in B.gates(k.get("runs", runs), k.get("topo", _bench_topo()), k.get("verify", _bench_verify()), k.get("expect", B.KRC))}  # noqa: E731
    assert gate(runs=[_bench_run(t) for t in (44.0, 45.0, 46.0)])["import time"]["pass"] is False     # median 45.0 is not under 45
    assert gate(runs=[_bench_run(40.0), _bench_run(40.0), _bench_run(40.0, ok=False)])["import time"]["pass"] is False   # a failed run is not dropped
    assert gate(runs=[])["import time"]["pass"] is False
    assert gate(topo=_bench_topo(prototypes=331))["instances"]["pass"] is False
    assert gate(topo={"stats": _bench_topo()["stats"]})["instances"]["pass"] is False                   # not instanced at all
    assert gate(topo=_bench_topo(volume=533011.29 * (1 + 3e-6)))["nothing lost"]["pass"] is False
    assert gate(topo=_bench_topo(bodies=1606))["nothing lost"]["pass"] is False
    assert gate(verify=None)["copies are real"]["pass"] is False                                        # not run is not a pass
    assert gate(verify=_bench_verify(failed=1))["copies are real"]["pass"] is False
    assert gate(verify=_bench_verify(centroid=2e-6))["copies are real"]["pass"] is False
    assert gate(verify=_bench_verify(bodies=1606))["copies are real"]["pass"] is False
    over = gate(runs=[_bench_run(40.0, pss=1600.0)] * 3)["memory"]
    assert over["pass"] is True and over["target_met"] is False                                         # reported; the target is not a gate
    other = gate(expect=None)["nothing lost"]
    assert other["pass"] is None                                                                        # another file: no known totals, no verdict


def test_bench_report_lists_gates_and_stages():
    runs = [_bench_run(t) for t in (39.6, 41.1, 44.9)]
    data = {"file": "krc_actuator.step", "sha256": "85ad9c97aecfdece" + "0" * 48, "threads": 4, "commit": "abc1234", "cpus": 4, "runs": runs, "median_run": runs[1],
            "verify": _bench_verify(), "gates": B.gates(runs, _bench_topo(), _bench_verify(), B.KRC)}
    data["median_run"]["instancing"] = {"prototypes": 313, "bodies": 1607, "repeated_prototypes": 114, "instanced_bodies": 1408, "file_instances": 101, "geometric_instances": 1193,
                                        "candidates_rejected": 28, "max_deviation": 3.14e-6}
    md = B.report_md(data)
    assert "| import time |" in md and "| kernel | 36.1 | geometry ready |" in md and "| interfaces | 90.0 | follow-on |" in md
    assert "313 prototypes for 1607 bodies" in md and "FAIL" not in md


# ---- the benchmark of the pilot suite (Wave C, PR-C5): report arithmetic, solver choice, resume ----------------------------
def bench_model(mid: str, category: str = "general", **kw) -> dict:
    row = model(mid, **kw)
    row.update(category=category, license="MIT", mode="batch", session_seconds=10.0)
    row["mesh"].setdefault("nodes", 2000)
    return row


def test_benchmark_arithmetic_and_gate():
    """10 models with every way of not getting through: the counts, the percentages over all models, the per-category
    rows and the two gates of decision D2 (90 % solvable, at most 5 % verdict FAIL)."""
    rows = [
        bench_model("p1", "casting"), bench_model("p2", "casting"), bench_model("p3", "casting"),
        bench_model("w1", "bracket", mesh={"verdict": "warn", "warned_elements": 3}),
        bench_model("f1", "bracket", mesh={"verdict": "fail", "failed_elements": 7, "gate_rules": [{"id": "sicn_fail", "level": "fail", "count": 7}]}),
        bench_model("imp", "impeller", **{"import": {"status": "failed", "error": "reader failed"}}, mesh={}, inp_validate=None, ccx=None),
        bench_model("nomesh", "impeller", mesh={"status": "failed", "error": "PLC Error:  A segment and a facet intersect", "verdict": None}, inp_validate=None, ccx=None),
        bench_model("deck", "pressure", inp_validate={"status": "fail", "failed": [{"name": "tie.surfaces"}]}),
        bench_model("slow", "pressure", mesh={"verdict": "warn"}, ccx={"status": "timeout", "seconds": 300.0, "reason": "ccx did not finish in 300 s", "solver": "direct"}),
        bench_model("skip", "pressure", ccx={"status": "skip", "reason": "500000 nodes > --ccx-max-nodes 400000"}),
    ]
    rows[5]["mesh"] = {}
    b = R.benchmark({"models": rows, "git": "abc1234", "suite": None})
    t = b["total"]
    assert (t["models"], t["imported"], t["meshed"], t["pass"], t["warn"], t["fail"], t["no_mesh"], t["deck_valid"], t["solved"], t["solvable"]) == (10, 9, 8, 5, 2, 1, 2, 7, 6, 5)
    assert t["percent"] == {"imported": 90.0, "meshed": 80.0, "pass": 50.0, "warn": 20.0, "fail": 10.0, "no_mesh": 20.0, "deck_valid": 70.0, "solved": 60.0, "solvable": 50.0}
    assert t["through"] == 4                                          # solvable and not FAIL: p1 p2 p3 w1
    assert t["runtime_seconds"] == {"total": 407.0, "median": 11.0, "max": 310.0}   # sessions 10 x 10 s, ccx 1 s on 7 decks and 300 s on `slow`
    by = {r["id"]: r for r in b["models"]}
    assert by["f1"]["solvable"] and not by["f1"]["through"] and by["f1"]["why"] == "verdict FAIL: sicn_fail 7"
    assert not by["slow"]["solved"] and by["slow"]["deck_valid"] and "ccx timeout" in by["slow"]["why"]
    assert not by["skip"]["solvable"] and "ccx skip" in by["skip"]["why"]       # a check that did not run is not a solved deck
    assert not by["deck"]["solvable"] and by["deck"]["solved"] and "tie.surfaces" in by["deck"]["why"]
    assert by["imp"]["outcome"] == "IMPORT FAIL" and by["nomesh"]["outcome"] == "MESH FAIL" and by["nomesh"]["verdict"] is None
    assert "PLC Error: A segment" in by["nomesh"]["why"]
    c = b["by_category"]
    assert list(c) == ["casting", "bracket", "impeller", "pressure"]            # the order of the categories, only those present
    assert c["casting"]["percent"]["solvable"] == 100.0 and c["impeller"]["percent"]["solvable"] == 0.0 and c["bracket"]["percent"]["fail"] == 50.0
    assert c["pressure"]["solvable"] == 0 and c["pressure"]["percent"]["deck_valid"] == 66.7
    g = b["gate"]
    assert not g["pass"] and not g["solvable"]["pass"] and not g["fail_rate"]["pass"] and "not a run of the whole fixed suite" in g["suite"]["note"]
    md = R.render_benchmark(b)
    for h in ("## Gate C-PILOT", "## Benchmark table", "## By category", "## Models that do not get through (6)", "## Models"):
        assert h in md
    assert "| **all** | 10 | 90.0 % (9) | 50.0 % (5) | 20.0 % (2) | 10.0 % (1) | 20.0 % (2) | 70.0 % (7) | 60.0 % (6) | **50.0 % (5)** |" in md
    assert "| solvable | at least 90 %" in md and "| 50.0 % (5 of 10) | **FAIL** |" in md and "| 10.0 % (1 of 10) | **FAIL** |" in md
    assert "`nomesh` (Impellers): **MESH FAIL**. mesh failed: PLC Error" in md


def suite_rows(n_fail: int = 0, n_unsolved: int = 0) -> list[dict]:
    cats = [c for c in R.MISSION_CATEGORIES for _ in range(3)] + ["general"] * 22          # 40 models, 3 in each of the six
    rows = [bench_model(f"m{k:02d}", c) for k, c in enumerate(cats)]
    for r in rows[:n_fail]:
        r["mesh"].update(verdict="fail", failed_elements=1, gate_rules=[{"id": "sicn_fail", "level": "fail", "count": 1}])
    for r in rows[len(rows) - n_unsolved:]:
        r["ccx"] = {"status": "fail", "errors": ["*ERROR in e_c3d: nonpositive jacobian"], "findings": ["negative Jacobian"]}
    return rows


def test_benchmark_gate_edges_and_wrap_rule():
    """Decision D2 at its edges: 90 % solvable passes and one model less does not; 5 % FAIL passes and one more does
    not; a wrapped model counts only under 1 % volume delta; fewer than 3 models in a category fails the suite row."""
    ok = R.benchmark({"models": suite_rows(n_fail=2, n_unsolved=4), "suite": "pilot"})          # 36 of 40 = 90 %, 2 of 40 = 5 %
    assert ok["gate"]["pass"] and ok["gate"]["suite"]["pass"] and ok["gate"]["solvable"]["measured_percent"] == 90.0 and ok["gate"]["fail_rate"]["measured_percent"] == 5.0
    assert not R.benchmark({"models": suite_rows(n_unsolved=5), "suite": "pilot"})["gate"]["solvable"]["pass"]      # 87.5 %
    assert not R.benchmark({"models": suite_rows(n_fail=3), "suite": "pilot"})["gate"]["fail_rate"]["pass"]         # 7.5 %
    assert not R.benchmark({"models": suite_rows(), "suite": None})["gate"]["pass"]                                 # any folder: never "the gate passed"
    few = [r for r in suite_rows() if r["category"] != "impeller"] + [bench_model("imp1", "impeller"), bench_model("imp2", "impeller")]
    g = R.benchmark({"models": few, "suite": "pilot"})["gate"]
    assert not g["suite"]["pass"] and g["suite"]["categories_below_minimum"] == ["Impellers"] and not g["pass"]
    assert not R.benchmark({"models": suite_rows()[:29], "suite": "pilot"})["gate"]["suite"]["pass"]               # under 30 models
    # the wrap: counted under 1 % volume delta, not counted at 1 % or without a number
    rows = suite_rows()
    rows[0]["mesh"]["wrap"] = {"volume_delta_percent": -0.18}
    rows[1]["mesh"]["wrap"] = {"volume_delta_percent": 1.0}
    rows[2]["mesh"]["wrap"] = {}
    b = R.benchmark({"models": rows, "suite": "pilot"})
    by = {r["id"]: r for r in b["models"]}
    assert by["m00"]["solvable"] and by["m00"]["wrapped"] and not by["m01"]["solvable"] and "volume delta of 1.0 %" in by["m01"]["why"]
    assert not by["m02"]["solvable"] and b["total"]["wrapped"] == 3 and b["total"]["solvable"] == 38
    # the repair report is in every summary (PR-C1): only a kept operator makes a model "repaired"
    rows = suite_rows()
    rows[0]["mesh"]["repair"] = {"status": "measured", "changed": False, "operators": []}
    rows[1]["mesh"]["repair"] = {"status": "repaired", "changed": True, "operators": [{"name": "collapse", "kept": True}]}
    b = R.benchmark({"models": rows, "suite": "pilot"})
    by = {r["id"]: r for r in b["models"]}
    assert not by["m00"]["repaired"] and by["m00"]["repair_status"] == "measured" and by["m01"]["repaired"] and not by["m02"]["repaired"]
    assert b["total"]["repaired"] == 1 and by["m02"]["repair_status"] is None


def test_benchmark_rescued_against_a_baseline():
    """The "rescued" column: not through in the baseline (verdict FAIL, or no valid solved deck), through now."""
    base_rows = suite_rows(n_fail=2, n_unsolved=1)
    base = R.benchmark({"models": base_rows, "suite": "pilot", "git": "base123"})
    now_rows = suite_rows(n_fail=1)                       # m01 repaired (FAIL -> PASS), m39 solves now, m00 still FAIL
    now_rows[5]["mesh"] = {"status": "failed", "error": "worker died (signal 11)"}   # and one model that got through before does not now
    b = R.benchmark({"models": now_rows, "suite": "pilot", "git": "now4567"}, base)
    assert b["rescued"] == ["m01", "m39"] and b["lost"] == ["m05"]
    by = {r["id"]: r for r in b["models"]}
    assert by["m01"]["baseline_outcome"] == "FAIL" and by["m00"]["baseline_outcome"] == "FAIL" and not by["m00"]["rescued"]
    assert b["baseline"]["commit"] == "base123" and b["baseline"]["total"]["fail"] == 2
    md = R.render_benchmark(b)
    assert "Rescued (not through in the baseline, through now): `m01`, `m39`." in md and "Lost (through in the baseline, not through now): `m05`." in md
    assert "| baseline (`base123`) | 40 |" in md and "| FAIL | yes |" in md
    # the trend record is plain JSON and keeps its shape through a write and a read
    assert json.loads(json.dumps(b))["total"] == b["total"]


def test_committed_baseline_is_the_suite(tmp_path):
    """docs/qa-audit/raw/pilot_baseline.json: one row per model of the suite, counts that add up, and the benchmark
    CLI writes into a folder that does not exist yet (a run against the baseline rescues and loses nothing itself)."""
    base = json.loads(P.SUITE_BASELINE.read_text())
    assert [m["id"] for m in base["models"]] == [i.id for i in F.ITEMS] and base["commit"] and not base["settings_changed"]
    assert {m["id"]: m["category"] for m in base["models"]} == {i.id: i.category for i in F.ITEMS}
    t = base["total"]
    assert t["models"] == len(F.ITEMS) == t["pass"] + t["warn"] + t["fail"] + t["no_mesh"] and t["repaired"] == 0 and t["wrapped"] == 0
    assert t["solvable"] == sum(m["solvable"] for m in base["models"]) and t["fail"] == sum(m["verdict"] == "fail" for m in base["models"])
    assert sum(c["models"] for c in base["by_category"].values()) == t["models"]
    assert base["gate"]["suite"]["pass"] and not base["gate"]["pass"]          # the suite is in order; main does not pass the gate yet
    # the same rows against themselves: nothing rescued, nothing lost
    rows = [bench_model(m["id"], m["category"]) for m in base["models"]]
    results = tmp_path / "pilot_results.json"
    results.write_text(json.dumps({"models": rows, "suite": "pilot"}))
    same = R.benchmark({"models": rows, "suite": "pilot"})
    (tmp_path / "b.json").write_text(json.dumps(same))
    assert R.main(["bench", str(results), "--baseline", str(tmp_path / "b.json"), "--out", str(tmp_path / "new" / "dir")]) == 0
    again = json.loads((tmp_path / "new" / "dir" / "pilot_benchmark.json").read_text())
    assert again["rescued"] == [] and again["lost"] == [] and (tmp_path / "new" / "dir" / "PILOT_BENCHMARK.md").exists()
    # against the committed baseline, a run where every model is through rescues exactly the baseline's misses
    b = R.benchmark({"models": rows, "suite": "pilot"}, base)
    assert b["rescued"] == [m["id"] for m in base["models"] if not m["through"]] and b["lost"] == []


def test_solver_follows_the_deck_size():
    """Decision D4 (b): the direct solver up to 150,000 nodes, the iterative one above."""
    assert P.ITERATIVE_ABOVE_NODES == 150_000
    assert P.solver_for(150_000) is None and P.solver_for(150_001) == "ITERATIVE CHOLESKY" and P.solver_for(10) is None
    assert P.solver_for(5_000, iterative_above=1_000) == "ITERATIVE CHOLESKY"
    # the other solver is the second attempt, and it runs only when the first gives no answer
    assert P.solver_plan(100_000) == [None, "ITERATIVE CHOLESKY"] and P.solver_plan(200_000) == ["ITERATIVE CHOLESKY", None]
    assert P.no_answer({"status": "timeout", "exit": None, "errors": []})
    assert P.no_answer({"status": "ran", "exit": -9, "errors": []}) and P.no_answer({"status": "ran", "exit": 134, "errors": []})    # killed, SPOOLES abort
    assert not P.no_answer({"status": "ran", "exit": 0, "errors": []})
    assert not P.no_answer({"status": "ran", "exit": 201, "errors": ["*ERROR in e_c3d: nonpositive jacobian"]})                      # CalculiX's own verdict: an answer


def test_a_deck_of_tetrahedra_takes_the_direct_solver_while_its_estimated_memory_is_under_12_gb():
    """Decision D5 (a) of the Wave D plan (PR-D7): by element type and estimated memory, not by size alone."""
    assert P.DIRECT_MEMORY_LIMIT_GB == 12 and P.DIRECT_FALLBACK_MEMORY_GB == 12
    assert P.tets_of({"C3D10": 82_712}) == 82_712 and P.tets_of({"C3D4": 80}) == 10 and P.tets_of({"C3D10": 5, "C3D20R": 5}) is None
    # measured (4 vCPU): the thin-walled SO-ARM base, 145,797 nodes, 3.2 GB; the solid ODRI pulley, 150,006 nodes, 11.4 GB
    assert 3.2 < P.direct_memory_gb(145_797, 82_712) < 4.3 and 11.4 < P.direct_memory_gb(150_006, 103_636) < 14
    assert P.solver_plan(145_797, None, 82_712) == [None, "ITERATIVE CHOLESKY"]
    assert P.solver_plan(275_400, None, 170_735) == [None, "ITERATIVE CHOLESKY"]            # 9.3 GB, 150 s with the direct solver
    assert P.solver_plan(150_006, None, 103_636) == ["ITERATIVE CHOLESKY", None]
    assert "under 12 GB, so it runs first" in P.solver_rule(145_797, None, 82_712)
    # without a count of tetrahedra (any other deck) the node rule of decision D4 (b) stands
    assert P.solver_plan(275_400) == ["ITERATIVE CHOLESKY", None] and "above 150,000 nodes" in P.solver_rule(275_400)


def test_quick_check_of_a_deck_of_tetrahedra_holds_the_direct_solver_to_its_memory_limit(tmp_path, monkeypatch):
    deck = tmp_path / "one.inp"
    deck.write_text("*NODE\n1, 0., 0., 0.\n2, 1., 0., 0.\n3, 0., 1., 0.\n4, 0., 0., 1.\n*ELEMENT, TYPE=C3D4, ELSET=EALL\n1, 1, 2, 3, 4\n")
    calls = []

    def attempt(ccx, work, text, solver, timeout_s, memory_gb):
        calls.append((solver or "direct", memory_gb))
        (work / "job.frd").write_text("")
        return {"solver": solver or "direct", "status": "ran", "seconds": 1.0, "exit": 0, "log": ""}

    import tests.agentic.oracles.ccx_check as C
    monkeypatch.setattr(C, "find_ccx", lambda: "ccx")
    monkeypatch.setattr(P, "_ccx_attempt", attempt)
    r = P.ccx_quick({"id": "one", "mesh": {"deck": str(deck), "nodes": 4}}, tmp_path, 300.0, 400_000)        # the default: decision D5 (a)
    assert r["status"] == "pass" and calls == [("direct", 12)] and r["solver_rule"].startswith("tetrahedra only, 4 nodes")
    calls.clear()
    monkeypatch.setattr(P, "DIRECT_MEMORY_FIT", (1e9, 1.0, 0.0))
    r = P.ccx_quick({"id": "one", "mesh": {"deck": str(deck), "nodes": 4}}, tmp_path, 300.0, 400_000)
    assert calls == [("ITERATIVE CHOLESKY", None)] and "not under 12 GB" in r["solver_rule"]


def quick_check_with(monkeypatch, tmp_path, nodes_over: bool, outcomes: dict) -> tuple[dict, list]:
    """ccx_quick on a one-element deck with the ccx runs replaced: `outcomes` maps a solver name to (status, exit, log)."""
    deck = tmp_path / "one.inp"
    deck.write_text("*NODE\n1, 0., 0., 0.\n2, 1., 0., 0.\n3, 0., 1., 0.\n4, 0., 0., 1.\n*ELEMENT, TYPE=C3D4, ELSET=EALL\n1, 1, 2, 3, 4\n")
    calls = []

    def attempt(ccx, work, text, solver, timeout_s, memory_gb):
        name = solver or "direct"
        calls.append((name, memory_gb))
        status, code, log = outcomes[name]
        if status == "ran" and code == 0:
            (work / "job.frd").write_text("")
        return {"solver": name, "status": status, "seconds": 1.0, "exit": code, "log": log}

    import tests.agentic.oracles.ccx_check as C
    monkeypatch.setattr(C, "find_ccx", lambda: "ccx")
    monkeypatch.setattr(P, "_ccx_attempt", attempt)
    r = P.ccx_quick({"id": "one", "mesh": {"deck": str(deck), "nodes": 4}}, tmp_path, 300.0, 400_000, iterative_above=3 if nodes_over else 150_000)
    return r, calls


def test_quick_check_takes_the_other_solver_when_the_first_gives_no_answer(tmp_path, monkeypatch):
    ok, timeout = ("ran", 0, "Job finished"), ("timeout", None, "")
    # the solver of decision D4 (b) answers: one run, no second
    r, calls = quick_check_with(monkeypatch, tmp_path, False, {"direct": ok})
    assert r["status"] == "pass" and r["solver"] == "direct" and calls == [("direct", None)] and len(r["attempts"]) == 1
    r, calls = quick_check_with(monkeypatch, tmp_path, True, {"ITERATIVE CHOLESKY": ok})
    assert r["status"] == "pass" and r["solver"] == "ITERATIVE CHOLESKY" and len(calls) == 1
    # the iterative solver runs into the time limit (a mesh with slivers): the direct solver gets one run, under a memory limit
    r, calls = quick_check_with(monkeypatch, tmp_path, True, {"ITERATIVE CHOLESKY": timeout, "direct": ok})
    assert r["status"] == "pass" and r["solver"] == "direct" and calls == [("ITERATIVE CHOLESKY", None), ("direct", P.DIRECT_FALLBACK_MEMORY_GB)]
    assert [a["status"] for a in r["attempts"]] == ["timeout", "ran"] and r["seconds"] >= 0
    # the direct solver aborts inside SPOOLES without a CalculiX error: the iterative solver gets one run
    r, calls = quick_check_with(monkeypatch, tmp_path, False, {"direct": ("ran", 134, "fatal error in GPart_makeYCmap"), "ITERATIVE CHOLESKY": ok})
    assert r["status"] == "pass" and r["solver"] == "ITERATIVE CHOLESKY" and [c[0] for c in calls] == ["direct", "ITERATIVE CHOLESKY"]
    # neither answers in time: not solved, and the reason names both
    r, calls = quick_check_with(monkeypatch, tmp_path, False, {"direct": timeout, "ITERATIVE CHOLESKY": timeout})
    assert r["status"] == "timeout" and "the direct solver or the ITERATIVE CHOLESKY solver" in r["reason"] and len(calls) == 2
    # a CalculiX error is an answer: the deck fails, the other solver is not asked
    bad = ("ran", 201, " *ERROR in e_c3d: nonpositive jacobian\n determinant in element 1")
    r, calls = quick_check_with(monkeypatch, tmp_path, False, {"direct": bad})
    assert r["status"] == "fail" and r["findings"] == ["negative Jacobian"] and len(calls) == 1
    # both end without an answer: a failure that says so
    dead = ("ran", -9, "")
    r, calls = quick_check_with(monkeypatch, tmp_path, True, {"ITERATIVE CHOLESKY": dead, "direct": dead})
    assert r["status"] == "fail" and "exit code -9 and no CalculiX error" in r["findings"][0] and len(calls) == 2


def fake_pilot(monkeypatch, tmp_path, die_on: str | None = None) -> tuple[Path, Path, list[str]]:
    """run_pilot.main() offline: three model files, a session that writes a row without the product, no deck checks.
    `die_on`: the session of this model dies with the runner (KeyboardInterrupt, as when the run is killed)."""
    folder, out = tmp_path / "models", tmp_path / "out"
    folder.mkdir(exist_ok=True)
    for name in ("a", "b", "c"):
        (folder / f"{name}.step").write_bytes(STEP + name.encode())
    ran: list[str] = []

    def session(mid, f, out_dir, a, recipe=False):
        if mid == die_on:
            raise KeyboardInterrupt
        ran.append(mid)
        row = bench_model(mid)
        row.update(inp_validate=None, ccx=None)
        return row

    monkeypatch.setattr(P, "run_session", session)
    monkeypatch.setattr(P, "validate_deck", lambda row: {"status": "pass", "checks": 20})
    monkeypatch.setattr(P, "ccx_quick", lambda row, *a, **k: {"status": "pass", "seconds": 1.0, "solver": "direct"})
    return folder, out, ran


def test_resume_after_a_killed_model(tmp_path, monkeypatch):
    """A run killed during its second model leaves the first model's finished row and nothing for the second.
    --resume takes the first over and runs the other two; without --resume everything runs again; a row made from
    another file, or with other options, is not taken over."""
    folder, out, ran = fake_pilot(monkeypatch, tmp_path, die_on="b")
    with pytest.raises(KeyboardInterrupt):
        P.main([str(folder), "--batch", "--out", str(out)])
    assert ran == ["a"] and sorted(p.name for p in (out / "rows").iterdir()) == ["a.json"] and not (out / "pilot_results.json").exists()

    folder, out, ran = fake_pilot(monkeypatch, tmp_path)
    assert P.main([str(folder), "--batch", "--resume", "--out", str(out)]) == 0
    assert ran == ["b", "c"]
    data = json.loads((out / "pilot_results.json").read_text())
    assert [m["id"] for m in data["models"]] == ["a", "b", "c"] and data["resumed_rows"] == 1 and data["mode"] == "batch"
    bench = json.loads((out / "pilot_benchmark.json").read_text())
    assert bench["total"]["models"] == 3 and bench["total"]["solvable"] == 3 and (out / "PILOT_BENCHMARK.md").exists()

    ran.clear()
    assert P.main([str(folder), "--batch", "--resume", "--out", str(out)]) == 0 and ran == []           # everything finished: nothing runs
    (folder / "b.step").write_bytes(STEP + b"changed")                                                    # another file under the same name
    assert P.main([str(folder), "--batch", "--resume", "--out", str(out)]) == 0 and ran == ["b"]
    ran.clear()
    assert P.main([str(folder), "--batch", "--resume", "--out", str(out), "--set", "repair=off"]) == 0 and ran == ["a", "b", "c"]   # other settings
    ran.clear()
    (out / "rows" / "c.json").write_text('{"id": "c", "row_fin')                                         # a row cut short is no row
    assert P.main([str(folder), "--batch", "--resume", "--out", str(out), "--set", "repair=off"]) == 0 and ran == ["c"]
    ran.clear()
    assert P.main([str(folder), "--batch", "--out", str(out)]) == 0 and ran == ["a", "b", "c"]           # no --resume: all again
    # --gate turns a failing gate into the exit code; a folder that is not the suite never passes it
    assert P.main([str(folder), "--batch", "--resume", "--out", str(out), "--gate"]) == 1


def test_batch_settings_and_metrics():
    import batch_session as S
    sets = S.parse_set(["repair=off", "global_settings.fineness=0.7", "repair_spec={\"max_move\": 0}", "wrap=true"])
    st = S.apply_set({"global_settings": {"fineness": 0.5, "element_order": 2}}, sets)
    assert st == {"global_settings": {"fineness": 0.7, "element_order": 2}, "repair": "off", "repair_spec": {"max_move": 0}, "wrap": True}
    with pytest.raises(ValueError):
        S.parse_set(["repair"])
    m = S.mesh_metrics({"id": "m1", "num_elements": 10, "num_nodes": 30, "element_counts": {"C3D10": 10},
                        "gates": {"verdict": "fail", "failed_elements": 2, "warned_elements": 1, "rules": [{"id": "sicn_fail", "level": "fail", "count": 2}, {"id": "x", "level": "info", "count": 5}]},
                        "quality": [{"name": "sicn", "min": 0.004, "max": 0.9, "below_threshold": 2}], "repair": {"operators": []}})
    assert (m["verdict"], m["failed_elements"], m["dof"], m["worst"]["sicn"], m["gate_rules"]) == ("fail", 2, 90, 0.004, [{"id": "sicn_fail", "level": "fail", "count": 2}])
    assert m["repair"] == {"operators": []} and "wrap" not in m
    i = S.import_metrics({"units": "mm", "bodies": [{"name": "Base", "volume": 2.0}, {"name": "Solid 2", "volume": 1.0}], "faces": [1, 2], "edges": [], "vertices": [],
                          "small_features": [{"kind": "sliver_face"}, {"kind": "sliver_face"}], "interfaces": [{"kind": "contact", "tied": True}], "gaps": [{"distance": 0.05}]})
    assert (i["bodies"], i["faces"], i["named_body_count"], i["volume_total"], i["small_features"]["by_kind"], i["interfaces"]["tied"], i["gaps"]["min_distance"]) == \
        (2, 2, 1, 3.0, {"sliver_face": 2}, 1, 0.05)


def test_batch_rows_need_no_screenshots():
    rows = [bench_model("a")]
    rows[0]["screenshots"] = {}
    assert not [i for i in R.friction(rows) if "screenshot" in i["text"]]
    md = R.render(Path("/out"), {"title": "T", "models": rows, "options": {}})
    assert "| Input (Imported CAD) | Output (Mesh & Quality) |" not in md and "### a" in md
