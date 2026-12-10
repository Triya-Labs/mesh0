#!/usr/bin/env python3
"""Real-world STEP pilot: every .step/.stp file of a folder through import, default meshing (C3D10, fineness 0.5),
optional stress modes, deck validation, a CalculiX check and UI screenshots, then PILOT_REPORT.md + pilot_results.json.

    python3 tests/agentic/pilot/run_pilot.py pilot-models/mit-corpus
    python3 tests/agentic/pilot/run_pilot.py pilot-models/private --out pilot-models/results/private
    python3 tests/agentic/pilot/run_pilot.py <folder> --only knight,gt2_pulley_20t --try-hex --try-shell --try-inflation
    python3 tests/agentic/pilot/run_pilot.py <folder> --report-only      # rebuild the reports from <out>/pilot_results.json
    python3 tests/agentic/pilot/run_pilot.py --suite                     # the benchmark of the fixed pilot suite (62 models)
    python3 tests/agentic/pilot/run_pilot.py <folder> --batch --resume   # any folder without the browser, picking up a stopped run

Per model, one `node tests/agentic/pilot/pilot_session.ts` process (fresh FastAPI + Vite dev in server mode +
Chromium) does the import, the mesh, the deck export and the screenshots; it is killed at --cap-min (default 15) so a
huge assembly cannot stall the run, and whatever it recorded before the cap is kept. Then this script runs
tests/agentic/oracles/inp_validate.validate() on the deck and a quick ccx static check (ccx_quick below), and
report.py writes the report. Exit code 0 unless the harness itself broke (a model that fails to mesh is a finding, not
a harness error).

--batch (Wave C, PR-C5): no browser and no screenshots. One `python3 batch_session.py` process per model runs the same
import, default mesh and deck export through the product's job manager; the deck checks are the same. Made for the
benchmark of the pilot suite: `--suite` fetches the fixed suite (fetch_pilot_corpus.py: licence and sha256 checks),
runs it in batch mode with --resume and writes PILOT_BENCHMARK.md and pilot_benchmark.json (import %, PASS / WARN /
FAIL %, deck valid %, solve %, runtime, per category; gate C-PILOT of WAVE_C_PLAN.md section 6).

--resume: every finished model leaves <out>/rows/<id>.json. A later run with --resume takes a row as it is when it
was made from the same file (sha256), at the same commit, with the same options; a model whose run was killed has no
finished row and is run again. Without --resume every model is run again.

Solver of the quick check. A deck of tetrahedra only (decision D5 a of the Wave D plan): CalculiX's direct solver
first while its estimated memory (direct_memory_gb: from the nodes and how solid the part is) is under 12 GB, its
iterative solver (ITERATIVE CHOLESKY) first otherwise. Any other deck (decision D4 b of the Wave C plan): the direct solver up to 150,000 nodes, the iterative one
above. When the first solver gives no answer in its time limit the other one gets one run; the row names the solver
that answered, the rule that chose the first one and every attempt. `--ccx-iterative-above N` puts every deck under
the node rule with N.
"""
from __future__ import annotations

import argparse
import hashlib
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
SUITE_DIR = ROOT / "pilot-models" / "pilot-corpus"       # fetch_pilot_corpus.py
SUITE_OUT = ROOT / "pilot-models" / "results" / "suite"
SUITE_BASELINE = ROOT / "docs" / "qa-audit" / "raw" / "pilot_baseline.json"
ITERATIVE_ABOVE_NODES = 150_000   # decision D4 (b): the iterative solver above this many nodes, the direct one below
DIRECT_MEMORY_LIMIT_GB = 12       # decision D5 (a): a deck of tetrahedra takes the direct solver first under this estimate
TET_TYPES = frozenset({"C3D4", "C3D10"})
DIRECT_MEMORY_FIT = (1.25, 1.14, 0.77)   # direct_memory_gb: GB at 100,000 nodes, exponent of the nodes, exponent of the bulk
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
    if a.batch:
        cmd = [sys.executable, str(HERE / "batch_session.py"), "--file", str(f), "--id", mid, "--out", str(out),
               "--import-budget-s", str(a.import_budget_s), "--mesh-budget-s", str(a.mesh_budget_s)]
        for kv in a.set:
            cmd += ["--set", kv]
        if a.accept_offers:
            cmd.append("--accept-offers")
    else:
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


