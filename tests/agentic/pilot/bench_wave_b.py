#!/usr/bin/env python3
"""Wave B benchmarks (docs/qa-audit/WAVE_B_PLAN.md section 6), one sub-command per benchmark.

    python3 tests/agentic/pilot/bench_wave_b.py analyser --out <dir>
    python3 tests/agentic/pilot/bench_wave_b.py analyser --out <dir> pilot-models/mit-corpus/krc_actuator.step
    python3 tests/agentic/pilot/bench_wave_b.py hex --out <dir>          # B-HEX: the classes swept so far are gated
    python3 tests/agentic/pilot/bench_wave_b.py oracle --out <dir>       # B-ORACLE: A06, A04, H01, H03, instances
    python3 tests/agentic/pilot/bench_wave_b.py assemblies --out <dir>   # hex in assemblies, per body: corpus C01 C04 C05 D06 G01
    python3 tests/agentic/pilot/bench_wave_b.py assemblies --out <dir> pilot-models/mit-corpus/chess_clock.step [--large krc_actuator.step]

Every job goes through the product's job manager (the FastAPI application in this process, its workers in child
processes, a data directory of its own under --out), never through a raw worker: a crash of a worker is then a failed
job with the product's message, not a lost benchmark (open item A6-8 of WAVE_A_RESULTS.md).

`analyser` (PR-B1), the "analyser" row of the B-HEX gate: every corpus file that declares `mesh_expect.sweep_class` is
imported with default settings and the sweep classes of the report are compared with the manifest, body by body.
Gated: the classes. Reported: the time of the import and of the analysis, the reason of every body that is not
sweepable. Further files (pilot models) given on the command line are reported, not gated: there is no truth for them.

`assemblies` (PR-B5): a hex job on multi-body files, graded body by body with the pilot's own grading
(report.grade_hex: swept inside the bar, swept under it, tetrahedra with the reason), plus every inp_validate check of
the deck. Corpus files are gated on what the manifest says (the deck is valid; every body the swept mesher sweeps today
is swept inside the bar; G01 as an instanced import); files given on the command line are reported.
"""
from __future__ import annotations

import argparse
import collections
import json
import math
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
MESHER = ROOT / "services" / "mesher"
CORPUS = ROOT / "tests" / "corpus"
SWEEP_CLASSES = ("one_to_one", "stacked", "revolve", "none")
# B-HEX parts (plan section 6, decision D1): as imported, and after their Wave A recipe
HEX_PARTS = ["A01", "A02", "A04", "A05", "A06", "B01", "B02", "B03", "B05", "D01", "D02", "D03", "F03", "F04",
             "H01", "H02", "H03", "H04", "H05", "H06"]
HEX_PARTS_AFTER_RECIPE = ["B04", "G02", "G03"]
# their recipes replayed by a mesh job (PR-B3): the defeature steps of the manifest for G02, the automatic hole rule for
# B04 (its pinhole). G03's recipe is the virtual-topology suggestion of its import (PR-A5: merge_faces and
# collapse_edges at the suggested limit), accepted as the workspace does. The kernel leaves tolerant edges up to
# 0.004 mm off the surfaces: since Wave C PR-C6 the mesh job carries that deviation, measured by the recipe step, to
# the sweep's rules and to its check against the CAD (Wave C decision D4 a), and the row's `on_cad` gate asks the same
# (grade_run). B04 after its recipe is a 227,180 node quadratic deck: its solver check runs with the solver the oracle
# chooses by deck size (decision D4 b, ccx_check.solver_for), never the direct one.
HEX_RECIPES_NOT_BUILT: dict[str, str] = {}


def round_limit_up(v: float) -> float:
    """Three significant digits, rounded up: what the workspace stores when a suggested limit is accepted
    (apps/web/src/lib/virtualTopology.ts roundLimitUp; the same helper as bench_imp.py)."""
    p = 10 ** (math.floor(math.log10(v)) - 2)
    return float(f"{math.ceil(v / p - 1e-9) * p:.3g}")


def suggested_operations(topo: dict[str, Any]) -> list[dict[str, Any]]:
    """The virtual-topology suggestion of an import, accepted: the two operations at the suggested limit."""
    sug = (topo.get("suggested") or {}).get("virtual_topology")
    if not sug:
        raise NotBuilt("the topology report suggests no virtual-topology operation for this file")
    limit, scale = round_limit_up(sug["limit"]), topo.get("scale_applied") or 1.0
    return [{"id": "op_bench_faces", "kind": "merge_faces", "max_width": limit, "scale": scale},
            {"id": "op_bench_edges", "kind": "collapse_edges", "max_length": limit, "scale": scale}]


