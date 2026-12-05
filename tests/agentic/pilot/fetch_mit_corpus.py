#!/usr/bin/env python3
"""Fetch the MIT pilot corpus: 8 real-world STEP files from 5 MIT (or MIT/Apache-2.0) GitHub repos, each at a pinned
commit SHA, into pilot-models/mit-corpus/ (gitignored). Plan: docs/qa-audit/PRE_BETA_PLAN.md section 2.

    python3 -I tests/agentic/pilot/fetch_mit_corpus.py             # licences + downloads + SOURCES.md
    python3 -I tests/agentic/pilot/fetch_mit_corpus.py --dry-run   # licence checks only, nothing downloaded
    python3 -I tests/agentic/pilot/fetch_mit_corpus.py --only gt2_pulley_20t,foxtrot_cube_hole

For every repo the LICENSE text at the pinned SHA must be MIT (foxtrot: MIT and Apache-2.0, dual). For step.parts the
part must also be project-original (MIT-original rule below). Every file must match its pinned sha256 and start with
`ISO-10303-21;`. A failed check skips that file and says why; nothing is ever substituted from another source.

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

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_OUT = ROOT / "pilot-models" / "mit-corpus"
RAW = "https://raw.githubusercontent.com"
MEDIA = "https://media.githubusercontent.com/media"
MAX_BYTES = 64 * 1024 * 1024  # largest accepted download or zip member (KRC STEP is 36.8 MB)

MIT_GRANT = "Permission is hereby granted, free of charge, to any person obtaining a copy"
MIT_WARRANTY = 'THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND'
APACHE_TITLE = "Apache License"
APACHE_VERSION = "Version 2.0, January 2004"


@dataclass(frozen=True)
class Repo:
    name: str
    sha: str
    licenses: tuple[str, ...]  # LICENSE files to check at the SHA
    license_label: str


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


REPOS = {
    "rickb3n/EM_GMN50_3D_Models": Repo("rickb3n/EM_GMN50_3D_Models", "e44f4a7edb18d41307e1d87795cdb859f52480b8", ("LICENSE",), "MIT"),
    "KoshiroRobot/KRC-Actuator": Repo("KoshiroRobot/KRC-Actuator", "5abb8482171ed2bd76223d1bfe3baabb3d0889c9", ("LICENSE",), "MIT"),
    "KoalbyMQP/Hardware-Parts": Repo("KoalbyMQP/Hardware-Parts", "168224b00089b72e359ddeb55ecad32c48786bf7", ("LICENSE",), "MIT"),
    "Formlabs/foxtrot": Repo("Formlabs/foxtrot", "69fb37688892246e670fc08eb60b7d3a92d70d3f", ("LICENSE-MIT", "LICENSE-APACHE"), "MIT OR Apache-2.0"),
    "earthtojake/step.parts": Repo("earthtojake/step.parts", "c6113328a5695b976a010a203a90fe86191769bf", ("LICENSE",), "MIT (project-original part)"),
}

ITEMS = [
    Item("impeller_gmn50", "rickb3n/EM_GMN50_3D_Models", "Girante_GMN50_v2.step", False,
         "108a9c32124e4558d6a3a858a64059e65eff6b032c2937fb46efd1ef4ca30832", 2333833, "circulator pump impeller: curved blades, NURBS"),
    Item("krc_actuator", "KoshiroRobot/KRC-Actuator", "cad/KRC_Actuator.zip", False,
         "85ad9c97aecfdecec0a7e0e07c9e2ee60b7b3a0ff53f520d27dc3522fe5e012a", 36822171,
         "large multi-body actuator assembly: tight clearances, *TIE", zip_member="KRC_Actuator.step",
         zip_sha256="3ceb5b17b630754fee974d5465e36f7eaba2f8d2cee86b4744475f87425ba5db"),
    Item("chess_clock", "KoalbyMQP/Hardware-Parts", "Chess/Chess clock/CLOCK.step", True,
         "73f2ee1b871970af9c0a3e384df95d446ebf4bdbb15537e434da009f9d4db1f3", 216818, "small multi-part assembly, STEP product names"),
    Item("knight", "KoalbyMQP/Hardware-Parts", "Chess/Pieces/Knight/Knight.step", True,
         "f4b9f346801b17deb186e23200efee7106d4feacbb51470d4963c8417161e63f", 695789, "organic free-form surfaces"),
    Item("foxtrot_abstract_pca", "Formlabs/foxtrot", "examples/abstract_pca.step", False,
         "ce657edd78efaa32b4df148d6e3df7272474a35b8f193475156957aacb440a18", 19177, "trimmed-NURBS test fixture"),
    Item("foxtrot_cube_hole", "Formlabs/foxtrot", "examples/cube_hole.step", False,
         "e94a62c2551e6758ffb60922599f365b603e07f2690866855e9b56e4448408cf", 9243, "minimal trimmed hole"),
    Item("heatsink_w50_l100", "earthtojake/step.parts", "catalog/step/extruded_heatsink_profile_w50_l0100.step", True,
         "081f54b5a1cfbfa07815532beef89b346abead3bb2945e957216e63780b91100", 215069, "extruded heatsink: thin fins, proximity",
         step_parts_id="extruded_heatsink_profile_w50_l0100"),
    Item("gt2_pulley_20t", "earthtojake/step.parts", "catalog/step/gt2_pulley_20t_bore5_w6.step", True,
         "93ca4c8cffe3471c06db2171fc20222948fc63ae07c472aaf13a393136ad3d56", 24420, "GT2 pulley: teeth, flanges, small features",
         step_parts_id="gt2_pulley_20t_bore5_w6"),
]

# Sources that were requested but are excluded (PRE_BETA_PLAN section 2): never fetched, never substituted.
EXCLUDED = {
    "UCSDMorimotoLab/unified-actuation-hardware": "all STEP files are vendor catalog models (Maxon, Nanotec)",
    "KoalbyMQP/Hardware-Parts 3421-0014-0060 assembly.STEP": "vendor part number (SolidWorks 2016 export)",
    "archimedes-market/parametric-bracket-library": "no STEP committed; generating needs CadQuery/OCP",
    "MIT-Senseable-City-Lab/octopus-fabrication": "STL only, no STEP",
    "FabriCAD, Faze4, occt-import-js": "not MIT",
}

STEP_HEADER_MARKERS = re.compile(rb"SPDX-License-Identifier|KiCad|FreeCAD", re.I)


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


def check_license_text(name: str, text: str) -> str | None:
    """None when the file is the expected licence text, else why not."""
    if name == "LICENSE-APACHE":
        return None if APACHE_TITLE in text and APACHE_VERSION in text else "LICENSE-APACHE is not the Apache-2.0 text"
    if MIT_GRANT not in text or MIT_WARRANTY not in text.upper():
        return f"{name} is not the MIT licence text"
    return None


def check_repo(repo: Repo, cache: dict) -> dict:
    """Licence verdict of a repo at its SHA (cached per run)."""
    if repo.name in cache:
        return cache[repo.name]
    out = {"ok": True, "license": repo.license_label, "notes": [], "copyright": None}
    for lic in repo.licenses:
        try:
            text = get(url_for(repo, lic, False), limit=1 << 20).decode("utf-8", "replace")
        except CheckFailed as e:
            out["ok"] = False
            out["notes"].append(str(e))
            continue
        why = check_license_text(lic, text)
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


def fetch_item(item: Item, out: Path, cache: dict, dry: bool) -> dict:
    repo = REPOS[item.repo]
    row = {"id": item.id, "repo": repo.name, "path": item.path + (f" -> {item.zip_member}" if item.zip_member else ""), "sha": repo.sha,
           "license": repo.license_label, "file": f"{item.id}.step", "size": None, "sha256": item.sha256, "why": item.why, "status": "ok", "reason": ""}
    try:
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
        if dest.exists() and hashlib.sha256(dest.read_bytes()).hexdigest() == item.sha256:
            data = dest.read_bytes()
            row["cached"] = True
        else:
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


def sources_md(rows: list[dict]) -> str:
    lines = [
        "# MIT pilot corpus: sources",
        "",
        "Written by `tests/agentic/pilot/fetch_mit_corpus.py`. Every file comes from a repo whose LICENSE at the pinned",
        "commit is MIT (foxtrot: MIT OR Apache-2.0); step.parts parts also pass the MIT-original rule. Do not commit",
        "these files (pilot-models/ is gitignored).",
        "",
        "| file | repo | path | pinned commit | licence (verified) | size | sha256 | status |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        st = r["status"] if not r["reason"] else f"{r['status']}: {r['reason']}"
        lines.append(f"| `{r['file']}` | [{r['repo']}](https://github.com/{r['repo']}/tree/{r['sha']}) | `{r['path']}` | `{r['sha'][:12]}` | "
                     f"{r['license']}{' (' + r['copyright'] + ')' if r.get('copyright') else ''} | {human(r['size'])} | `{r['sha256'][:16]}…` | {st} |")
    lines += ["", "Excluded sources (never fetched, never substituted):", ""]
    lines += [f"- {k}: {v}" for k, v in EXCLUDED.items()]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--dry-run", action="store_true", help="check licences (and the step.parts rule) only")
    ap.add_argument("--only", default="", help="comma-separated ids")
    a = ap.parse_args(argv)
    only = {s.strip() for s in a.only.split(",") if s.strip()}
    unknown = only - {i.id for i in ITEMS}
    if unknown:
        ap.error(f"unknown ids: {', '.join(sorted(unknown))} (known: {', '.join(i.id for i in ITEMS)})")
    cache: dict = {}
    rows = []
    for item in ITEMS:
        if only and item.id not in only:
            continue
        r = fetch_item(item, a.out, cache, a.dry_run)
        rows.append(r)
        print(f"{r['id']:<22} {r['status']:<22} {human(r['size']):>9}  {r['reason']}", flush=True)
    if not a.dry_run:
        a.out.mkdir(parents=True, exist_ok=True)
        (a.out / "SOURCES.md").write_text(sources_md(rows))
        print(f"wrote {a.out / 'SOURCES.md'}")
    bad = [r for r in rows if r["status"] == "skipped"]
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