def direct_memory_gb(nodes: int, tetrahedra: float) -> float:
    """Estimated peak memory (GB) of CalculiX's direct solver (SPOOLES, two threads) on a deck of `tetrahedra`
    quadratic tetrahedra with `nodes` nodes: a * (nodes / 100,000) ** p * bulk ** q, with (a, p, q) =
    DIRECT_MEMORY_FIT and bulk = tetrahedra / (nodes - 1.36 * tetrahedra), about the tetrahedra per triangle of the
    skin (a mesh of C3D10 has about 1.36 nodes per element inside and one more per skin triangle).

    Size alone does not say it: a thin-walled part of 145,797 nodes took 3.2 GB and a solid pulley of 150,006 took
    11.4 GB. Fitted to the peak resident memory of 13 decks of the pilot suite (65,866 to 275,400 nodes, 2.9 to
    12.4 GB, 4 vCPU; docs/DECISIONS.md): the estimate is 0.93 to 1.32 times what was measured. Near the limit it can
    be wrong either way; the other solver then gets its run (solver_plan)."""
    a, p, q = DIRECT_MEMORY_FIT
    nodes, tetrahedra = max(float(nodes), 1.0), max(float(tetrahedra), 1.0)
    skin = max(nodes - 1.36 * tetrahedra, 0.04 * nodes)
    return a * (nodes / 1e5) ** p * (tetrahedra / skin) ** q


def tets_of(counts: dict[str, int] | None) -> float | None:
    """For a deck whose elements are all tetrahedra (C3D4, C3D10; `counts`: elements per type), their number as
    quadratic tetrahedra, else None: the decks decision D5 (a) speaks of. Eight C3D4 count as one C3D10 (a C3D10 cut
    into eight has the same nodes)."""
    counts = {k: int(v) for k, v in (counts or {}).items() if int(v) > 0}
    if not counts or not set(counts) <= TET_TYPES:
        return None
    return counts.get("C3D10", 0) + counts.get("C3D4", 0) / 8.0


def solver_for(nodes: int, iterative_above: int | None = ITERATIVE_ABOVE_NODES, tetrahedra: float | None = None,
               memory_limit_gb: float = DIRECT_MEMORY_LIMIT_GB) -> str | None:
    """The first equation solver of the quick check: None = CalculiX's default direct solver, or ITERATIVE CHOLESKY.

    `tetrahedra` given (a deck of tetrahedra only, tets_of; Wave D decision D5 a): the direct solver while
    direct_memory_gb is under `memory_limit_gb`, the iterative one otherwise. Any other deck (Wave C decision D4 b):
    the iterative solver above `iterative_above` nodes (the direct solver needs minutes and gigabytes there)."""
    if tetrahedra is not None:
        return None if direct_memory_gb(nodes, tetrahedra) < memory_limit_gb else "ITERATIVE CHOLESKY"
    return "ITERATIVE CHOLESKY" if nodes > (ITERATIVE_ABOVE_NODES if iterative_above is None else iterative_above) else None


def solver_rule(nodes: int, iterative_above: int | None = ITERATIVE_ABOVE_NODES, tetrahedra: float | None = None,
                memory_limit_gb: float = DIRECT_MEMORY_LIMIT_GB) -> str:
    """Why solver_for chose as it did, for the row."""
    if tetrahedra is not None:
        est = direct_memory_gb(nodes, tetrahedra)
        return (f"tetrahedra only, {nodes:,} nodes: the direct solver is estimated at {est:.1f} GB, "
                + (f"under {memory_limit_gb:g} GB, so it runs first" if est < memory_limit_gb else f"not under {memory_limit_gb:g} GB, so the iterative solver runs first"))
    above = ITERATIVE_ABOVE_NODES if iterative_above is None else iterative_above
    return f"{nodes:,} nodes: the {'iterative' if nodes > above else 'direct'} solver runs first ({'above' if nodes > above else 'up to'} {above:,} nodes)"


