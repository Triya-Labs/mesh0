"""Fasteners in the topology report (Wave D PR-D5): `GeometryTopology.fasteners`.

The recognition is the OCP kernel's (geometry_kernel/fasteners.py: candidates by name and by shape, the context test,
groups). This module carries its result into the report in the report's own tags and words:

* gmsh path (the default import): the bodies are those of the BREP export the sweep analysis already reads in its
  helper process (worker/sweep_report.analyse_brep), so the kernel is loaded once and never in the worker itself.
* instanced path (large assemblies): shapes are judged once per prototype and the context per instance; the analysis
  runs after "geometry ready", beside the interface checks, so the time to geometry ready does not grow.
* a single body, a mesh file or a server without the kernel: the report says so (status "not_analysed").

Nothing here changes the model and nothing is idealised: the report lists candidates with their evidence and the
groups that are pre-selected for the Connections panel. A failure never fails the import.

Report: {"status": "done" | "not_analysed" | "checking", "reason" when not analysed,
  "summary": {"bodies", "candidates", "groups", "joints", "seated", "preselected_bodies", "named", "by_class",
              "by_kind", "not_preselected", "prototypes", "budget_s" when the budget ran out},
  "groups": [{"id" (from 1), "kind": "bolt_nut" | "screw" | "stud_nut" | "seated_screw", "joint", "label",
              "bolt", "washers", "washers_head" (those under the head), "nut", "insert", "clamped", "threaded",
              "loose": body tags,
              "bodies": the fastener bodies an idealisation would take out, "axis": {"point", "direction"},
              "shank_radius", "shank_length", "head_radius", "grip_length", "gap", "countersunk", "drive",
              "bearing": [{"side", "kind", "body", "faces": face tags, "centre", "normal", "inner_radius",
                           "outer_radius", "length"}], "preselected", "evidence": {"name", "shape", "context"}}],
  "candidates": [{"body", "name", "class", "name_class", "shape_class", "by_name", "by_shape",
                  "context": "passed" | "member" | "failed" | "not_analysed", "reason": {"code", "text"} | None,
                  "group": id | None, "preselected", "axis", "shank_radius", "length"}],
  "engine", "api"}.
No times in it (two imports of one file give the same report): they are stage_seconds "fasteners".

This module imports neither gmsh nor OCP at import time.
"""
from __future__ import annotations

from typing import Any

NOT_ANALYSED = {
    "single_body": "The model has one body: fasteners are looked for in assemblies.",
    "mesh_source": "The bodies come from a mesh file, which has no CAD faces: fastener recognition needs STEP, IGES or BREP geometry.",
    "no_kernel": "The OCP geometry kernel is not installed on this server, so fasteners were not looked for.",
    "error": "The fastener analysis failed",
    "unfinished": "The fastener analysis did not finish",
}
KIND_WORDS = {"bolt_nut": "bolt and nut", "screw": "screw", "stud_nut": "stud and nut", "seated_screw": "screw that holds nothing"}
THREAD_WORDS = {"wall": "a threaded hole of", "embedded": "the material of (no hole is drawn)", "ring": "", "cone": ""}
ROUND = 9


def not_analysed(code: str, detail: str = "") -> dict[str, Any]:
    return {"status": "not_analysed", "reason": NOT_ANALYSED[code] + (f" ({detail})." if detail else ""), "code": code,
            "summary": None, "groups": [], "candidates": []}


def checking() -> dict[str, Any]:
    """What the report holds between "geometry ready" and the end of the follow-on checks (instanced imports)."""
    return {"status": "checking", "summary": None, "groups": [], "candidates": []}


def _r(v: Any) -> Any:
    """Numbers as the report carries them: rounded, no negative zero."""
    if isinstance(v, float):
        return round(v, ROUND) + 0.0
    if isinstance(v, (list, tuple)):
        return [_r(x) for x in v]
    if isinstance(v, dict):
        return {k: _r(x) for k, x in v.items()}
    return v


def _g(v: float) -> str:
    return f"{v:.4g}"


