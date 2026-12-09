"""Wave C PR-C1: the repair engine's foundation (docs/qa-audit/WAVE_C_PLAN.md section 5, PR-C1).

The seven plan tests:
  1. gmsh, OCP and mmgpy load in one worker process; the FastAPI process imports none of mmgpy, scipy, OCP.
  2. The array SICN equals gmsh's minSICN within 1e-12 on every tetrahedron of A03 and of G03 as imported.
  3. Patch of G03 as imported: failing elements plus 2 rings; skin split into interface and CAD triangles; every CAD
     triangle carries its face tag; putting the patch back unchanged gives the same mesh bit for bit.
  4. MMG on that patch with every skin triangle required: skin nodes unchanged to 1e-12; a budget overrun kills the
     child and returns "no change".
  5. Causes: every failing element of G03 as imported stands on a short boundary edge; a planted interior sliver is
     "interior".
  6. Contract validation (a target below the gate constants is refused); the `repair` recipe step round-trips; every
     Wave A and B recipe fixture still parses. The gate table of worker/quality.py is pinned.
  7. With `repair: "auto"` every deck of A06, G03 and C04 is bit for bit the deck of `repair: "off"` (in this PR the
     stage only measures; the same decks were compared by hand with `main` = cfd20c9, see the PR).

The worker runs and the two process checks are started together by one fixture (time budget of the file: 15 s).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import gmsh
import numpy as np
import pytest
from pydantic import ValidationError

from mesh0_mesher import repair
from mesh0_mesher.geometry_kernel import recipe as R
from mesh0_mesher.models import GlobalMeshSettings, MeshSettings, MeshSummary
from mesh0_mesher.repair import metrics, mmg, patch as P, report as RR, spec as SP
from mesh0_mesher.repair.spec import RepairSpec
from mesh0_mesher.worker import quality as Q
from mesh0_mesher.worker import repair_stage
from mesh0_mesher.worker.geometry_io import init_gmsh
from test_pipeline import result_of, run_worker

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]
PACKAGE = ROOT / "mesh0_mesher"
CORPUS = REPO / "tests" / "corpus"
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "recipes"
PARTS = {"A03": CORPUS / "A" / "A03_sphere_r50.step", "A06": CORPUS / "A" / "A06_cantilever_200x20x20.step",
         "C04": CORPUS / "C" / "C04_groups_tie_3body.step", "G03": CORPUS / "G" / "G03_block_strip_faces.step"}

pytestmark = pytest.mark.skipif(not all(p.exists() for p in PARTS.values()), reason="QA corpus not present")

THREE_ENGINES = """
import sys
import numpy as np
import gmsh
from mesh0_mesher.geometry_kernel import shapes          # the kernel loads OCP (geometry_kernel/_ocp.py)
import mmgpy
from mesh0_mesher.repair import metrics

cad_volume = shapes.mass_properties(shapes.read_cad(sys.argv[1]), 3)["mass"]       # volume at unit density
gmsh.initialize(); gmsh.option.setNumber("General.Terminal", 0)
gmsh.model.occ.importShapes(sys.argv[1]); gmsh.model.occ.synchronize()
gmsh.option.setNumber("Mesh.MeshSizeMax", 8); gmsh.model.mesh.generate(3)
tags, xyz, _ = gmsh.model.mesh.getNodes()
lut = np.full(int(tags.max()) + 1, -1, dtype=np.int64); lut[tags.astype(np.int64)] = np.arange(len(tags))
xyz = xyz.reshape(-1, 3)
tets = lut[gmsh.model.mesh.getElementsByType(4)[1].astype(np.int64)].reshape(-1, 4)
tris = lut[gmsh.model.mesh.getElementsByType(2)[1].astype(np.int64)].reshape(-1, 3)
gmsh.finalize()
m = mmgpy.MmgMesh3D()
m.set_mesh_size(vertices=len(xyz), tetrahedra=len(tets), triangles=len(tris), edges=0)
m.set_vertices(xyz); m.set_tetrahedra(tets.astype(np.int32), np.ones(len(tets), dtype=np.int32))
m.set_triangles(tris.astype(np.int32), np.ones(len(tris), dtype=np.int32))
m.remesh(optim=True, nosurf=True, verbose=-1)
out = metrics.tet_volume(np.asarray(m.get_vertices()), np.asarray(m.get_tetrahedra(), dtype=np.int64))
assert out.min() > 0 and abs(out.sum() - cad_volume) < 1e-6 * cad_volume, (out.sum(), cad_volume)
assert abs(metrics.tet_volume(xyz, tets).sum() - cad_volume) < 1e-6 * cad_volume
loaded = {m.split(".")[0] for m in sys.modules}
assert {"gmsh", "OCP", "mmgpy"} <= loaded, loaded
print("three engines", mmgpy.__version__, mmgpy.MMG_VERSION, gmsh.__version__)
"""

API_PROCESS = """
import sys, time
from fastapi.testclient import TestClient
from mesh0_mesher.main import app
import mesh0_mesher.repair, mesh0_mesher.repair.spec, mesh0_mesher.repair.report, mesh0_mesher.repair.metrics
import mesh0_mesher.repair.patch, mesh0_mesher.repair.mmg, mesh0_mesher.worker.repair_stage, mesh0_mesher.geometry_kernel.recipe

def wait(c, job):
    t0 = time.time()
    while time.time() - t0 < 120:
        j = c.get(f"/api/jobs/{job}").json()
        if j["status"] in ("succeeded", "failed", "cancelled"):
            return j
        time.sleep(0.05)
    raise SystemExit("job did not end")

