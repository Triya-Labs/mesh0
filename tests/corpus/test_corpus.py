"""Integrity of the synthetic CAD corpus (lane 1A of the QA audit): run with  python3 -m pytest -q tests/corpus

* manifest.json validates against manifest.schema.json; every file exists with its sha256 and size, within budget
* every locator (manifest and E-tier settings) resolves to exactly one entity of the topology the mesher's own geometry
  worker reports, both exactly (OpenCASCADE distances, locate_exact.py) and with the harness's reference resolver
  (tests/agentic/harness/locate.ts) on the worker's tessellation, and both give the same tag
* names used by measurements, selection sets, scenarios and solver set-ups exist
* `generate_corpus.py --check` regenerates every file byte for byte (set MESH0_CORPUS_SKIP_REGEN=1 to skip)

These tests check the corpus, not the product: product results against the truth are the Wave 2 suites' job.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import warnings
from functools import lru_cache
from pathlib import Path

import pytest

CORPUS = Path(__file__).resolve().parent
ROOT = CORPUS.parents[1]
MESHER = ROOT / "services" / "mesher"
MANIFEST = json.loads((CORPUS / "manifest.json").read_text())
GEOMS = {g["id"]: g for g in MANIFEST["geometries"]}
CAD_KEYS = ("step", "brep", "iges", "step_v1")

sys.path.insert(0, str(MESHER))


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _primary(g: dict) -> str | None:
    for k in CAD_KEYS:
        if k in g["files"]:
            return g["files"][k]["path"]
    return None


# ---- product workers (read-only use) -------------------------------------------------------------
@lru_cache(maxsize=None)
def _worker(rel: str, ops_json: str = "[]") -> tuple[dict | None, str]:
    """Run mesh0_mesher.worker.geometry_worker on a corpus file (as apps/web/tests/helpers.ts:runPythonWorker does).
    Returns (topology, out_dir), or (None, error message) when the product fails on the file: that is a product
    finding for the Wave 2 suites, not a corpus defect, so the locator checks then fall back to exact resolution."""
    job = Path(tempfile.mkdtemp(prefix="mesh0-corpus-"))
    out = job / "out"
    src = CORPUS / rel
    (job / "input.json").write_text(json.dumps({"source_path": str(src), "filename": src.name, "healing": {}, "out_dir": str(out),
                                                "operations": json.loads(ops_json), "threads": 1}))
    r = subprocess.run([sys.executable, "-m", "mesh0_mesher.worker.geometry_worker", str(job)], cwd=MESHER, capture_output=True,
                       text=True, timeout=180)
    if r.returncode != 0:
        errs = [json.loads(ln).get("error", "") for ln in r.stdout.splitlines() if ln.startswith("{") and '"error"' in ln]
        return None, (errs[-1] if errs else r.stderr[-500:])
    return json.loads((out / "topology.json").read_text()), str(out)


def _exact(rel: str, locators: dict, ops: list) -> dict:
    req = {"source_path": str(CORPUS / rel), "healing": {}, "operations": ops, "locators": locators}
    r = subprocess.run([sys.executable, str(CORPUS / "locate_exact.py")], input=json.dumps(req), capture_output=True, text=True,
                       timeout=180, cwd=ROOT)
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads(r.stdout.strip().splitlines()[-1])


@lru_cache(maxsize=1)
def _node_ok() -> bool:
    node = shutil.which("node")
    if not node:
        return False
    r = subprocess.run([node, "-e", "process.exit(Number(process.versions.node.split('.')[0]) >= 22 ? 0 : 1)"])
    return r.returncode == 0


def _harness(out_dir: str, locators: dict) -> dict:
    r = subprocess.run(["node", str(CORPUS / "locate_with_harness.ts"), out_dir], input=json.dumps(locators), capture_output=True,
                       text=True, timeout=120, cwd=ROOT)
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads(r.stdout)


def _tags(topo: dict, dim: int) -> set[int]:
    key = {0: "vertices", 1: "edges", 2: "faces", 3: "bodies"}[dim]
    return {int(e["tag"]) for e in topo[key]}


def _check_locators(rel: str, locators: dict, ops: list | None = None) -> dict:
    """Resolve locators on the worker's topology both ways; returns {name: tag}. Fails on any disagreement."""
    ops = ops or []
    topo, out = _worker(rel, json.dumps(ops, sort_keys=True))
    if topo is None:
        warnings.warn(f"product geometry worker fails on {rel} ({out}); locators checked by exact resolution only")
    exact = _exact(rel, locators, ops)
    problems = []
    for name, loc in locators.items():
        hits = exact[name]
        if len(hits) != 1:
            problems.append(f"{name}: exact resolution gives {hits}")
        elif topo is not None and hits[0] not in _tags(topo, loc["dim"]):
            problems.append(f"{name}: tag {hits[0]} is not in the worker's topology")
    if topo is not None and _node_ok():
        h = _harness(out, locators)
        for name in locators:
            if isinstance(h[name], str):
                problems.append(f"{name}: harness locate.ts {h[name]}")
            elif len(exact[name]) == 1 and h[name] != exact[name][0]:
                problems.append(f"{name}: harness locate.ts gives {h[name]}, exact gives {exact[name][0]}")
    assert not problems, f"{rel}:\n  " + "\n  ".join(problems)
    return {k: v[0] for k, v in exact.items()}


