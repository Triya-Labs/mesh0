#!/usr/bin/env python3
"""One pilot model through the product without the browser (called by `run_pilot.py --batch`, one process per model so
a crash or a time cap never takes the other models down):

    python3 tests/agentic/pilot/batch_session.py --file x.step --id x --out <dir> [--import-budget-s 600]
            [--mesh-budget-s 600] [--set global_settings.repair=off ...]

The Python counterpart of pilot_session.ts for the benchmark of the pilot suite (Wave C, PR-C5): the mesher service in
this process (FastAPI test client, its workers as child processes, a data directory of its own under <out>/data/<id>),
the file imported with the project's default healing, then the pilot's default mesh as the workspace's Generate button
asks for it (C3D10, fineness 0.5, automatic sizes), then the deck. Every job goes through the product's job manager,
so a worker that dies is a failed job with the product's message.

Writes <out>/raw/<id>.json (the same row as pilot_session.ts, without screenshots and browser fields, `mode: "batch"`),
<out>/decks/<id>.inp and <id>.summary.json. Nothing here raises past main(): every stage records its own failure.

--set KEY=VALUE changes one mesh setting of the default job (VALUE is JSON, or a plain word; a dotted KEY goes into a
nested object): the gate run uses it to run the suite with and without the repair loop, for example `--set global_settings.repair=off`
(repair, wrap, fineness and the other mesh settings live under `global_settings`; a key without that prefix lands beside it and changes nothing).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(HERE))

DEFAULT_MESH = {"element_type": "tetrahedral", "element_order": 2, "fineness": 0.5, "size_mode": "auto", "max_size": None, "min_size": None}
GENERIC_BODY = re.compile(r"^(body|solid|volume)[ _-]?\d*$", re.I)


class RssProbe:
    """Peak resident memory of this service's gmsh worker processes (Linux /proc; VmHWM is the kernel's own
    high-water mark), sampled every 200 ms like pilot_session.ts."""

    def __init__(self, data_dir: str, module: str):
        self.data_dir, self.module, self.peak_kb = data_dir, module, 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> "RssProbe":
        self._thread.start()
        return self

    def stop(self) -> int | None:
        self._stop.set()
        self._thread.join(timeout=2)
        self._sample()
        return round(self.peak_kb / 1024) if self.peak_kb else None

    def _run(self) -> None:
        while not self._stop.wait(0.2):
            self._sample()

    def _sample(self) -> None:
        try:
            pids = [p for p in os.listdir("/proc") if p.isdigit()]
        except OSError:
            return
        for pid in pids:
            try:
                cmd = Path(f"/proc/{pid}/cmdline").read_text()
                if self.module not in cmd or self.data_dir not in cmd:
                    continue
                m = re.search(r"VmHWM:\s+(\d+) kB", Path(f"/proc/{pid}/status").read_text())
                if m:
                    self.peak_kb = max(self.peak_kb, int(m.group(1)))
            except OSError:
                pass   # exited between listing and reading


def import_metrics(topo: dict[str, Any]) -> dict[str, Any]:
    """pilot_session.ts importMetrics, field for field."""
    by_kind: dict[str, int] = {}
    for f in topo.get("small_features") or []:
        by_kind[f["kind"]] = by_kind.get(f["kind"], 0) + 1
    inter, gaps, bodies = topo.get("interfaces") or [], topo.get("gaps") or [], topo.get("bodies") or []
    return {
        "units": topo.get("units"), "source_units": topo.get("source_units"), "scale_applied": topo.get("scale_applied") or 1,
        "bbox": topo.get("bbox"), "diagonal": topo.get("diagonal"),
        "bodies": len(bodies), "faces": len(topo.get("faces") or []), "edges": len(topo.get("edges") or []), "vertices": len(topo.get("vertices") or []),
        "body_names": [b["name"] for b in bodies if b.get("name")][:50],
        "named_body_count": sum(1 for b in bodies if b.get("name") and not GENERIC_BODY.match(b["name"])),
        "ns_tags": [{"name": s["name"], "dim": s["dim"], "count": len(s["tags"])} for s in topo.get("cad_named_selections") or []],
        "small_features": {"total": len(topo.get("small_features") or []), "by_kind": by_kind},
        "interfaces": {"contact": sum(1 for i in inter if i.get("kind") == "contact"), "overlap": sum(1 for i in inter if i.get("kind") == "overlap"),
                       "tied": sum(1 for i in inter if i.get("tied"))},
        "gaps": {"count": len(gaps), "tolerance": (topo.get("healing_applied") or {}).get("gap_tolerance"),
                 "min_distance": min((g["distance"] for g in gaps), default=None)},
        "warnings": topo.get("warnings") or [],
        "volume_total": sum(b.get("volume") or 0 for b in bodies),
        "stats": topo.get("stats"), "suggested": topo.get("suggested"),
        "large_assembly": bool((topo.get("stats") or {}).get("large_assembly")), "instanced": bool((topo.get("instancing") or {}).get("enabled")),
    }


def mesh_metrics(m: dict[str, Any]) -> dict[str, Any]:
    """pilot_session.ts meshMetrics, plus what a repair or a wrap says about itself (Wave C: the summary's `repair`
    and `wrap` objects, copied as they are when the product reports them)."""
    q = {x["name"]: x for x in m.get("quality") or []}

    def lo(k: str) -> Any:
        return q[k]["min"] if k in q else None

    def hi(k: str) -> Any:
        return q[k]["max"] if k in q else None

    gates = m.get("gates") or {}
    out = {
        "mesh_id": m.get("id"), "elements": m.get("num_elements"), "nodes": m.get("num_nodes"), "dof": m.get("dof") or 3 * (m.get("num_nodes") or 0),
        "element_counts": m.get("element_counts"),
        "verdict": gates.get("verdict"), "failed_elements": gates.get("failed_elements"), "warned_elements": gates.get("warned_elements"),
        "gate_rules": [{"id": r["id"], "level": r["level"], "count": r["count"]} for r in gates.get("rules") or [] if r.get("count", 0) > 0 and r.get("level") != "info"],
        "worst": {"element_quality": lo("element_quality"), "sicn": lo("sicn"), "gamma": lo("gamma"), "jacobian": lo("jacobian"), "aspect": hi("aspect"),
                  "min_angle": lo("min_angle"), "max_angle": hi("max_angle"), "skewness": hi("skewness")},
        "below_threshold": {x["name"]: x.get("below_threshold") for x in m.get("quality") or []},
        "warnings": m.get("warnings") or [], "retries": m.get("retries") or [], "mesh_seconds": m.get("mesh_seconds"), "job_wall_seconds": m.get("wall_seconds"),
        "algorithm_3d_used": m.get("algorithm_3d_used"), "threads_used": m.get("threads_used"), "gmsh_version": m.get("gmsh_version"),
    }
    for k in ("repair", "wrap"):
        if m.get(k) is not None:
            out[k] = m[k]
    sh = m.get("shell")
    if sh is not None:   # Wave D: the shell bodies and their mass delta (decision D3 counts a shell only under 1 %)
        out["shell"] = {"mixed": sh.get("mixed"), "quad_fraction": sh.get("quad_fraction"), "ties": sh.get("ties"),
                        "bodies": [{k: b.get(k) for k in ("tag", "name", "thickness", "elements", "mass_delta_percent")} for b in sh.get("bodies") or []]}
    if m.get("connections") is not None:
        out["connections"] = {"summary": (m["connections"] or {}).get("summary")}
    return out


def parse_set(pairs: list[str]) -> list[tuple[list[str], Any]]:
    """--set a.b=VALUE -> [(["a", "b"], value)]; VALUE is JSON when it parses, else the plain word."""
    out = []
    for p in pairs:
        key, sep, raw = p.partition("=")
        if not sep or not key:
            raise ValueError(f"--set wants KEY=VALUE, got {p!r}")
        try:
            val = json.loads(raw)
        except json.JSONDecodeError:
            val = raw
        out.append((key.split("."), val))
    return out


def apply_set(settings: dict[str, Any], sets: list[tuple[list[str], Any]]) -> dict[str, Any]:
    for path, val in sets:
        d = settings
        for k in path[:-1]:
            if not isinstance(d.get(k), dict):
                d[k] = {}
            d = d[k]
        d[path[-1]] = val
    return settings


def log_lines(job: dict[str, Any] | None, levels: tuple[str, ...] = ("warning", "error")) -> list[str]:
    return [ln["text"] for ln in (job or {}).get("log") or [] if ln.get("level") in levels][-40:]


def run_mesh(svc: Any, pid: str, settings: dict[str, Any], data_dir: Path, decks: Path, mid: str, budget: float, tag: str = "") -> dict[str, Any]:
    """One mesh job with these settings through the job manager: the row's `mesh` object (status, metrics, deck)."""
    mesh: dict[str, Any] = {}
    probe = RssProbe(str(data_dir), "mesh0_mesher.worker.mesh_worker").start()
    tm = time.time()
    job = None
    try:
        r = svc.client.post(f"/api/projects/{pid}/meshes", json={"name": "pilot" + tag, "settings": settings})
        if r.status_code >= 400:
            mesh["status"], mesh["error"] = "rejected", r.text[:2000]
        else:
            job = svc.wait(r.json()["id"], budget)
            if job["status"] != "timeout":   # the job with its log (wait returns the last poll)
                job = svc.client.get(f"/api/jobs/{r.json()['id']}").json()
    except Exception as e:  # noqa: BLE001  the service itself broke: a finding of this model
        mesh["error"] = f"{type(e).__name__}: {e}"[:2000]
    mesh["peak_rss_mb"] = probe.stop()
    mesh["wall_seconds"] = round(time.time() - tm, 2)
    if job is not None:
        mesh["status"] = job["status"]
        mesh["log_warnings"] = log_lines(job)
        if job["status"] != "succeeded":
            mesh["error"] = job.get("error") or mesh.get("error")
            mesh["diagnostics"] = (job.get("result") or {}).get("diagnostics")
            mesh["retries"] = [t for t in log_lines(job, ("info", "warning")) if re.search("retr", t, re.I)]
    mesh.setdefault("status", "error")
    mesh_id = (job.get("result") or {}).get("mesh_id") if job and job["status"] == "succeeded" else None
    if mesh_id:
        summary = svc.client.get(f"/api/projects/{pid}/meshes/{mesh_id}").json()
        mesh.update(mesh_metrics(summary))
        (decks / f"{mid}{tag}.summary.json").write_text(json.dumps(summary))
        try:
            r = svc.client.get(f"/api/projects/{pid}/meshes/{mesh_id}/export/inp")
            if r.status_code >= 400:
                raise RuntimeError(f"export {r.status_code}: {r.text[:500]}")
            (decks / f"{mid}{tag}.inp").write_bytes(r.content)
            mesh["deck"] = str(decks / f"{mid}{tag}.inp")
            mesh["deck_bytes"] = len(r.content)
        except Exception as e:  # noqa: BLE001
            mesh["deck_error"] = f"{type(e).__name__}: {e}"[:2000]
    return mesh