with TestClient(app) as c:
    pid = c.post("/api/projects", json={"name": "wc1"}).json()["id"]
    try:
        job = c.post(f"/api/projects/{pid}/geometry", files={"file": ("G03.step", open(sys.argv[1], "rb"), "application/step")}).json()
        assert wait(c, job["id"])["status"] == "succeeded"
        s = c.get(f"/api/projects/{pid}/mesh-settings").json()
        g = s["global_settings"]
        assert g["repair"] == "auto" and g["repair_contract"]["min_sicn"] == 0.01 and g["repair_contract"]["max_edge_ratio"] is None, g
        loose = c.post(f"/api/projects/{pid}/meshes", json={"name": "x", "settings": {**s, "global_settings": {**g, "repair_contract": {"min_sicn": 0.001}}}})
        assert loose.status_code == 422 and "never looser" in loose.text, loose.text
        assert c.post(f"/api/projects/{pid}/meshes", json={"name": "x", "settings": {**s, "global_settings": {**g, "repair": "always"}}}).status_code == 422
        g["deterministic"] = True
        m = c.post(f"/api/projects/{pid}/meshes", json={"name": "t", "settings": s}).json()
        j = wait(c, m["id"])
        assert j["status"] == "succeeded", j
        summary = next(x for x in c.get(f"/api/projects/{pid}/meshes").json() if x["name"] == "t")
        r = summary["repair"]
        # since PR-C2 the loop repairs what it measured (graded in test_wc2_sliver_repair.py)
        assert r["status"] == "repaired" and r["mode"] == "auto" and r["changed"] and r["operators"], r
        assert r["before"]["failing"] > 0 and r["after"]["failing"] == 0, r
        assert summary["gates"]["verdict"] == "pass" and summary["settings"]["global_settings"]["repair"] == "auto"
        assert any(line["text"].startswith("Repair:") for line in j["log"]), [line["text"] for line in j["log"]][-8:]
    finally:
        c.delete(f"/api/projects/{pid}")
bad = sorted({m.split(".")[0] for m in sys.modules} & {"mmgpy", "scipy", "OCP"})
assert not bad, f"the API process imported {bad}"
print("clean")
"""


def mesh_job(job: Path, source: Path, **global_settings) -> dict:
    payload = {"source_path": str(source), "filename": source.name, "out_dir": str(job / "out"), "mode": "mesh",
               "settings": {"global_settings": {"deterministic": True, **global_settings}},
               "body_names": {"1": "Main"}, "mesh_name": "t"}
    events = run_worker("mesh0_mesher.worker.mesh_worker", job, payload)
    return {"summary": result_of(events)["summary"], "out": job / "out",
            "log": [e["text"] for e in events if e["event"] == "log"]}


def python(code: str, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-c", code, *args], cwd=ROOT, capture_output=True, text=True, env={**os.environ, **(env or {})})


@pytest.fixture(scope="module")
def runs(tmp_path_factory) -> dict:
    """Every process the tests below read, started together: the mesh jobs with repair "auto" and "off", the
    three-engine worker process and the API process."""
    base = tmp_path_factory.mktemp("wc1")
    jobs = {(part, mode): (base / f"{part}_{mode}", PARTS[part], mode)
            for part in ("A06", "C04", "G03") for mode in ("auto", "off")}
    jobs[("A03", "auto")] = (base / "A03_auto", PARTS["A03"], "auto")
    with ThreadPoolExecutor(4) as pool:
        engines = pool.submit(python, THREE_ENGINES, str(PARTS["A06"]))
        api = pool.submit(python, API_PROCESS, str(PARTS["G03"]), env={"MESH0_DATA_DIR": str(base / "data")})
        futures = {k: pool.submit(mesh_job, job, src, repair=mode) for k, (job, src, mode) in jobs.items()}
        out = {k: f.result() for k, f in futures.items()}
        out["engines"], out["api"] = engines.result(), api.result()
    return out


def read_linear(msh: Path) -> tuple[P.TetMesh, np.ndarray]:
    """The mesh of a job as the repair stage reads it (corner skeleton with the CAD classification), and gmsh's own
    minSICN of every tetrahedron made straight-sided, in the same order."""
    init_gmsh(1, 0)
    try:
        gmsh.open(str(msh))
        gmsh.model.mesh.setOrder(1)
        mesh = repair_stage.read_model()
        tags = np.concatenate([gmsh.model.mesh.getElementsByType(4, v)[0] for _, v in gmsh.model.getEntities(3)])
        return mesh, np.asarray(gmsh.model.mesh.getElementQualities(tags, "minSICN"), dtype=np.float64)
    finally:
        gmsh.finalize()


@pytest.fixture(scope="module")
def g03(runs) -> dict:
    mesh, gmsh_sicn = read_linear(runs[("G03", "off")]["out"] / "mesh.msh")     # the mesh the stage reads: G03 unrepaired
    failing = np.nonzero(metrics.tet_sicn(mesh.xyz, mesh.tets) <= Q.SICN_FAIL)[0]
    return {"mesh": mesh, "gmsh_sicn": gmsh_sicn, "failing": failing, "patches": P.patches(mesh, failing)}


def rule(summary: dict, rule_id: str) -> int:
    return next(r["count"] for r in summary["gates"]["rules"] if r["id"] == rule_id)


# ---- 1. three engines in one worker process; none of them in the API process ------------------------------------------
def test_1_gmsh_ocp_and_mmgpy_load_in_one_worker_process(runs):
    p = runs["engines"]
    assert p.returncode == 0 and "three engines" in p.stdout, p.stderr[-3000:]
    assert f"three engines {mmg.MMGPY_VERSION} 5.8.0" in p.stdout     # the pinned release, with MMG 5.8.0 inside


def test_1_api_process_imports_none_of_mmgpy_scipy_ocp(runs):
    """A whole import and mesh job of G03 through the service with repair "auto": the report comes back in the
    summary, a contract looser than the gate is refused with 422, and the service's own process stays clean."""
    p = runs["api"]
    assert p.returncode == 0 and p.stdout.strip().endswith("clean"), (p.stdout[-500:], p.stderr[-3000:])


