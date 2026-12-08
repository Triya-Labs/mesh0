#!/usr/bin/env python3
"""Fetch the pilot suite: 62 real-world STEP files from 8 open-licensed GitHub repositories, each at a pinned commit and
sha256, into pilot-models/pilot-corpus/ (gitignored). The suite is fixed by a written rule (SUITE_RULE below,
docs/qa-audit/PILOT_SUITE.md); its data is tests/agentic/pilot/pilot_suite.json.

    python3 -I tests/agentic/pilot/fetch_pilot_corpus.py              # licences + downloads + SOURCES.md + suite.json
    python3 -I tests/agentic/pilot/fetch_pilot_corpus.py --dry-run    # licence checks only, nothing downloaded
    python3 -I tests/agentic/pilot/fetch_pilot_corpus.py --only gt2_pulley_20t,fc_kp08
    python3 -I tests/agentic/pilot/fetch_pilot_corpus.py --suite first8   # the 8 models of the first pilot only
    python3 -I tests/agentic/pilot/fetch_pilot_corpus.py --write-doc  # rewrite docs/qa-audit/PILOT_SUITE.md (no network)

Checks, per file: the licence text of its repository at the pinned commit (MIT, Apache-2.0, BSD-3-Clause, or CC-BY 3.0
for the FreeCAD library), the vendor rule (no path that names a bought-in component; a FreeCAD-library file must come
from a folder the rule lists and its STEP header must name FreeCAD as the originating system), for step.parts the
MIT-original rule, the size limit, the pinned sha256 and the `ISO-10303-21;` header. A failed check skips that file and
says why; nothing is ever substituted from another source.

Downloads are untrusted data: they are only hashed, header-checked and written; zip members are read by exact name
(no extraction of other members, no paths from the archive). Nothing downloaded is ever executed.

Access: raw.githubusercontent.com (normal files) and media.githubusercontent.com (Git LFS content) at the pinned SHA.
The GitHub REST API and codeload zip archives are not used.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
SUITE_FILE = HERE / "pilot_suite.json"
SUITE_DOC = ROOT / "docs" / "qa-audit" / "PILOT_SUITE.md"
DEFAULT_OUT = ROOT / "pilot-models" / "pilot-corpus"
FIRST8_OUT = ROOT / "pilot-models" / "mit-corpus"   # where the first pilot keeps its 8 files (fetch_mit_corpus.py)
RAW = "https://raw.githubusercontent.com"
MEDIA = "https://media.githubusercontent.com/media"
MAX_BYTES = 64 * 1024 * 1024  # largest accepted download or zip member (KRC STEP is 36.8 MB): the rule's size limit

MIT_GRANT = "Permission is hereby granted, free of charge, to any person obtaining a copy"
MIT_WARRANTY = 'THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND'
APACHE_TITLE = "Apache License"
APACHE_VERSION = "Version 2.0, January 2004"
BSD3_MARKS = ("Redistribution and use in source and binary forms", "Neither the name of the copyright holder",
              'THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"')
CC_BY_3_MARKS = ("Creative Commons Attribution 3.0 Unported", "CC-BY-3.0")
CC_NOT = ("ShareAlike", "NonCommercial", "NoDerivs")   # none of these may qualify the grant

# ---- the rule ----------------------------------------------------------------------------------------------------------
# The mission's six categories (at least 3 models each, gate C-PILOT) and one more for everything else.
CATEGORIES = {
    "casting": "Castings",
    "sheet_metal": "Sheet metal",
    "bracket": "Brackets",
    "impeller": "Impellers",
    "bolted_assembly": "Bolted assemblies",
    "pressure": "Pressure components",
    "general": "General parts (printed, machined, free-form, extruded)",
}
MISSION_CATEGORIES = ("casting", "sheet_metal", "bracket", "impeller", "bolted_assembly", "pressure")
MIN_PER_CATEGORY = 3
MIN_MODELS = 30
CAP_PER_SOURCE = 20            # files per permissive repository
CAP_GENERATED_CATALOGUE = 2    # step.parts: the two families of the first pilot
CAP_TIER2_PER_CATEGORY = 8     # files per category from the CC-BY source
# The CC-BY source is used only for these categories, and only from these folders (path order inside a category).
TIER2_FOLDERS = {
    "sheet_metal": ("HVAC/",),
    "pressure": ("Pipes and tubes/", "Mechanical Parts/Racor/"),
    "casting": ("Mechanical Parts/Mountings/Corner/", "Mechanical Parts/Mountings/KFL08/", "Mechanical Parts/Mountings/KP08/",
                "Mechanical Parts/Mountings/SHF08/", "Mechanical Parts/Mountings/SK08/"),
    "impeller": ("Electrical Parts/fans/",),
}
# Paths that name a bought-in component of a manufacturer: never in the suite, whatever the repository's licence.
VENDOR_RE = re.compile(r"STS3215|antigravity|3421-0014-0060|FESTO|Guss\s*&\s*Roch|Electro-pneumatic/|Maxon|Nanotec", re.I)
EXCLUSION_KINDS = ("licence", "vendor", "size", "cap")   # the only reasons a file is left out: never a failing result

SUITE_RULE = f"""\
The suite is fixed by this rule, written on 2026-12-08 before any repair code of Wave C ran on a model.

