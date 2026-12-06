"""PILOT_REPORT.md from pilot_results.json (run_pilot.py writes both; `run_pilot.py <folder> --report-only` rebuilds
the Markdown). Pure functions over the JSON rows, so the report can be regenerated and unit-tested without a run.

Sections: executive summary and pass/warn/fail table, visual model gallery (input CAD and output mesh screenshots
side by side), stress modes, a friction log by category, and a Milestone 4 priority computed from the friction
items (each item counts toward the M4 track that would remove it; the mapping is printed with the result).
"""
from __future__ import annotations

import os
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

CATEGORIES = ["Import/Healing", "Contacts/*TIE", "Meshing/Timeouts", "Quality Verdict", "Export/Solver", "UI/UX"]

# Milestone 4 tracks and the friction tags that point at each (one item can point at more than one track)
TRACKS = {
    "swept hex (PR-23)": "hex stress mode fails or grades fail, prismatic parts whose tets fail aspect / angle gates",
    "mid-surface shells (PR-23)": "thin walls: sliver faces, tet aspect / thin-wall failures, very large tet counts, shell stress mode problems",
    "OCP / BRepCheck (PR-24b)": "import failures, healing warnings, small features, units the file declares oddly",
    "contact / inflation (PR-11 L)": "overlaps, gaps, *TIE and solver problems between bodies, inflation stress mode failures",
}

BIG_MESH = 1_000_000  # elements: a tet mesh this large on a thin part is a shell candidate
SLOW_S = 300          # seconds for one default mesh
HIGH_RSS_MB = 4096


def _g(d: Any, *keys: str, default: Any = None) -> Any:
    for k in keys:
        if not isinstance(d, dict):
            return default
        d = d.get(k)
    return default if d is None else d


def fmt(v: Any, digits: int = 3) -> str:
    if v is None or v == "":
        return "–"
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, int):
        return f"{v:,}"
    if isinstance(v, float):
        if v != v:
            return "NaN"
        if abs(v) >= 1000:
            return f"{v:,.0f}"
        return f"{v:.{digits}g}"
    return str(v)


def secs(v: Any) -> str:
    if v is None:
        return "–"
    v = float(v)
    return f"{v:.1f} s" if v < 120 else f"{v / 60:.1f} min"


def size(n: Any) -> str:
    n = n or 0
    return f"{n / 1e6:.2f} MB" if n >= 1e6 else f"{n / 1e3:.0f} KB"


def part_capped(stage: dict) -> bool:
    """Whether a failed mesh (default or stress mode) stopped at the per-part element cap."""
    d = stage.get("diagnostics") or {}
    return d.get("category") == "part_cap" or "per-part element cap" in str(stage.get("error") or "")


def overall(row: dict) -> str:
    """One-word outcome of a model: PASS / WARN / FAIL (or IMPORT FAIL, MESH FAIL, CAPPED, PART CAP).

    CAPPED: the pilot's per-model time cap killed the session. PART CAP: the mesher refused the default mesh because a
    part would pass the per-part element cap (worker/part_cap.py); not a crash or a timeout."""
    imp = _g(row, "import", "status")
    mesh = row.get("mesh") or {}
    if row.get("capped") and mesh.get("status") != "succeeded":
        return "CAPPED"
    if imp != "succeeded":
        return "IMPORT FAIL"
    if mesh.get("status") != "succeeded":
        return "PART CAP" if part_capped(mesh) else "MESH FAIL"
    v = (mesh.get("verdict") or "").upper() or "?"
    solver_bad = _g(row, "inp_validate", "status") in ("fail", "error") or _g(row, "ccx", "status") in ("fail", "timeout")
    if v == "PASS" and solver_bad:
        return "WARN"
    return v


def dedupe(lines: list[str], limit: int = 8) -> list[str]:
    c = Counter(lines)
    return [f"{t} (x{n})" if n > 1 else t for t, n in c.most_common(limit)]


# ---- friction --------------------------------------------------------------------------------------------------