def recipe_of(g: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """(the defeature steps of a part of HEX_PARTS_AFTER_RECIPE, its volume and area once they are applied)."""
    def step(kind: str, max_size: float | None) -> dict[str, Any]:
        return {"id": f"df_{kind}", "name": kind, "kind": "defeature", "enabled": True, "feature": kind, "max_size": max_size, "faces": []}

    if g["id"] == "G02":
        df = g["truth"]["defeature"]
        return [step(k, df["limits"].get(k)) for k in ("holes", "fillets", "chamfers", "text")], {**g["truth"], "volume": df["after"]["volume"], "area": df["after"]["area"]}
    if g["id"] == "B04":
        r, t = 0.15, 5.0          # the pinhole (generate_corpus.py B04): filled, the plate gains its volume and loses its wall
        return [step("holes", None)], {**g["truth"], "volume": g["truth"]["volume"] + math.pi * r * r * t, "area": g["truth"]["area"] + 2 * math.pi * r * r - 2 * math.pi * r * t}
    if g["id"] == "G03":
        # no defeature step: its recipe is operations, built from the import's own suggestion (suggested_operations).
        # The strips it removes are 2 to 4 micron wide: volume and area stay inside the gate's tolerances
        return [], g["truth"]
    raise NotBuilt(HEX_RECIPES_NOT_BUILT.get(g["id"], f"no recipe for {g['id']}"))


class NotBuilt(RuntimeError):
    """A benchmark whose subject is not in the product yet."""


# ---- the product, through its job manager ------------------------------------------------------------------------------
class Service:
    """The mesher service in this process (FastAPI test client): projects, uploads and jobs as a browser makes them."""

    def __init__(self, data_dir: Path):
        data_dir.mkdir(parents=True, exist_ok=True)
        os.environ["MESH0_DATA_DIR"] = str(data_dir)
        sys.path.insert(0, str(MESHER))
        os.chdir(MESHER)
        from fastapi.testclient import TestClient

        from mesh0_mesher.main import app

        self._ctx = TestClient(app)
        self.client = self._ctx.__enter__()

    def close(self) -> None:
        self._ctx.__exit__(None, None, None)

    def wait(self, job_id: str, timeout: float) -> dict[str, Any]:
        t0 = time.time()
        while time.time() - t0 < timeout:
            j = self.client.get(f"/api/jobs/{job_id}").json()
            if j["status"] in ("succeeded", "failed", "cancelled"):
                return j
            time.sleep(0.05)
        self.client.post(f"/api/jobs/{job_id}/cancel")
        return {"status": "timeout", "error": f"no result after {timeout:g} s"}

    def import_file(self, path: Path, timeout: float = 600.0, healing: dict[str, Any] | None = None) -> dict[str, Any]:
        """A project with this file imported with default settings (or the given healing settings, saved to the
        project first as the page does): {pid, job, seconds, topology or None}."""
        pid = self.client.post("/api/projects", json={"name": f"bench {path.name}"}).json()["id"]
        if healing:
            self.client.put(f"/api/projects/{pid}/mesh-settings", json={"healing": healing})
        t0 = time.time()
        with open(path, "rb") as f:
            r = self.client.post(f"/api/projects/{pid}/geometry", files={"file": (path.name, f, "application/octet-stream")})
        if r.status_code >= 400:
            return {"pid": pid, "job": {"status": "rejected", "error": r.text[:500]}, "seconds": time.time() - t0, "topology": None}
        job = self.wait(r.json()["id"], timeout)
        seconds = time.time() - t0
        topo = self.client.get(f"/api/projects/{pid}/geometry/topology").json() if job["status"] == "succeeded" else None
        return {"pid": pid, "job": job, "seconds": seconds, "topology": topo}

    def drop(self, pid: str) -> None:
        self.client.delete(f"/api/projects/{pid}")


def manifest() -> dict[str, Any]:
    return json.loads((CORPUS / "manifest.json").read_text())


def commit() -> str:
    return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()


# ---- analyser ---------------------------------------------------------------------------------------------------------
def analyser_row(svc: Service, path: Path, declared: list[str] | None) -> dict[str, Any]:
    """One file through a geometry job. `declared`: the manifest's class per body in file order, None for a file
    without truth (reported only)."""
    res = svc.import_file(path)
    row: dict[str, Any] = {"file": str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path), "declared": declared,
                           "job": res["job"]["status"], "seconds": round(res["seconds"], 3)}
    topo = res["topology"]
    try:
        if topo is None:
            row.update(status="fail" if declared is not None else "reported", why=f"geometry job {res['job']['status']}: {str(res['job'].get('error') or '')[:300]}")
            return row
        bodies = topo["bodies"]
        summary = topo.get("sweep") or {}
        got = [(b.get("sweep") or {}).get("class") for b in bodies]
        row.update(
            bodies=len(bodies), classes=dict(collections.Counter(c or "missing" for c in got)),
            not_analysed=sum(1 for b in bodies if not (b.get("sweep") or {}).get("analysed")),
            analysis_seconds=(topo.get("stats", {}).get("stage_seconds") or {}).get("sweep_analysis"), stage_seconds=(topo.get("stats", {}).get("stage_seconds") or {}).get("sweep"),
            kernel_path=(topo.get("kernel") or {}).get("path"), instanced=bool((topo.get("instancing") or {}).get("enabled")),
            reasons=dict(collections.Counter((b["sweep"].get("reason") or {}).get("code") for b in bodies if b.get("sweep") and b["sweep"]["class"] == "none")),
        )
        if declared is None:
            row["status"] = "reported"
        elif len(got) != len(declared):
            # the import changes the bodies (overlapping bodies are fragmented): no body-by-body truth for this file
            row.update(status="reported", why=f"the import gives {len(got)} bodies, the file has {len(declared)}: classes are those of the bodies after the import")
        elif sorted(got, key=str) == sorted(declared):
            row["status"] = "pass"
        else:
            row.update(status="fail", why=f"classes {sorted(got, key=str)} differ from the manifest's {sorted(declared)}")
        return row
    finally:
        svc.drop(res["pid"])


def analyser(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="bench_wave_b.py analyser")
    ap.add_argument("models", nargs="*", type=Path, help="further CAD files: reported, not gated")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--only", default="", help="comma-separated corpus ids")
    a = ap.parse_args(argv)
    a.out.mkdir(parents=True, exist_ok=True)
    only = {x for x in a.only.split(",") if x}
    models = [m.resolve() for m in a.models]
    svc = Service(a.out.resolve() / "data")
    rows = []
    try:
        for g in manifest()["geometries"]:
            if only and g["id"] not in only:
                continue
            for key, declared in g["mesh_expect"].get("sweep_class", {}).items():
                row = {"id": g["id"], "key": key, **analyser_row(svc, CORPUS / g["files"][key]["path"], declared)}
                rows.append(row)
                print(f"{row['id']:4s} {key:8s} {row['status']:9s} {row.get('classes')} {row['seconds']:.2f} s  {row.get('why', '')}", flush=True)
        for m in models:
            row = {"id": m.stem, "key": "model", **analyser_row(svc, m, None)}
            rows.append(row)
            print(f"{m.name:40s} {row['status']:9s} {row.get('classes')} not analysed {row.get('not_analysed')} {row['seconds']:.1f} s (analysis {row.get('analysis_seconds')} s)  {row.get('why', '')}", flush=True)
    finally:
        svc.close()
    gated = [r for r in rows if r["declared"] is not None and r["status"] in ("pass", "fail")]
    failed = [r for r in gated if r["status"] == "fail"]
    out = {"benchmark": "wave-b analyser", "commit": commit(), "gate": {"rows": len(gated), "passed": len(gated) - len(failed), "failed": [f"{r['id']}.{r['key']}" for r in failed]},
           "reported": len(rows) - len(gated), "rows": rows}
    (a.out / "bench_wave_b_analyser.json").write_text(json.dumps(out, indent=1) + "\n")
    print(f"analyser gate: {out['gate']['passed']} of {out['gate']['rows']} corpus files reproduce the manifest's classes; {out['reported']} reported; {a.out / 'bench_wave_b_analyser.json'}")
    return 1 if failed else 0


# ---- B-HEX -----------------------------------------------------------------------------------------------------------
# What each merged PR sweeps (manifest classes): the parts of B-HEX whose class is in here are gated, the others are
# run once and reported as "not swept yet". PR-B2: one_to_one; PR-B3: stacked and revolve; PR-B4 adds the blocks of
# class "none".
SWEPT_CLASSES = {"one_to_one", "stacked", "revolve", "blocks"}
SJ_MIN, SJ_MEDIAN = 0.35, 0.85                      # the plan's source bar, also asked of the hexahedra
NODE_RTOL, VOLUME_RTOL_QUADRATIC = 1e-9, 5e-4       # boundary nodes over the diagonal; volume of a quadratic mesh
HEX_FAMILY = {"C3D8": 1, "C3D8I": 1, "C3D8R": 1, "C3D20": 2, "C3D20R": 2}
SPOOLES_ABORT = "fatal error in GPart_makeYCmap"    # SPOOLES' graph partitioner giving up on a large regular grid