def test_1_mmgpy_is_imported_in_one_place_and_only_in_the_child():
    """Static rule: `import mmgpy` appears only in repair/mmg.py, inside the child's function; scipy likewise, and
    (PR-C4) inside functions of repair/wrap.py, which only a mesh worker calls (the wrap's k-d tree and connected
    components); the repair package imports neither gmsh nor OCP; requirements.txt pins the release the module names."""
    imports = re.compile(r"^(\s*)(?:import|from)\s+(mmgpy|scipy)\b", re.M)
    allowed = {"mmgpy": {PACKAGE / "repair" / "mmg.py"}, "scipy": {PACKAGE / "repair" / "mmg.py", PACKAGE / "repair" / "wrap.py"}}
    for path in PACKAGE.rglob("*.py"):
        for m in imports.finditer(path.read_text()):
            assert path in allowed[m.group(2)] and m.group(1), f"{path.relative_to(ROOT)} imports {m.group(2)}"
    child = (PACKAGE / "repair" / "mmg.py").read_text().split("def _child(")[1].split("\nif __name__")[0]
    assert "import mmgpy" in child and "from scipy" in child
    for path in (PACKAGE / "repair").glob("*.py"):
        assert not re.search(r"^\s*(import|from)\s+(gmsh|OCP)\b", path.read_text(), re.M), path.name
    assert f"mmgpy=={mmg.MMGPY_VERSION}" in (ROOT / "requirements.txt").read_text()
    assert re.search(rf"^mmgpy=={re.escape(mmg.MMGPY_VERSION)} \\$", (ROOT / "requirements.lock").read_text(), re.M)
    assert repair.REPAIR_API == 2          # 1: measures only (PR-C1); 2: the loop repairs (PR-C2)


# ---- 2. the array SICN is gmsh's minSICN ---------------------------------------------------------------------------------
@pytest.mark.parametrize("part", ["A03", "G03"])
def test_2_array_sicn_equals_gmsh_min_sicn(runs, part):
    mode = "off" if part == "G03" else "auto"            # G03 as meshed: with repair "auto" its failing elements are gone
    mesh, gmsh_sicn = read_linear(runs[(part, mode)]["out"] / "mesh.msh")
    ours = metrics.tet_sicn(mesh.xyz, mesh.tets)
    assert len(ours) == len(gmsh_sicn) == runs[(part, mode)]["summary"]["num_elements"] > 5000
    assert np.abs(ours - gmsh_sicn).max() < 1e-12
    if part == "G03":   # the part has the elements the stage is for, and both measures agree on which they are
        assert (gmsh_sicn <= Q.SICN_FAIL).sum() > 50 and np.array_equal(ours <= Q.SICN_FAIL, gmsh_sicn <= Q.SICN_FAIL)
    # the other array metrics against gmsh's definitions: volume of the whole part, edge ratio as the gate computes it
    lengths = metrics.tet_edge_lengths(mesh.xyz, mesh.tets)
    assert np.allclose(metrics.tet_edge_ratio(mesh.xyz, mesh.tets), lengths.max(axis=1) / lengths.min(axis=1))
    assert metrics.tet_volume(mesh.xyz, mesh.tets).min() > 0


def test_2_sicn_of_known_tetrahedra():
    regular = np.array([[1.0, 1, 1], [-1, 1, -1], [1, -1, -1], [-1, -1, 1]])
    tet = np.array([[0, 1, 2, 3]])
    assert metrics.tet_sicn(regular, tet)[0] == pytest.approx(1.0, abs=1e-14)
    assert metrics.tet_sicn(regular, tet[:, [1, 0, 2, 3]])[0] == pytest.approx(-1.0, abs=1e-14)    # inverted
    flat = np.array([[0.0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, 0]])
    assert metrics.tet_sicn(flat, tet)[0] == 0.0 and metrics.tet_volume(flat, tet)[0] == 0.0
    assert metrics.tet_sicn(np.zeros((4, 3)), tet)[0] == 0.0                                       # four nodes in one point
    assert metrics.tet_volume(np.array([[0.0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]]), tet)[0] == pytest.approx(1 / 6)
    assert metrics.tet_sicn(regular, np.zeros((0, 4), dtype=int)).shape == (0,)


# ---- 3. the patch ----------------------------------------------------------------------------------------------------------
def test_3_patch_of_g03_is_the_failing_elements_and_two_rings(g03):
    mesh, failing, patches = g03["mesh"], g03["failing"], g03["patches"]
    assert len(failing) > 50 and patches
    # two rings, by hand: elements sharing a node, twice
    tets = mesh.tets.tolist()
    around: dict[int, set[int]] = {}
    for e, t in enumerate(tets):
        for n in t:
            around.setdefault(n, set()).add(e)
    want = set(failing.tolist())
    for _ in range(2):
        want = set().union(*(around[n] for e in want for n in tets[e]))
    assert P.RINGS == 2 and np.array_equal(P.grow(mesh, failing, 2), np.array(sorted(want)))
    got = np.concatenate([p.elements for p in patches])
    assert len(got) == len(set(got.tolist())) == len(want) and set(got.tolist()) == want          # each element in one patch
    seeds = np.concatenate([p.elements[p.seeds] for p in patches])
    assert np.array_equal(np.sort(seeds), failing)
    for a in patches:                                    # patches are apart: no node in two of them
        for b in patches:
            assert a is b or not np.intersect1d(a.nodes, b.nodes).size


