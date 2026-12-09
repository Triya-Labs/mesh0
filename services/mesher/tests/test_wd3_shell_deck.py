"""Wave D, PR-D3: the shell mesher (worker/shell_mesh.py), the shell deck (*SHELL SECTION, *NODAL THICKNESS, sets and
surfaces carried to the mid-surface) and the shell checks of the audit oracles.

The tests of docs/qa-audit/WAVE_D_PLAN.md section 5 (PR-D3), each against an oracle that does not come from the code
under test:
  1. J01, J02, J03 set to "Shell": the deck passes `inp_validate` with its shell checks (every shell element in one
     section that names a material, thickness positive, no inverted element, normals consistent, no element thicker
     than the radius of its wall), at least 90 % quadrilaterals, the area of the mesh is the closed-form area of the
     manifest, the section thickness is the wall the generator built. The checks themselves are tried on planted
     faults: a flipped element, a zero thickness, an element in no section, a wall thicker than its radius.
  2. CalculiX: a plate strip as a shell cantilever within 1.5 % of beam theory (nu = 0; B01 has a slot and a hole,
     see the PR text), and J03 within 2 % of its swept C3D20R reference in deflection and gauge stress. The reference
     values are in fixtures/wd3_shell_references.json, written by `bench_wave_d.py shell --write-reference` from two
     element sizes of the solid that agree within 0.5 % (decision D1).
  3. Named selections of J01 on the shell deck: a wall face (node set on the mid plane, element set, a surface on the
     side the face was picked on), a wall edge (the rim of the lip: nodes on its line, a surface of element edges of
     its length) and a hole rim (nodes on the circle).
  4. Nodal thickness: a taper planted into the kernel's report of a plate (2 mm to 1 mm) gives NODAL THICKNESS cards
     equal to the field at every node, and CalculiX's tip deflection is the closed form of the tapered cantilever.
  5. Algorithm 11 on request: used where it finishes; with a budget it cannot meet the job falls back to the default
     rule in bounded time, gives the default mesh and says why. Never in a deterministic job.
  6. (UI lane, server: `ui/server/shell/J01` in tests/agentic/audit.)
Further: the deterministic deck repeats; linear order writes S4 / S4R; a shell beside a solid is meshed beside it (PR-D4)
the estimate knows a shell job; the service's mesh summary carries the
shell block and its API process loads none of OCP, mmgpy, scipy. That decks without a shell choice are the decks of
`main` is pinned by sha256 in test_wd1_midsurface.py (test 7), which this PR keeps green.
Every worker job, service process and CalculiX run is started by one fixture, four at a time (time budget of the
file: 25 s on 4 vCPU).
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pytest

from mesh0_mesher.models import GlobalMeshSettings, MeshSettings
from mesh0_mesher.worker import elements, shell_mesh

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]
CORPUS = REPO / "tests" / "corpus"
MANIFEST = json.loads((CORPUS / "manifest.json").read_text()) if (CORPUS / "manifest.json").exists() else {"geometries": []}
GEOMS = {g["id"]: g for g in MANIFEST["geometries"]}
REFERENCES = json.loads((Path(__file__).resolve().parent / "fixtures" / "wd3_shell_references.json").read_text())
SHEETS = ("J01", "J02", "J03")
STRIP = (100.0, 20.0, 2.0)                  # length, width, thickness of the cantilever
TAPER = (2.0, 1.0)                          # planted wall thickness at x = 0 and at x = length
STEEL_NU0 = {"E": 210000.0, "nu": 0.0, "density": 7.85e-9}
J01_SELECTIONS = ("floor_outside", "wall_inside", "lip_rim", "floor_hole")
ALG11_BUDGET_S = "0.05"

pytestmark = pytest.mark.skipif("J01" not in GEOMS, reason="QA corpus (tier J) not present")

# the mesh worker with a taper planted into the kernel's mid-surface report (argv: the job directory, t0, t1, length):
# the kernel of PR-D1 builds constant walls only, PR-D2 brings the real ones (J04). The samples are the contract
# shell_mesh reads: `thickness_samples` rows [x, y, z, t] on a mid face.
PLANTED_TAPER = """
import sys
from mesh0_mesher.geometry_kernel import midsurface
t0, t1, length = (float(v) for v in sys.argv[2:5])
real = midsurface.build
def build(solid, walls=None, budget_s=20.0):
    shape, report = real(solid, walls, budget_s)
    for f in report.get("faces") or []:
        if len(sys.argv) > 5 and sys.argv[5] == "field":     # the linear field of PR-D2's general junctions
            f["thickness"] = 0.5 * (t0 + t1)
            f["thickness_field"] = {"kind": "linear", "point": [0.5 * length, 10.0, 1.0], "value": 0.5 * (t0 + t1), "gradient": [(t1 - t0) / length, 0.0, 0.0],
                                    "min": min(t0, t1), "max": max(t0, t1)}
        else:
            f["thickness_samples"] = [[x, y, 1.0, t0 + (t1 - t0) * x / length] for x in (0.0, 0.3 * length, length) for y in (0.0, 20.0)]
    return shape, report