1. **Sources.** The repositories of `WAVE_C_PLAN.md` section 3.6, each at one pinned commit. No other source.
2. **Licences.** The licence text of a repository is checked at its pinned commit by the fetch script.
   Tier 1: MIT, Apache-2.0, BSD-3-Clause, for every category. Tier 2: the FreeCAD library (CC-BY 3.0), only for sheet
   metal, pressure components and castings, which no permissive source offers (decision D3), and for impellers, of
   which the permissive sources hold one (extension of D3, decided by Shubham on 2026-12-08). No share-alike, no GPL.
3. **What is taken.** Every STEP file of a tier 1 repository at its pinned commit. From the tier 2 repository every
   STEP file of the folders listed per category below.
4. **What is left out, and only for these reasons.**
   * *Licence*: a tier 2 file outside the listed folders.
   * *Vendor origin*: a model of a bought-in component of a named manufacturer (servo, motor, valve, catalogue part
     number), whatever the licence of the repository around it; a tier 2 file whose STEP header does not name FreeCAD
     as the originating system; a folder that carries a manufacturer's own licence file.
   * *Size*: a file over 64 MB.
   * *Cap per source*: {CAP_PER_SOURCE} files per tier 1 repository, {CAP_TIER2_PER_CATEGORY} files per category from
     the tier 2 repository, in path order. A repository with two generations of one design gives its current
     generation first. `step.parts` is a generated catalogue of 16,847 files whose "simple" parts are 4-face
     placeholder tubes whatever their name: its cap is {CAP_GENERATED_CATALOGUE}, the two families fixed in the first
     pilot on 2026-12-05.
   * **Never for failing.** The eight parts that do not get through on `main` today (plan section 3.5) are in the
     suite.
5. **Categories.** One per model, from what the part is (its name and folder in the source), assigned before the
   model was run: the mission's six (castings, sheet metal, brackets, impellers, bolted assemblies, pressure
   components), each with at least {MIN_PER_CATEGORY} models, and "general parts" for everything else.
6. **Files.** Fetched at the pinned commit, checked against a pinned sha256, never committed. Attribution is written
   to `SOURCES.md` beside the files.