def test_3_patch_skin_is_split_into_interface_and_cad_triangles(g03):
    mesh, patches = g03["mesh"], g03["patches"]
    cad = {tuple(sorted(t)): f for t, f in zip(mesh.tris.tolist(), mesh.tri_face.tolist())}
    used: dict[tuple, int] = {}
    for t in mesh.tets.tolist():
        for f in metrics.TET_FACES:
            key = tuple(sorted(t[i] for i in f))
            used[key] = used.get(key, 0) + 1
    for p in patches:
        assert np.array_equal(p.xyz, mesh.xyz[p.nodes]) and np.array_equal(p.nodes[p.tets], mesh.tets[p.elements])
        inside: dict[tuple, int] = {}
        for t in p.nodes[p.tets].tolist():
            for f in metrics.TET_FACES:
                key = tuple(sorted(t[i] for i in f))
                inside[key] = inside.get(key, 0) + 1
        skin = [tuple(sorted(t)) for t in p.nodes[p.skin].tolist()]
        assert sorted(skin) == sorted(k for k, n in inside.items() if n == 1)           # the skin, each triangle once
        for key, face, locked in zip(skin, p.skin_face.tolist(), p.skin_locked.tolist()):
            if face == P.INTERFACE:      # shared with an element outside the patch; required
                assert key not in cad and used[key] == 2 and locked
            else:                        # on the boundary of the body, with the tag of its CAD face
                assert cad[key] == face and used[key] == 1 and not locked               # G03 is one body: no locked face
        assert 0 < p.interface.sum() < len(p.skin) and p.counts()["cad_triangles"] == (~p.interface).sum()
        # seen from outside: every skin normal points away from the element it belongs to
        a, b, c = (p.xyz[p.skin[:, i]] for i in range(3))
        centre = p.xyz[p.tets].mean(axis=1)
        owner = {tuple(sorted(t[i] for i in f)): e for e, t in enumerate(p.tets.tolist()) for f in metrics.TET_FACES}
        own = np.array([owner[tuple(sorted(t))] for t in p.skin.tolist()])
        assert (np.einsum("ij,ij->i", np.cross(b - a, c - a), a - centre[own]) > 0).all()
        # curve edges and CAD vertices on the skin, with their tags
        curve = {tuple(sorted(e)): t for e, t in zip(mesh.edges.tolist(), mesh.edge_curve.tolist())}
        assert len(p.edges) and all(curve[tuple(sorted(e))] == t for e, t in zip(p.nodes[p.edges].tolist(), p.edge_curve.tolist()))
        assert set(p.nodes[p.corners].tolist()) <= set(mesh.corners.tolist())
    assert sum(len(p.corners) for p in patches) > 0


def test_3_locked_faces_are_required(g03):
    mesh, first = g03["mesh"], g03["patches"][0]
    face = int(first.skin_face[~first.interface][0])
    locked = P.extract(P.TetMesh(**{**mesh.__dict__, "locked_faces": frozenset({face})}), first.elements)
    assert np.array_equal(locked.skin_locked, locked.interface | (locked.skin_face == face)) and locked.skin_locked.sum() > first.skin_locked.sum()


def test_3_putting_the_patch_back_unchanged_gives_the_same_mesh_bit_for_bit(g03):
    mesh, patches = g03["mesh"], g03["patches"]
    back = mesh
    for p in patches:
        back = P.put_back(back, p)
    for name in ("xyz", "tets", "tet_body", "tris", "tri_face", "edges", "edge_curve", "corners"):
        a, b = getattr(mesh, name), getattr(back, name)
        assert a.dtype == b.dtype and a.shape == b.shape and a.tobytes() == b.tobytes(), name
    # a result in another numbering: one new node, one element more, one fewer; the rest of the mesh stays in place
    p = patches[0]
    centre = p.xyz[p.tets[0]].mean(axis=0)
    xyz = np.vstack([p.xyz, centre])
    n = len(p.xyz)
    a, b, c, d = p.tets[0]
    split = np.array([[a, b, c, n], [a, b, n, d], [a, n, c, d], [n, b, c, d]])
    more = P.put_back(mesh, p, xyz, np.vstack([split, p.tets[1:]]))
    assert len(more.tets) == len(mesh.tets) + 3 and len(more.xyz) == len(mesh.xyz) + 1
    assert metrics.tet_volume(more.xyz, more.tets).sum() == pytest.approx(metrics.tet_volume(mesh.xyz, mesh.tets).sum(), rel=1e-12)
    assert metrics.tet_volume(more.xyz, more.tets).min() > 0 and (more.tet_body[len(mesh.tets):] == p.body).all()
    outside = np.setdiff1d(np.arange(len(mesh.tets)), p.elements)
    assert np.array_equal(more.tets[outside], mesh.tets[outside]) and np.array_equal(more.xyz[: len(mesh.xyz)], mesh.xyz)
    fewer = P.put_back(mesh, p, p.xyz, p.tets[:-1])
    assert len(fewer.tets) == len(mesh.tets) - 1 and np.array_equal(fewer.tets, np.delete(mesh.tets, p.elements[-1], axis=0))
    with pytest.raises(ValueError, match="one body"):
        P.extract(P.TetMesh(xyz=mesh.xyz, tets=mesh.tets, tet_body=np.arange(len(mesh.tets))), p.elements)