midsurface.build = build
from mesh0_mesher.worker import mesh_worker
mesh_worker.main(sys.argv[1])
"""

# the service as a browser uses it (argv: J03, the two face tags): Shell on the body, two named selections, an
# estimate and a mesh; prints the estimate, the mesh summary and which engines this API process loaded
SERVICE = """
import json, sys, time
from fastapi.testclient import TestClient
from mesh0_mesher.main import app

def wait(client, job_id):
    t0 = time.time()
    while time.time() - t0 < 120:
        j = client.get(f"/api/jobs/{job_id}").json()
        if j["status"] in ("succeeded", "failed", "cancelled"):
            return j
        time.sleep(0.05)
    raise AssertionError("job did not end")

out = {}
with TestClient(app) as client:
    pid = client.post("/api/projects", json={"name": "wd3"}).json()["id"]
    try:
        with open(sys.argv[1], "rb") as fh:
            j = client.post(f"/api/projects/{pid}/geometry", files={"file": ("J03.step", fh, "application/step")}).json()
        assert wait(client, j["id"])["status"] == "succeeded"
        topo = client.get(f"/api/projects/{pid}/geometry/topology").json()
        out["offered"] = [b["thin_wall"]["shell"]["offered"] for b in topo["bodies"]]
        settings = {"body_methods": [{"method": "shell", "bodies": [{"dim": 3, "tag": b["tag"]} for b in topo["bodies"]]}],
                    "named_selections": [{"name": "fixed", "entities": [{"dim": 2, "tag": int(sys.argv[2])}]},
                                         {"name": "load", "entities": [{"dim": 2, "tag": int(sys.argv[3])}]}]}
        j = wait(client, client.post(f"/api/projects/{pid}/estimate", json={"settings": settings}).json()["id"])
        out["estimate"] = j.get("result", {}).get("estimate")
        j = wait(client, client.post(f"/api/projects/{pid}/meshes", json={"name": "shell", "settings": settings}).json()["id"])
        assert j["status"] == "succeeded", j.get("error")
        out["summary"] = client.get(f"/api/projects/{pid}/meshes/{j['result']['mesh_id']}").json()
    finally:
        client.delete(f"/api/projects/{pid}")