MAX_OFFER_JOBS = 4


def accept_offers(svc: Any, pid: str, topo: dict[str, Any], settings: dict[str, Any], R: dict[str, Any], data_dir: Path, decks: Path,
                  mid: str, budget: float, flush: Any) -> None:
    """Decision D3 of the Wave D plan: a model counts when its deck comes from steps the product itself offers and one
    click accepts. After a failed default mesh the offers are taken in the order the product makes them, each on the
    settings of the job before it: "Idealise selected" when the import pre-selected fastener groups (the Connections
    panel's one click), "Mesh the thin bodies as shells" (`diagnostics.shell`, PR-D4), "Wrap and mesh"
    (`diagnostics.wrap`, PR-C4) and, on a wrapped mesh outside 1 % of the volume, "Use <size> for the next mesh"
    (`wrap.proposal`, PR-D7). The last job becomes the row's `mesh`; the default job stays as `mesh_default`, every
    job is listed in `offers`. A model whose default mesh succeeded takes no step."""
    if (R.get("mesh") or {}).get("status") == "succeeded":
        return
    steps: list[dict[str, Any]] = []
    R["offers"] = steps
    R["mesh_default"] = R["mesh"]
    cur = json.loads(json.dumps(settings))
    last = R["mesh"]
    groups = [g for g in (topo.get("fasteners") or {}).get("groups") or [] if g.get("preselected")]
    idealised = False
    for k in range(MAX_OFFER_JOBS):
        diag = last.get("diagnostics") or {}
        step = None
        if groups and not idealised:
            by_kind: dict[str, list[dict[str, Any]]] = {}
            for g in groups:
                by_kind.setdefault(g["kind"], []).append({"dim": 3, "tag": g["bolt"]})
            cur["connections"] = {**(cur.get("connections") or {}), "fasteners": [{"id": f"fst_{k2}", "name": k2, "bolts": v} for k2, v in by_kind.items()]}
            idealised, step = True, {"step": "idealise", "groups": len(groups)}
        elif (diag.get("shell") or {}).get("offered"):
            bodies = [int(t) for t in diag["shell"].get("bodies") or []]
            cur["body_methods"] = [*(cur.get("body_methods") or []), {"id": "offer_shell", "method": "shell", "bodies": [{"dim": 3, "tag": t} for t in bodies]}]
            step = {"step": "shell", "bodies": len(bodies)}
        elif (diag.get("wrap") or {}).get("offered"):
            cur["global_settings"] = {**cur["global_settings"], "wrap": True}
            step = {"step": "wrap"}
        elif last.get("status") == "succeeded" and (last.get("wrap") or {}).get("proposal") and not any(s["step"] == "wrap_size" for s in steps):
            p = last["wrap"]["proposal"]
            cur["global_settings"] = {**cur["global_settings"], "size_mode": "manual", "max_size": p["element_size"]}
            step = {"step": "wrap_size", "element_size": p["element_size"]}
        if step is None:
            break
        last = run_mesh(svc, pid, cur, data_dir, decks, mid, budget, tag=f"_offer{k + 1}")
        step.update(status=last.get("status"), error=(last.get("error") or "")[:300] or None, verdict=last.get("verdict"),
                    wrap_volume_delta_percent=(last.get("wrap") or {}).get("volume_delta_percent"))
        steps.append(step)
        R["mesh"] = {**last, "settings": "after offers: " + ", ".join(s["step"] for s in steps)}
        flush()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--file", type=Path, required=True)
    ap.add_argument("--id", default=None)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--import-budget-s", type=float, default=600)
    ap.add_argument("--mesh-budget-s", type=float, default=600)
    ap.add_argument("--set", action="append", default=[], metavar="KEY=VALUE")
    ap.add_argument("--keep-data", action="store_true", help="keep the service's data directory of this model")
    ap.add_argument("--accept-offers", action="store_true", help="after a failed default mesh, take the steps the product offers (decision D3 of the Wave D plan)")
    a = ap.parse_args(argv)
    f = a.file.resolve()
    mid = a.id or re.sub(r"\.(step|stp)$", "", f.name, flags=re.I)
    out = a.out.resolve()
    raw, decks, data_dir = out / "raw", out / "decks", out / "data" / mid
    for d in (raw, decks):
        d.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(data_dir, ignore_errors=True)
    sets = parse_set(a.set)
    R: dict[str, Any] = {"id": mid, "file": str(f), "bytes": f.stat().st_size, "mode": "batch", "notes": [],
                         "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "settings_changed": {".".join(p): v for p, v in sets}}

    def flush() -> None:
        tmp = raw / f"{mid}.json.part"
        tmp.write_text(json.dumps(R, indent=2, default=str))
        os.replace(tmp, raw / f"{mid}.json")

    flush()
    svc = None
    try:
        # the pilot reports what a beta user gets: the product's own per-part cap (an explicit MESH0_MAX_TETS_PER_PART wins)
        from bench_wave_b import Service   # the service in this process; changes the working directory to services/mesher

        t0 = time.time()
        svc = Service(data_dir)
        R["startup_seconds"] = round(time.time() - t0, 2)

        # 1. import, default healing
        ti = time.time()
        res = svc.import_file(f, timeout=a.import_budget_s)
        job = res["job"]
        imp: dict[str, Any] = {"status": job["status"], "wall_seconds": round(time.time() - ti, 2), "job_wall_seconds": job.get("wall_seconds"),
                               "error": job.get("error"), "log_warnings": log_lines(job)}
        R["import"] = imp
        topo = res["topology"]
        if topo is not None:
            imp.update(import_metrics(topo))
        flush()

        # 2. the pilot's default mesh
        if topo is not None:
            pid = res["pid"]
            settings = svc.client.get(f"/api/projects/{pid}/mesh-settings").json()
            settings["global_settings"] = {**settings["global_settings"], **DEFAULT_MESH}
            apply_set(settings, sets)
            mesh = run_mesh(svc, pid, settings, data_dir, decks, mid, a.mesh_budget_s)
            mesh["settings"] = "tetrahedral, order 2 (C3D10), fineness 0.5, automatic sizes"
            R["mesh"] = mesh
            flush()
            # 3. (--accept-offers, decision D3 of the Wave D plan) the steps the product offers, each taken with one click
            if a.accept_offers:
                accept_offers(svc, pid, topo, settings, R, data_dir, decks, mid, a.mesh_budget_s, flush)
        R["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        R["complete"] = True
    except Exception as e:  # noqa: BLE001
        R["fatal"] = f"{type(e).__name__}: {e}"[:2000]
    finally:
        flush()
        try:
            if svc is not None:
                svc.close()
        except Exception:  # noqa: BLE001
            pass
        if not a.keep_data:
            shutil.rmtree(data_dir, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