def in_report_tags(result: dict[str, Any], body_tag: Any, face_tag: Any, names: list[str], engine: str = "") -> dict[str, Any]:
    """The kernel's result (body indices from 0, faces numbered within their body) as the report's `fasteners` entry.
    body_tag(index) gives the report's body tag; face_tag(index, local face) the report's face tag or None; names:
    the report's body names by index."""
    from ..geometry_kernel import KERNEL_API
    from ..geometry_kernel.fasteners import REASONS

    def name(i: int | None) -> str:
        return "" if i is None else (names[i] or f"Body {body_tag(i)}")

    def faces(i: int, local: list[int]) -> list[int]:
        out = [face_tag(i, j) for j in local]
        return sorted(t for t in out if t is not None)

    groups = []
    for k, g in enumerate(result["groups"], start=1):
        bearing = [{"side": b["side"], "kind": b["kind"], "body": body_tag(b["body"]), "faces": faces(b["body"], b["faces"]),
                    "centre": _r(b["centre"]), "normal": _r(b["normal"]), "inner_radius": _r(b["inner_radius"]),
                    "outer_radius": _r(b["outer_radius"]), "length": _r(b["length"])} for b in g["bearing"]]
        d = 2.0 * g["shank_radius"]
        first = g["bearing"][0]["body"]
        if not g["joint"]:
            label = f"{name(g['bolt'])}: seated in {name(g['threaded'])}, holds nothing"
            context = (f"The head bears on {name(first)} and the shank sits in a hole of the same body; no second body is clamped "
                       "in this model. Pre-selected to be left out, not to become a connection.")
        else:
            end = g["bearing"][-1]
            if g["nut"] is not None and g["kind"] != "stud_nut":
                tail = f"ends in the nut {name(g['nut'])}"
            elif g["kind"] == "stud_nut":
                tail = f"is screwed into {name(g['threaded'])} and carries the nut {name(g['nut'])}"
            elif g["insert"] is not None:
                tail = f"ends in the insert {name(g['insert'])}"
            else:
                tail = f"ends in {THREAD_WORDS.get(end['kind'], '')} {name(g['threaded'])}".replace("  ", " ")
            through = [name(b) for b in g["clamped"]]
            parts = sorted({name(b) for b in g["clamped"]} | ({name(g["threaded"])} if g["threaded"] is not None else set()))
            label = f"{name(g['bolt'])}: {' + '.join(parts) if parts else 'joint'}"
            context = (f"{'The nut' if g['kind'] == 'stud_nut' else 'The head'}"
                       f"{' (over ' + ('a washer' if len(g['washers_head']) == 1 else str(len(g['washers_head'])) + ' washers') + ')' if g['washers_head'] else ''}"
                       f" bears on {name(first)}; the shank passes through {', '.join(through) if through else 'no clamped part'} and {tail}.")
            if g.get("gap"):
                context += f" It spans a gap of {_g(g['gap'])}" + (f" and carries {', '.join(name(b) for b in g['loose'])} loose on the shank." if g["loose"] else ".")
        nc = result["candidates_by_body"][g["bolt"]]
        evidence = {
            "name": f"named \"{name(g['bolt'])}\"" + (f" ({nc['name_class']})" if nc["name_class"] else ": the name says nothing"),
            "shape": (f"headless shank, diameter {_g(d)}, length {_g(g['shank_length'])}" if g["kind"] == "stud_nut" else
                      f"shank diameter {_g(d)}, length {_g(g['shank_length'])}, {'countersunk ' if g['countersunk'] else ''}head diameter "
                      f"{_g(2.0 * g['head_radius'])}{', with a drive' if g.get('drive') else ''}"),
            "context": context,
        }
        groups.append({
            "id": k, "kind": g["kind"], "joint": bool(g["joint"]), "label": label, "bolt": body_tag(g["bolt"]),
            "washers": [body_tag(b) for b in g["washers"]], "washers_head": [body_tag(b) for b in g["washers_head"]], "nut": None if g["nut"] is None else body_tag(g["nut"]),
            "insert": None if g["insert"] is None else body_tag(g["insert"]), "clamped": [body_tag(b) for b in g["clamped"]],
            "threaded": None if g["threaded"] is None else body_tag(g["threaded"]), "loose": [body_tag(b) for b in g.get("loose", [])],
            "bodies": [body_tag(b) for b in g["bodies"]], "axis": _r(g["axis"]), "shank_radius": _r(g["shank_radius"]),
            "shank_length": _r(g["shank_length"]), "head_radius": _r(g["head_radius"]), "grip_length": _r(g["grip_length"]),
            "gap": _r(g.get("gap", 0.0)), "countersunk": bool(g["countersunk"]), "drive": bool(g.get("drive")), "bearing": bearing,
            "preselected": bool(g["preselected"]), "evidence": evidence})
    candidates = []
    for c in result["candidates"]:
        reason = None
        if c["reason"]:
            text = REASONS.get(c["reason"], c["reason"])
            if c["detail"].get("gap") is not None:
                text += f" (gap {_g(c['detail']['gap'])})"
            if c["detail"].get("bodies"):
                text += f" (in {', '.join(name(b) for b in c['detail']['bodies'][:3])})"
            reason = {"code": c["reason"], "text": text[0].upper() + text[1:] + "."}
        candidates.append({
            "body": body_tag(c["body"]), "name": name(c["body"]), "class": c["class"], "name_class": c["name_class"],
            "shape_class": c["shape_class"], "by_name": bool(c["by_name"]), "by_shape": bool(c["by_shape"]), "context": c["context"],
            "reason": reason, "group": None if c["group"] is None else c["group"] + 1, "preselected": bool(c["preselected"]),
            "axis": _r(c["axis"]), "shank_radius": _r(c["shank_radius"]), "length": _r(c["length"])})
    s = dict(result["summary"])
    s.pop("seconds", None)
    by_kind: dict[str, int] = {}
    for g in groups:
        by_kind[g["kind"]] = by_kind.get(g["kind"], 0) + 1
    s.update(joints=sum(1 for g in groups if g["joint"]), seated=sum(1 for g in groups if not g["joint"]), by_kind=dict(sorted(by_kind.items())))
    return {"status": "done", "summary": s, "groups": groups, "candidates": candidates, "engine": engine, "api": KERNEL_API}