out["engines_in_api_process"] = sorted(m for m in ("OCP", "mmgpy", "scipy") if m in sys.modules)
print(json.dumps(out))
"""


def corpus(gid: str) -> Path:
    return CORPUS / GEOMS[gid]["files"]["step"]["path"]


def truth(gid: str) -> dict:
    return GEOMS[gid]["truth"]["midsurface"]["bodies"][0]


def oracles():
    sys.path.insert(0, str(REPO))
    try:
        from tests.agentic.oracles import ccx_check, inp_parse, inp_validate
    except Exception as e:  # pragma: no cover - the oracles live in the repository, outside the service package
        pytest.skip(f"oracles not importable: {e}")
    return ccx_check, inp_parse, inp_validate


def face_tags(path: Path, locators: dict[str, dict]) -> dict[str, int]:
    """Face tags of a CAD file at locator points, with gmsh as a calculator (the face closest to the point). The
    tests then check on the deck that the sets lie where the locator is: a wrong tag cannot pass."""
    import gmsh

    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.occ.importShapes(str(path))
        gmsh.model.occ.synchronize()
        out = {}
        for name, loc in locators.items():
            best = min(gmsh.model.getEntities(2), key=lambda e: math.dist(gmsh.model.getClosestPoint(2, e[1], loc["point"])[0], loc["point"]))
            out[name] = best[1]
        return out
    finally:
        gmsh.finalize()


def write_step(path: Path, boxes: list[tuple[float, ...]]) -> Path:
    """Boxes (x, y, z, dx, dy, dz) as one STEP file, written by gmsh."""
    import gmsh

    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        for b in boxes:
            gmsh.model.occ.addBox(*b)
        gmsh.model.occ.synchronize()
        gmsh.write(str(path))
    finally:
        gmsh.finalize()
    return path


def shell_settings(tags: dict[str, int] | None = None, bodies: tuple[int, ...] = (1,), **gs) -> dict:
    return {"body_methods": [{"method": "shell", "bodies": [{"dim": 3, "tag": b} for b in bodies]}], "global_settings": gs,
            "named_selections": [{"name": n, "entities": [{"dim": 2, "tag": t}]} for n, t in (tags or {}).items()]}


def worker(job_dir: Path, source: Path, settings: dict, mode: str = "mesh", script: list[str] | None = None, env: dict | None = None) -> dict:
    """One mesh worker process: {"summary" | "estimate", "warnings", "out", "seconds", "sha256"}; raises on an error event."""
    job_dir.mkdir(parents=True, exist_ok=True)
    out = job_dir / "out"
    (job_dir / "input.json").write_text(json.dumps({"source_path": str(source), "filename": source.name, "settings": settings, "mode": mode,
                                                    "out_dir": str(out), "mesh_name": "wd3"}))
    cmd = [sys.executable, "-c", script[0], str(job_dir), *script[1:]] if script else [sys.executable, "-m", "mesh0_mesher.worker.mesh_worker", str(job_dir)]
    t0 = time.time()
    p = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=120, env={**os.environ, **(env or {})})
    seconds = time.time() - t0
    events = [json.loads(line) for line in p.stdout.splitlines() if line.startswith("{")]
    errors = [e for e in events if e.get("event") == "error"]
    assert not errors and p.returncode == 0, (errors or p.stderr[-800:])
    res = next(e for e in events if e.get("event") == "result")
    got = {"warnings": res.get("warnings") or (res.get("summary") or {}).get("warnings") or [], "out": out, "seconds": seconds,
           "summary": res.get("summary"), "estimate": res.get("estimate")}
    if mode == "mesh":
        got["sha256"] = hashlib.sha256((out / "mesh.inp").read_bytes()).hexdigest()
    return got


def solve(run: dict, spec: dict) -> dict:
    """CalculiX on the deck of a run through the audit's solver oracle; the report as a dict, or None without ccx."""
    ccx_check, _, _ = oracles()
    if not ccx_check.find_ccx():
        return None
    rep = ccx_check.run({"inp": str(run["out"] / "mesh.inp"), "workdir": str(run["out"] / "ccx"), "timeout_s": 120, **spec})
    return {"status": rep.status, "failed": [c for c in rep.checks if c["status"] == "fail"], "extra": rep.extra}


@pytest.fixture(scope="module")
def runs(tmp_path_factory) -> dict:
    """Every process of this file, started four at a time."""
    tmp = tmp_path_factory.mktemp("wd3")
    L, W, T = STRIP
    strip = write_step(tmp / "strip.step", [(0, 0, 0, L, W, T)])
    two = write_step(tmp / "plate_and_block.step", [(0, 0, 0, 100, 40, 2), (0, 60, 0, 40, 40, 40)])
    ends = {"fixed": {"point": [0, W / 2, T / 2]}, "load": {"point": [L, W / 2, T / 2]}}
    tags = {gid: face_tags(corpus(gid), GEOMS[gid]["locators"]) for gid in SHEETS}
    strip_tags = face_tags(strip, ends)
    case = REFERENCES["parts"]["J03"]["case"]
    j03_tags = {"fixed": tags["J03"][case["fixed"][0]], "load": tags["J03"][case["load"][0]]}
    cantilever = {"material": STEEL_NU0, "fixed": {"surface": "fixed"}, "load": {"on": {"surface": "load"}, "force": [0, 0, -10.0]},
                  "analytic": {"kind": "cantilever", "length": L, "width": W, "height": T, "axis": 2}, "expect": {"tip_rel": 0.015, "max_displacement": 1e6}}
    j03_spec = {"fixed": {"surface": "fixed"}, "load": {"on": {"surface": "load"}, "force": case["force"]}, "expect": {"max_displacement": 1e6},
                "probes": [{"name": k, "point": p} for k, p in case["probes"].items()],
                "gauges": [{"name": k, "point": p, "radius": r} for k, (p, r) in case["gauges"].items()],
                "reference": {"probes": {k: REFERENCES["parts"]["J03"]["values"][k] for k in case["probes"]},
                              "gauges": {k: REFERENCES["parts"]["J03"]["values"][k] for k in case["gauges"]}, "rel": 0.02}}

    def job(key, source, settings, spec=None, **kw):
        def go():
            run = worker(tmp / key.replace(" ", "_"), source, settings, **kw)
            if spec is not None:
                run["ccx"] = solve(run, spec)
            return run
        return key, go

    def service():
        p = subprocess.run([sys.executable, "-c", SERVICE, str(corpus("J03")), str(j03_tags["fixed"]), str(j03_tags["load"])], cwd=ROOT,
                           capture_output=True, text=True, timeout=120, env={**os.environ, "MESH0_DATA_DIR": str(tmp / "data")})
        assert p.returncode == 0, p.stderr[-1500:]
        return json.loads(p.stdout.strip().splitlines()[-1])

    todo = [
        job("J01", corpus("J01"), shell_settings({n: tags["J01"][n] for n in J01_SELECTIONS})),
        job("J02", corpus("J02"), shell_settings(deterministic=True)),
        job("J02 again", corpus("J02"), shell_settings(deterministic=True)),
        job("J03", corpus("J03"), shell_settings(j03_tags), spec=j03_spec),
        job("strip", strip, shell_settings(strip_tags), spec=cantilever),
        job("taper", strip, shell_settings(strip_tags), spec=cantilever, script=[PLANTED_TAPER, str(TAPER[0]), str(TAPER[1]), str(L)]),
        job("taper field", strip, shell_settings(strip_tags), script=[PLANTED_TAPER, str(TAPER[0]), str(TAPER[1]), str(L), "field"]),
        job("alg11 strip", strip, shell_settings(algorithm_2d="quasi_structured_quad")),
        job("alg11 no time", corpus("J01"), shell_settings(algorithm_2d="quasi_structured_quad"), env={"MESH0_SHELL_ALG11_BUDGET_S": ALG11_BUDGET_S}),
        job("alg11 deterministic", strip, shell_settings(algorithm_2d="quasi_structured_quad", deterministic=True)),
        job("linear", strip, shell_settings(element_order=1, shell_formulation="reduced")),
        job("beside a solid", two, shell_settings()),
        job("estimate", corpus("J01"), shell_settings(), mode="estimate"),
        ("service", service),
    ]
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {key: pool.submit(fn) for key, fn in todo}
        got = {key: f.result() for key, f in futures.items()}
    got["tags"] = tags
    return got