# ---- manifest and files ---------------------------------------------------------------------------
def test_manifest_validates_against_schema():
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads((CORPUS / "manifest.schema.json").read_text())
    jsonschema.Draft202012Validator.check_schema(schema)
    errors = sorted(jsonschema.Draft202012Validator(schema).iter_errors(MANIFEST), key=lambda e: list(e.path))
    assert not errors, "\n".join(f"{e.json_path}: {e.message}" for e in errors[:20])


def test_manifest_shape():
    ids = [g["id"] for g in MANIFEST["geometries"]]
    assert len(ids) == len(set(ids)) == 51
    assert {g["tier"] for g in MANIFEST["geometries"]} == set("ABCDEFGHIJ")
    for g in MANIFEST["geometries"]:
        assert g["id"][0] == g["tier"]
        t = g["truth"]
        if t.get("volume") is not None:
            assert t["bodies"] == len(t["body_list"])
            assert abs(sum(b["volume"] for b in t["body_list"]) - t["volume"]) <= 1e-6 * t["volume"]
            for mat, rho in MANIFEST["densities_kg_m3"].items():
                assert abs(t["mass_kg"][mat] - t["volume"] * rho * 1e-9) <= 1e-9 * t["mass_kg"][mat]
            I = t["inertia_unit_density"]
            assert all(abs(I[i][j] - I[j][i]) <= 1e-9 * abs(I[0][0]) for i in range(3) for j in range(3)), "inertia not symmetric"


def test_total_size_budget():
    total = sum(f["bytes"] for g in MANIFEST["geometries"] for f in g["files"].values())
    assert total == MANIFEST["total_bytes"] <= 15 * 1024 * 1024


@pytest.mark.parametrize("gid", sorted(GEOMS))
def test_files_exist_with_hash(gid):
    for key, f in GEOMS[gid]["files"].items():
        p = CORPUS / f["path"]
        assert p.is_file(), f"{gid}.{key}: {f['path']} missing"
        assert p.stat().st_size == f["bytes"] <= 3 * 1024 * 1024
        assert _sha(p) == f["sha256"], f"{gid}.{key}: {f['path']} does not match its manifest sha256 (regenerate the corpus)"


@pytest.mark.parametrize("gid", sorted(GEOMS))
def test_named_references_exist(gid):
    g = GEOMS[gid]
    names = set(g["locators"])
    t = g["truth"]
    refs = [m[k] for m in t["measurements"] for k in ("a", "b")]
    refs += [x[k] for x in t["interfaces"] + t["gaps"] for k in ("a", "b")]
    for s in (t.get("selection_sets") or {}).values():
        seed = s["seed"] if isinstance(s["seed"], list) else [s["seed"]]
        refs += seed + list(s.get("expect") or [])
    solver = t.get("solver") or {}
    refs += [solver[k] for k in ("fixed", "load_face") if k in solver] + [ld["face"] for ld in solver.get("loads", [])]
    for sc in (t.get("scenarios") or {}).values():
        refs += [b for grp in sc.get("body_groups", []) for b in grp["bodies"]] + sc.get("bodies_to_mesh", [])
        if "op" in sc:
            refs.append(sc["op"]["body"])
    missing = sorted({r for r in refs if r not in names})
    assert not missing, f"{gid}: names without a locator: {missing}"