def oracles():
    sys.path.insert(0, str(ROOT / "tests" / "agentic"))
    from oracles import ccx_check, common, inp_parse, inp_validate

    return ccx_check, common, inp_parse, inp_validate


def mesh_job(svc: Service, pid: str, gs: dict[str, Any], out: Path, timeout: float = 900.0, keep_project_settings: bool = False,
             **settings: Any) -> dict[str, Any]:
    """One mesh job: {status, error, seconds, summary, inp}. The deck is saved under `out`. `settings`: other mesh
    settings (defeature_steps). keep_project_settings: the project's own settings (its healing, as an instanced import
    needs) with these."""
    t0 = time.time()
    full: dict[str, Any] = {"global_settings": gs, **settings}
    if keep_project_settings:
        full = {**svc.client.get(f"/api/projects/{pid}/mesh-settings").json(), **settings}
        full["global_settings"] = {**full["global_settings"], **gs}
    r = svc.client.post(f"/api/projects/{pid}/meshes", json={"name": "bench", "settings": full})   # one name: it is written into the deck
    if r.status_code >= 400:
        return {"status": "rejected", "error": r.text[:500], "seconds": time.time() - t0, "summary": None, "inp": None}
    job = svc.wait(r.json()["id"], timeout)
    res: dict[str, Any] = {"status": job["status"], "error": str(job.get("error") or "")[:500], "seconds": time.time() - t0, "summary": None, "inp": None}
    if job["status"] == "succeeded":
        mid = job["result"]["mesh_id"]
        res["summary"] = svc.client.get(f"/api/projects/{pid}/meshes/{mid}").json()
        out.mkdir(parents=True, exist_ok=True)
        res["inp"] = out / "mesh.inp"
        res["inp"].write_bytes(svc.client.get(f"/api/projects/{pid}/meshes/{mid}/export/inp").content)
        svc.client.delete(f"/api/projects/{pid}/meshes/{mid}")
    return res


def deck_facts(inp: Path) -> dict[str, Any]:
    """Read back from the deck, with the audit's own code and none of the product's: element types, corner scaled
    Jacobian of the hexahedra, how often each element face is used and the area of the faces used once."""
    import numpy as np

    _, common, inp_parse, _ = oracles()
    d = inp_parse.parse(str(inp))
    index = np.full(int(d.node_ids.max()) + 1, -1, dtype=np.int64)
    index[d.node_ids] = np.arange(len(d.node_ids))
    nodes = np.asarray(d.coords, dtype=float)
    types: dict[str, int] = {}
    sj_all, faces = [], []
    for blk in d.blocks:
        types[blk.type] = types.get(blk.type, 0) + len(blk.ids)
        if blk.type not in HEX_FAMILY:
            continue
        conn = index[np.asarray(blk.conn)[:, :8]]
        sj_all.append(common.corner_jacobians("hex", nodes[conn]).min(axis=1))
        for f in ((0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)):
            faces.append(conn[:, f])
    out: dict[str, Any] = {"types": types, "hexahedra": sum(n for t, n in types.items() if t in HEX_FAMILY), "elements": sum(types.values())}
    if faces:
        sj = np.concatenate(sj_all)
        quads = np.concatenate(faces)
        _, first, count = np.unique(np.sort(quads, axis=1), axis=0, return_index=True, return_counts=True)
        free = nodes[quads[first[count == 1]]]
        area = 0.5 * (np.linalg.norm(np.cross(free[:, 1] - free[:, 0], free[:, 2] - free[:, 0]), axis=1)
                      + np.linalg.norm(np.cross(free[:, 2] - free[:, 0], free[:, 3] - free[:, 0]), axis=1)).sum()
        out.update(scaled_jacobian={"min": float(sj.min()), "median": float(np.median(sj))}, faces_used_more_than_twice=int((count > 2).sum()),
                   free_faces=int((count == 1).sum()), free_area_corners=float(area))
    return out


def sweep_load_case(truth: dict[str, Any], axis: list[float], band: float = 0.0) -> dict[str, Any]:
    """The quick solver check of a swept body: one end face held, 1 kN pulled on the other, along the sweep axis (the
    axis of a revolve). `band`: for a body with no flat end there (a torus), the faces within this fraction of its
    extent from each end."""
    b = truth["bbox"]
    k = max(range(3), key=lambda i: abs(axis[i]))
    lo, hi, n = [0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]
    lo[k], hi[k], n[k] = b[k], b[k + 3], 1.0
    force = [0.0, 0.0, 0.0]
    force[k] = 1000.0
    tol = max(1e-6, band * (b[k + 3] - b[k]))
    return {"fixed": {"plane": {"point": lo, "normal": n, "tol": tol}}, "load": {"on": {"plane": {"point": hi, "normal": n, "tol": tol}}, "force": force}, "timeout_s": 1800}


def on_cad(body: dict[str, Any]) -> bool:
    """The boundary nodes of one swept body against the CAD: within NODE_RTOL of the diagonal, or, for a body whose
    recipe moved its edges (virtual topology: the row carries `recipe_deviation`, what the recipe step measured),
    within that deviation on top of it (Wave C decision D4 a). The row states both numbers; a body with no recipe
    deviation is held to the exact rule as before."""
    stated = float(body.get("recipe_deviation") or 0.0)
    if stated <= 0.0:
        return (body.get("cad_deviation_relative") or 0.0) <= NODE_RTOL
    dev, rel = float(body.get("cad_deviation") or 0.0), float(body.get("cad_deviation_relative") or 0.0)
    diag = dev / rel if rel > 0.0 else 0.0
    return dev <= NODE_RTOL * diag + stated