def deck_of(run: dict):
    _, inp_parse, _ = oracles()
    return inp_parse.parse(str(run["out"] / "mesh.inp"))


def element_normals(d) -> dict[int, np.ndarray]:
    """Unit normal of every shell element of a parsed deck, from its corner nodes (right-hand rule of the node order)."""
    index = d.node_index()
    out = {}
    for b in d.blocks:
        corners = 3 if b.type in ("S3", "S6") else 4
        for eid, conn in zip(b.ids.tolist(), b.conn.tolist()):
            p = np.array([d.coords[index[n]][:3] for n in conn[:corners]])
            n = np.cross(p[1] - p[0], p[-1] - p[0])
            out[eid] = n / np.linalg.norm(n)
    return out


def nodes_of(d, name: str) -> np.ndarray:
    index = d.node_index()
    return np.array([d.coords[index[int(n)]][:3] for n in d.nsets[name.upper()]])


# ---- 1. the decks -------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("part", SHEETS)
def test_1_shell_decks_pass_validation_with_quads(runs, part):
    _, inp_parse, inp_validate = oracles()
    run, want = runs[part], truth(part)
    s = run["summary"]
    rep = inp_validate.validate({"inp": str(run["out"] / "mesh.inp"), "summary": s,
                                 "expect": {"shell_area": want["area"], "shell_area_rel": 2e-4, "min_quad_fraction": 0.9}})
    assert rep.status == "pass", [c for c in rep.checks if c["status"] == "fail"]
    passed = {c["name"] for c in rep.checks if c["status"] == "pass"}
    assert {"shell_elements_in_one_section", "shell_section_material", "shell_thickness_positive", "shell_elements_not_inverted",
            "shell_normals_consistent", "shell_thickness_vs_curvature", "body_elsets_cover_shells", "shell_quad_fraction"} <= passed
    stats = rep.extra["stats"]["shell"]
    assert set(s["element_counts"]) <= {"S8R", "S6"} and s["element_counts"]["S8R"] == stats["quads"]
    assert stats["quad_fraction"] >= 0.9 and stats["quad_fraction"] == pytest.approx(s["shell"]["quad_fraction"])
    assert str(s["gates"]["verdict"]).upper() in ("PASS", "WARN")
    assert s["dof"] == 6 * s["num_nodes"]
    # one section per wall thickness, at the thickness the generator built (closed form), on every element
    sections = inp_parse.shell_sections(deck_of(run))
    assert [(x["thickness"], x["material"], x["nodal"]) for x in sections] == [(want["thickness"], shell_mesh.SHELL_MATERIAL, False)]
    assert stats["volume"] == pytest.approx(want["area"] * want["thickness"], rel=2e-4)
    body = s["shell"]["bodies"][0]
    assert body["faces"] == want["faces"] and body["free_edges"] == want["free_edges"]
    assert body["mass_delta_percent"] == pytest.approx(want["mass_delta_percent"], abs=1e-6)
    assert s["per_body"][0]["method"] == "shell" and s["per_body"][0]["thickness"] == want["thickness"]
    assert s["shell"]["normals"]["conflicts"] == 0 and not [w for w in run["warnings"] if "Shell" in w]
    text = (run["out"] / "mesh.inp").read_text()
    lines = text.splitlines()
    assert f"** Shell '{s['per_body'][0]['name']}': mid-surface of the solid" in text
    assert not [line for line in lines if line.upper().startswith(("*MATERIAL", "*STEP", "*BOUNDARY"))]    # a mesh deck: the solver setup adds them
    assert max(len(line) for line in lines) <= 132