7. **Changes.** A model enters or leaves the suite only by a change of this rule, in a pull request that says so.
"""


@dataclass(frozen=True)
class Repo:
    name: str
    sha: str
    licenses: tuple[str, ...]  # LICENSE files to check at the SHA
    license_label: str
    tier: int = 1
    license_kinds: tuple[str, ...] = ()   # one per file: MIT, Apache-2.0, BSD-3-Clause, CC-BY-3.0


@dataclass(frozen=True)
class Item:
    id: str
    repo: str
    path: str
    lfs: bool
    sha256: str  # of the STEP file (for zip entries: of the extracted member)
    size: int
    why: str
    zip_member: str | None = None
    zip_sha256: str | None = None
    step_parts_id: str | None = None  # step.parts catalog id: MIT-original rule applies
    category: str = "general"
    first8: bool = False              # one of the 8 models of the first pilot (browser session and screenshots)


def load_suite(path: Path = SUITE_FILE) -> tuple[dict[str, Repo], list[Item], list[dict], dict[str, list[str]]]:
    d = json.loads(path.read_text())
    repos = {r["name"]: Repo(r["name"], r["sha"], tuple(f for f, _ in r["license_files"]), r["license"], r["tier"], tuple(k for _, k in r["license_files"]))
             for r in d["repos"]}
    items = [Item(**i) for i in d["items"]]
    return repos, items, d["excluded"], d["source_files"]


REPOS, ITEMS, EXCLUDED_FILES, SOURCE_FILES = load_suite()
FIRST8 = [i for i in ITEMS if i.first8]

# Sources that were looked at and are not in the suite at all: never fetched, never substituted.
EXCLUDED = {
    "UCSDMorimotoLab/unified-actuation-hardware": "all STEP files are vendor catalog models (Maxon, Nanotec)",
    "KoalbyMQP/Hardware-Parts 3421-0014-0060 assembly.STEP": "vendor part number (SolidWorks 2016 export)",
    "archimedes-market/parametric-bracket-library": "no STEP committed; generating needs CadQuery/OCP",
    "MIT-Senseable-City-Lab/octopus-fabrication": "STL only, no STEP",
    "FabriCAD, Faze4, occt-import-js": "not MIT",
    "nasa-jpl/open-source-rover, ODriveRobotics/ODriveHardware": "electronic vendor models and boards only",
    "AngelLM/Thor, prusa3d/Original-Prusa-i3, VoronDesign/Voron-2": "share-alike or GPL (CC-BY-SA 4.0, GPL-2, GPL-3)",
}

STEP_HEADER_MARKERS = re.compile(rb"SPDX-License-Identifier|KiCad|FreeCAD", re.I)
STEP_RE = re.compile(r"\.(step|stp)$", re.I)


class CheckFailed(Exception):
    pass


def url_for(repo: Repo, path: str, lfs: bool) -> str:
    return f"{MEDIA if lfs else RAW}/{repo.name}/{repo.sha}/{urllib.parse.quote(path)}"


def get(url: str, limit: int = MAX_BYTES, tries: int = 4) -> bytes:
    last: Exception | None = None
    for k in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "mesh0-pilot-fetch"})
            with urllib.request.urlopen(req, timeout=120) as r:
                data = r.read(limit + 1)
            if len(data) > limit:
                raise CheckFailed(f"{url}: larger than {limit} bytes")
            return data
        except CheckFailed:
            raise
        except Exception as e:  # network: retry with backoff
            last = e
            time.sleep(2 ** k)
    raise CheckFailed(f"download failed: {url}: {last}")


def check_license_text(name: str, text: str, kind: str | None = None) -> str | None:
    """None when the file is the expected licence text, else why not. `kind`: MIT, Apache-2.0, BSD-3-Clause or
    CC-BY-3.0; without it the file name decides (LICENSE-APACHE: Apache-2.0, anything else: MIT), as in the first
    pilot."""
    kind = kind or ("Apache-2.0" if name == "LICENSE-APACHE" else "MIT")
    flat = " ".join(text.split())
    if kind == "Apache-2.0":
        return None if APACHE_TITLE in text and APACHE_VERSION in text else f"{name} is not the Apache-2.0 text"
    if kind == "BSD-3-Clause":
        return None if all(m in flat for m in BSD3_MARKS) else f"{name} is not the BSD-3-Clause text"
    if kind == "CC-BY-3.0":
        # the grant sentence of the file: "licensed under the Creative Commons Attribution 3.0 Unported license (SPDX identifier: CC-BY-3.0)"
        m = re.search(r"licensed under the (Creative Commons [^()]*?) license \(SPDX identifier: ([A-Za-z0-9.-]+)\)", flat)
        if not m or m.group(1) != CC_BY_3_MARKS[0] or m.group(2) != CC_BY_3_MARKS[1] or any(x.lower() in m.group(0).lower() for x in CC_NOT):
            return f"{name} does not grant CC-BY 3.0 (Attribution 3.0 Unported, no further condition)"
        return None
    if kind != "MIT":
        return f"{name}: unknown licence kind {kind}"
    if MIT_GRANT not in text or MIT_WARRANTY not in text.upper():
        return f"{name} is not the MIT licence text"
    return None


def check_repo(repo: Repo, cache: dict) -> dict:
    """Licence verdict of a repo at its SHA (cached per run)."""
    if repo.name in cache:
        return cache[repo.name]
    out = {"ok": True, "license": repo.license_label, "notes": [], "copyright": None}
    kinds = repo.license_kinds or (None,) * len(repo.licenses)
    for lic, kind in zip(repo.licenses, kinds):
        try:
            text = get(url_for(repo, lic, False), limit=1 << 20).decode("utf-8", "replace")
        except CheckFailed as e:
            out["ok"] = False
            out["notes"].append(str(e))
            continue
        why = check_license_text(lic, text, kind)
        if why:
            out["ok"] = False
            out["notes"].append(why)
        m = re.search(r"Copyright \(c\)[^\n]*", text, re.I)
        if m and not out["copyright"]:
            out["copyright"] = m.group(0).strip()
    if repo.name == "earthtojake/step.parts":
        try:
            notes = get(url_for(repo, "THIRD_PARTY_NOTICES.md", False), limit=4 << 20).decode("utf-8", "replace")
            if "MIT License for original project material" not in notes:
                out["ok"] = False
                out["notes"].append("THIRD_PARTY_NOTICES.md no longer states MIT for original project material")
        except CheckFailed as e:
            out["ok"] = False
            out["notes"].append(str(e))
    cache[repo.name] = out
    return out


def step_parts_catalog(repo: Repo, cache: dict) -> tuple[dict, set[str]]:
    """catalog/parts.json (by id) and the ids listed in catalog/new-parts-review.csv (third-party-derived parts)."""
    if "catalog" not in cache:
        parts = json.loads(get(url_for(repo, "catalog/parts.json", False)))
        by_id = {p["id"]: p for p in parts if isinstance(p, dict) and "id" in p}
        review = get(url_for(repo, "catalog/new-parts-review.csv", False)).decode("utf-8", "replace")
        derived = {row["id"] for row in csv.DictReader(io.StringIO(review)) if row.get("id")}
        cache["catalog"] = (by_id, derived)
    return cache["catalog"]


def step_header(data: bytes) -> bytes:
    end = data.find(b"ENDSEC;")
    return data[: end if 0 < end < 1 << 20 else 1 << 16]


def mit_original(item: Item, repo: Repo, cache: dict, data: bytes | None) -> list[str]:
    """Reasons the step.parts part is NOT project-original (empty = passes the MIT-original rule)."""
    by_id, derived = step_parts_catalog(repo, cache)
    why = []
    p = by_id.get(item.step_parts_id)
    if p is None:
        why.append(f"{item.step_parts_id} is not in catalog/parts.json")
    else:
        for k in ("stepSource", "productPage"):
            if p.get(k):
                why.append(f"catalog entry has {k} ({p[k]})")
    if item.step_parts_id in derived:
        why.append("listed in catalog/new-parts-review.csv (third-party-derived)")
    if data is not None and STEP_HEADER_MARKERS.search(step_header(data)):
        why.append("STEP header carries an SPDX / KiCad / FreeCAD marker")
    return why


def suite_rule_reasons(item: Item, repo: Repo, data: bytes | None = None) -> list[str]:
    """Reasons the suite rule keeps this file out (empty = inside the rule). Pure: the vendor rule on the path, the
    category, and for the CC-BY source the folder list and (when `data` is given) the STEP header's originating
    system."""
    why = []
    if item.category not in CATEGORIES:
        why.append(f"unknown category {item.category}")
    if VENDOR_RE.search(item.path):
        why.append(f"vendor rule: the path names a bought-in component ({VENDOR_RE.search(item.path).group(0)})")
    if item.size > MAX_BYTES:
        why.append(f"size rule: {item.size} bytes (limit {MAX_BYTES})")
    if repo.tier == 2:
        folders = TIER2_FOLDERS.get(item.category)
        if folders is None:
            why.append(f"licence rule: {repo.license_label} is not used for the category {item.category}")
        elif not item.path.startswith(folders):
            why.append(f"licence rule: {item.path} is outside the folders listed for {item.category}")
        if data is not None:
            m = re.search(rb"FILE_NAME\s*\((.*?)\)\s*;", step_header(data), re.S)
            if not m or b"'FreeCAD'" not in m.group(1):
                why.append("vendor rule: the STEP header does not name FreeCAD as the originating system")
    return why


def fetch_item(item: Item, out: Path, cache: dict, dry: bool, reuse: tuple[Path, ...] = ()) -> dict:
    repo = REPOS[item.repo]
    row = {"id": item.id, "repo": repo.name, "path": item.path + (f" -> {item.zip_member}" if item.zip_member else ""), "sha": repo.sha,
           "license": repo.license_label, "tier": repo.tier, "category": item.category, "file": f"{item.id}.step", "size": None, "sha256": item.sha256,
           "why": item.why, "first8": item.first8, "status": "ok", "reason": ""}
    try:
        reasons = suite_rule_reasons(item, repo)
        if reasons:
            raise CheckFailed("; ".join(reasons))
        lic = check_repo(repo, cache)
        row["copyright"] = lic["copyright"]
        if not lic["ok"]:
            raise CheckFailed("; ".join(lic["notes"]))
        if item.step_parts_id:
            reasons = mit_original(item, repo, cache, None)
            if reasons:
                raise CheckFailed("not MIT-original: " + "; ".join(reasons))
        if dry:
            row["status"] = "licence ok (dry run)"
            return row
        dest = out / row["file"]
        data = None
        for cand in (dest, *(d / row["file"] for d in reuse)):   # this folder, then folders of earlier fetches
            if cand.exists() and cand.stat().st_size == item.size and hashlib.sha256(cand.read_bytes()).hexdigest() == item.sha256:
                data = cand.read_bytes()
                row["cached"] = cand == dest
                break
        if data is None:
            blob = get(url_for(repo, item.path, item.lfs))
            if item.lfs and blob.startswith(b"version https://git-lfs"):
                raise CheckFailed("got a Git LFS pointer, not the file content")
            if item.zip_member:
                zsha = hashlib.sha256(blob).hexdigest()
                if zsha != item.zip_sha256:
                    raise CheckFailed(f"zip sha256 {zsha} != pinned {item.zip_sha256}")
                with zipfile.ZipFile(io.BytesIO(blob)) as z:
                    info = z.getinfo(item.zip_member)  # exact name only; KeyError if absent
                    if info.file_size > MAX_BYTES:
                        raise CheckFailed(f"zip member is {info.file_size} bytes (limit {MAX_BYTES})")
                    data = z.read(info)
            else:
                data = blob
            sha = hashlib.sha256(data).hexdigest()
            if sha != item.sha256:
                raise CheckFailed(f"sha256 {sha} != pinned {item.sha256}")
        if not data.lstrip(b"\xef\xbb\xbf").startswith(b"ISO-10303-21;"):
            raise CheckFailed("not a STEP file (no ISO-10303-21; header)")
        if item.step_parts_id:
            reasons = mit_original(item, repo, cache, data)
            if reasons:
                raise CheckFailed("not MIT-original: " + "; ".join(reasons))
        reasons = suite_rule_reasons(item, repo, data)
        if reasons:
            raise CheckFailed("; ".join(reasons))
        out.mkdir(parents=True, exist_ok=True)
        if not row.get("cached"):
            tmp = dest.with_suffix(".part")
            tmp.write_bytes(data)
            os.replace(tmp, dest)
        row["size"] = len(data)
    except (CheckFailed, KeyError, zipfile.BadZipFile, json.JSONDecodeError) as e:
        row["status"] = "skipped"
        row["reason"] = str(e)
    return row


def human(n: int | None) -> str:
    if n is None:
        return "-"
    return f"{n / 1e6:.2f} MB" if n >= 1e6 else f"{n / 1e3:.0f} KB"


def history_url(repo: Repo, path: str) -> str:
    return f"https://github.com/{repo.name}/commits/{repo.sha}/{urllib.parse.quote(path)}"


def sources_md(rows: list[dict]) -> str:
    lines = [
        "# Pilot corpus: sources",
        "",
        "Written by `tests/agentic/pilot/fetch_pilot_corpus.py`. Every file comes from a repository whose licence text at",
        "the pinned commit was checked (MIT, Apache-2.0, BSD-3-Clause; CC-BY 3.0 for the FreeCAD library); step.parts",
        "parts also pass the MIT-original rule. The rule that fixes the suite: `docs/qa-audit/PILOT_SUITE.md`. Do not",
        "commit these files (pilot-models/ is gitignored).",
        "",
        "| file | category | repo | path | pinned commit | licence (verified) | size | sha256 | status |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        st = r["status"] if not r["reason"] else f"{r['status']}: {r['reason']}"
        lines.append(f"| `{r['file']}` | {CATEGORIES.get(r['category'], r['category'])} | [{r['repo']}](https://github.com/{r['repo']}/tree/{r['sha']}) | `{r['path']}` | "
                     f"`{r['sha'][:12]}` | {r['license']}{' (' + r['copyright'] + ')' if r.get('copyright') else ''} | {human(r['size'])} | `{r['sha256'][:16]}…` | {st} |")
    cc = [r for r in rows if r.get("tier") == 2]
    if cc:
        lines += ["", "## Attribution (CC-BY 3.0)", "",
                  "The files below are parts of the [FreeCAD parts library](https://github.com/FreeCAD/FreeCAD-library), licensed under",
                  "[Creative Commons Attribution 3.0 Unported](https://creativecommons.org/licenses/by/3.0/). Each part is copyrighted by",
                  "its own author; the library records authorship in the git history of the part, linked per file. The files are used",
                  "unchanged.", ""]
        lines += [f"- `{r['file']}`: `{r['path']}`, [authors]({history_url(REPOS[r['repo']], r['path'])})" for r in cc]
    asm = [r for r in rows if r["category"] == "bolted_assembly" and not r.get("first8")]
    if asm:
        lines += ["", "Assemblies: " + ", ".join(f"`{r['file']}`" for r in asm) + " are their projects' own assembly files and contain bought-in components",
                  "(servos, motors, bearings, boards, fasteners) as bodies. The stand-alone models of such components stay outside the suite."]
    lines += ["", "Excluded sources (never fetched, never substituted):", ""]
    lines += [f"- {k}: {v}" for k, v in EXCLUDED.items()]
    return "\n".join(lines) + "\n"


def exclusion_of(repo: str, path: str) -> dict | None:
    """The exclusion entry that covers a file of a source that is not in the suite (most specific match first)."""
    hits = [e for e in EXCLUDED_FILES if e["repo"] == repo and path.startswith(e["match"])]
    return max(hits, key=lambda e: len(e["match"])) if hits else None


def suite_doc() -> str:
    """docs/qa-audit/PILOT_SUITE.md: the rule, the models, the files left out and why. Built from pilot_suite.json
    only (no network), so a test can hold the committed file to it."""
    by_cat = {c: [i for i in ITEMS if i.category == c] for c in CATEGORIES}
    L = ["# Pilot suite (Wave C, PR-C5)", "",
         f"{len(ITEMS)} open-licensed STEP models from {len({i.repo for i in ITEMS})} repositories. This file is written by",
         "`python3 -I tests/agentic/pilot/fetch_pilot_corpus.py --write-doc` from `tests/agentic/pilot/pilot_suite.json`;",
         "a unit test holds the two together. Gate C-PILOT of `WAVE_C_PLAN.md` section 6 is measured on this suite.", "",
         "## The rule", "", SUITE_RULE,
         "## Sources", "", "| repository | pinned commit | licence | tier | models |", "|---|---|---|---|---|"]
    for r in REPOS.values():
        n = sum(1 for i in ITEMS if i.repo == r.name)
        L.append(f"| [{r.name}](https://github.com/{r.name}/tree/{r.sha}) | `{r.sha[:12]}` | {r.license_label} | {r.tier} | {n} |")
    L += ["", "## Categories", "", "| category | models | from |", "|---|---|---|"]
    for c, label in CATEGORIES.items():
        srcs = sorted({i.repo.split("/")[1] for i in by_cat[c]})
        L.append(f"| {label} | {len(by_cat[c])} | {', '.join(srcs)} |")
    L += ["", f"Folders of the CC-BY source, per category: " + "; ".join(f"{CATEGORIES[c]}: " + ", ".join(f"`{f}`" for f in fs) for c, fs in TIER2_FOLDERS.items()) + ".",
          "", "## Models", "", "| # | id | category | repository | path | licence | size | sha256 | what it is |", "|---|---|---|---|---|---|---|---|---|"]
    for k, i in enumerate(ITEMS, 1):
        r = REPOS[i.repo]
        path = i.path + (f" -> {i.zip_member}" if i.zip_member else "")
        L.append(f"| {k} | `{i.id}`{' (first pilot)' if i.first8 else ''} | {CATEGORIES[i.category]} | {r.name.split('/')[1]} | `{path}` | {r.license_label} | {human(i.size)} | "
                 f"`{i.sha256[:12]}` | {i.why} |")
    L += ["", "## Files of the sources that are not in the suite", "",
          "Every STEP file of the tier 1 repositories at their pinned commits, and of the tier 2 folders looked at, is either a",
          "model above or in this table.", "", "| repository | file or folder | reason | detail |", "|---|---|---|---|"]
    taken = {(i.repo, i.path) for i in ITEMS}
    covered: dict[int, list[str]] = {}
    for repo, paths in SOURCE_FILES.items():
        for p in paths:
            if (repo, p) not in taken:
                e = exclusion_of(repo, p)
                covered.setdefault(EXCLUDED_FILES.index(e) if e else -1, []).append(p)
    for k, e in enumerate(EXCLUDED_FILES):
        paths = covered.get(k, [])
        what = "everything else" if not paths else f"`{paths[0]}`" if len(paths) == 1 else f"`{e['match']}` ({len(paths)} files)"
        L.append(f"| {e['repo'].split('/')[1]} | {what} | {e['kind']} | {e['reason']} |")
    for p in covered.get(-1, []):
        L.append(f"| ? | `{p}` | ? | no rule covers this file |")
    L += ["", "Sources looked at and not used at all:", ""]
    L += [f"- {k}: {v}" for k, v in EXCLUDED.items()]
    L += ["", "## Notes", "",
          "* `so101_assembly` and `odri_biped_6dof` are their projects' own assembly files and contain bought-in components",
          "  (servos, motors, bearings, boards, fasteners) as bodies. The stand-alone models of such components stay out.",
          "* The plan named the pneumatic cylinders and the valve manifold of the FreeCAD library as pressure components. They",
          "  are manufacturer models under a manufacturer's own terms (`Electro-pneumatic/Cylinders/Guss&Roch/LICENCIA.MD`) and",
          "  are left out by the vendor rule. The pressure category is flanges, fittings and tanks.",
          "* CC-BY 3.0 asks for attribution: `SOURCES.md`, written beside the fetched files, links every FreeCAD-library part to",
          "  the history that names its author.",
          "* The suite was not chosen by result. Of the 62 models, 29 had been run before the rule was written: the 8 of the",
          "  first pilot and all 21 real candidates of the plan's baseline, which include the eight that do not get through",
          "  today. The other 33 had not been run."]
    return "\n".join(L) + "\n"


def suite_json(rows: list[dict]) -> str:
    """suite.json beside the fetched files: what run_pilot.py and report.py need per model (category, licence, source)."""
    keep = ("id", "file", "category", "repo", "path", "sha", "license", "tier", "sha256", "size", "first8", "status")
    return json.dumps({"suite": "pilot", "models": [{k: r.get(k) for k in keep} for r in rows]}, indent=1) + "\n"


def main(argv: list[str] | None = None, default_suite: str = "all") -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", type=Path, default=None, help="default: pilot-models/pilot-corpus (pilot-models/mit-corpus for --suite first8)")
    ap.add_argument("--suite", choices=("all", "first8"), default=default_suite)
    ap.add_argument("--dry-run", action="store_true", help="check licences (and the step.parts rule) only")
    ap.add_argument("--only", default="", help="comma-separated ids")
    ap.add_argument("--write-doc", action="store_true", help=f"rewrite {SUITE_DOC.relative_to(ROOT)} from pilot_suite.json and stop")
    a = ap.parse_args(argv)
    if a.write_doc:
        SUITE_DOC.write_text(suite_doc())
        print(f"wrote {SUITE_DOC}")
        return 0
    items = FIRST8 if a.suite == "first8" else ITEMS
    out = a.out or (FIRST8_OUT if a.suite == "first8" else DEFAULT_OUT)
    only = {s.strip() for s in a.only.split(",") if s.strip()}
    unknown = only - {i.id for i in items}
    if unknown:
        ap.error(f"unknown ids: {', '.join(sorted(unknown))} (known: {', '.join(i.id for i in items)})")
    cache: dict = {}
    rows = []
    reuse = tuple(d for d in (FIRST8_OUT, DEFAULT_OUT) if d.resolve() != out.resolve() and d.is_dir())
    for item in items:
        if only and item.id not in only:
            continue
        r = fetch_item(item, out, cache, a.dry_run, reuse)
        rows.append(r)
        print(f"{r['id']:<32} {r['status']:<22} {human(r['size']):>9}  {r['reason']}", flush=True)
    if not a.dry_run:
        out.mkdir(parents=True, exist_ok=True)
        (out / "SOURCES.md").write_text(sources_md(rows))
        (out / "suite.json").write_text(suite_json(rows))
        print(f"wrote {out / 'SOURCES.md'} and suite.json")
    bad = [r for r in rows if r["status"] == "skipped"]
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