def grade_run(res: dict[str, Any], order: int, truth: dict[str, Any], axis: list[float] | None, cache: dict[str, Any]) -> dict[str, Any]:
    """One run against the B-HEX gates. `cache`: results of the deck checks by deck hash (structured sources give the
    same deck every run)."""
    import hashlib

    ccx_check, _, _, inp_validate = oracles()
    row: dict[str, Any] = {"job": res["status"], "seconds": round(res["seconds"], 2)}
    if res["status"] != "succeeded":
        row.update(gates={"job": False}, why=res["error"])
        return row
    s = res["summary"]
    hexb = s.get("hex") or {}
    bodies = s.get("per_body") or []
    row.update(elements=s["num_elements"], nodes=s["num_nodes"], element_counts=s.get("element_counts"), verdict=(s.get("gates") or {}).get("verdict"),
               hex_fraction=hexb.get("hex_fraction"), stage_seconds=hexb.get("seconds"), seconds_mesh=(s.get("stats") or {}).get("seconds"),
               bodies=[{k: b.get(k) for k in ("tag", "method", "class", "source_rung", "source_quads", "layers", "scaled_jacobian", "source_scaled_jacobian", "straightened",
                                               "cad_deviation", "cad_deviation_relative", "cad_tolerance", "recipe_deviation", "thin_levels", "volume_error", "reason", "blocks",
                                               "partition", "conformal", "conformal_with") if b.get(k) is not None} for b in bodies])
    sha = hashlib.sha256(res["inp"].read_bytes()).hexdigest()
    row["deck_sha256"] = sha[:16]
    if sha not in cache:
        facts = deck_facts(res["inp"])
        all_hex = facts["hexahedra"] == facts["elements"] > 0
        checks: dict[str, Any] = {"facts": facts}
        if all_hex:
            # decision D3: linear swept hexahedra are C3D8I
            expect = {"order": order, "volume": truth["volume"], "volume_rel": VOLUME_RTOL_QUADRATIC if order == 2 else 0.03, "hex_formulation": "incompatible" if order == 1 else "default"}
            rep = inp_validate.validate({"inp": str(res["inp"]), "summary": s, "expect": expect})
            checks["inp_validate"] = {"status": rep.status, "failed": [c["name"] for c in rep.to_json()["checks"] if c["status"] == "fail"]}
            if axis is None:
                checks["ccx"] = {"status": "skip", "why": "no sweep axis in the report"}
            elif not ccx_check.find_ccx():
                checks["ccx"] = {"status": "skip", "why": "CalculiX (ccx) is not installed"}
            else:
                c = ccx_check.run({"inp": str(res["inp"]), **sweep_load_case(truth, axis)})
                band = 0.0
                if any(x["name"] in ("fixed_selection", "load_selection") and x["status"] == "fail" for x in c.to_json()["checks"]):
                    band = 0.15       # no flat end across the axis (a torus): hold and pull the faces near each end
                    c = ccx_check.run({"inp": str(res["inp"]), **sweep_load_case(truth, axis, band)})
                # the oracle chooses the solver by the deck's node count (Wave C decision D4 b) and says which rule
                checks["ccx"] = {"status": c.status, "failed": [x["name"] for x in c.to_json()["checks"] if x["status"] == "fail"], "band": band,
                                 "solver": c.extra.get("solver") or "default (SPOOLES)", "solver_rule": c.extra.get("solver_rule"), "nodes": c.extra.get("nodes")}
                crash = next((x for x in c.to_json()["checks"] if x["name"] == "solver_accepted" and x["status"] == "fail" and SPOOLES_ABORT in str(x.get("detail"))), None)
                if crash:
                    # the direct solver aborted while ordering the equations, before it looked at an element: that is
                    # not a verdict on the deck. The same deck, the same checks, with CalculiX's iterative solver;
                    # the row keeps both results
                    c = ccx_check.run({"inp": str(res["inp"]), **sweep_load_case(truth, axis, band), "solver": "ITERATIVE CHOLESKY"})
                    checks["ccx"] = {"status": c.status, "failed": [x["name"] for x in c.to_json()["checks"] if x["status"] == "fail"], "band": band,
                                     "solver": "ITERATIVE CHOLESKY", "direct_solver": f"SPOOLES aborted ({SPOOLES_ABORT})", "nodes": c.extra.get("nodes")}
        cache[sha] = checks
    checks = cache[sha]
    facts = checks["facts"]
    row["deck"] = {k: v for k, v in facts.items() if k != "types"}
    sj = facts.get("scaled_jacobian") or {"min": 0.0, "median": 0.0}
    swept = [b for b in bodies if b.get("method") == "sweep"]
    g = {
        "hex_fraction": facts["hexahedra"] == facts["elements"] > 0 and hexb.get("hex_fraction") == 1,
        "scaled_jacobian": sj["min"] >= SJ_MIN and sj["median"] >= SJ_MEDIAN,
        "quadratic_validity": (s.get("gates") or {}).get("failed_elements") == 0,
        # the mesher measures every boundary node against the CAD entity it lies on (hex_sweep.cad_deviation) before
        # it keeps a swept body; the volume is the deck's, integrated by the audit oracle (inside inp_validate)
        "on_cad": bool(swept) and all(on_cad(b) for b in swept)
                  and (order != 2 or all(abs(b.get("volume_error") or 0.0) <= VOLUME_RTOL_QUADRATIC for b in swept)),
        # no face is used by three elements, and the faces used once are the skin of the part: a crack inside the
        # body would add its two sides to them (area from the corner nodes, so within 2 % on curved parts)
        "conformal": facts.get("faces_used_more_than_twice") == 0 and abs(facts.get("free_area_corners", 0.0) / truth["area"] - 1.0) <= 0.02
                     and not (s.get("ties") or []),
        "verdict": (s.get("gates") or {}).get("verdict") in ("pass", "warn"),
        "deck": checks.get("inp_validate", {}).get("status") == "pass" and checks.get("ccx", {}).get("status") == "pass",
    }
    row.update(gates=g, inp_validate=checks.get("inp_validate"), ccx=checks.get("ccx"), straightened=sum(int(b.get("straightened") or 0) for b in swept))
    return row