def test_1_the_shell_checks_catch_planted_faults(runs, tmp_path):
    """The validator's shell checks are oracles of this PR: each one must fail on the fault it is there for."""
    _, _, inp_validate = oracles()
    text = (runs["strip"]["out"] / "mesh.inp").read_text()
    lines = text.splitlines()

    def failed(new_text: str, source: str = "strip") -> set[str]:
        p = tmp_path / "planted.inp"
        p.write_text(new_text)
        return {c["name"] for c in inp_validate.validate({"inp": str(p), "quality": False}).checks if c["status"] == "fail"}

    assert failed(text) == set()
    # an element turned over: its corners run the other way round, so its normal points to the other side
    first = next(i for i, line in enumerate(lines) if line.startswith("*ELEMENT")) + 1
    e = [v.strip() for v in lines[first].split(",")]
    turned = [e[0], e[1], e[4], e[3], e[2], e[8], e[7], e[6], e[5]]
    assert "shell_normals_consistent" in failed("\n".join(lines[:first] + [", ".join(turned)] + lines[first + 1:]) + "\n")
    # a section of no thickness
    sec = next(i for i, line in enumerate(lines) if line.startswith("*SHELL SECTION"))
    assert "shell_thickness_positive" in failed("\n".join(lines[:sec + 1] + ["0"] + lines[sec + 2:]) + "\n")
    # an element that is in no section: the section's set loses its first line of members
    name = lines[sec].split("ELSET=")[1].split(",")[0]
    at = next(i for i, line in enumerate(lines) if line.upper().startswith(f"*ELSET, ELSET={name}".upper()))
    assert "shell_elements_in_one_section" in failed("\n".join(lines[:at + 1] + lines[at + 2:]) + "\n")
    # no material named
    assert "shell_section_material" in failed(text.replace(f", MATERIAL={shell_mesh.SHELL_MATERIAL}", ""))
    # a wall thicker than the radius it bends with: the tube of J03 (mid radius 50) given a thickness of 60
    tube = (runs["J03"]["out"] / "mesh.inp").read_text().splitlines()
    sec = next(i for i, line in enumerate(tube) if line.startswith("*SHELL SECTION"))
    assert failed("\n".join(tube[:sec + 1] + ["60"] + tube[sec + 2:]) + "\n") == {"shell_thickness_vs_curvature"}


# ---- 2. CalculiX --------------------------------------------------------------------------------------------------------
def test_2_strip_as_a_shell_cantilever_matches_beam_theory(runs):
    run = runs["strip"]
    if run["ccx"] is None:
        pytest.skip("CalculiX (ccx) is not installed")
    assert run["ccx"]["status"] == "pass", run["ccx"]["failed"]
    L, W, T = STRIP
    want = 10.0 * L ** 3 / (3 * STEEL_NU0["E"] * W * T ** 3 / 12) + 10.0 * L / ((10 / 12) * (STEEL_NU0["E"] / 2) * W * T)   # bending + shear, by hand
    assert run["ccx"]["extra"]["cantilever"]["fe"] == pytest.approx(want, rel=0.015)
    assert set(run["summary"]["element_counts"]) == {"S8R"}


