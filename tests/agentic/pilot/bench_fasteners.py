#!/usr/bin/env python3
"""Fastener recognition benchmark (Wave D PR-D5; gate D-CONN, recognition rows of docs/qa-audit/WAVE_D_PLAN.md).

    python3 tests/agentic/pilot/bench_fasteners.py --out <dir>                 # corpus rows and the three pilot assemblies
    python3 tests/agentic/pilot/bench_fasteners.py --out <dir> --no-pilot      # corpus rows only (seconds)
    python3 tests/agentic/pilot/bench_fasteners.py --out <dir> --gate          # exit code 1 when a gated row misses

Rows:
  J07     the bolted flange pair of the corpus, through a geometry job (default import): 9 of 9 joints with every part
          of `truth.fasteners`, the axis, the shank radius and the grip length; no other group.            (gated)
  G01     12 of 12 bolts are candidates by name and by shape (their heads stand 1 mm above the plate, so none is a
          joint and none is pre-selected).                                                                  (gated)
  so101_assembly, odri_biped_6dof (gated), krc_actuator (reported): each file goes through a geometry job with default
          settings, as an upload does (all three are large assemblies, so the shapes are judged once per prototype),
          and the report's groups are graded against the committed name list tests/agentic/pilot/fastener_names.json:
            recall     bodies named as screws, bolts or studs that are in a pre-selected group: at least 95 %
            false      pre-selected groups that hold a body which is not a fastener by name: at most 5 %
          The report tells two kinds of group apart, and so does this table: a joint (the screw clamps at least two
          bodies) and a screw that is seated in one body and holds nothing in the model (pre-selected to be left out,
          never a connection). "recall" counts both; "in a joint" is the stricter number.
          names hidden: the same analysis by the kernel with every product name blanked (shape and context alone).

Ground truth is by name, because the files of these three projects name their screws; the name list was written by
reading every distinct product name of each file, not by the recogniser's rules. Models are fetched with
`python3 tests/agentic/pilot/fetch_pilot_corpus.py` into pilot-models/pilot-corpus (gitignored).
Writes bench_fasteners.json and BENCH_FASTENERS.md into --out.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
MESHER = REPO / "services" / "mesher"
CORPUS = REPO / "tests" / "corpus"
NAME_LIST = Path(__file__).resolve().parent / "fastener_names.json"
PILOT = ("so101_assembly", "odri_biped_6dof", "krc_actuator")
GATED = ("so101_assembly", "odri_biped_6dof")
RECALL_MIN, FALSE_MAX = 95.0, 5.0
_SUFFIX = re.compile(r"\s*\(\d+\)$")


def geometry_job(path: Path, work: Path, healing: dict | None = None) -> tuple[dict, float]:
    """One geometry job of the product on this file (its worker process); (topology report, wall seconds)."""
    out = work / "out"
    work.mkdir(parents=True, exist_ok=True)
    (work / "input.json").write_text(json.dumps({"source_path": str(path), "filename": path.name, "healing": healing or {},
                                                 "out_dir": str(out), "threads": 4}))
    t0 = time.time()
    p = subprocess.run([sys.executable, "-m", "mesh0_mesher.worker.geometry_worker", str(work)], cwd=MESHER, capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"geometry job of {path.name} failed: {p.stderr[-1500:]}")
    return json.loads((out / "topology.json").read_text()), time.time() - t0


def base(name: str) -> str:
    return _SUFFIX.sub("", (name or "").strip())


def corpus_rows(work: Path) -> list[dict]:
    manifest = json.loads((CORPUS / "manifest.json").read_text())
    geoms = {g["id"]: g for g in manifest["geometries"]}
    rows = []
    # J07
    g = geoms["J07"]
    truth = g["truth"]["fasteners"]
    topo, seconds = geometry_job(CORPUS / g["files"]["step"]["path"], work / "J07")
    f = topo["fasteners"]
    tags = [b["tag"] for b in topo["bodies"]]
    tag = lambda key: tags[truth["order"].index(key)]   # noqa: E731
    by_bolt = {x["bolt"]: x for x in f["groups"]}
    good, wrong = 0, []
    for t in truth["groups"]:
        x = by_bolt.get(tag(t["bolt"]))
        ok = (x is not None and x["kind"] == t["kind"] and x["nut"] == tag(t["nut"])
              and sorted(x["washers"]) == sorted(tag(k) for k in t["washers"]) and sorted(x["clamped"]) == sorted(tag(k) for k in t["clamped"])
              and x["threaded"] == (None if t["threaded"] is None else tag(t["threaded"]))
              and math.dist(x["axis"]["point"], t["axis"]["point"]) <= 1e-6 and math.dist(x["axis"]["direction"], t["axis"]["direction"]) <= 1e-9
              and abs(x["shank_radius"] - t["shank_radius"]) <= 1e-9 and abs(x["grip_length"] - t["grip_length"]) <= 1e-9)
        good += ok
        if not ok:
            wrong.append(t["bolt"])
    extra = len(f["groups"]) - len(truth["groups"])
    rows.append({"row": "J07", "gated": True, "pass": good == 9 and extra == 0, "joints_found": good, "joints": 9, "other_groups": max(extra, 0),
                 "fastener_bodies": sum(len(x["bodies"]) for x in f["groups"]), "wrong": wrong, "path": topo["kernel"]["path"],
                 "seconds_job": round(seconds, 2), "seconds_fasteners": topo["stats"]["stage_seconds"].get("fasteners")})
    # G01
    g = geoms["G01"]
    topo, seconds = geometry_job(CORPUS / g["files"]["step"]["path"], work / "G01")
    f = topo["fasteners"]
    bolts = [b["tag"] for b in topo["bodies"] if b["name"].startswith("M5_bolt")]
    cands = [c for c in f["candidates"] if c["body"] in bolts and c["by_name"] and c["by_shape"] and c["class"] == "bolt"]
    rows.append({"row": "G01", "gated": True, "pass": len(bolts) == 12 and len(cands) == 12 and len(f["candidates"]) == 12 and not f["groups"],
                 "bolts": len(bolts), "candidates": len(cands), "other_candidates": len(f["candidates"]) - len(cands), "groups": len(f["groups"]),
                 "reasons": dict(Counter((c["reason"] or {}).get("code") for c in f["candidates"])), "path": topo["kernel"]["path"],
                 "seconds_job": round(seconds, 2), "seconds_fasteners": topo["stats"]["stage_seconds"].get("fasteners")})
    return rows


def grade(names: list[str], groups: list[dict], body_index, listed: dict) -> dict:
    """Recall and false groups against the name list. names: product name per body; groups name bodies by
    body_index(tag) -> position in names."""
    kind_of = {n: k for k, ns in listed["fasteners"].items() for n in ns}
    cls = [kind_of.get(base(n)) for n in names]
    screws = {i for i, c in enumerate(cls) if c == "screw"}
    in_group, in_joint = set(), set()
    false_groups = []
    for g in groups:
        bodies = [body_index(b) for b in g["bodies"]]
        in_group.update(bodies)
        if g["joint"]:
            in_joint.update(bodies)
        stray = [names[i] for i in bodies if cls[i] is None]
        if stray:
            false_groups.append({"group": g.get("id"), "kind": g["kind"], "bodies_not_fasteners_by_name": stray})
    hit = screws & in_group
    return {"named_screws": len(screws), "in_preselected_group": len(hit), "recall_percent": round(100.0 * len(hit) / max(len(screws), 1), 1),
            "in_a_joint": len(screws & in_joint), "joint_percent": round(100.0 * len(screws & in_joint) / max(len(screws), 1), 1),
            "seated_holding_nothing": len(hit - in_joint), "groups": len(groups), "joints": sum(1 for g in groups if g["joint"]),
            "false_groups": len(false_groups), "false_percent": round(100.0 * len(false_groups) / max(len(groups), 1), 1),
            "false_group_list": false_groups[:20], "kinds": dict(sorted(Counter(g["kind"] for g in groups).items())),
            "missed": sorted(Counter(base(names[i]) for i in screws - in_group).items())}


def pilot_row(model: str, path: Path, work: Path, listed: dict) -> dict:
    topo, seconds = geometry_job(path, work / model)
    f = topo["fasteners"]
    row: dict = {"row": model, "gated": model in GATED, "bodies": topo["stats"]["bodies"], "path": topo["kernel"]["path"],
                 "large_assembly": topo["stats"].get("large_assembly"), "status": f["status"],
                 "seconds_job": round(seconds, 1), "seconds_fasteners": topo["stats"]["stage_seconds"].get("fasteners")}
    if f["status"] != "done":
        row.update({"pass": False, "reason": f.get("reason")})
        return row
    names = [b["name"] for b in topo["bodies"]]
    index = {b["tag"]: i for i, b in enumerate(topo["bodies"])}
    row.update(grade(names, f["groups"], index.__getitem__, listed))
    row["prototypes"] = f["summary"]["prototypes"]
    row["name_counts_match_list"] = {k: sum(1 for n in names if base(n) in ns) for k, ns in listed["fasteners"].items()} == listed["counts"]
    row["not_preselected"] = sorted(Counter((c["class"], (c["reason"] or {}).get("code"), "named" if c["by_name"] else "by shape")
                                            for c in f["candidates"] if not c["preselected"] and c["context"] != "member").items())
    row["not_preselected"] = [{"class": k[0], "reason": k[1], "evidence": k[2], "count": v} for k, v in row["not_preselected"]]
    row["members_that_stay"] = sum(1 for c in f["candidates"] if c["context"] == "member" and not c["preselected"])
    row["with_gap"] = sum(1 for g in f["groups"] if g.get("gap"))
    row["pass"] = row["recall_percent"] >= RECALL_MIN and row["false_percent"] <= FALSE_MAX
    # names hidden: the kernel alone, every product name blanked
    code = (
        "import json, math, sys\n"
        "from mesh0_mesher.geometry_kernel import assembly, fasteners, instancing, shapes\n"
        "asm = assembly.read_step_assembly(sys.argv[1])\n"
        "solids = [b['shape'] for b in asm.bodies]\n"
        "box = shapes.bbox(asm.shape)\n"
        "found = instancing.find_instances(solids, math.dist(box[:3], box[3:]), 4)\n"
        "res = fasteners.analyse(found['shapes'], [''] * len(solids), found['prototype'], found['matrix'])\n"
        "print(json.dumps({'names': [b['name'] for b in asm.bodies], 'seconds': res['summary']['seconds'],\n"
        "                  'groups': [{k: g[k] for k in ('kind', 'joint', 'bodies')} for g in res['groups']],\n"
        "                  'shape_only': sum(1 for c in res['candidates'] if not c['preselected'] and c['context'] != 'member')}))\n"
    )
    p = subprocess.run([sys.executable, "-c", code, str(path)], cwd=MESHER, capture_output=True, text=True)
    if p.returncode == 0:
        hidden = json.loads(p.stdout.strip().splitlines()[-1])
        g = grade(hidden["names"], hidden["groups"], lambda i: i, listed)
        row["names_hidden"] = {k: g[k] for k in ("in_preselected_group", "recall_percent", "in_a_joint", "seated_holding_nothing", "groups", "false_groups",
                                                 "false_percent", "kinds")}
        row["names_hidden"].update(shape_candidates_without_group=hidden["shape_only"], seconds_analysis=hidden["seconds"],
                                   false_group_list=g["false_group_list"][:10])
    else:
        row["names_hidden"] = {"error": p.stderr[-500:]}
    return row


def table(rows: list[dict]) -> str:
    out = ["# Fastener recognition benchmark (Wave D PR-D5, gate D-CONN recognition rows)", "",
           "| Row | Gate | Result | Pass |", "|---|---|---|---|"]
    for r in rows:
        mark = "PASS" if r.get("pass") else ("FAIL" if r["gated"] else "reported")
        if r["row"] == "J07":
            out.append(f"| J07 bolted flange pair | 9 of 9 joints with every part, no other group | {r['joints_found']} of 9, "
                       f"{r['other_groups']} other, {r['fastener_bodies']} fastener bodies ({r['seconds_fasteners']} s) | {mark} |")
        elif r["row"] == "G01":
            out.append(f"| G01 | 12 of 12 bolts are candidates | {r['candidates']} of {r['bolts']} by name and shape, {r['groups']} groups "
                       f"(reason {', '.join(str(k) for k in r['reasons'])}) | {mark} |")
        elif r.get("status") != "done":
            out.append(f"| {r['row']} | | not analysed: {r.get('reason')} | {mark} |")
        else:
            gate = f"recall ≥ {RECALL_MIN:g} %, false ≤ {FALSE_MAX:g} %" if r["gated"] else "reported only"
            out.append(f"| {r['row']} ({r['bodies']} bodies, {r['prototypes']} shapes) | {gate} | recall {r['in_preselected_group']} of {r['named_screws']} = "
                       f"{r['recall_percent']} % ({r['in_a_joint']} in a joint, {r['seated_holding_nothing']} seated and holding nothing); "
                       f"false {r['false_groups']} of {r['groups']} groups = {r['false_percent']} %; {r['seconds_fasteners']} s | {mark} |")
    out += ["", "## Real assemblies in detail", ""]
    for r in rows:
        if r["row"] not in PILOT or r.get("status") != "done":
            continue
        h = r.get("names_hidden", {})
        out += [f"### {r['row']}", "",
                f"- import path `{r['path']}`, {r['bodies']} bodies, {r['prototypes']} distinct shapes; job {r['seconds_job']} s, fastener analysis {r['seconds_fasteners']} s",
                f"- groups {r['groups']}: " + ", ".join(f"{v} {k}" for k, v in r["kinds"].items()) + f"; {r['with_gap']} span a gap; "
                f"{r['members_that_stay']} named washers, spacers or inserts are members that stay in the model",
                f"- named screws {r['named_screws']}: {r['in_a_joint']} in a joint ({r['joint_percent']} %), {r['seated_holding_nothing']} seated in one body and "
                f"holding nothing, {r['named_screws'] - r['in_preselected_group']} in no group" + (f" ({r['missed']})" if r["missed"] else ""),
                f"- groups holding a body that is not a fastener by name: {r['false_groups']}" + (f" ({r['false_group_list']})" if r["false_groups"] else ""),
                "- listed without a group: " + ("; ".join(f"{x['count']} {x['class']} ({x['evidence']}, {x['reason']})" for x in r["not_preselected"]) or "none")]
        if "error" not in h and h:
            out.append(f"- names hidden (shape and context alone): {h['in_preselected_group']} of {r['named_screws']} named screws in a group = {h['recall_percent']} % "
                       f"({h['in_a_joint']} in a joint, {h['seated_holding_nothing']} seated); {h['false_groups']} of {h['groups']} groups hold a body that is not a "
                       f"fastener by name; {h['shape_candidates_without_group']} bodies are fastener-shaped and in no group")
        out.append("")
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=REPO / "pilot-models" / "results" / "wave-d" / "fasteners")
    ap.add_argument("--models-dir", type=Path, default=REPO / "pilot-models" / "pilot-corpus")
    ap.add_argument("--no-pilot", action="store_true", help="corpus rows only")
    ap.add_argument("--only", help="comma-separated pilot models (default: all three)")
    ap.add_argument("--gate", action="store_true", help="exit code 1 when a gated row misses (a missing model file is a miss)")
    args = ap.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    listed = json.loads(NAME_LIST.read_text())["models"]
    rows = []
    with tempfile.TemporaryDirectory(prefix="bench_fasteners_") as tmp:
        rows += corpus_rows(Path(tmp))
        for model in ([] if args.no_pilot else [m for m in PILOT if not args.only or m in args.only.split(",")]):
            path = args.models_dir / f"{model}.step"
            if not path.exists():
                rows.append({"row": model, "gated": model in GATED, "pass": False, "status": "missing",
                             "reason": f"{path} not found: run tests/agentic/pilot/fetch_pilot_corpus.py"})
                continue
            rows.append(pilot_row(model, path, Path(tmp), listed[model]))
            print(f"{model}: done", flush=True)
    commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=REPO, capture_output=True, text=True).stdout.strip()
    result = {"benchmark": "fasteners", "commit": commit, "gate": {"recall_min_percent": RECALL_MIN, "false_max_percent": FALSE_MAX, "gated_models": list(GATED)},
              "rows": rows, "pass": all(r.get("pass") for r in rows if r["gated"])}
    (args.out / "bench_fasteners.json").write_text(json.dumps(result, indent=1, ensure_ascii=False))
    text = table(rows)
    (args.out / "BENCH_FASTENERS.md").write_text(text)
    print(text)
    return 1 if args.gate and not result["pass"] else 0


if __name__ == "__main__":
    sys.exit(main())
