#!/usr/bin/env python3
"""Wave B benchmarks (docs/qa-audit/WAVE_B_PLAN.md section 6), one sub-command per benchmark.

    python3 tests/agentic/pilot/bench_wave_b.py analyser --out <dir>
    python3 tests/agentic/pilot/bench_wave_b.py analyser --out <dir> pilot-models/mit-corpus/krc_actuator.step
    python3 tests/agentic/pilot/bench_wave_b.py hex --out <dir>          # B-HEX: arrives with the swept mesher (PR-B2)
    python3 tests/agentic/pilot/bench_wave_b.py oracle --out <dir>       # B-ORACLE: arrives with PR-B2 and PR-B4

Every job goes through the product's job manager (the FastAPI application in this process, its workers in child
processes, a data directory of its own under --out), never through a raw worker: a crash of a worker is then a failed
job with the product's message, not a lost benchmark (open item A6-8 of WAVE_A_RESULTS.md).

`analyser` (PR-B1), the "analyser" row of the B-HEX gate: every corpus file that declares `mesh_expect.sweep_class` is
imported with default settings and the sweep classes of the report are compared with the manifest, body by body.
Gated: the classes. Reported: the time of the import and of the analysis, the reason of every body that is not
sweepable. Further files (pilot models) given on the command line are reported, not gated: there is no truth for them.
"""
from __future__ import annotations

import argparse
import collections
import json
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

    def import_file(self, path: Path, timeout: float = 600.0) -> dict[str, Any]:
        """A project with this file imported with default settings: {pid, job, seconds, topology or None}."""
        pid = self.client.post("/api/projects", json={"name": f"bench {path.name}"}).json()["id"]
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


# ---- B-HEX and B-ORACLE: the protocol is fixed here, the runs arrive with the mesher ----------------------------------------
def hex_bench(argv: list[str]) -> int:
    """B-HEX: `element_type: hexahedral`, `hex_method: auto`, quadratic and linear, 5 normal runs and 1 deterministic
    run per part of HEX_PARTS (as imported) and HEX_PARTS_AFTER_RECIPE (after their Wave A recipe), every job through
    Service. Gates: plan section 6. PR-B2 adds the runs for the one-to-one parts; B3 and B4 the rest."""
    raise NotBuilt("B-HEX needs the swept hex mesher, which arrives with PR-B2 (one-to-one), PR-B3 (stacked, revolve) and PR-B4 (blocks). "
                   f"Parts fixed by the plan: {', '.join(HEX_PARTS)}; after their Wave A recipe: {', '.join(HEX_PARTS_AFTER_RECIPE)}.")


def oracle_bench(argv: list[str]) -> int:
    """B-ORACLE: tip deflections of swept C3D20R meshes against theory (A06, A04) and against a converged C3D10 mesh
    (H01, H03), through tests/agentic/oracles/ccx_check.py."""
    raise NotBuilt("B-ORACLE needs the swept hex mesher (PR-B2 for A06 and A04, PR-B3 for H01, PR-B4 for H03).")


BENCHMARKS = {"analyser": analyser, "hex": hex_bench, "oracle": oracle_bench}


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