def friction(rows: list[dict]) -> list[dict]:
    """Friction items: {model, category, text, tracks}."""
    items: list[dict] = []

    def add(row: dict, cat: str, text: str, *tracks: str) -> None:
        items.append({"model": row["id"], "category": cat, "text": text, "tracks": list(tracks)})

    hexT, shellT, ocpT, contactT = list(TRACKS)
    for r in rows:
        imp = r.get("import") or {}
        mesh = r.get("mesh") or {}
        if r.get("capped"):
            add(r, "Meshing/Timeouts", f"per-model cap reached after {secs(r.get('session_seconds'))}")
        if r.get("fatal"):
            add(r, "UI/UX", f"pilot session error: {r['fatal'][:200]}")
        if imp and imp.get("status") != "succeeded":
            add(r, "Import/Healing", f"import {imp.get('status')}: {(imp.get('error') or '')[:200]}", ocpT)
        for w in dedupe(imp.get("warnings") or [], 5):
            add(r, "Import/Healing", f"healing/topology warning: {w[:200]}", ocpT)
        sf = _g(imp, "small_features", "by_kind", default={})
        if sf:
            add(r, "Import/Healing", "small features: " + ", ".join(f"{n} {k}" for k, n in sorted(sf.items())),
                *([ocpT] + ([shellT] if sf.get("sliver_face") else [])))
        if imp.get("source_units") and imp.get("units") and imp["source_units"] != imp["units"]:
            add(r, "Import/Healing", f"file declares {imp['source_units']}, converted to {imp['units']} (check the model size {fmt(_g(imp, 'diagonal'))} {imp['units']} diagonal)")
        inter = imp.get("interfaces") or {}
        if inter.get("overlap"):
            add(r, "Contacts/*TIE", f"{inter['overlap']} overlapping body pair(s) (interference)", contactT)
        gaps = imp.get("gaps") or {}
        if gaps.get("count"):
            add(r, "Contacts/*TIE", f"{gaps['count']} gap(s) below {fmt(gaps.get('tolerance'))} {imp.get('units', '')} (min {fmt(gaps.get('min_distance'))})", contactT)
        if (imp.get("bodies") or 0) > 1 and not inter.get("contact") and not inter.get("overlap"):
            add(r, "Contacts/*TIE", f"{imp['bodies']} bodies but no contact detected: bodies float free in the deck", contactT)
        if imp.get("status") == "succeeded":
            st = mesh.get("status")
            if st and st != "succeeded":
                diag = mesh.get("diagnostics") or {}
                add(r, "Meshing/Timeouts", f"default mesh {st}: {(mesh.get('error') or diag.get('message') or '')[:200]}"
                    + (f" [{diag.get('category')}]" if diag.get("category") else ""), ocpT)
            for t in mesh.get("retries") or []:
                add(r, "Meshing/Timeouts", f"automatic retry: {t[:200]}")
            if (mesh.get("wall_seconds") or 0) > SLOW_S:
                add(r, "Meshing/Timeouts", f"slow default mesh: {secs(mesh['wall_seconds'])}")
            if (mesh.get("peak_rss_mb") or 0) > HIGH_RSS_MB:
                add(r, "Meshing/Timeouts", f"worker peak RSS {fmt(mesh['peak_rss_mb'])} MB")
            if (mesh.get("elements") or 0) > BIG_MESH:
                add(r, "Meshing/Timeouts", f"{fmt(mesh['elements'])} elements at fineness 0.5", shellT)
            v = mesh.get("verdict")
            if v in ("warn", "fail"):
                rules = ", ".join(f"{g['id']} {fmt(g['count'])}" for g in mesh.get("gate_rules") or [])
                tracks = []
                if any(k in rules for k in ("aspect", "angle", "edge_ratio")):
                    tracks += [hexT, shellT]
                add(r, "Quality Verdict", f"verdict {v.upper()}: {rules or 'see quality report'} (worst SICN {fmt(_g(mesh, 'worst', 'sicn'))}, EQ {fmt(_g(mesh, 'worst', 'element_quality'))})", *tracks)
        for s in r.get("stress") or []:
            track = {"hex": hexT, "shell": shellT, "inflation": contactT}.get(s.get("mode"), "")
            if s.get("status") != "succeeded":
                d = s.get("diagnostics") or {}
                add(r, "Meshing/Timeouts", f"--try-{s.get('mode')} {s.get('status')}: {(s.get('error') or d.get('message') or '')[:200]}", track)
            elif s.get("verdict") == "fail":
                add(r, "Quality Verdict", f"--try-{s.get('mode')} meshes but grades FAIL (worst SICN {fmt(_g(s, 'worst', 'sicn'))})", track)
        iv = r.get("inp_validate") or {}
        if iv.get("status") in ("fail", "error"):
            names = ", ".join(c["name"] for c in iv.get("failed") or []) or iv.get("error", "")
            add(r, "Export/Solver", f"inp_validate {iv['status']}: {names[:200]}", *([contactT] if "tie" in names.lower() or "surface" in names.lower() else []))
        if mesh.get("deck_error"):
            add(r, "Export/Solver", f"deck export failed: {mesh['deck_error'][:200]}")
        cx = r.get("ccx") or {}
        if cx.get("status") in ("fail", "timeout"):
            add(r, "Export/Solver", f"ccx {cx['status']}: {'; '.join((cx.get('findings') or []) + (cx.get('errors') or []))[:240] or cx.get('reason', '')}",
                *([contactT] if any("singular" in f for f in cx.get("findings") or []) else []))
        elif cx.get("status") == "warn":
            add(r, "Export/Solver", f"ccx warnings: {'; '.join(cx.get('warnings') or [])[:240]}")
        for e in dedupe(_g(r, "ui", "console_errors", default=[]), 3):
            add(r, "UI/UX", f"browser error: {e[:200]}")
        for n in r.get("notes") or []:
            add(r, "UI/UX", n[:240])
        shots = r.get("screenshots") or {}
        for k in ("input", "output"):
            s = shots.get(k)
            if imp.get("status") == "succeeded" and (not s or not s.get("variety")):
                add(r, "UI/UX", f"{k} screenshot missing or blank")
    return items