# ---- 4. MMG in a child process ------------------------------------------------------------------------------------------
def test_4_mmg_leaves_a_required_skin_where_it_is(g03):
    mesh = g03["mesh"]
    p = min(g03["patches"], key=lambda q: len(q.tets))
    assert metrics.tet_sicn(p.xyz, p.tets).min() <= Q.SICN_FAIL
    r = mmg.remesh_patch(p, budget_s=60.0)                    # surface frozen: every skin triangle is required
    assert r.changed and r.status == "remeshed" and r.reason == "", (r.reason, r.message)
    assert r.versions == {"mmgpy": mmg.MMGPY_VERSION, "mmg": "5.8.0"} and r.pid != os.getpid()
    skin_nodes = np.unique(p.skin)
    where = np.full(len(p.xyz), -1)
    where[r.origin[r.origin >= 0]] = np.nonzero(r.origin >= 0)[0]
    assert (where[skin_nodes] >= 0).all()
    shift = np.linalg.norm(r.xyz[where[skin_nodes]] - p.xyz[skin_nodes], axis=1)
    assert shift.max() <= 1e-12 and r.required_shift <= 1e-12
    # the skin triangles themselves are still there, with their CAD faces
    before = sorted((tuple(sorted(t)), f) for t, f in zip(p.skin.tolist(), p.skin_face.tolist()))
    after = sorted((tuple(sorted(t)), f) for t, f in zip(r.origin[r.tris].tolist(), r.tri_face.tolist()))
    assert before == after
    assert metrics.tet_volume(r.xyz, r.tets).min() > 0
    assert metrics.tet_volume(r.xyz, r.tets).sum() == pytest.approx(metrics.tet_volume(p.xyz, p.tets).sum(), rel=1e-9)
    # back in the mesh: kept nodes are the mesh's own nodes (bit for bit), the rest of the mesh did not move
    new = P.put_back(mesh, p, r.xyz, r.tets, r.origin)
    assert np.array_equal(new.xyz[: len(mesh.xyz)], mesh.xyz)
    outside = np.setdiff1d(np.arange(len(mesh.tets)), p.elements)
    assert len(new.tets) == len(mesh.tets) - len(p.tets) + len(r.tets)
    assert np.array_equal(new.tets[outside], mesh.tets[outside]) if len(r.tets) >= len(p.tets) else True
    assert metrics.tet_volume(new.xyz, new.tets).min() > 0
    assert metrics.tet_volume(new.xyz, new.tets).sum() == pytest.approx(metrics.tet_volume(mesh.xyz, mesh.tets).sum(), rel=1e-9)
    faces = np.sort(np.concatenate([new.tets[:, list(f)] for f in metrics.TET_FACES]), axis=1)
    _, count = np.unique(faces, axis=0, return_counts=True)
    assert count.max() == 2 and (count == 1).sum() == len(mesh.tris)          # conformal, and the same closed skin


def test_4_a_budget_overrun_kills_the_child_and_returns_no_change(g03):
    p = min(g03["patches"], key=lambda q: len(q.tets))
    r = mmg.remesh_patch(p, budget_s=0.001)
    assert not r.changed and r.status == "no_change" and r.reason == "budget" and "0.001 s" in r.message
    assert r.xyz is None and r.tets is None and r.seconds < 5
    with pytest.raises(ProcessLookupError):       # the child is gone (killed and reaped)
        os.kill(r.pid, 0)


def test_4_an_mmg_error_costs_the_operator_not_the_job(g03):
    p = min(g03["patches"], key=lambda q: len(q.tets))
    r = mmg.remesh_patch(p, budget_s=60.0, not_an_mmg_option=1)
    assert not r.changed and r.reason == "error" and "not_an_mmg_option" in r.message and r.tets is None


# ---- 5. causes ---------------------------------------------------------------------------------------------------------------
def test_5_every_failing_element_of_g03_stands_on_a_short_boundary_edge(runs, g03):
    """What the stage measures before the loop runs (the loop itself is graded in test_wc2_sliver_repair.py)."""
    s, off = runs[("G03", "auto")]["summary"], runs[("G03", "off")]["summary"]
    r = RR.validate(s["repair"])
    assert r["mode"] == "auto" and r["api"] == 2
    before = r["before"]
    assert before["tetrahedra"] == off["num_elements"] and before["failing"] == len(g03["failing"]) > 50
    short = before["by_cause"]["short_boundary_edge"] + before["by_cause"]["short_boundary_edge_apex_inside"]
    assert short == before["failing"] and before["by_cause"]["short_boundary_edge"] > 0
    assert before["min_sicn"] == pytest.approx(float(g03["gmsh_sicn"].min()), abs=1e-12)
    # the verdict's own count without repair: every element the gate fails on SICN fails straight-sided
    assert off["gates"]["verdict"] == "fail" and rule(off, "sicn_fail") + rule(off, "inverted") <= before["failing"]
    assert r["volume_before"] == pytest.approx(float(metrics.tet_volume(g03["mesh"].xyz, g03["mesh"].tets).sum()), rel=1e-12)
    assert r["patches"]["count"] == len(g03["patches"]) and r["patches"]["tetrahedra"] == sum(len(p.tets) for p in g03["patches"])
    log = [line for line in runs[("G03", "auto")]["log"] if line.startswith("Repair:")]
    assert log and f"{before['failing']:,} of {before['tetrahedra']:,} tetrahedra" in log[0]


def box_mesh() -> P.TetMesh:
    init_gmsh(1, 0)
    try:
        gmsh.model.occ.addBox(0, 0, 0, 10, 10, 10)
        gmsh.model.occ.synchronize()
        gmsh.option.setNumber("Mesh.MeshSizeMax", 2.0)
        gmsh.option.setNumber("Mesh.MeshSizeMin", 2.0)
        gmsh.model.mesh.generate(3)
        return repair_stage.read_model()
    finally:
        gmsh.finalize()


def test_5_a_planted_interior_sliver_is_interior():
    mesh = box_mesh()
    assert not len(mesh.locked_faces) and (metrics.tet_sicn(mesh.xyz, mesh.tets) > 0.1).all()
    on_boundary = mesh.boundary_nodes()
    inside = np.nonzero(~on_boundary[mesh.tets].any(axis=1))[0]
    assert len(inside) > 10
    centre = mesh.xyz[mesh.tets[inside]].mean(axis=1)
    e = int(inside[np.argmin(np.linalg.norm(centre - 5.0, axis=1))])       # the element in the middle of the box
    a, b, c, d = mesh.tets[e]
    xyz = mesh.xyz.copy()
    normal = np.cross(xyz[b] - xyz[a], xyz[c] - xyz[a])
    xyz[d] = (xyz[a] + xyz[b] + xyz[c]) / 3 + 1e-4 * normal / np.linalg.norm(normal)     # node d pressed onto face abc
    planted = P.TetMesh(**{**mesh.__dict__, "xyz": xyz})
    sicn = metrics.tet_sicn(planted.xyz, planted.tets)
    assert 0 < sicn[e] <= Q.SICN_FAIL
    assert P.causes(planted, np.array([e])) == ["interior"]
    # all of them: the planted element and the neighbours its node dragged flat are inside the body
    failing = np.nonzero(sicn <= Q.SICN_FAIL)[0]
    names = P.causes(planted, failing)
    assert set(names) == {"interior"} and P.count_causes(names)["interior"] == len(failing)
    # the element alone as a patch: no CAD triangle on its skin, all four faces are interface and required
    patches = P.patches(planted, np.array([e]), rings=0)
    assert len(patches) == 1 and len(patches[0].skin) == 4 and patches[0].interface.all() and patches[0].skin_locked.all()
    assert not len(patches[0].edges) and not len(patches[0].corners)


