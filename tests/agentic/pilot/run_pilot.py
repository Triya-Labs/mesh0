#!/usr/bin/env python3
"""Real-world STEP pilot: every .step/.stp file of a folder through import, default meshing (C3D10, fineness 0.5),
optional stress modes, deck validation, a CalculiX check and UI screenshots, then PILOT_REPORT.md + pilot_results.json.

    python3 tests/agentic/pilot/run_pilot.py pilot-models/mit-corpus
    python3 tests/agentic/pilot/run_pilot.py pilot-models/private --out pilot-models/results/private
    python3 tests/agentic/pilot/run_pilot.py <folder> --only knight,gt2_pulley_20t --try-hex --try-shell --try-inflation
    python3 tests/agentic/pilot/run_pilot.py <folder> --report-only      # rebuild the report from <out>/raw/*.json

Per model, one `node tests/agentic/pilot/pilot_session.ts` process (fresh FastAPI + Vite dev in server mode +
Chromium) does the import, the mesh, the deck export and the screenshots; it is killed at --cap-min (default 15) so a
huge assembly cannot stall the run, and whatever it recorded before the cap is kept. Then this script runs
tests/agentic/oracles/inp_validate.validate() on the deck and a quick ccx static check (ccx_quick below), and
report.py writes the report. Exit code 0 unless the harness itself broke (a model that fails to mesh is a finding, not
a harness error).
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))

import report  # noqa: E402  (tests/agentic/pilot/report.py)

DEFAULT_OUT = ROOT / "pilot-models" / "results"
STEP_RE = re.compile(r"\.(step|stp)$", re.I)


def slug(p: Path) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", STEP_RE.sub("", p.name)).strip("_") or "model"


def find_models(folder: Path, only: set[str]) -> list[tuple[str, Path]]:
    files = sorted(p for p in folder.rglob("*") if p.is_file() and STEP_RE.search(p.name))
    seen: dict[str, int] = {}
    out = []
    for f in files:
        s = slug(f)
        seen[s] = seen.get(s, 0) + 1
        mid = s if seen[s] == 1 else f"{s}_{seen[s]}"
        if not only or mid in only or f.name in only:
            out.append((mid, f))
    return out


def descendants(pid: int) -> list[int]:
    """Every process below pid (Linux /proc). The API, Vite and gmsh workers run in their own process groups and
    sessions, so killing the session's group alone would leave them running."""
    children: dict[int, list[int]] = {}
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            stat = Path(f"/proc/{d}/stat").read_text()
            ppid = int(stat.rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            continue
        children.setdefault(ppid, []).append(int(d))
    out, todo = [], [pid]
    while todo:
        for c in children.get(todo.pop(), []):
            out.append(c)
            todo.append(c)
    return out


def kill_tree(pid: int) -> None:
    for q in [pid, *descendants(pid)]:
        try:
            os.kill(q, signal.SIGKILL)
        except ProcessLookupError:
            pass


# ---- per-model session -------------------------------------------------------------------------------------------

def run_session(mid: str, f: Path, out: Path, a: argparse.Namespace, recipe: bool = False) -> dict:
    raw = out / "raw" / f"{mid}.json"
    raw.unlink(missing_ok=True)
    cmd = ["node", str(HERE / "pilot_session.ts"), "--file", str(f), "--id", mid, "--out", str(out),
           "--import-budget-s", str(a.import_budget_s), "--mesh-budget-s", str(a.mesh_budget_s), "--stress-budget-s", str(a.stress_budget_s)]
    cmd += [f"--try-{m}" for m in ("hex", "shell", "inflation") if getattr(a, f"try_{m}")] if not recipe else ["--recipe"]
    log = out / "logs" / f"{mid}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    capped = False
    with open(log, "w") as lf:
        p = subprocess.Popen(cmd, cwd=ROOT, stdout=lf, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            p.wait(timeout=a.cap_min * 60)
        except subprocess.TimeoutExpired:
            capped = True
            kill_tree(p.pid)
            p.wait()
    row = json.loads(raw.read_text()) if raw.exists() else {"id": mid, "file": str(f), "bytes": f.stat().st_size, "notes": []}
    row["session_seconds"] = round(time.time() - t0, 2)
    row["session_exit"] = p.returncode
    if capped:
        row["capped"] = True
        row["notes"].append(f"per-model cap of {a.cap_min} min reached; the session was killed (stages after the cap are missing)")
    elif not row.get("complete"):
        row["notes"].append(f"session ended early (exit {p.returncode}); see logs/{mid}.log")
    return row


# ---- deck checks -----------------------------------------------------------------------------------------------

def validate_deck(row: dict) -> dict | None:
    deck = (row.get("mesh") or {}).get("deck")
    if not deck or not Path(deck).exists():
        return None
    from tests.agentic.oracles import inp_validate
    summary = Path(deck).with_suffix(".summary.json")
    t0 = time.time()
    try:
        r = inp_validate.validate({"inp": deck, "summary": str(summary) if summary.exists() else None, "quality": False})
        failed = [c for c in r.checks if c["status"] == "fail"]
        return {"status": r.status, "seconds": round(time.time() - t0, 2), "checks": len(r.checks),
                "failed": [{"name": c["name"], "expected": c["expected"], "actual": c["actual"], "detail": c["detail"]} for c in failed][:12],
                "stats": r.extra.get("stats", {})}
    except Exception as e:  # the validator broke on this deck: a finding
        return {"status": "error", "seconds": round(time.time() - t0, 2), "error": f"{type(e).__name__}: {e}"[:1500]}


def ccx_quick(row: dict, out: Path, timeout_s: float, max_nodes: int) -> dict | None:
    """A fast static ccx run on the exported deck: steel on every element, the nodes in the lowest 2 % of the z extent
    held, gravity along -z. It catches what the solver refuses (negative Jacobians, unknown keywords, bad *TIE,
    unrestrained bodies as a singular matrix) and reports its warnings; it is not an accuracy check."""
    mesh = row.get("mesh") or {}
    deck = mesh.get("deck")
    if not deck or not Path(deck).exists():
        return None
    from tests.agentic.oracles.ccx_check import find_ccx, parse_frd_disp, solver_for
    from tests.agentic.oracles.common import ELEMENTS
    from tests.agentic.oracles.inp_parse import parse
    ccx = find_ccx()
    if not ccx:
        return {"status": "skip", "reason": "ccx is not installed"}
    if (mesh.get("nodes") or 0) > max_nodes:
        return {"status": "skip", "reason": f"{mesh.get('nodes')} nodes > --ccx-max-nodes {max_nodes}"}
    d = parse(deck)
    if not d.blocks or any(ELEMENTS[b.type][3] != 3 for b in d.blocks):
        return {"status": "skip", "reason": "not a solid-only deck"}
    z = d.coords[:, 2]
    zmin, dz = float(z.min()), float(z.max() - z.min())
    fixed = d.node_ids[z <= zmin + 0.02 * max(dz, 1e-12)]
    work = out / "ccx" / row["id"]
    work.mkdir(parents=True, exist_ok=True)
    rows = [", ".join(str(int(v)) for v in fixed[i:i + 16]) for i in range(0, len(fixed), 16)]
    text = Path(deck).read_text().rstrip() + "\n** ---- appended by tests/agentic/pilot/run_pilot.py (ccx_quick) ----\n"
    text += "*NSET, NSET=PILOT_FIX\n" + "\n".join(rows) + "\n"
    # the solver by deck size, the oracle's rule (Wave C decision D4 b): the direct solver's memory grows much faster
    # than the deck, and a large swept deck took 13.5 GB with it
    solver, solver_rule = solver_for(len(d.node_ids))
    static = f"*STATIC, SOLVER={solver}" if solver else "*STATIC"
    text += ("*MATERIAL, NAME=PILOT_STEEL\n*ELASTIC\n210000., 0.3\n*DENSITY\n7.85e-9\n"
             "*SOLID SECTION, ELSET=EALL, MATERIAL=PILOT_STEEL\n*BOUNDARY\nPILOT_FIX, 1, 3, 0.\n"
             f"*STEP\n{static}\n*DLOAD\nEALL, GRAV, 9810., 0., 0., -1.\n*NODE FILE\nU\n*END STEP\n")
    (work / "job.inp").write_text(text)
    env = {**os.environ, "OMP_NUM_THREADS": "2", "CCX_NPROC_EQUATION_SOLVER": "2"}
    t0 = time.time()
    try:
        p = subprocess.run([ccx, "-i", "job"], cwd=work, capture_output=True, text=True, timeout=timeout_s, env=env)
    except subprocess.TimeoutExpired:
        return {"status": "timeout", "seconds": round(time.time() - t0, 2), "reason": f"ccx did not finish in {timeout_s:.0f} s", "fixed_nodes": int(len(fixed)),
                "solver": solver or "default", "solver_rule": solver_rule}
    log = p.stdout + p.stderr
    (work / "ccx.log").write_text(log)
    errors = sorted({ln.strip() for ln in log.splitlines() if "*ERROR" in ln})
    warnings = sorted({ln.strip() for ln in log.splitlines() if "*WARNING" in ln})
    low = log.lower()
    findings = []
    if "negative jacobian" in low or "nonpositive jacobian" in low:
        findings.append("negative Jacobian")
    if "zero pivot" in low or "singular" in low or "rigid body" in low:
        findings.append("singular stiffness (unrestrained body?)")
    umax = None
    if p.returncode == 0 and not errors:
        U = parse_frd_disp(work / "job.frd")
        if U:
            umax = max(math.sqrt(sum(c * c for c in v)) for v in U.values())
            if not math.isfinite(umax):
                findings.append("non-finite displacement")
    status = "fail" if (p.returncode or errors or findings) else ("warn" if warnings else "pass")
    return {"status": status, "seconds": round(time.time() - t0, 2), "exit": p.returncode, "errors": errors[:8], "warnings": warnings[:8],
            "findings": findings, "max_displacement": umax, "fixed_nodes": int(len(fixed)), "workdir": str(work.relative_to(out)),
            "solver": solver or "default", "solver_rule": solver_rule}


# ---- main --------------------------------------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("folder", type=Path)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--only", default="", help="comma-separated model ids (file stem) or file names")
    ap.add_argument("--try-hex", action="store_true")
    ap.add_argument("--try-shell", action="store_true")
    ap.add_argument("--try-inflation", action="store_true")
    ap.add_argument("--cap-min", type=float, default=15.0, help="wall-time cap per model (minutes)")
    ap.add_argument("--import-budget-s", type=int, default=600)
    ap.add_argument("--mesh-budget-s", type=int, default=600)
    ap.add_argument("--stress-budget-s", type=int, default=300)
    ap.add_argument("--ccx-timeout-s", type=float, default=300.0)
    ap.add_argument("--ccx-max-nodes", type=int, default=400_000)
    ap.add_argument("--recipe", default="", help="comma-separated model ids that get a second row '<id>_recipe': the same model with the automatic "
                    "preparation recipe applied after import (text / logo defeature step, then the virtual-topology suggestion accepted)")
    ap.add_argument("--title", default="")
    ap.add_argument("--report-only", action="store_true", help="rebuild the report from <out>/pilot_results.json")
    a = ap.parse_args(argv)
    out = a.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    folder = a.folder.resolve()
    if a.report_only:
        data = json.loads((out / "pilot_results.json").read_text())
        report.write(out, data)
        print(f"wrote {out / 'PILOT_REPORT.md'}")
        return 0
    only = {s.strip() for s in a.only.split(",") if s.strip()}
    models = find_models(folder, only)
    if not models:
        print(f"no .step/.stp files in {folder}" + (f" matching {sorted(only)}" if only else ""), file=sys.stderr)
        return 2
    sources = folder / "SOURCES.md"
    recipe = {s.strip() for s in a.recipe.split(",") if s.strip()}
    jobs = [(mid, f, False) for mid, f in models]
    for mid, f in models:   # the recipe row right after the model's default row
        if mid in recipe or f.name in recipe:
            jobs.insert(jobs.index((mid, f, False)) + 1, (f"{mid}_recipe", f, True))
    rows = []
    t0 = time.time()
    for k, (mid, f, with_recipe) in enumerate(jobs, 1):
        print(f"[{k}/{len(jobs)}] {mid} ({f.stat().st_size / 1e6:.2f} MB)", flush=True)
        row = run_session(mid, f, out, a, with_recipe)
        row["inp_validate"] = validate_deck(row)
        row["ccx"] = ccx_quick(row, out, a.ccx_timeout_s, a.ccx_max_nodes)
        rows.append(row)
        m = row.get("mesh") or {}
        print(f"    import {(row.get('import') or {}).get('status', '-')}, mesh {m.get('status', '-')}, verdict {m.get('verdict', '-')}, "
              f"elements {m.get('elements', '-')}, inp {(row['inp_validate'] or {}).get('status', '-')}, ccx {(row['ccx'] or {}).get('status', '-')}, "
              f"{row['session_seconds']:.0f} s", flush=True)
    data = {
        "title": a.title or f"Pilot: {folder.name}",
        "folder": str(folder.relative_to(ROOT)) if folder.is_relative_to(ROOT) else folder.name,
        "sources_md": sources.read_text() if sources.exists() else None,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "options": {k: getattr(a, k) for k in ("try_hex", "try_shell", "try_inflation", "cap_min", "ccx_max_nodes")},
        "git": subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip() or None,
        "total_seconds": round(time.time() - t0, 1),
        "models": rows,
    }
    (out / "pilot_results.json").write_text(json.dumps(data, indent=2, default=str))
    report.write(out, data)
    print(f"wrote {out / 'PILOT_REPORT.md'} and pilot_results.json ({len(rows)} models, {data['total_seconds']:.0f} s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