def test_stl_triangle_truth():
    import generate_corpus as gc  # noqa: PLC0415  (tests/corpus is on sys.path under pytest's rootdir insertion)

    d01 = GEOMS["D01"]
    vol, area = gc.stl_volume_area((CORPUS / d01["files"]["stl"]["path"]).read_bytes())
    assert vol == pytest.approx(d01["truth"]["stl"]["triangle_volume"], rel=1e-9)
    assert vol == pytest.approx(d01["truth"]["volume"], rel=d01["truth"]["formats"]["stl"]["volume_rel_vs_truth"])
    d05 = GEOMS["D05"]["truth"]["stl"]
    closed = (CORPUS / GEOMS["D05"]["files"]["stl_closed"]["path"]).read_bytes()
    leaky = (CORPUS / GEOMS["D05"]["files"]["stl_leaky"]["path"]).read_bytes()
    assert len(gc.stl_triangles(closed)) == d05["closed"]["triangles"]
    assert len(gc.stl_triangles(leaky)) == d05["leaky"]["triangles"] == d05["closed"]["triangles"] - 1


# ---- locators against the mesher's own topology ---------------------------------------------------
@pytest.mark.parametrize("gid", sorted(g for g in GEOMS if GEOMS[g]["locators"] and _primary(GEOMS[g]) and GEOMS[g]["tier"] != "E"))
def test_locators_resolve_once(gid):
    g = GEOMS[gid]
    _check_locators(_primary(g), g["locators"])
    # per-body truth locators too (bodies of the processed model)
    _check_locators(_primary(g), {f"body:{b['name']}": b["locator"] for b in g["truth"]["body_list"]})


def _settings_refs(x, out: dict, skip_ops: bool) -> dict:
    if isinstance(x, dict):
        if "locator" in x and "name" in x:
            out[x["name"]] = x["locator"]
        for k, v in x.items():
            if not (skip_ops and k == "operations"):
                _settings_refs(v, out, skip_ops)
    elif isinstance(x, list):
        for v in x:
            _settings_refs(v, out, skip_ops)
    return out


@pytest.mark.parametrize("gid", sorted(g for g in GEOMS if GEOMS[g]["tier"] == "E"))
def test_remap_settings_locators(gid):
    """E-tier settings: operation bodies resolve on v1 without operations; every other reference on v1 with the
    operations replayed; references expected `found` also resolve on v2 (with the operations replayed there)."""
    from mesh0_mesher.remap import fingerprint_of

    g = GEOMS[gid]
    doc = json.loads((CORPUS / g["files"]["settings"]["path"]).read_text())
    s = doc["settings"]
    v1, v2 = g["files"]["step_v1"]["path"], g["files"]["step_v2"]["path"]
    op_refs = {o["body"]["name"]: o["body"]["locator"] for o in s.get("operations", [])}
    tags = _check_locators(v1, op_refs)
    topo_v1, err = _worker(v1)
    assert topo_v1 is not None, err
    ops = []
    for o in s.get("operations", []):
        tag = tags[o["body"]["name"]]
        ops.append({"id": o["id"], "name": o["name"], "kind": "split", "enabled": True, "point": o["point"], "normal": o["normal"],
                    "keep": o["keep"], "scale": 1.0, "body": {"dim": 3, "tag": tag, "fingerprint": fingerprint_of(topo_v1, 3, tag)}})
    refs = _settings_refs(s, {}, skip_ops=True)
    _check_locators(v1, refs, ops)
    found = {x["ref"] for x in doc["expect"] if x["expect"] == "found"} - set(op_refs)
    _check_locators(v2, {k: v for k, v in refs.items() if k in found}, ops)
    # every expectation names a reference of the settings
    assert {x["ref"] for x in doc["expect"]} <= set(refs) | set(op_refs)


# ---- determinism ---------------------------------------------------------------------------------
@pytest.mark.skipif(os.environ.get("MESH0_CORPUS_SKIP_REGEN") == "1", reason="MESH0_CORPUS_SKIP_REGEN=1")
def test_regeneration_is_byte_identical():
    r = subprocess.run([sys.executable, str(CORPUS / "generate_corpus.py"), "--check"], capture_output=True, text=True, timeout=600, cwd=ROOT)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]