def solver_plan(nodes: int, iterative_above: int | None = ITERATIVE_ABOVE_NODES, tetrahedra: float | None = None,
                memory_limit_gb: float = DIRECT_MEMORY_LIMIT_GB) -> list[str | None]:
    """The solvers of the quick check, in order: the one solver_for names, then the other.

    The second runs only when the first gives no answer (no_answer below). Measured on the pilot suite: by size alone
    (PR-C5, decision D4 b) the iterative solver ran first above 150,000 nodes and answered 0 of 10 decks of tetrahedra
    of 173,000 to 276,000 nodes in 300 s, where the direct one answered 9 in 58 to 271 s (Wave C gate run); it does not
    finish on a mesh with slivers (SO-ARM base: 155,504 nodes, worst SICN 0.000003) that the direct solver solves in
    26 s. So a deck of tetrahedra takes the direct solver first while it fits in memory (decision D5 a).
    "CalculiX solves the deck" is true when either solver does, and the row names which."""
    first = solver_for(nodes, iterative_above, tetrahedra, memory_limit_gb)
    return [first, None if first else "ITERATIVE CHOLESKY"]


def no_answer(attempt: dict) -> bool:
    """An attempt that says nothing about the deck: the time limit, or the equation solver ending on its own (a
    signal, out of memory, an abort inside SPOOLES) without one `*ERROR` of CalculiX. A `*ERROR` is an answer."""
    return attempt["status"] == "timeout" or (attempt.get("exit") not in (0, None) and not attempt.get("errors"))


DIRECT_FALLBACK_MEMORY_GB = DIRECT_MEMORY_LIMIT_GB   # address-space limit of a direct solve of a deck of tetrahedra, and of
#                                                     the direct solver as the second try on any other deck


def _ccx_attempt(ccx: str, work: Path, text: str, solver: str | None, timeout_s: float, memory_gb: float | None) -> dict:
    """One ccx run of the quick check's deck with one solver: {solver, status, seconds, exit, log}."""
    step = "*STEP\n*STATIC" + (f", SOLVER={solver}" if solver else "") + "\n*DLOAD\nEALL, GRAV, 9810., 0., 0., -1.\n*NODE FILE\nU\n*END STEP\n"
    (work / "job.inp").write_text(text + step)
    for stale in ("job.frd", "job.dat"):
        (work / stale).unlink(missing_ok=True)
    env = {**os.environ, "OMP_NUM_THREADS": "2", "CCX_NPROC_EQUATION_SOLVER": "2"}

    def limit() -> None:   # in the child, before ccx starts
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (int(memory_gb * 2 ** 30),) * 2)

    name = solver or "direct"
    t0 = time.time()
    try:
        p = subprocess.run([ccx, "-i", "job"], cwd=work, capture_output=True, text=True, timeout=timeout_s, env=env, preexec_fn=limit if memory_gb else None)
    except subprocess.TimeoutExpired:
        return {"solver": name, "status": "timeout", "seconds": round(time.time() - t0, 2), "exit": None, "log": ""}
    return {"solver": name, "status": "ran", "seconds": round(time.time() - t0, 2), "exit": p.returncode, "log": p.stdout + p.stderr}