def analyse(solids: list[Any], names: list[str], body_tag: Any, face_tag: Any, proto: list[int] | None = None,
            matrix: list[list[float]] | None = None, mass: dict[int, dict[str, Any]] | None = None,
            budget_s: float | None = None) -> tuple[dict[str, Any], float]:
    """Run the kernel's recognition and return (report entry, seconds). Loads OCP: kernel processes only."""
    from ..geometry_kernel import _ocp as K
    from ..geometry_kernel import fasteners

    result = fasteners.analyse(solids, names, proto, matrix, budget_s=fasteners.BUDGET_S if budget_s is None else budget_s, mass=mass)
    result["candidates_by_body"] = {c["body"]: c for c in result["candidates"]}
    seconds = float(result["summary"].get("seconds", 0.0))
    return in_report_tags(result, body_tag, face_tag, names, engine=f"ocp {K.ocp_version()}"), seconds


def analyse_prototypes(prep: Any, rows: dict[str, list[dict[str, Any]]]) -> tuple[dict[str, Any], float]:
    """Instanced path: shapes judged once per prototype of a prepared assembly, context per instance. Tags are the
    prototype's local face numbers plus the body's offsets, as in instanced.topology_rows."""
    bodies = rows["bodies"]
    if len(bodies) < 2:
        return not_analysed("single_body"), 0.0
    fo = prep.offsets["face"]
    mass = {p: m["raw"]["volume"] for p, m in (prep.measures or {}).items() if m and m.get("raw")}
    try:
        return analyse(prep.final, [b["name"] for b in bodies], lambda i: i + 1, lambda i, j: int(fo[i]) + j,
                       proto=prep.proto, matrix=prep.matrix, mass=mass)
    except Exception as e:   # a report: never a failed import
        return not_analysed("error", f"{type(e).__name__}: {e}"), 0.0


def log_line(report: dict[str, Any] | None) -> str | None:
    """One line for the job log, or None when there is nothing to say."""
    if not report or report.get("status") != "done":
        return None
    s = report["summary"]
    if not s["candidates"]:
        return "Fasteners: none found."
    kinds = ", ".join(f"{n} {KIND_WORDS.get(k, k)}" for k, n in s["by_kind"].items()) or "no group"
    return (f"Fasteners: {s['candidates']} candidates, {s['groups']} pre-selected groups ({kinds}); "
            f"{s['not_preselected']} listed without a group.")