def hex_bench(argv: list[str]) -> int:
    """B-HEX: `element_type: hexahedral`, `hex_method: auto`, quadratic and linear, 5 normal runs and 1 deterministic
    run per part of HEX_PARTS (as imported), every job through Service. Gates: plan section 6. A part whose class no
    merged PR sweeps yet is run once per order and reported. The parts of HEX_PARTS_AFTER_RECIPE are gated with their
    Wave A recipe replayed by the mesh job (rows "B04+recipe", "G02+recipe"; recipe_of) and run once per order as
    imported, reported with their minimum. G03's recipe is the virtual-topology suggestion of its import, accepted
    (row "G03+recipe", suggested_operations); its nodes are checked within the deviation that step measured (on_cad)."""
    ap = argparse.ArgumentParser(prog="bench_wave_b.py hex")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--only", default="", help="comma-separated corpus ids")
    ap.add_argument("--runs", type=int, default=5, help="normal runs per part and order (the plan: 5), plus 1 deterministic run")
    ap.add_argument("--no-compare", action="store_true", help="skip the two reference jobs per part (subdivision hexes, C3D10)")
    a = ap.parse_args(argv)
    a.out.mkdir(parents=True, exist_ok=True)
    only = {x for x in a.only.split(",") if x}
    geoms = {g["id"]: g for g in manifest()["geometries"]}
    svc = Service(a.out.resolve() / "data")
    parts = []
    try:
        recipes = [gid for gid in HEX_PARTS_AFTER_RECIPE if gid not in HEX_RECIPES_NOT_BUILT]
        for gid, with_recipe in [(gid, False) for gid in HEX_PARTS + recipes] + [(gid, True) for gid in recipes]:
            if only and gid not in only:
                continue
            g = geoms[gid]
            cls = g["mesh_expect"]["sweep_class"]["step"]
            steps, truth = recipe_of(g) if with_recipe else ([], g["truth"])
            extra: dict[str, Any] = {"defeature_steps": steps} if steps else {}
            name = f"{gid}+recipe" if with_recipe else gid
            # a part that carries small features on purpose is gated after its recipe; as imported it is reported
            in_scope = with_recipe or (gid not in HEX_PARTS_AFTER_RECIPE and len(cls) == 1 and cls[0] in SWEPT_CLASSES)
            imp = svc.import_file(CORPUS / g["files"]["step"]["path"])
            part: dict[str, Any] = {"id": name, "class": cls, "gated": in_scope, "recipe": [s["feature"] for s in steps], "import": imp["job"]["status"], "runs": []}
            parts.append(part)
            try:
                if imp["topology"] is None:
                    part.update(status="fail", why=f"geometry job {imp['job']['status']}")
                    continue
                if with_recipe and not steps:
                    extra = {"operations": suggested_operations(imp["topology"])}
                    part["recipe"] = [f"{o['kind']} at {o.get('max_width', o.get('max_length'))}" for o in extra["operations"]]
                sweep = (imp["topology"]["bodies"][0].get("sweep") or {}) if imp["topology"]["bodies"] else {}
                # a body in blocks (PR-B4) has no one axis: its quick solver check pulls along its first block's
                axis = sweep.get("axis") or next((b["axis"] for b in (sweep.get("partition") or {}).get("blocks") or []), None)
                cache: dict[str, Any] = {}
                for order in (2, 1):
                    for k in range(a.runs + 1):
                        det = k == a.runs
                        gs = {"element_type": "hexahedral", "hex_method": "auto", "element_order": order, "deterministic": det}
                        res = mesh_job(svc, imp["pid"], gs, a.out / "decks" / f"{name}_o{order}_{'det' if det else k}", **extra)
                        row = {"order": order, "deterministic": det, "run": k, **grade_run(res, order, truth, axis, cache)}
                        part["runs"].append(row)
                        if not in_scope:
                            break      # a refusal is the same every run: one run per order is the report
                if not a.no_compare:
                    part["compare"] = {}
                    for ref, gs in (("subdivision_hex_o2", {"element_type": "hexahedral", "hex_method": "subdivision", "element_order": 2}),
                                     ("tet_o2", {"element_type": "tetrahedral", "element_order": 2})):
                        res = mesh_job(svc, imp["pid"], gs, a.out / "decks" / f"{name}_{ref}", **extra)
                        part["compare"][ref] = {"job": res["status"], "elements": (res["summary"] or {}).get("num_elements"), "nodes": (res["summary"] or {}).get("num_nodes"),
                                                 "verdict": ((res["summary"] or {}).get("gates") or {}).get("verdict"), "seconds": round(res["seconds"], 2), "why": res["error"]}
                failed = sorted({f"o{r['order']}{' deterministic' if r['deterministic'] else ''}: {name}" for r in part["runs"] for name, ok in r["gates"].items() if not ok})
                swept_runs = [r for r in part["runs"] if r.get("hex_fraction") == 1]
                part.update(rungs=sorted({b.get("source_rung") for r in swept_runs for b in r["bodies"] if b.get("source_rung")}),
                            decks={f"o{o}": len({r.get("deck_sha256") for r in part["runs"] if r["order"] == o and not r["deterministic"] and r.get("deck_sha256")}) for o in (2, 1)})
                if in_scope:
                    part.update(status="fail" if failed else "pass", failed=failed)
                else:
                    part.update(status="swept" if part["runs"] and all(all(r["gates"].values()) for r in part["runs"]) else "not swept yet" if gid not in HEX_PARTS_AFTER_RECIPE else "reported")
                why = sorted({(b.get("reason") or {}).get("code") for r in part["runs"] for b in r.get("bodies", []) if b.get("reason")} | {r["why"][:120] for r in part["runs"] if r.get("why")})
                part["reasons"] = why
                first = next((r for r in part["runs"] if r.get("elements")), {})
                print(f"{name:10s} {'/'.join(cls):10s} {part['status']:14s} {','.join(part['rungs']) or '-':28s} {first.get('elements', '-')!s:>8s} elements (o2)  "
                      f"{'; '.join(failed[:4]) if in_scope else ', '.join(why)}", flush=True)
            finally:
                svc.drop(imp["pid"])
    finally:
        svc.close()
    gated = [p for p in parts if p["gated"]]
    failed = [p["id"] for p in gated if p["status"] != "pass"]
    out = {"benchmark": "wave-b B-HEX", "commit": commit(), "cpu_count": os.cpu_count(), "protocol": {"runs": a.runs, "deterministic_runs": 1, "orders": [2, 1], "swept_classes": sorted(SWEPT_CLASSES)},
           "gate": {"parts": len(gated), "passed": len(gated) - len(failed), "failed": failed}, "not_gated_yet": [p["id"] for p in parts if not p["gated"]],
           "after_recipe_not_run": HEX_RECIPES_NOT_BUILT, "parts": parts}
    (a.out / "bench_wave_b_hex.json").write_text(json.dumps(out, indent=1, default=str) + "\n")
    print(f"B-HEX: {out['gate']['passed']} of {out['gate']['parts']} parts of the classes swept so far ({', '.join(sorted(SWEPT_CLASSES))}) pass every gate in all runs"
          + (f"; failing: {', '.join(failed)}" if failed else "") + f"; {len(out['not_gated_yet'])} parts wait for a later PR; {a.out / 'bench_wave_b_hex.json'}")
    return 1 if failed else 0


# ---- B-ORACLE ---------------------------------------------------------------------------------------------------------
TUBE_REFERENCE = 0.07658       # mm at 1 kN: bending PL^3/3EI plus shear PL/kGA with k = 0.541 (plan section 3.1)
ORACLES_NOT_BUILT: dict[str, str] = {}
# H03's reference (PR-B4): C3D10 at these sizes, the last one the reference
H03_REFERENCE_MESHES = [{"size_mode": "manual", "max_size": 3.0}, {"size_mode": "manual", "max_size": 2.0}, {"size_mode": "manual", "max_size": 1.5}]
# H01's reference: C3D10 at these global settings, the last one the reference (the others show it has converged)
H01_REFERENCE_MESHES = [{}, {"fineness": 0.8}, {"fineness": 1.0}]
LARGE = {"large_assembly": "on"}     # the instanced import (PR-A2): repeated shapes are found, PR-A3 meshes each once


def shaft_oracle(svc: Service, g: dict[str, Any], out: Path) -> dict[str, Any]:
    """H01 (stepped shaft, stacked sweep): held at x = 0, 1 kN across its tip. Swept C3D20R at default settings against
    a converged C3D10 mesh of the same part, both through ccx_check; gate 2 %."""
    b = g["truth"]["bbox"]
    case = {"fixed": {"plane": {"point": [b[0], 0, 0], "normal": [1, 0, 0], "tol": 1e-6}},
            "load": {"on": {"plane": {"point": [b[3], 0, 0], "normal": [1, 0, 0], "tol": 1e-6}}, "force": [0, 0, -1000]}, "timeout_s": 1800}
    return converged_oracle(svc, g, out, case, H01_REFERENCE_MESHES)