def test_5_the_other_causes_on_single_elements():
    tet = np.array([[0, 1, 2, 3]])
    faces = np.array([[0, 2, 1], [0, 1, 3], [0, 3, 2], [1, 2, 3]])
    body = np.array([1])
    flat = np.array([[0.0, 0, 0], [1, 0, 0], [0, 1, 0], [0.33, 0.33, 1e-3]])       # flat, no short edge
    on_four_faces = P.TetMesh(xyz=flat, tets=tet, tet_body=body, tris=faces, tri_face=np.array([1, 2, 3, 4]))
    assert P.causes(on_four_faces, np.array([0])) == ["boundary_feature"]
    on_one_face = P.TetMesh(xyz=flat, tets=tet, tet_body=body, tris=faces, tri_face=np.array([7, 7, 7, 7]))
    assert P.causes(on_one_face, np.array([0])) == ["other"]
    three_on_boundary = P.TetMesh(xyz=flat, tets=tet, tet_body=body, tris=faces[:1], tri_face=np.array([1]))
    assert P.causes(three_on_boundary, np.array([0])) == ["other"]
    strip = np.array([[0.0, 0, 0], [0.01, 0, 0], [0.5, 1, 0], [0.5, 0.5, 1]])       # edge 0-1 is a hundredth of the element
    assert P.causes(P.TetMesh(xyz=strip, tets=tet, tet_body=body, tris=faces, tri_face=np.array([1, 2, 3, 4])), np.array([0])) == ["short_boundary_edge"]
    apex = P.TetMesh(xyz=strip, tets=tet, tet_body=body, tris=faces[:1], tri_face=np.array([1]))      # node 3 inside
    assert P.causes(apex, np.array([0])) == ["short_boundary_edge_apex_inside"]
    short_inside = P.TetMesh(xyz=strip, tets=tet, tet_body=body, tris=np.array([[2, 3, 2]]), tri_face=np.array([1]))
    assert P.causes(short_inside, np.array([0])) == ["interior"]                      # the short edge is not on the boundary
    assert P.causes(on_one_face, np.zeros(0, dtype=int)) == [] and set(P.count_causes([])) == set(P.CAUSES)


# ---- 6. contract, recipe step, old recipes, the gate table ---------------------------------------------------------------
def test_6_the_contract_defaults_are_the_gate_constants_and_never_looser():
    spec = RepairSpec()
    assert spec.min_sicn == Q.SICN_FAIL == SP.GATE_SICN_FAIL and SP.GATE_EDGE_RATIO_HARD == Q.ASPECT_HARD
    assert spec.max_edge_ratio is None and spec.max_elements is None and spec.failing_only and spec.surface_may_move
    # decision D1: a fifth of the local element size and 0.5 % of the body diagonal, whichever is smaller
    assert (spec.max_move_size_fraction, spec.max_move_diagonal_fraction, spec.max_volume_change_percent) == (0.2, 0.005, 0.5)
    assert spec.allowed_move(1.0, 100.0) == pytest.approx(0.2) and spec.allowed_move(10.0, 100.0) == pytest.approx(0.5)
    with pytest.raises(ValidationError, match="below the quality gate's fail line 0.01.*never looser"):
        RepairSpec(min_sicn=0.005)
    with pytest.raises(ValidationError, match="above the quality gate's hard limit 30.*never looser"):
        RepairSpec(max_edge_ratio=40)
    for bad in ({"min_sicn": 1.0}, {"max_edge_ratio": 1.0}, {"max_elements": 0}, {"max_move_size_fraction": -0.1},
                {"max_move_size_fraction": 1.5}, {"max_move_diagonal_fraction": 0.2}, {"max_volume_change_percent": -1}, {"min_quality": 0.3}):
        with pytest.raises(ValidationError):
            RepairSpec(**bad)
    strict = RepairSpec(min_sicn=0.05, max_edge_ratio=20, max_elements=500_000, max_move_size_fraction=0)
    assert not strict.failing_only and not strict.surface_may_move and strict.allowed_move(5.0, 100.0) == 0
    # the stage's targets: at or below the minimum, not a number, or over the edge ratio when the contract has one
    sicn, ratio = np.array([0.5, 0.01, 0.0100001, np.nan, 0.03]), np.array([2.0, 2.0, 2.0, 2.0, 25.0])
    assert repair_stage.targets(RepairSpec(), sicn, ratio).tolist() == [False, True, False, True, False]
    assert repair_stage.targets(strict, sicn, ratio).tolist() == [False, True, True, True, True]
    # in the mesh settings: "auto" with the default contract; old settings without the fields read the same
    g = GlobalMeshSettings()
    assert g.repair == "auto" and g.repair_contract == RepairSpec() and SP.REPAIR_MODES == ("auto", "off")
    assert MeshSettings.model_validate({"global_settings": {"fineness": 0.3}}).global_settings.repair == "auto"
    assert GlobalMeshSettings(repair="off", repair_contract={"min_sicn": 0.02}).repair_contract.min_sicn == 0.02
    with pytest.raises(ValidationError, match="never looser"):
        GlobalMeshSettings(repair_contract={"min_sicn": 0.001})
    with pytest.raises(ValidationError):
        GlobalMeshSettings(repair="always")
    assert "repair" in MeshSummary.model_fields


