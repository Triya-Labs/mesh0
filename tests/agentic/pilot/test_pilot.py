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