def bracket_oracle(svc: Service, g: dict[str, Any], out: Path) -> dict[str, Any]:
    """H03 (L-bracket with holes in both legs, swept in two blocks, PR-B4): held at the back of the upright leg, 500 N
    down on the end of the base, so the load passes through the cut. Swept C3D20R at default settings against a
    converged C3D10 mesh of the same part; gate 2 %. The deck has no *TIE: the blocks are one mesh."""
    b = g["truth"]["bbox"]
    case = {"fixed": {"plane": {"point": [b[0], 0, 0], "normal": [1, 0, 0], "tol": 1e-6}},
            "load": {"on": {"plane": {"point": [b[3], 0, 0], "normal": [1, 0, 0], "tol": 1e-6}}, "force": [0, 0, -500]}, "timeout_s": 1800}
    row = converged_oracle(svc, g, out, case, H03_REFERENCE_MESHES)
    if row.get("status") == "pass" and not (row.get("ties") == 0 and row.get("classes") == ["blocks"]):
        row["status"] = "fail"
    return row


def converged_oracle(svc: Service, g: dict[str, Any], out: Path, case: dict[str, Any], references: list[dict[str, Any]]) -> dict[str, Any]:
    """Swept C3D20R of a part at default settings against C3D10 meshes of the same part at the settings of
    `references` (the last one is the reference, the one before shows it has converged: within 0.5 %), all through
    ccx_check with the load case `case`: the mean deflection of the loaded face along the force; gate 2 %."""
    import numpy as np

    ccx_check, _, inp_parse, _ = oracles()
    k_force = max(range(3), key=lambda i: abs(case["load"]["force"][i]))
    sign = 1.0 if case["load"]["force"][k_force] > 0 else -1.0

    def tip(res: dict[str, Any]) -> tuple[str, float]:
        rep = ccx_check.run({"inp": str(res["inp"]), **case})
        disp = ccx_check.parse_dat(Path(rep.extra["workdir"]) / "job.dat")["displacements"]["ORACLE_LOAD"]
        return rep.status, sign * float(np.mean([v[k_force] for v in disp.values()]))

    row: dict[str, Any] = {"id": g["id"], "tolerance": 0.02, "reference_kind": "converged C3D10 mesh of the same part", "reference_meshes": []}
    imp = svc.import_file(CORPUS / g["files"]["step"]["path"])
    try:
        for k, gs in enumerate(references):
            res = mesh_job(svc, imp["pid"], {"element_type": "tetrahedral", "element_order": 2, **gs}, out / "decks" / f"{g['id']}_c3d10_{k}")
            if res["status"] != "succeeded":
                return {**row, "job": res["status"], "status": "fail", "why": res["error"]}
            status, t = tip(res)
            row["reference_meshes"].append({"settings": gs, "elements": res["summary"]["num_elements"], "nodes": res["summary"]["num_nodes"], "ccx": status, "tip": t})
        row["reference"] = row["reference_meshes"][-1]["tip"]
        row["reference_change_last_step"] = row["reference"] / row["reference_meshes"][-2]["tip"] - 1.0
        res = mesh_job(svc, imp["pid"], {"element_type": "hexahedral", "hex_method": "auto", "element_order": 2}, out / "decks" / f"{g['id']}_oracle")
        row["job"] = res["status"]
        if res["status"] != "succeeded":
            return {**row, "status": "fail", "why": res["error"]}
        s = res["summary"]
        status, t = tip(res)
        row.update(element_counts=s["element_counts"], nodes=s["num_nodes"], hex_fraction=(s.get("hex") or {}).get("hex_fraction"),
                   source_rung=[x.get("source_rung") for x in s["per_body"]], layers=[x.get("layers") for x in s["per_body"]], tip=t, ratio=t / row["reference"], ccx=status,
                   classes=[x.get("class") for x in s["per_body"]], ties=len(inp_parse.parse(res["inp"]).ties))
        ok = (status == "pass" and row["hex_fraction"] == 1 and set(row["element_counts"]) == {"C3D20R"} and abs(row["ratio"] - 1.0) <= row["tolerance"]
              and all(m["ccx"] == "pass" for m in row["reference_meshes"]) and abs(row["reference_change_last_step"]) <= 0.005)
        row.update(status="pass" if ok else "fail", error_percent=round(100.0 * (row["ratio"] - 1.0), 3))
        return row
    finally:
        svc.drop(imp["pid"])


def instances_oracle(svc: Service, out: Path) -> dict[str, Any]:
    """B-ORACLE "instances" (PR-B5): PR-A3's two cantilevers (one bar, and the same bar turned 90 degrees and moved,
    found as its copy by the instanced import) in swept C3D20R: both tips within 1.5 % of Timoshenko theory and equal
    to each other within 1e-6 relative. The bars and the load case are those of the PR-A3 test."""
    import numpy as np

    sys.path.insert(0, str(MESHER / "tests"))
    from test_wa3_instanced_mesh import BAR, MOVE, TURN, solve_bars, write_bars

    ccx_check, _, inp_parse, _ = oracles()
    step = out / "instances" / "bars.step"
    step.parent.mkdir(parents=True, exist_ok=True)
    write_bars(step)
    row: dict[str, Any] = {"id": "instances", "tolerance": 0.015, "equal_tolerance": 1e-6}
    imp = svc.import_file(step, healing=LARGE)
    try:
        if imp["topology"] is None:
            return {**row, "job": imp["job"]["status"], "status": "fail", "why": str(imp["job"].get("error"))[:300]}
        names = [b["name"] for b in imp["topology"]["bodies"]]
        res = mesh_job(svc, imp["pid"], {"element_type": "hexahedral", "hex_method": "auto", "element_order": 2}, out / "decks" / "instances_oracle",
                       keep_project_settings=True)
        row["job"] = res["status"]
        if res["status"] != "succeeded":
            return {**row, "status": "fail", "why": res["error"]}
        s = res["summary"]
        bodies = s["per_body"]
        row.update(element_counts=s["element_counts"], nodes=s["num_nodes"], hex_fraction=(s.get("hex") or {}).get("hex_fraction"),
                   source_rung=[b.get("source_rung") for b in bodies], layers=[b.get("layers") for b in bodies], mesh_of=[b.get("mesh_of") for b in bodies])
        sets = [k for k in inp_parse.parse(res["inp"]).elsets if k.startswith("BODY_")]     # written in body order
        assert len(sets) == len(names) == 2, sets
        tips = solve_bars(res["inp"], out / "instances" / "ccx", [(sets[0], np.eye(3), np.zeros(3)), (sets[1], TURN, MOVE)])
        ref = ccx_check.cantilever_deflection({"length": BAR[0], "width": BAR[1], "height": BAR[2]}, ccx_check.STEEL, 1000.0)["total"]
        row.update(reference=ref, reference_kind="Timoshenko beam", tip=tips[0], tips=tips, ratio=tips[0] / ref, ratios=[t / ref for t in tips],
                   equal_relative=abs(tips[1] - tips[0]) / tips[0], error_percent=round(100.0 * (tips[0] / ref - 1.0), 3))
        ok = (row["hex_fraction"] == 1 and set(row["element_counts"]) == {"C3D20R"} and bodies[1].get("mesh_of") == bodies[0]["tag"]
              and all(abs(t / ref - 1.0) <= row["tolerance"] for t in tips) and row["equal_relative"] <= row["equal_tolerance"])
        row["status"] = "pass" if ok else "fail"
        print(f"instances {row['status']:5s} swept C3D20R {sum(row['element_counts'].values()):,} elements, body 2 a copy of body {bodies[1].get('mesh_of')}: "
              f"tips {tips[0]:.6f} and {tips[1]:.6f} mm against {ref:.5f} mm ({row['error_percent']:+.2f} %, gate 1.5 %), "
              f"relative difference {row['equal_relative']:.1e} (gate 1e-6)", flush=True)
        return row
    finally:
        svc.drop(imp["pid"])