def test_2_j03_as_a_shell_is_within_2_percent_of_its_solid_reference(runs):
    ref = REFERENCES["parts"]["J03"]
    assert ref["converged"] and ref["elements"] == "hexahedral" and max(abs(v) for v in ref["change"].values()) <= 0.005
    assert all(set(m["element_counts"]) == {"C3D20R"} for m in ref["meshes"])
    run = runs["J03"]
    if run["ccx"] is None:
        pytest.skip("CalculiX (ccx) is not installed")
    assert run["ccx"]["status"] == "pass", run["ccx"]["failed"]
    got = {**{k: v["u"] for k, v in run["ccx"]["extra"]["probes"].items()}, **{k: v["mises"] for k, v in run["ccx"]["extra"]["gauges"].items()}}
    assert set(got) == set(ref["values"]) and len(ref["case"]["probes"]) >= 2 and len(ref["case"]["gauges"]) >= 2
    for k, v in ref["values"].items():
        assert got[k] == pytest.approx(v, rel=0.02), (k, got[k], v)
    # the gauges are at least three wall thicknesses from the junction with the plate and from the held end
    assert all(3 * truth("J03")["thickness"] <= p[2] <= 200 - 3 * truth("J03")["thickness"] for p, _ in ref["case"]["gauges"].values())


# ---- 3. named selections on the shell deck ---------------------------------------------------------------------------------
def test_3_named_selections_of_j01_resolve_on_the_shell(runs):
    run = runs["J01"]
    d = deck_of(run)
    t = truth("J01")["thickness"]
    normals = element_normals(d)
    index = d.node_index()
    said = {x["name"]: x for x in run["summary"]["shell"]["selections"]}
    assert set(said) == set(J01_SELECTIONS) and all(x["unresolved"] == 0 for x in said.values())
    # a wall face picked on the outside of the floor: nodes on the floor's mid plane, the elements of the floor, and a
    # surface on the side that looks down (S2 is the side the element normal points to, S1 the other)
    floor = nodes_of(d, "floor_outside")
    assert np.allclose(floor[:, 2], t / 2, atol=1e-9) and floor[:, 0].min() == pytest.approx(t / 2) and floor[:, 0].max() == pytest.approx(120 - t / 2)
    faces = d.surfaces["FLOOR_OUTSIDE"]["faces"]
    assert sorted(e for e, _ in faces) == sorted(d.elsets["FLOOR_OUTSIDE"].tolist()) and len(faces) == said["floor_outside"]["elements"] > 100
    assert all(k in (1, 2) and (normals[e][2] < -0.99 if k == 2 else normals[e][2] > 0.99) for e, k in faces)
    # the inside of the long wall y = 0: its mid plane is y = t / 2 and the picked side looks to +y
    wall = nodes_of(d, "wall_inside")
    assert np.allclose(wall[:, 1], t / 2, atol=1e-9)
    assert all(k in (1, 2) and (normals[e][1] > 0.99 if k == 2 else normals[e][1] < -0.99) for e, k in d.surfaces["WALL_INSIDE"]["faces"])
    # a wall edge, the rim of the lip at x = -10: nodes on its line, and element edges (S3 to S6) that add up to its length
    rim = nodes_of(d, "lip_rim")
    assert np.allclose(rim[:, 0], -10.0, atol=1e-9) and np.allclose(rim[:, 2], 40 - t / 2, atol=1e-9)
    assert rim[:, 1].min() == pytest.approx(-10.0) and rim[:, 1].max() == pytest.approx(90.0)
    lookup = d.element_lookup()
    length = 0.0
    for e, k in d.surfaces["LIP_RIM"]["faces"]:
        b, row = lookup[e]
        conn = d.blocks[b].conn[row]
        corners = 3 if d.blocks[b].type in ("S3", "S6") else 4
        assert 3 <= k <= 2 + corners
        a, c = (np.array(d.coords[index[int(conn[i])]][:3]) for i in (k - 3, (k - 2) % corners))
        assert a[0] == pytest.approx(-10.0) and c[0] == pytest.approx(-10.0)
        length += float(np.linalg.norm(c - a))
    assert length == pytest.approx(100.0, rel=1e-9) and "LIP_RIM" not in d.elsets
    # a hole rim: the wall of the hole in the floor (radius 6 about (40, 40)) becomes the circle on the mid plane
    hole = nodes_of(d, "floor_hole")
    assert len(hole) >= 16 and np.allclose(np.hypot(hole[:, 0] - 40, hole[:, 1] - 40), 6.0, atol=1e-6) and np.allclose(hole[:, 2], t / 2, atol=1e-9)
    assert all(3 <= k <= 6 for _, k in d.surfaces["FLOOR_HOLE"]["faces"]) and len(d.surfaces["FLOOR_HOLE"]["faces"]) * 2 == len(hole)