def m4_priority(items: list[dict]) -> list[tuple[str, int, list[str]]]:
    score: dict[str, int] = {t: 0 for t in TRACKS}
    models: dict[str, set[str]] = defaultdict(set)
    for it in items:
        for t in it["tracks"]:
            if t in score:
                score[t] += 1
                models[t].add(it["model"])
    return sorted(((t, score[t], sorted(models[t])) for t in TRACKS), key=lambda x: (-x[1], -len(x[2])))


# ---- markdown ----------------------------------------------------------------------------------------------------

def rel(out: Path, p: str | None) -> str | None:
    if not p:
        return None
    try:
        return os.path.relpath(p, out)
    except ValueError:
        return p


def img(out: Path, shot: dict | None, alt: str) -> str:
    p = rel(out, (shot or {}).get("path"))
    return f'<img src="{p}" alt="{alt}" width="420">' if p else "_no screenshot_"


def render(out: Path, data: dict) -> str:
    rows: list[dict] = data.get("models") or []
    items = friction(rows)
    L: list[str] = [f"# {data.get('title') or 'Pilot report'}", ""]
    L.append(f"Generated {data.get('generated_at', '')} from `{data.get('folder', '')}` at commit `{data.get('git') or '?'}`, "
             f"{len(rows)} model(s), {secs(data.get('total_seconds'))} in total. Default mesh: quadratic tets (C3D10), fineness 0.5, "
             "automatic sizes, server mode. Options: " + ", ".join(f"{k}={v}" for k, v in (data.get("options") or {}).items()) + ".")
    L.append("")

    # executive summary
    outcomes = Counter(overall(r) for r in rows)
    L += ["## Executive summary", ""]
    L.append(", ".join(f"**{n} {k}**" for k, n in sorted(outcomes.items())) + f" out of {len(rows)} models. "
             f"{sum(1 for r in rows if _g(r, 'import', 'status') == 'succeeded')} imported, "
             f"{sum(1 for r in rows if _g(r, 'mesh', 'status') == 'succeeded')} meshed, "
             f"{sum(1 for r in rows if _g(r, 'inp_validate', 'status') == 'pass')} decks passed `inp_validate`, "
             f"{sum(1 for r in rows if _g(r, 'ccx', 'status') in ('pass', 'warn'))} ran in `ccx`. "
             f"{len(items)} friction items (section below).")
    L.append("")
    L.append("| model | result | bodies | faces | import | elements | DOF | verdict | worst SICN | worst EQ | inp_validate | ccx | mesh time | peak RSS |")
    L.append("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for r in rows:
        imp, m = r.get("import") or {}, r.get("mesh") or {}
        L.append(f"| [{r['id']}](#{r['id'].lower()}) | **{overall(r)}** | {fmt(imp.get('bodies'))} | {fmt(imp.get('faces'))} | {secs(imp.get('wall_seconds'))} | "
                 f"{fmt(m.get('elements'))} | {fmt(m.get('dof'))} | {(m.get('verdict') or m.get('status') or '–')} | {fmt(_g(m, 'worst', 'sicn'))} | "
                 f"{fmt(_g(m, 'worst', 'element_quality'))} | {_g(r, 'inp_validate', 'status', default='–')} | {_g(r, 'ccx', 'status', default='–')} | "
                 f"{secs(m.get('wall_seconds'))} | {fmt(m.get('peak_rss_mb'))} MB |")
    L.append("")

    # gallery
    L += ["## Visual model gallery", ""]
    for r in rows:
        imp, m, shots = r.get("import") or {}, r.get("mesh") or {}, r.get("screenshots") or {}
        L += [f"### {r['id']}", ""]
        L.append(f"`{Path(r.get('file', '')).name}`, {size(r.get('bytes'))}, result **{overall(r)}**.")
        L.append("")
        L.append("| Input (Imported CAD) | Output (Mesh & Quality) |")
        L.append("|---|---|")
        L.append(f"| {img(out, shots.get('input'), r['id'] + ' input')} | {img(out, shots.get('output'), r['id'] + ' output')} |")
        L.append("")
        if shots.get("extra"):
            L.append(f"{img(out, shots['extra'], r['id'] + ' detail')}  ")
            L.append(f"_{shots['extra'].get('kind', '')}_")
            L.append("")
        w = m.get("worst") or {}
        inter, gaps = imp.get("interfaces") or {}, imp.get("gaps") or {}
        L.append(f"- **Import:** {imp.get('status', '–')} in {secs(imp.get('wall_seconds'))}; units {imp.get('units', '–')}"
                 + (f" (file: {imp['source_units']})" if imp.get("source_units") and imp.get("source_units") != imp.get("units") else "")
                 + f"; {fmt(imp.get('bodies'))} bodies, {fmt(imp.get('faces'))} faces, {fmt(imp.get('edges'))} edges, {fmt(imp.get('vertices'))} vertices; "
                 f"diagonal {fmt(imp.get('diagonal'))} {imp.get('units', '')}.")
        names = imp.get("body_names") or []
        if names:
            more = (imp.get("bodies") or 0) - len(names)
            L.append(f"- **Body names:** {', '.join('`' + n + '`' for n in names[:12])}" + (f" and {len(names) - 12 + max(more, 0)} more" if len(names) > 12 or more > 0 else "")
                     + (f"; NS_ tags: {', '.join(t['name'] for t in imp.get('ns_tags') or [])}" if imp.get("ns_tags") else "; no `NS_` tags."))
        sf = _g(imp, "small_features", "by_kind", default={})
        L.append(f"- **Healing / features:** {', '.join(f'{n} {k}' for k, n in sf.items()) or 'no small features'}; "
                 f"{len(imp.get('warnings') or [])} warning(s); interfaces: {fmt(inter.get('contact'))} contact, {fmt(inter.get('overlap'))} overlap, "
                 f"{fmt(inter.get('tied'))} tied; gaps < {fmt(gaps.get('tolerance'))}: {fmt(gaps.get('count'))}.")
        rec = r.get("recipe")
        if rec:
            parts = []
            for st in rec.get("steps") or []:
                if st.get("kind") == "defeature":
                    parts.append(f"text / logo defeature: {fmt(st.get('features_removed'))} of {fmt(st.get('features_found'))} features removed, faces "
                                 f"{fmt(st.get('faces_before'))} to {fmt(st.get('faces_after'))}, volume {st.get('volume_delta_percent', 0):+.4f} %, valid {st.get('valid')}, {secs(st.get('seconds'))}")
                elif st.get("skipped"):
                    parts.append(f"virtual topology: {st['skipped']}")
                else:
                    parts.append(f"virtual topology at {fmt(st.get('limit'))}: {fmt(st.get('strip_faces'))} strip faces and {fmt(st.get('short_edges'))} short edges suppressed, "
                                 f"largest deviation {fmt(st.get('max_deviation'))}, {secs(st.get('seconds'))}")
            L.append(f"- **Automatic recipe (applied after import):** {'; '.join(parts)}. Volume against the part as imported: "
                     f"{rec.get('volume_delta_percent') if rec.get('volume_delta_percent') is not None else '–'} %; faces {fmt(rec.get('faces_before'))} to {fmt(rec.get('faces_after'))}."
                     + (f" Error: {rec['error']}" if rec.get("error") else ""))
        if m:
            if m.get("status") == "succeeded":
                L.append(f"- **Default mesh:** {fmt(m.get('elements'))} elements ({', '.join(f'{k} {fmt(v)}' for k, v in (m.get('element_counts') or {}).items())}), "
                         f"{fmt(m.get('dof'))} DOF, verdict **{(m.get('verdict') or '?').upper()}** "
                         f"({fmt(m.get('failed_elements'))} failed, {fmt(m.get('warned_elements'))} warned); {secs(m.get('wall_seconds'))}, peak worker RSS {fmt(m.get('peak_rss_mb'))} MB"
                         + (f", retries: {'; '.join(m['retries'])}" if m.get("retries") else "") + ".")
                L.append(f"- **Worst metrics:** EQ {fmt(w.get('element_quality'))}, SICN {fmt(w.get('sicn'))}, Jacobian {fmt(w.get('jacobian'))}, "
                         f"aspect {fmt(w.get('aspect'))}, dihedral {fmt(w.get('min_angle'))}° to {fmt(w.get('max_angle'))}°.")
            else:
                d = m.get("diagnostics") or {}
                L.append(f"- **Default mesh:** {m.get('status', '–')} after {secs(m.get('wall_seconds'))}: {m.get('error') or d.get('message') or ''}"
                         + (f" (hint: {d.get('hint')})" if d.get("hint") else ""))
        iv, cx = r.get("inp_validate"), r.get("ccx")
        if iv:
            L.append(f"- **inp_validate:** {iv['status']} ({fmt(iv.get('checks'))} checks)" + (f"; failed: {', '.join(c['name'] for c in iv.get('failed') or [])}" if iv.get("failed") else "") + (f"; {iv['error']}" if iv.get("error") else ""))
        if cx:
            extra = "; ".join((cx.get("findings") or []) + (cx.get("errors") or [])[:3] + (cx.get("warnings") or [])[:3]) or cx.get("reason", "")
            L.append(f"- **ccx quick check:** {cx['status']}" + (f" in {secs(cx.get('seconds'))}" if cx.get("seconds") is not None else "") + (f"; {extra}" if extra else ""))
        L.append("")

    # stress modes
    stress = [(r["id"], s) for r in rows for s in r.get("stress") or []]
    if stress:
        L += ["## Stress modes", "", "| model | mode | status | elements | verdict | worst SICN | time | peak RSS | note |", "|---|---|---|---|---|---|---|---|---|"]
        for mid, s in stress:
            note = (s.get("error") or _g(s, "diagnostics", "message") or "; ".join((s.get("warnings") or [])[:2]) or "")[:160].replace("|", "/")
            L.append(f"| {mid} | {s.get('mode')} | {'part cap' if s.get('status') != 'succeeded' and part_capped(s) else s.get('status')} | {fmt(s.get('elements'))} | {s.get('verdict') or '–'} | {fmt(_g(s, 'worst', 'sicn'))} | "
                     f"{secs(s.get('wall_seconds'))} | {fmt(s.get('peak_rss_mb'))} MB | {note} |")
        L.append("")

    # friction log
    L += ["## Friction log", ""]
    by = defaultdict(list)
    for it in items:
        by[it["category"]].append(it)
    for c in CATEGORIES:
        L.append(f"### {c} ({len(by[c])})")
        L.append("")
        L += [f"- **{it['model']}**: {it['text']}" for it in by[c]] or ["- none"]
        L.append("")

    # M4 recommendation
    pr = m4_priority(items)
    L += ["## Milestone 4 priority recommendation", ""]
    if pr and pr[0][1] > 0:
        top = pr[0]
        L.append(f"Recommended first: **{top[0]}**, with {top[1]} friction item(s) across {len(top[2])} model(s) ({', '.join(top[2])}).")
    else:
        L.append("No friction item points at a Milestone 4 track in this run; pick by roadmap order.")
    L += ["", "| track | friction items | models | what counts toward it |", "|---|---|---|---|"]
    L += [f"| {t} | {n} | {', '.join(ms) or '–'} | {TRACKS[t]} |" for t, n, ms in pr]
    L.append("")
    L.append("Scores count the friction items above that each track would remove (an item can count for two tracks). "
             "Small samples: read the items, not only the totals.")
    L.append("")
    if data.get("sources_md"):
        L += ["## Sources", "", "The input folder's SOURCES.md:", ""]
        L += ["> " + ln if ln else ">" for ln in data["sources_md"].strip().splitlines()]
        L.append("")
    return "\n".join(L)


def write(out: Path, data: dict) -> Path:
    p = Path(out) / "PILOT_REPORT.md"
    p.write_text(render(Path(out), data))
    return p