def oracle_bench(argv: list[str]) -> int:
    """B-ORACLE: tip deflections of swept C3D20R meshes against theory (A06, A04, the instanced pair of bars of PR-B5)
    and against a converged C3D10 mesh of the same part (H01, PR-B3; H03 in two blocks, PR-B4) through
    tests/agentic/oracles/ccx_check.py."""
    import numpy as np

    ap = argparse.ArgumentParser(prog="bench_wave_b.py oracle")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    a.out.mkdir(parents=True, exist_ok=True)
    ccx_check, _, _, _ = oracles()
    if not ccx_check.find_ccx():
        print("B-ORACLE needs CalculiX (ccx), which is not installed")
        return 2
    geoms = {g["id"]: g for g in manifest()["geometries"]}
    svc = Service(a.out.resolve() / "data")
    rows = []
    try:
        for gid in ("A06", "A04"):
            imp = svc.import_file(CORPUS / geoms[gid]["files"]["step"]["path"])
            try:
                res = mesh_job(svc, imp["pid"], {"element_type": "hexahedral", "hex_method": "auto", "element_order": 2}, a.out / "decks" / f"{gid}_oracle")
                row: dict[str, Any] = {"id": gid, "job": res["status"], "tolerance": 0.015}
                rows.append(row)
                if res["status"] != "succeeded":
                    row.update(status="fail", why=res["error"])
                    continue
                s = res["summary"]
                row.update(element_counts=s["element_counts"], nodes=s["num_nodes"], hex_fraction=(s.get("hex") or {}).get("hex_fraction"),
                           source_rung=[b.get("source_rung") for b in s["per_body"]], layers=[b.get("layers") for b in s["per_body"]])
                if gid == "A06":
                    rep = ccx_check.run({"inp": str(res["inp"]), "fixed": {"plane": {"point": [0, 0, 0], "normal": [1, 0, 0], "tol": 1e-6}},
                                         "load": {"on": {"plane": {"point": [200, 0, 0], "normal": [1, 0, 0], "tol": 1e-6}}, "force": [0, 0, -1000]},
                                         "analytic": {"kind": "cantilever", "length": 200, "width": 20, "height": 20, "axis": 2}, "expect": {"tip_rel": 0.015}, "timeout_s": 300})
                    c = rep.extra["cantilever"]
                    row.update(reference=c["total"], reference_kind="Timoshenko beam", tip=c["tip"] if "tip" in c else c["total"] * c["ratio"], ratio=c["ratio"])
                else:
                    rep = ccx_check.run({"inp": str(res["inp"]), "fixed": {"plane": {"point": [0, 0, 0], "normal": [0, 0, 1], "tol": 1e-6}},
                                         "load": {"on": {"plane": {"point": [0, 0, 200], "normal": [0, 0, 1], "tol": 1e-6}}, "force": [1000, 0, 0]}, "timeout_s": 300})
                    disp = ccx_check.parse_dat(Path(rep.extra["workdir"]) / "job.dat")["displacements"]["ORACLE_LOAD"]
                    tip = float(np.mean([v[0] for v in disp.values()]))
                    row.update(reference=TUBE_REFERENCE, reference_kind="beam with shear, k = 0.541", tip=tip, ratio=tip / TUBE_REFERENCE)
                ok = rep.status == "pass" and row["hex_fraction"] == 1 and set(row["element_counts"]) == {"C3D20R"} and abs(row["ratio"] - 1.0) <= row["tolerance"]
                row.update(status="pass" if ok else "fail", ccx=rep.status, error_percent=round(100.0 * (row["ratio"] - 1.0), 3))
                print(f"{gid:4s} {row['status']:5s} swept C3D20R {sum(row['element_counts'].values()):,} elements: tip {row['tip']:.5f} mm against {row['reference']:.5f} mm "
                      f"({row['error_percent']:+.2f} %, gate 1.5 %)", flush=True)
            finally:
                svc.drop(imp["pid"])
        row = shaft_oracle(svc, geoms["H01"], a.out)
        rows.append(row)
        print(f"H01  {row['status']:5s} swept C3D20R {sum((row.get('element_counts') or {}).values()):,} elements: tip {row.get('tip', float('nan')):.5f} mm against {row.get('reference', float('nan')):.5f} mm "
              f"({row.get('error_percent', float('nan')):+.2f} %, gate 2 %; C3D10 reference of {row['reference_meshes'][-1]['elements'] if row['reference_meshes'] else 0:,} elements, "
              f"last refinement changed it by {100.0 * row.get('reference_change_last_step', float('nan')):+.2f} %)", flush=True)
        row = bracket_oracle(svc, geoms["H03"], a.out)
        rows.append(row)
        print(f"H03  {row['status']:5s} swept C3D20R {sum((row.get('element_counts') or {}).values()):,} elements in blocks, {row.get('ties')} ties: tip {row.get('tip', float('nan')):.5f} mm against "
              f"{row.get('reference', float('nan')):.5f} mm ({row.get('error_percent', float('nan')):+.2f} %, gate 2 %; C3D10 reference of "
              f"{row['reference_meshes'][-1]['elements'] if row['reference_meshes'] else 0:,} elements, last refinement changed it by {100.0 * row.get('reference_change_last_step', float('nan')):+.2f} %)", flush=True)
        try:
            rows.append(instances_oracle(svc, a.out.resolve()))
        except AssertionError as e:           # the PR-A3 load case asserts what it selects and that ccx ran
            rows.append({"id": "instances", "status": "fail", "why": f"load case: {e}"[:400]})
            print(f"instances fail  {rows[-1]['why']}", flush=True)
    finally:
        svc.close()
    failed = [r["id"] for r in rows if r["status"] != "pass"]
    out = {"benchmark": "wave-b B-ORACLE", "commit": commit(), "gate": {"rows": len(rows), "passed": len(rows) - len(failed), "failed": failed}, "not_built": ORACLES_NOT_BUILT, "rows": rows}
    (a.out / "bench_wave_b_oracle.json").write_text(json.dumps(out, indent=1, default=str) + "\n")
    print(f"B-ORACLE: {out['gate']['passed']} of {out['gate']['rows']} rows pass; not built yet: {', '.join(ORACLES_NOT_BUILT)}; {a.out / 'bench_wave_b_oracle.json'}")
    return 1 if failed else 0