# ---- 4. nodal thickness -----------------------------------------------------------------------------------------------------
def test_4_a_planted_taper_gives_nodal_thickness_equal_to_the_field(runs):
    _, inp_parse, inp_validate = oracles()
    run = runs["taper"]
    d = deck_of(run)
    L, W, _ = STRIP
    sections = inp_parse.shell_sections(d)
    assert len(sections) == 1 and sections[0]["nodal"] and sections[0]["elset"].endswith("_N1")
    nodal = inp_parse.nodal_thickness(d)
    assert sorted(nodal) == sorted(d.node_ids.tolist())
    index = d.node_index()
    for n, got in nodal.items():
        x = d.coords[index[n]][0]
        assert got == pytest.approx(TAPER[0] + (TAPER[1] - TAPER[0]) * x / L, abs=1e-9)
    assert run["summary"]["shell"]["nodal_thickness_nodes"] == len(nodal)
    row = run["summary"]["shell"]["bodies"][0]["sections"][0]
    assert row["nodal"] and row["thickness_min"] == pytest.approx(TAPER[1]) and row["thickness_max"] == pytest.approx(TAPER[0])
    rep = inp_validate.validate({"inp": str(run["out"] / "mesh.inp"), "summary": run["summary"]})
    assert rep.status == "pass", [c for c in rep.checks if c["status"] == "fail"]
    assert rep.extra["stats"]["shell"]["nodal_thickness_nodes"] == len(nodal)
    # the same wall given as the kernel's linear field (value at a point, gradient, range): the same cards
    d2 = deck_of(runs["taper field"])
    nodal2, index2 = inp_parse.nodal_thickness(d2), d2.node_index()
    assert inp_parse.shell_sections(d2)[0]["nodal"] and sorted(nodal2) == sorted(d2.node_ids.tolist())
    for n, got in nodal2.items():
        assert got == pytest.approx(TAPER[0] + (TAPER[1] - TAPER[0]) * d2.coords[index2[n]][0] / L, abs=1e-9)
    # the tip of the tapered cantilever, by quadrature of M^2 / EI (Euler-Bernoulli, nu = 0), against CalculiX
    if run["ccx"] is None:
        pytest.skip("CalculiX (ccx) is not installed")
    x = np.linspace(0.0, L, 200001)
    inertia = W * (TAPER[0] + (TAPER[1] - TAPER[0]) * x / L) ** 3 / 12
    y = 10.0 * (L - x) ** 2 / (STEEL_NU0["E"] * inertia)
    want = float(np.sum(0.5 * (y[1:] + y[:-1]) * np.diff(x)))
    assert run["ccx"]["extra"]["cantilever"]["fe"] == pytest.approx(want, rel=0.015)
    assert want > 1.5 * runs["strip"]["ccx"]["extra"]["cantilever"]["fe"]          # and it is not the plate of constant thickness
    # a deck that leaves a node out of the card is caught
    text = (run["out"] / "mesh.inp").read_text().splitlines()
    at = next(i for i, line in enumerate(text) if line.startswith("*NODAL THICKNESS"))
    p = run["out"] / "node_missing.inp"
    p.write_text("\n".join(text[:at + 1] + text[at + 2:]) + "\n")
    assert "shell_thickness_positive" in {c["name"] for c in inp_validate.validate({"inp": str(p), "quality": False}).checks if c["status"] == "fail"}


# ---- 5. Algorithm 11 on request ----------------------------------------------------------------------------------------------
def test_5_algorithm_11_is_used_on_request_and_falls_back_with_a_reason(runs):
    used = runs["alg11 strip"]["summary"]["shell"]
    assert used["rules"]["method"] == "quasi_structured" and used["rules"]["quasi_structured"]["used"] and used["quad_fraction"] == 1.0
    assert not [w for w in runs["alg11 strip"]["warnings"] if "Algorithm 11" in w]
    # no time: the default rule's mesh, in bounded time, and the job says why
    run, default = runs["alg11 no time"], runs["J01"]
    sh = run["summary"]["shell"]
    assert sh["rules"]["quasi_structured"]["used"] is False and "time budget" in sh["rules"]["quasi_structured"]["reason"]
    assert sh["rules"]["method"] == default["summary"]["shell"]["rules"]["method"] == "mapped_then_frontal_quads"
    # (two jobs on several threads may differ by a few elements: the same rules, not the same mesh)
    assert set(run["summary"]["element_counts"]) == set(default["summary"]["element_counts"]) == {"S6", "S8R"}
    assert abs(run["summary"]["num_elements"] - default["summary"]["num_elements"]) <= 0.01 * default["summary"]["num_elements"]
    assert sh["face_rules"] == default["summary"]["shell"]["face_rules"]
    said = [w for w in run["warnings"] if "Algorithm 11" in w]
    assert len(said) == 1 and "not used" in said[0] and "time budget" in said[0]
    assert run["seconds"] < default["seconds"] + float(ALG11_BUDGET_S) + 10.0
    # a deterministic job never takes it (it runs in a child process of its own with a time limit)
    det = runs["alg11 deterministic"]
    assert det["summary"]["shell"]["rules"]["quasi_structured"]["used"] is False
    assert len([w for w in det["warnings"] if "Algorithm 11" in w and "deterministic" in w]) == 1
    # the default: mapped four-sided faces first, frontal quads with Blossom on the rest
    assert default["summary"]["shell"]["face_rules"] == {"frontal_quads": 3, "mapped": 3}
    assert runs["J03"]["summary"]["shell"]["face_rules"] == {"frontal_quads": 1, "frontal_triangles_blossom": 1}