def test_6_the_gate_table_of_quality_py_is_pinned():
    """Wave C repairs meshes; it never moves a threshold. worker/quality.py is the file of main at b0ada79, and its
    gate constants and rules are these. A change here needs Shubham's approval of the new numbers first."""
    assert (Q.SICN_FAIL, Q.JACOBIAN_FAIL, Q.JACOBIAN_WARN, Q.ASPECT_WARN, Q.ASPECT_HARD) == (0.01, 0.025, 0.1, 10.0, 30.0)
    assert (Q.SHAPE_FACTOR_WARN, Q.SKEWNESS_WARN, Q.LAYER_ASPECT_WARN, Q.WARN_FRACTION, Q.NODE_TOL) == (1e-4, 0.9, 100.0, 0.0005, 1e-9)
    assert Q.ANGLE_LIMITS == {True: (5.0, 170.0), False: (10.0, 160.0)}
    one = np.zeros(1, dtype=bool)
    _, rows = Q.evaluate_gates({}, one)
    assert [(r["id"], r["level"]) for r in rows] == [
        ("inverted", "fail"), ("sicn_fail", "fail"), ("non_finite", "fail"), ("jacobian_fail", "fail"), ("jacobian_warn", "warn"),
        ("aspect_warn", "warn"), ("aspect_hard", "warn"), ("min_angle_warn", "warn"), ("max_angle_warn", "warn"),
        ("shape_factor_warn", "warn"), ("skewness_warn", "warn")]
    assert {k: (v[1], v[3]) for k, v in Q.METRICS.items()} == {
        "element_quality": (True, 0.05), "sicn": (True, 0.1), "gamma": (True, 0.15), "aspect": (False, 10.0), "skewness": (False, 0.9),
        "jacobian": (True, 0.1), "min_angle": (True, 10.0), "max_angle": (False, 160.0), "shape_factor": (True, 1e-4)}
    text = (PACKAGE / "worker" / "quality.py").read_bytes().replace(b"\r\n", b"\n")
    assert hashlib.sha256(text).hexdigest() == "00c903d5aba7a40dc793c513fbe77be292378584c5fb5e7dfc826d7c09e88608", \
        "worker/quality.py differs from main at b0ada79 (Wave C never changes it)"


def test_6_repair_recipe_step_round_trips_and_is_validated():
    body = R.Signature(kind="body", type="Solid", size=5835.4, centroid=[20.0, 7.5, 5.0], tag=1)
    recipe = R.PrepRecipe(steps=[
        R.DefeatureStep(id="df_1", feature="fillets", max_size=0.5),                  # a Wave A step beside the new one
        R.HexMethodStep(id="hx_1", method="tet"),                                     # and a Wave B step
        R.RepairStep(id="rp_1"),
        R.RepairStep(id="rp_2", name="Mesh to spec", mode="auto", bodies=[body],
                     contract=RepairSpec(min_sicn=0.05, max_edge_ratio=20, max_elements=400_000, max_move_size_fraction=0.1),
                     outcome=R.StepOutcome(status="applied", engine="repair", message="106 failing elements, 0 after",
                                           numbers={"failing_before": 106, "failing_after": 0, "largest_node_move": 0.004})),
        R.RepairStep(id="rp_3", mode="off"),
    ])
    data = R.dump_recipe(recipe)
    assert data["schema"] == "mesh0.prep-recipe" and data["version"] == 1          # a new step kind, the same version
    assert [s["kind"] for s in data["steps"]] == ["defeature", "hex_method", "repair", "repair", "repair"]
    text = json.dumps(data)
    assert R.parse_recipe(data) == recipe and R.parse_recipe(text) == recipe and R.dump_recipe(R.parse_recipe(text)) == data
    assert R.STEP_KINDS[:8] == ("split", "defeature", "merge_faces", "collapse_edges", "instancing", "partition", "hex_method", "repair")
    assert set(R.STEP_KINDS) == {s["properties"]["kind"]["const"] for s in R.recipe_json_schema()["$defs"].values()
                                 if "kind" in s.get("properties", {}) and "const" in s["properties"]["kind"]}
    # defaults: a repair step with nothing set is the product's default (auto, the gate's own lines, every body)
    d = R.parse_recipe({"schema": "mesh0.prep-recipe", "version": 1, "steps": [{"kind": "repair", "id": "r"}]}).steps[0]
    assert (d.mode, d.contract, d.bodies) == ("auto", RepairSpec(), [])
    assert data["steps"][2]["contract"] == RepairSpec().model_dump(mode="json")

    steps = data["steps"]

    def rejected(step: dict, match: str) -> None:
        with pytest.raises(R.RecipeError, match=match):
            R.parse_recipe({**data, "steps": [step]})

    rejected({**steps[3], "contract": {"min_sicn": 0.005}}, "never looser")
    rejected({**steps[3], "contract": {"max_edge_ratio": 50}}, "never looser")
    rejected({**steps[3], "contract": {"max_move_size_fraction": 2}}, "repair.contract.max_move_size_fraction")
    rejected({**steps[3], "contract": {"target": 0.5}}, "repair.contract.target")
    rejected({**steps[3], "mode": "always"}, "repair.mode")
    rejected({**steps[3], "bodies": [{**steps[3]["bodies"][0], "kind": "face"}]}, "signature of a body")
    rejected({**steps[3], "operators": ["collapse"]}, "repair.operators")
    rejected({"kind": "rewrap", "id": "w"}, "unknown kind 'rewrap'")               # PR-C4 added "wrap" (test_wc4_wrap)


OLD_RECIPES = sorted(p.name for p in FIXTURES.glob("wave_[ab]_*.json"))


@pytest.mark.parametrize("name", OLD_RECIPES or ["missing"])
def test_6_every_wave_a_and_b_recipe_still_parses(name):
    """wave_a_*: written by the recipe module before PR-B1 (b01ba34); wave_b_*: by the module on main before PR-C1
    (cfd20c9). They parse, and writing them again gives the same document: the repair step changes no old recipe."""
    assert name != "missing", "no recipe fixtures found"
    doc = json.loads((FIXTURES / name).read_text())
    assert R.dump_recipe(R.parse_recipe(doc)) == doc
    assert "repair" not in {s["kind"] for s in doc["steps"]}