def ccx_quick(row: dict, out: Path, timeout_s: float, max_nodes: int, iterative_above: int | None = None) -> dict | None:
    """A fast static ccx run on the exported deck: steel on every element, the nodes in the lowest 2 % of the z extent
    held, gravity along -z. It catches what the solver refuses (negative Jacobians, unknown keywords, bad *TIE,
    unrestrained bodies as a singular matrix) and reports its warnings; it is not an accuracy check.

    The solver (solver_plan): a deck of tetrahedra only takes the direct solver first while its estimated memory is
    under 12 GB and the iterative one otherwise (Wave D decision D5 a); any other deck takes the direct solver up to
    150,000 nodes and the iterative one above (Wave C decision D4 b). A given `iterative_above` puts every deck under
    the node rule with that number. When the first solver gives no answer in `timeout_s`, the other gets one run of
    the same length. The result names the solver that answered, the rule and every attempt. The iterative solver does
    not stop at a singular matrix, so with it a displacement larger than ten model diagonals is reported as a
    finding."""
    mesh = row.get("mesh") or {}
    deck = mesh.get("deck")
    if not deck or not Path(deck).exists():
        return None
    from tests.agentic.oracles.ccx_check import find_ccx, parse_frd_disp
    from tests.agentic.oracles.common import ELEMENTS
    from tests.agentic.oracles.inp_parse import parse
    ccx = find_ccx()
    if not ccx:
        return {"status": "skip", "reason": "ccx is not installed"}
    if (mesh.get("nodes") or 0) > max_nodes:
        return {"status": "skip", "reason": f"{mesh.get('nodes')} nodes > --ccx-max-nodes {max_nodes}"}
    d = parse(deck)
    dims = [ELEMENTS[b.type][3] for b in d.blocks]
    shells = any(x == 2 for x in dims) and "*SHELL SECTION" in Path(deck).read_text().upper()
    if not d.blocks or any(x != 3 and not (x == 2 and shells) for x in dims):
        return {"status": "skip", "reason": "not a solid-only deck" if not shells else "not a solid, shell or mixed deck"}
    nodes = len(d.node_ids)
    diagonal = float(math.dist(d.coords.min(axis=0), d.coords.max(axis=0)))
    z = d.coords[:, 2]
    zmin, dz = float(z.min()), float(z.max() - z.min())
    low = z <= zmin + 0.02 * max(dz, 1e-12)
    fixed = d.node_ids[low]
    work = out / "ccx" / row["id"]
    work.mkdir(parents=True, exist_ok=True)

    def id_rows(ids) -> str:
        return "\n".join(", ".join(str(int(v)) for v in ids[i:i + 16]) for i in range(0, len(ids), 16))

    text = Path(deck).read_text().rstrip() + "\n** ---- appended by tests/agentic/pilot/run_pilot.py (ccx_quick) ----\n"
    text += "*NSET, NSET=PILOT_FIX\n" + id_rows(fixed) + "\n"
    if not shells:
        text += ("*MATERIAL, NAME=PILOT_STEEL\n*ELASTIC\n210000., 0.3\n*DENSITY\n7.85e-9\n"
                 "*SOLID SECTION, ELSET=EALL, MATERIAL=PILOT_STEEL\n*BOUNDARY\nPILOT_FIX, 1, 3, 0.\n")
    else:
        # a shell or mixed deck (Wave D PR-D3, PR-D4): its shell sections name a material the deck does not define;
        # the solids get steel through a set of their own, and the held shell nodes their rotations too
        import re

        import numpy as np

        names = sorted({m.group(1).upper() for m in re.finditer(r"^\*SHELL SECTION[^\n]*MATERIAL=([^,\s]+)", text, re.I | re.M)})
        solid_ids = np.concatenate([b.ids for b, x in zip(d.blocks, dims) if x == 3]) if any(x == 3 for x in dims) else []
        index = {int(v): i for i, v in enumerate(d.node_ids)}
        on_shell = np.zeros(nodes, dtype=bool)
        for b, x in zip(d.blocks, dims):
            if x == 2:
                on_shell[[index[int(v)] for v in np.unique(b.conn)]] = True
        held_rot = d.node_ids[low & on_shell]
        for name in ["PILOT_STEEL"] + [n for n in names if n != "PILOT_STEEL"]:
            text += f"*MATERIAL, NAME={name}\n*ELASTIC\n210000., 0.3\n*DENSITY\n7.85e-9\n"
        if len(solid_ids):
            text += "*ELSET, ELSET=PILOT_SOLID\n" + id_rows(np.sort(solid_ids)) + "\n*SOLID SECTION, ELSET=PILOT_SOLID, MATERIAL=PILOT_STEEL\n"
        text += "*BOUNDARY\nPILOT_FIX, 1, 3, 0.\n"
        if len(held_rot):
            text = text.replace("*BOUNDARY\nPILOT_FIX, 1, 3, 0.\n", "*NSET, NSET=PILOT_FIX_ROT\n" + id_rows(held_rot) + "\n*BOUNDARY\nPILOT_FIX, 1, 3, 0.\nPILOT_FIX_ROT, 4, 6, 0.\n")
    t0 = time.time()
    attempts: list[dict] = []
    counts: dict[str, int] = {}
    for b in d.blocks:
        counts[b.type.upper()] = counts.get(b.type.upper(), 0) + len(b.conn)
    tets = tets_of(counts) if iterative_above is None else None
    above = ITERATIVE_ABOVE_NODES if iterative_above is None else iterative_above
    rule = solver_rule(nodes, iterative_above, tets)
    for solver in solver_plan(nodes, iterative_above, tets):
        held = solver is None and (tets is not None or nodes > above)      # the estimate can be wrong: the direct solver is held to 12 GB
        att = _ccx_attempt(ccx, work, text, solver, timeout_s, DIRECT_FALLBACK_MEMORY_GB if held else None)
        log = att.pop("log")
        att["errors"] = sorted({ln.strip() for ln in log.splitlines() if "*ERROR" in ln})
        attempts.append(att)
        if not no_answer(att):
            break
    tried = [{k: a[k] for k in ("solver", "status", "seconds", "exit")} for a in attempts]
    att = attempts[-1]
    base = {"seconds": round(time.time() - t0, 2), "fixed_nodes": int(len(fixed)), "solver": att["solver"], "solver_rule": rule, "attempts": tried}
    if att["status"] == "timeout":
        return {"status": "timeout", **base, "reason": f"ccx did not finish in {timeout_s:.0f} s with " + " or ".join(f"the {a['solver']} solver" for a in tried)}
    (work / "ccx.log").write_text(log)
    errors = att["errors"]
    warnings = sorted({ln.strip() for ln in log.splitlines() if "*WARNING" in ln})
    low = log.lower()
    findings = []
    if "negative jacobian" in low or "nonpositive jacobian" in low:
        findings.append("negative Jacobian")
    if "zero pivot" in low or "singular" in low or "rigid body" in low:
        findings.append("singular stiffness (unrestrained body?)")
    if no_answer(att):
        findings.append(f"the solver ended with exit code {att['exit']} and no CalculiX error (out of memory or an abort in the equation solver)")
    umax = None
    if att["exit"] == 0 and not errors:
        U = parse_frd_disp(work / "job.frd")
        if U:
            umax = max(math.sqrt(sum(c * c for c in v)) for v in U.values())
            if not math.isfinite(umax):
                findings.append("non-finite displacement")
            elif att["solver"] != "direct" and umax > 10 * diagonal:
                findings.append(f"displacement {umax:.3g} on a model of diagonal {diagonal:.3g} (unrestrained body?)")
    status = "fail" if (att["exit"] or errors or findings) else ("warn" if warnings else "pass")
    return {"status": status, **base, "exit": att["exit"], "errors": errors[:8], "warnings": warnings[:8],
            "findings": findings, "max_displacement": umax, "workdir": str(work.relative_to(out))}