# ---- hex in assemblies (PR-B5) ------------------------------------------------------------------------------------------
ASSEMBLY_PARTS = {"C01": None, "C04": None, "C05": None, "D06": None, "G01": LARGE}     # corpus id -> healing of the import


def assembly_row(svc: Service, path: Path, healing: dict[str, Any] | None, out: Path, classes: list[str] | None, timeout: float) -> dict[str, Any]:
    """One file: import, a quadratic hex job with default sizes, the pilot's per-body grade and the deck checks.
    classes: the manifest's sweep class per body (a corpus file), which makes the row a gated one."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import report as R

    _, _, _, inp_validate = oracles()
    row: dict[str, Any] = {"file": path.name, "import": "large assembly" if healing else "default", "gated": classes is not None}
    imp = svc.import_file(path, healing=healing, timeout=timeout)
    row.update(import_status=imp["job"]["status"], import_seconds=round(imp["seconds"], 2))
    try:
        if imp["topology"] is None:
            return {**row, "status": "fail", "why": f"import {imp['job']['status']}: {str(imp['job'].get('error'))[:300]}"}
        row["bodies"] = len(imp["topology"]["bodies"])
        res = mesh_job(svc, imp["pid"], {"element_type": "hexahedral", "hex_method": "auto", "element_order": 2}, out / "decks" / path.stem,
                       timeout=timeout, keep_project_settings=bool(healing))
        row.update(job=res["status"], mesh_seconds=round(res["seconds"], 2))
        if res["status"] != "succeeded":
            return {**row, "status": "fail", "why": res["error"]}
        s = res["summary"]
        g = R.grade_hex({"mode": "hex", "status": "succeeded", "hex": s.get("hex"), "hex_bodies": s["per_body"]})
        vd = inp_validate.validate({"inp": str(res["inp"]), "summary": s, "expect": {"order": 2}})
        failed = [c["name"] for c in vd.checks if c["status"] == "fail"]
        row.update(elements=s["num_elements"], element_counts=s["element_counts"], verdict=(s.get("gates") or {}).get("verdict"), hex=s.get("hex"),
                   instancing={k: (s.get("instancing") or {}).get(k) for k in ("enabled", "meshed_bodies", "copied_bodies")},
                   grade=g and {k: v for k, v in g.items() if k != "rows"}, per_body=g["rows"] if g else None, line=R.hex_line(g) if g else None,
                   deck_checks=len(vd.checks), deck_failed=failed, warnings=s.get("warnings", [])[:12])
        ok = g is not None and not failed and not g["swept_low"] and row["verdict"] in ("pass", "warn")
        if classes is not None and g is not None:
            # every body of a class the swept mesher sweeps today, and that no contact divides, is swept (the copies with them)
            tags = [b["tag"] for b in imp["topology"]["bodies"]]
            by_tag = {r["tag"]: r for r in g["rows"]}
            owed = [t for t, c in zip(tags, classes) if c in SWEPT_CLASSES and (by_tag[t]["grade"] not in ("swept", "tet_chosen"))
                    and by_tag[t]["reason"] not in ("wall_imprint", "wall_split", "ends_differ")]
            row["not_swept_but_sweepable"] = owed
            ok = ok and not owed
        row["status"] = "pass" if ok else "fail"
        return row
    finally:
        svc.drop(imp["pid"])


def assemblies(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="bench_wave_b.py assemblies")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--large", action="append", default=[], metavar="NAME", help="import this file (by name) in large-assembly mode, as an instanced import")
    ap.add_argument("--no-corpus", action="store_true", help="only the files given on the command line")
    ap.add_argument("--timeout", type=float, default=1800.0)
    ap.add_argument("files", nargs="*", type=Path, help="further files (pilot models): reported, not gated")
    a = ap.parse_args(argv)
    a.out.mkdir(parents=True, exist_ok=True)
    extra = [f.resolve() for f in a.files]
    geoms = {g["id"]: g for g in manifest()["geometries"]}
    svc = Service(a.out.resolve() / "data")
    rows = []
    try:
        todo: list[tuple[Path, dict[str, Any] | None, list[str] | None]] = []
        if not a.no_corpus:
            todo += [(CORPUS / geoms[gid]["files"]["step"]["path"], healing, geoms[gid]["mesh_expect"]["sweep_class"]["step"]) for gid, healing in ASSEMBLY_PARTS.items()]
        todo += [(f, LARGE if f.name in a.large else None, None) for f in extra]
        for path, healing, classes in todo:
            row = assembly_row(svc, path, healing, a.out.resolve(), classes, a.timeout)
            rows.append(row)
            print(f"{path.name:34s} {row['status']:5s} {'gated   ' if row['gated'] else 'reported'} "
                  + (f"{row['elements']:,} elements {row['element_counts']}, verdict {row['verdict']}, {row['mesh_seconds']} s: {row['line']}"
                     + (f"; deck checks failed: {', '.join(row['deck_failed'])}" if row["deck_failed"] else "") if "elements" in row else row.get("why", "")), flush=True)
    finally:
        svc.close()
    failed = [r["file"] for r in rows if r["gated"] and r["status"] != "pass"]
    out = {"benchmark": "wave-b hex in assemblies", "commit": commit(), "gate": {"rows": sum(r["gated"] for r in rows), "failed": failed},
           "reported": [r["file"] for r in rows if not r["gated"]], "rows": rows}
    (a.out / "bench_wave_b_assemblies.json").write_text(json.dumps(out, indent=1, default=str) + "\n")
    print(f"assemblies: {out['gate']['rows'] - len(failed)} of {out['gate']['rows']} gated files pass; {len(out['reported'])} reported; {a.out / 'bench_wave_b_assemblies.json'}")
    return 1 if failed else 0


BENCHMARKS = {"analyser": analyser, "hex": hex_bench, "oracle": oracle_bench, "assemblies": assemblies}


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] not in BENCHMARKS:
        print(__doc__)
        print("benchmarks:", ", ".join(sorted(BENCHMARKS)))
        return 2
    try:
        return BENCHMARKS[argv[0]](argv[1:])
    except NotBuilt as e:
        print(f"not built yet: {e}")
        return 3


if __name__ == "__main__":
    sys.exit(main())
