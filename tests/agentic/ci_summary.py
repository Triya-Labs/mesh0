#!/usr/bin/env python3
"""Summarise audit lane results (docs/qa-audit/raw/<lane>.json) for a CI job page.

    python3 tests/agentic/ci_summary.py import_healing ui            # table to stdout (and $GITHUB_STEP_SUMMARY)
    python3 tests/agentic/ci_summary.py --gate import_healing ui     # exit 1 when a row is fail / error / timeout
    python3 tests/agentic/ci_summary.py --list-failing ui            # evidence paths of non-passing rows, one per line

CI deletes the raw files before a run, so every row in them comes from that run. `flaky` (passed on the one
automatic retry) and `known_gap` count as passing for the gate; `skip` is reported, never gating.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RAW = ROOT / "docs/qa-audit/raw"
BAD = ("fail", "error", "timeout")
ORDER = ("pass", "flaky", "known_gap", "skip", "fail", "timeout", "error")


def load(lane: str) -> list[dict]:
    p = RAW / f"{lane}.json"
    if not p.exists():
        return []
    try:
        return list(json.loads(p.read_text()).get("rows", []))
    except (OSError, ValueError):
        return []


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("lanes", nargs="+")
    ap.add_argument("--gate", action="store_true", help="exit 1 when any row is fail / error / timeout, or a lane has no rows")
    ap.add_argument("--list-failing", action="store_true", help="print evidence paths of non-passing rows and exit")
    ap.add_argument("--title", default="Audit rows (MESH0_QA_MODES=server)")
    a = ap.parse_args(argv)

    rows = {lane: load(lane) for lane in a.lanes}
    if a.list_failing:
        for lane_rows in rows.values():
            for r in lane_rows:
                if r.get("status") in BAD:
                    for e in r.get("evidence") or []:
                        print(e)
        return 0

    out = [f"### {a.title}", "", "| lane | rows | " + " | ".join(ORDER) + " |", "| --- | ---: | " + " | ".join("---:" for _ in ORDER) + " |"]
    bad_rows: list[tuple[str, dict]] = []
    empty: list[str] = []
    for lane, lane_rows in rows.items():
        c = Counter(r.get("status", "?") for r in lane_rows)
        out.append(f"| {lane} | {len(lane_rows)} | " + " | ".join(str(c.get(s, 0)) for s in ORDER) + " |")
        bad_rows += [(lane, r) for r in lane_rows if r.get("status") in BAD]
        if not lane_rows:
            empty.append(lane)
    if bad_rows:
        out += ["", "Rows that did not pass:", "", "| lane | row | status | seconds | note |", "| --- | --- | --- | ---: | --- |"]
        for lane, r in sorted(bad_rows, key=lambda x: (x[0], x[1].get("id", ""))):
            note = (r.get("notes") or "").replace("\n", " ").replace("|", "\\|")[:160]
            secs = (r.get("metrics") or {}).get("seconds")
            out.append(f"| {lane} | `{r.get('id')}` | {r.get('status')} | {secs if secs is None else round(float(secs), 1)} | {note} |")
    if empty:
        out += ["", f"No rows recorded for: {', '.join(empty)} (the lane did not run, or --grep matched nothing)."]
    text = "\n".join(out) + "\n"
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(text)
    if a.gate and (bad_rows or empty):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
