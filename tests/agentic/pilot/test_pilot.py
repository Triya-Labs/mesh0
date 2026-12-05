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

import fetch_mit_corpus as F  # noqa: E402
import report as R  # noqa: E402

MIT = "MIT License\n\nCopyright (c) 2026 X\n\n" + F.MIT_GRANT + " ...\n\n" + F.MIT_WARRANTY + ", EXPRESS OR IMPLIED\n"
STEP = b"ISO-10303-21;\nHEADER;\nFILE_NAME('x');\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n"


def test_license_texts():
    assert F.check_license_text("LICENSE", MIT) is None
    assert F.check_license_text("LICENSE", "GNU GENERAL PUBLIC LICENSE Version 3") is not None
    assert F.check_license_text("LICENSE-APACHE", "Apache License\n Version 2.0, January 2004") is None
    assert F.check_license_text("LICENSE-APACHE", MIT) is not None


def test_items_are_pinned():
    assert len(F.ITEMS) == 8 and len({i.id for i in F.ITEMS}) == 8
    for i in F.ITEMS:
        assert len(F.REPOS[i.repo].sha) == 40 and len(i.sha256) == 64
    excluded = " ".join(F.EXCLUDED)
    for i in F.ITEMS:
        assert i.repo not in excluded or i.repo == "KoalbyMQP/Hardware-Parts"  # only the vendor assembly of that repo is excluded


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