def test_6_the_fixtures_cover_every_step_kind_before_wave_c():
    kinds = {s["kind"] for n in OLD_RECIPES if n.startswith("wave_b_") for s in json.loads((FIXTURES / n).read_text())["steps"]}
    assert kinds == set(R.STEP_KINDS) - {"repair", "wrap", "midsurface", "connections"} and len([n for n in OLD_RECIPES if n.startswith("wave_a_")]) >= 2


def test_6_report_format():
    spec = RepairSpec()
    off = RR.build("off", spec, "off")
    assert off["before"] is None and off["operators"] == [] and not off["changed"] and off["api"] == repair.REPAIR_API
    clean = RR.build("auto", spec, "clean", before=RR.counts(100, 0, 0.3), volume_before=5.0)
    assert clean["after"] == clean["before"] and clean["volume_after"] == 5.0 and set(clean["before"]["by_cause"]) == set(P.CAUSES)
    row = RR.operator_row("collapse", "short_boundary_edge", 12, 5, 0, 0.004, 5.0, 4.9999, True, 0.1)
    assert set(row) == {"name", "cause", "elements_touched", "failing_before", "failing_after", "largest_node_move",
                        "volume_before", "volume_after", "kept", "seconds", "note"}
    for broken, match in (({**clean, "status": "repaired"}, "status"), ({**clean, "status": "improved"}, "status"),
                          ({**clean, "before": None}, "needs 'before'"),
                          ({k: v for k, v in clean.items() if k != "absorbed"}, "without absorbed"),
                          ({**clean, "largest_node_move": 0.1}, "without an operator"),
                          ({**clean, "volume_after": 4.0}, "without an operator"),
                          ({**clean, "before": {**clean["before"], "failing": 3}}, "do not add up"),
                          ({**clean, "operators": [{"name": "collapse"}]}, "incomplete"),
                          ({k: v for k, v in clean.items() if k != "curved_only"}, "without curved_only")):
        with pytest.raises(ValueError, match=match):
            RR.validate(broken)
    with pytest.raises(ValidationError):
        RR.validate({**clean, "contract": {"min_sicn": 0.001}})


# ---- 7. measuring changes nothing -------------------------------------------------------------------------------------------
@pytest.mark.parametrize("part", ["A06", "C04"])
def test_7_decks_with_repair_auto_are_bit_for_bit_those_of_repair_off(runs, part):
    """A part with no failing element (G03, which has some, is repaired since PR-C2: test_wc2_sliver_repair.py)."""
    auto, off = runs[(part, "auto")], runs[(part, "off")]
    for name in ("mesh.inp", "mesh.msh", "mesh.m0b"):
        a, b = (auto["out"] / name).read_bytes(), (off["out"] / name).read_bytes()
        assert len(a) > 1000 and hashlib.sha256(a).hexdigest() == hashlib.sha256(b).hexdigest(), f"{part} {name}"
    sa, so = auto["summary"], off["summary"]
    timing = {"wall_seconds", "mesh_seconds", "repair", "high_order"}
    assert {k: v for k, v in sa.items() if k not in timing} == {k: v for k, v in so.items() if k not in timing}
    # PR-C3: with repair "auto" the quadratic step also reports its curve guard, which found nothing to do on these parts
    apart = {"seconds", "curve_guard"}
    assert {k: v for k, v in sa["high_order"].items() if k not in apart} == {k: v for k, v in so["high_order"].items() if k not in apart}
    guard = sa["high_order"]["curve_guard"]
    assert "curve_guard" not in so["high_order"] and guard["checked"] == sa["num_elements"]
    assert (guard["curved_only"], guard["straightened"], guard["nodes_moved"], guard["jacobian_after"]) == (0, 0, 0, 0)
    ra, ro = RR.validate(sa["repair"]), RR.validate(so["repair"])
    assert ro["status"] == "off" and ro["mode"] == "off" and ro["before"] is None and ro["curved_only"] is None
    assert not [line for line in off["log"] if "Repair" in line]
    assert ra["mode"] == "auto" and not ra["changed"] and ra["operators"] == [] and ra["after"] == ra["before"]
    assert ra["before"]["tetrahedra"] == sa["num_elements"] and ra["contract"] == RepairSpec().model_dump(mode="json")
    # nothing to repair: said so, in a fraction of the job's time
    assert ra["status"] == "clean" and ra["before"]["failing"] == 0 and ra["curved_only"] == 0 and ra["patches"] is None
    assert sa["gates"]["failed_elements"] == 0 and ra["seconds"] < 0.5
    assert MeshSummary.model_fields["repair"].default is None


def test_7_a_surface_mesh_has_no_repair_report(tmp_path):
    """The stage is for volume meshes: a shell job says nothing about repair, and a hex job by subdivision says it saw
    no tetrahedra."""
    init_gmsh(1, 0)
    try:
        gmsh.model.occ.addBox(0, 0, 0, 4, 4, 4)
        gmsh.model.occ.synchronize()
        gmsh.option.setNumber("Mesh.MeshSizeMax", 2.0)
        gmsh.model.mesh.generate(2)
        r = RR.validate(repair_stage.run("auto", RepairSpec()))
        assert r["status"] == "no_tetrahedra" and r["before"] is None
        gmsh.model.mesh.generate(3)
        r = RR.validate(repair_stage.run("auto", RepairSpec()))
        assert r["status"] == "clean" and r["before"]["failing"] == 0 and r["volume_before"] == pytest.approx(64.0)
        strict = RR.validate(repair_stage.run("auto", RepairSpec(min_sicn=0.9)))       # a stricter contract has targets
        assert strict["status"] in ("improved", "unchanged") and strict["before"]["failing"] > 0 and strict["contract"]["min_sicn"] == 0.9
        assert strict["after"]["failing"] <= strict["before"]["failing"]
        assert RR.validate(repair_stage.run("off", RepairSpec()))["status"] == "off"
    finally:
        gmsh.finalize()