# ---- further ----------------------------------------------------------------------------------------------------------------
def test_deterministic_shell_decks_repeat(runs):
    assert runs["J02"]["sha256"] == runs["J02 again"]["sha256"]
    assert runs["J02"]["summary"]["deterministic"] is True


def test_linear_order_and_formulations():
    assert [shell_mesh.solver_type(t, f) for t in ("S8", "S4") for f in ("default", "reduced", "full")] == ["S8R", "S8R", "S8", "S4", "S4R", "S4"]
    assert shell_mesh.solver_type("S6", "default") == "S6" and shell_mesh.solver_type("S3", "reduced") == "S3"
    assert {"S3", "S6", "S4", "S4R", "S8", "S8R"} <= set(elements.CCX_SUPPORTED)
    assert GlobalMeshSettings().shell_formulation == "default" and MeshSettings().shell_bodies() == []
    with pytest.raises(Exception):
        GlobalMeshSettings(shell_formulation="incompatible")


def test_linear_shell_job_writes_s4r(runs):
    _, _, inp_validate = oracles()
    run = runs["linear"]
    assert set(run["summary"]["element_counts"]) == {"S4R"}
    rep = inp_validate.validate({"inp": str(run["out"] / "mesh.inp"), "summary": run["summary"], "expect": {"order": 1}})
    assert rep.status == "pass", [c for c in rep.checks if c["status"] == "fail"]


def test_a_shell_beside_a_solid_is_meshed_beside_it(runs):
    """Since PR-D4 a shell beside a solid is meshed as a shell next to the solid's tetrahedra (in PR-D3 the job meshed
    both as solids and said so). The plate and the block do not touch: no interface, no tie (test_wd4_mixed.py ties)."""
    run = runs["beside a solid"]
    s = run["summary"]
    assert set(s["element_counts"]) == {"C3D10", "S8R"} and s["shell"]["mixed"] is True
    assert s["shell"]["interfaces"] == [] and s["shell"]["ties"] == 0 and s["shell"]["solid_bodies"] == 1
    assert not [w for w in run["warnings"] if "\"Shell\"" in w]
    assert sorted(b.get("method", "solid") for b in s["per_body"]) == ["shell", "solid"]


def test_the_estimate_knows_a_shell_job(runs):
    est = runs["estimate"]["estimate"]
    # the estimate job meshes the mid-surface itself; two jobs on several threads may differ by a few elements
    assert est["shell"] == {"bodies": 1, "faces": 6} and est["elements"] == est["surface_elements"]
    assert abs(est["elements"] - runs["J01"]["summary"]["num_elements"]) <= 0.01 * runs["J01"]["summary"]["num_elements"]
    assert est["area"] == pytest.approx(truth("J01")["area"], rel=1e-9)
    # the nodes are counted on the surface mesh (one more per element edge for S8R), not guessed from a triangle ratio
    assert abs(est["nodes"] - runs["J01"]["summary"]["num_nodes"]) <= 0.01 * runs["J01"]["summary"]["num_nodes"]


def test_the_service_carries_the_shell_summary_and_loads_no_engine(runs):
    got = runs["service"]
    assert got["engines_in_api_process"] == [] and got["offered"] == [True]
    s = got["summary"]
    assert set(s["element_counts"]) == {"S8R"} and s["shell"]["bodies"][0]["thickness"] == truth("J03")["thickness"]
    assert s["shell"]["bodies"][0]["mass_delta_percent"] == pytest.approx(truth("J03")["mass_delta_percent"], abs=1e-6)
    assert [x["name"] for x in s["shell"]["selections"]] == ["fixed", "load"] and s["per_body"][0]["method"] == "shell"
    assert got["estimate"]["shell"] == {"bodies": 1, "faces": 2} and abs(got["estimate"]["elements"] - s["num_elements"]) <= 0.01 * s["num_elements"]