# ---- resume ------------------------------------------------------------------------------------------------------

def git_commit() -> str | None:
    return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip() or None


def file_sha256(f: Path) -> str:
    h = hashlib.sha256()
    with open(f, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def row_key(f: Path, a: argparse.Namespace, recipe: bool, commit: str | None) -> dict:
    """What a finished row was made from: a row is taken over by --resume only when all of this is the same."""
    opts = {k: getattr(a, k) for k in ("batch", "try_hex", "try_shell", "try_inflation", "import_budget_s", "mesh_budget_s", "ccx_timeout_s", "ccx_max_nodes", "ccx_iterative_above", "cap_min", "accept_offers")}
    return {"sha256": file_sha256(f), "commit": commit, "recipe": recipe, "set": sorted(a.set), "options": opts}


def load_row(out: Path, mid: str, key: dict) -> dict | None:
    """The finished row of an earlier run, or None (no row, a row cut short, or a row made from something else)."""
    p = out / "rows" / f"{mid}.json"
    try:
        row = json.loads(p.read_text())
    except (OSError, json.JSONDecodeError):
        return None
    return row if row.get("row_finished") and row.get("row_key") == key else None


def save_row(out: Path, row: dict) -> None:
    d = out / "rows"
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / f"{row['id']}.json.part"
    tmp.write_text(json.dumps(row, indent=1, default=str))
    os.replace(tmp, d / f"{row['id']}.json")   # a killed run never leaves half a row


def suite_table(folder: Path) -> dict[str, dict]:
    """<folder>/suite.json (fetch_pilot_corpus.py): category, licence and source per model id; {} for any other folder."""
    try:
        return {m["id"]: m for m in json.loads((folder / "suite.json").read_text())["models"]}
    except (OSError, json.JSONDecodeError, KeyError):
        return {}


def run_model(mid: str, f: Path, out: Path, a: argparse.Namespace, with_recipe: bool, key: dict) -> dict:
    """One model: the session, the deck checks, the finished row on disk."""
    row = run_session(mid, f, out, a, with_recipe)
    row["inp_validate"] = validate_deck(row)
    row["ccx"] = ccx_quick(row, out, a.ccx_timeout_s, a.ccx_max_nodes, a.ccx_iterative_above)
    row["row_key"], row["row_finished"] = key, True
    save_row(out, row)
    return row


# ---- main --------------------------------------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("folder", type=Path, nargs="?")
    ap.add_argument("--out", type=Path, default=None, help="default: pilot-models/results (pilot-models/results/suite with --suite)")
    ap.add_argument("--only", default="", help="comma-separated model ids (file stem) or file names")
    ap.add_argument("--suite", action="store_true", help="the benchmark of the fixed pilot suite: fetch what is missing into pilot-models/pilot-corpus, "
                    "then --batch --resume on it, compared with docs/qa-audit/raw/pilot_baseline.json")
    ap.add_argument("--batch", action="store_true", help="no browser and no screenshots: import, default mesh and deck through the job manager (batch_session.py)")
    ap.add_argument("--resume", action="store_true", help="take over the finished rows of an earlier run into the same --out (same file, commit and options)")
    ap.add_argument("--set", action="append", default=[], metavar="KEY=VALUE", help="batch mode: change one mesh setting of the default job, e.g. global_settings.repair=off")
    ap.add_argument("--baseline", type=Path, default=None, help="a pilot_benchmark.json to compare with (the 'rescued' column)")
    ap.add_argument("--no-fetch", action="store_true", help="with --suite: do not fetch, run what is in the folder")
    ap.add_argument("--gate", action="store_true", help="batch mode: exit 1 when gate C-PILOT does not pass (the default is to report it)")
    ap.add_argument("--accept-offers", action="store_true", help="batch mode: after a failed default mesh take the steps the product offers, one click each "
                    "(fastener idealisation, shells for thin bodies, the wrap and its proposed size; decision D3 of the Wave D plan)")
    ap.add_argument("--try-hex", action="store_true")
    ap.add_argument("--try-shell", action="store_true")
    ap.add_argument("--try-inflation", action="store_true")
    ap.add_argument("--cap-min", type=float, default=15.0, help="wall-time cap per model (minutes)")
    ap.add_argument("--import-budget-s", type=int, default=600)
    ap.add_argument("--mesh-budget-s", type=int, default=600)
    ap.add_argument("--stress-budget-s", type=int, default=300)
    ap.add_argument("--ccx-timeout-s", type=float, default=300.0)
    ap.add_argument("--ccx-max-nodes", type=int, default=400_000)
    ap.add_argument("--ccx-iterative-above", type=int, default=None,
                    help="nodes above which the quick check takes CalculiX's iterative solver first, for every deck (default: decks of tetrahedra "
                         f"by the direct solver's estimated memory, under {DIRECT_MEMORY_LIMIT_GB} GB direct first; other decks above {ITERATIVE_ABOVE_NODES:,} nodes)")
    ap.add_argument("--recipe", default="", help="comma-separated model ids that get a second row '<id>_recipe': the same model with the automatic "
                    "preparation recipe applied after import (text / logo defeature step, then the virtual-topology suggestion accepted)")
    ap.add_argument("--title", default="")
    ap.add_argument("--report-only", action="store_true", help="rebuild the reports from <out>/pilot_results.json")
    a = ap.parse_args(argv)
    if a.suite:
        a.folder = a.folder or SUITE_DIR
        a.batch = a.resume = True
        a.baseline = a.baseline or (SUITE_BASELINE if SUITE_BASELINE.exists() else None)
    if a.folder is None:
        ap.error("a folder of STEP files, or --suite")
    if a.batch and (a.try_hex or a.try_shell or a.try_inflation or a.recipe):
        ap.error("--batch runs the default mesh only (no --try-* and no --recipe: those need the browser session)")
    if a.set and not a.batch:
        ap.error("--set needs --batch")
    out = (a.out or (SUITE_OUT if a.suite else DEFAULT_OUT)).resolve()
    out.mkdir(parents=True, exist_ok=True)
    folder = a.folder.resolve()
    baseline = json.loads(a.baseline.read_text()) if a.baseline else None
    if a.report_only:
        data = json.loads((out / "pilot_results.json").read_text())
        report.write(out, data)
        print(f"wrote {out / 'PILOT_REPORT.md'}")
        if data.get("mode") == "batch":
            report.write_benchmark(out, data, baseline)
            print(f"wrote {out / 'PILOT_BENCHMARK.md'} and pilot_benchmark.json")
        return 0
    only = {s.strip() for s in a.only.split(",") if s.strip()}
    if a.suite and not a.no_fetch:
        cmd = [sys.executable, "-I", str(HERE / "fetch_pilot_corpus.py"), "--out", str(folder)]   # the whole suite: suite.json and SOURCES.md stay whole
        code = subprocess.run(cmd, cwd=ROOT).returncode
        if code:
            print("fetch_pilot_corpus.py skipped a file (see above): the benchmark is not run on an incomplete suite", file=sys.stderr)
            return 2
    models = find_models(folder, only)
    if not models:
        print(f"no .step/.stp files in {folder}" + (f" matching {sorted(only)}" if only else ""), file=sys.stderr)
        return 2
    suite = suite_table(folder)
    if suite:   # the suite's own order (the first pilot's 8 models first), not the alphabet
        order = {mid: k for k, mid in enumerate(suite)}
        models.sort(key=lambda m: order.get(m[0], len(order)))
    sources = folder / "SOURCES.md"
    recipe = {s.strip() for s in a.recipe.split(",") if s.strip()}
    jobs = [(mid, f, False) for mid, f in models]
    for mid, f in models:   # the recipe row right after the model's default row
        if mid in recipe or f.name in recipe:
            jobs.insert(jobs.index((mid, f, False)) + 1, (f"{mid}_recipe", f, True))
    rows = []
    commit = git_commit()
    t0 = time.time()
    resumed = 0
    for k, (mid, f, with_recipe) in enumerate(jobs, 1):
        print(f"[{k}/{len(jobs)}] {mid} ({f.stat().st_size / 1e6:.2f} MB)", flush=True)
        key = row_key(f, a, with_recipe, commit)
        row = load_row(out, mid, key) if a.resume else None
        taken = row is not None
        if taken:
            resumed += 1
        else:
            row = run_model(mid, f, out, a, with_recipe, key)
        meta = suite.get(mid.removesuffix("_recipe")) or {}
        for field in ("category", "license", "repo", "first8"):
            if meta.get(field) is not None:
                row[field] = meta[field]
        rows.append(row)
        m = row.get("mesh") or {}
        print(f"    {'(taken over) ' if taken else ''}import {(row.get('import') or {}).get('status', '-')}, mesh {m.get('status', '-')}, verdict {m.get('verdict', '-')}, "
              f"elements {m.get('elements', '-')}, inp {(row['inp_validate'] or {}).get('status', '-')}, ccx {(row['ccx'] or {}).get('status', '-')}, "
              f"{row['session_seconds']:.0f} s", flush=True)
    data = {
        "title": a.title or (f"Pilot suite benchmark ({len(rows)} models)" if a.suite else f"Pilot: {folder.name}"),
        "folder": str(folder.relative_to(ROOT)) if folder.is_relative_to(ROOT) else folder.name,
        "mode": "batch" if a.batch else "browser",
        "suite": "pilot" if suite and not only else None,
        "sources_md": sources.read_text() if sources.exists() else None,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "options": {**{k: getattr(a, k) for k in ("try_hex", "try_shell", "try_inflation", "cap_min", "ccx_max_nodes")}, **({"set": a.set} if a.set else {})},
        "git": commit,
        "total_seconds": round(sum(r.get("session_seconds") or 0 for r in rows) + sum((r.get("ccx") or {}).get("seconds") or 0 for r in rows), 1),
        "wall_seconds_this_run": round(time.time() - t0, 1),
        "resumed_rows": resumed,
        "models": rows,
    }
    (out / "pilot_results.json").write_text(json.dumps(data, indent=2, default=str))
    report.write(out, data)
    print(f"wrote {out / 'PILOT_REPORT.md'} and pilot_results.json ({len(rows)} models, {resumed} taken over, {data['wall_seconds_this_run']:.0f} s)")
    if a.batch:
        bench = report.write_benchmark(out, data, baseline)
        print(f"wrote {out / 'PILOT_BENCHMARK.md'} and pilot_benchmark.json")
        print(report.benchmark_line(bench))
        if a.gate and not bench["gate"]["pass"]:
            print("gate C-PILOT: not passed (see PILOT_BENCHMARK.md)", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
