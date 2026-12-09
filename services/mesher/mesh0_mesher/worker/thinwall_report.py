"""Wall classes in the topology report (Wave D PR-D1): every body gets a `thin_wall` entry, and the report a summary.

The walls come from the OCP kernel (geometry_kernel/thinwall.py: sheet, mixed or solid, with the wall pairs and their
exact thickness). For a sheet body the kernel also tries the mid-surface (geometry_kernel/midsurface.py), so the entry
says whether a shell can be offered for the body and, when it cannot, the named reason. This module carries both into
the report in the report's own tags and words. It rides on the sweep analysis (worker/sweep_report.py): the same BREP
export of the final gmsh model, the same helper process, the same matching of faces; on the instanced path the
prototypes are analysed once and the result is placed per instance.

Nothing here changes the model, and a failure never fails the import: the bodies then say why they were not analysed.
"Shell offered" is the kernel's verdict that the mid-surface comes out as one stitched shell. Meshing it and writing a
shell deck is PR-D3; until a body is set to "shell" every mesh and every deck is what it was.

This module imports neither gmsh nor OCP at import time.
"""
from __future__ import annotations

import time
from typing import Any

BUDGET_S = 10.0          # wall analysis and mid-surfaces of all bodies of one import; bodies after that say "not analysed"
CLASS_WORDS = {"sheet": "sheet", "mixed": "walls and solid parts", "solid": "solid"}
NOT_ANALYSED = {
    "mesh_source": "This body comes from a mesh file, which has no CAD faces: wall analysis needs STEP, IGES or BREP geometry.",
    "no_kernel": "The OCP geometry kernel is not installed on this server, so walls were not analysed.",
    "handoff_failed": "The geometry could not be passed to the OCP geometry kernel, so walls were not analysed",
    "body_not_found": "The OCP geometry kernel did not find this body again in the exported geometry, so its walls were not analysed.",
    "budget": "The time budget of the wall analysis ran out before this body.",
    "error": "The wall analysis of this body failed",
}


def _g(x: float) -> str:
    return f"{x:.4g}"


def summary_words(entry: dict[str, Any]) -> str:
    """One line for the outline and the inspector: "sheet, wall 1.5", "sheet, walls 4 to 5", "walls and solid parts",
    "solid", "not analysed"."""
    if not entry.get("analysed", True):
        return "not analysed"
    walls = entry.get("walls") or []
    if entry["class"] == "sheet" and walls:
        if len(walls) == 1:
            return f"sheet, wall {_g(walls[0]['thickness'])}"
        return f"sheet, walls {_g(walls[0]['thickness'])} to {_g(walls[-1]['thickness'])}"
    return CLASS_WORDS.get(entry["class"], entry["class"])


def reason_words(reason: dict[str, Any], texts: dict[str, str]) -> str:
    """The sentence shown for a body that is not a sheet, or whose shell is refused; faces by their report tags,
    numbers in model units."""
    text = texts.get(reason["code"], reason["code"])
    text = text[0].upper() + text[1:]
    n = reason.get("numbers") or {}
    parts = []
    if reason["code"] == "thick" and "thickness" in n:
        parts.append(f"wall {_g(n['thickness'])} is {_g(100.0 * n['wall_over_diagonal'])} % of the diagonal; the limit is {_g(100.0 * n['limit'])} %")
    elif reason["code"] == "thick_for_curvature" and "radius" in n:
        parts.append(f"wall {_g(n['thickness'])} at radius {_g(n['radius'])}")
    elif reason["code"] == "variable_thickness" and "spread" in n:
        parts.append(f"it varies by {_g(100.0 * n['spread'])} %")
    elif reason["code"] == "several_thicknesses" and "thinnest" in n:
        parts.append(f"{_g(n['thinnest'])} to {_g(n['thickest'])}")
    elif reason["code"] == "junction_not_supported" and "angle_degrees" in n:
        parts.append(f"walls at {_g(n['angle_degrees'])} degrees")
    elif reason["code"] == "volume_mismatch" and "mass_delta_percent" in n:
        parts.append(f"{n['mass_delta_percent']:+.3g} %")
    faces = reason.get("faces") or []
    if faces:
        more = reason.get("count", len(faces)) - len(faces)
        parts.append(f"face{'s' if len(faces) != 1 else ''} {', '.join(str(f) for f in faces[:6])}"
                     + (f" and {more + max(len(faces) - 6, 0)} more" if more + max(len(faces) - 6, 0) > 0 else ""))
    if reason.get("detail"):
        parts.append(str(reason["detail"]))
    return text + (" (" + "; ".join(parts) + ")" if parts else "") + "."


def no_shell(code: str, text: str) -> dict[str, Any]:
    return {"offered": False, "status": "not_built", "reason": {"code": code, "text": text, "faces": [], "count": 0, "numbers": {}},
            "faces": [], "face_count": 0, "edges": 0, "free_edges": 0, "junction_edges": 0, "area": 0.0, "thickness": None,
            "thickness_table": [], "volume": None, "shell_volume": None, "mass_delta_percent": None, "digest": None}


def not_analysed(code: str, detail: str = "") -> dict[str, Any]:
    text = NOT_ANALYSED[code] + (f" ({detail})." if detail else "")
    return {"class": "solid", "analysed": False, "summary": "not analysed", "thickness": None, "walls": [], "pairs": [],
            "paired_share": None, "wall_volume_share": None, "wall_over_diagonal": None, "edge_faces": [], "unpaired_faces": [],
            "reason": {"code": code, "text": text, "faces": [], "count": 0}, "entities_listed": False, "shell": no_shell(code, text)}


def entry(walls: dict[str, Any], mid: dict[str, Any] | None, face_tag: Any, digest: str | None = None) -> dict[str, Any]:
    """A kernel wall report (and the report of the mid-surface built from it, when one was tried) as the `thin_wall`
    entry of a body of the topology report. face_tag(local) gives the report's tag of a face of the body, or None
    when it was not found: the entry then keeps class, walls and reasons and lists no faces (entities_listed False)."""
    from ..geometry_kernel import midsurface, thinwall

    listed = True

    def tags(local: list[int]) -> list[int]:
        nonlocal listed
        out = [face_tag(j) for j in local]
        if any(t is None for t in out):
            listed = False
            return []
        return sorted(out)

    pairs = []
    for p in walls["pairs"]:
        faces = tags(p["faces"])
        pairs.append({**{k: p[k] for k in ("thickness", "spread", "exact", "surface", "area", "width", "radius")}, "faces": faces})
    out = {k: walls[k] for k in ("class", "analysed", "thickness", "walls", "paired_share", "wall_volume_share", "wall_over_diagonal")}
    out["pairs"] = pairs
    out["edge_faces"] = tags(walls["edge_faces"])
    out["unpaired_faces"] = tags(walls["unpaired_faces"])
    reason = None
    if walls.get("reason"):
        r = walls["reason"]
        reason = {"code": r["code"], "faces": tags(r["faces"]), "count": r["count"]}
        reason["text"] = reason_words(reason, thinwall.REASONS)
    out["reason"] = reason
    if mid is None:      # not a sheet: the class is the reason
        code = "no_wall_pair" if walls["class"] == "solid" else "not_a_sheet"
        r = {"code": code, "faces": out["unpaired_faces"][:midsurface.MAX_LISTED], "count": len(walls["unpaired_faces"]), "numbers": {}}
        r["text"] = reason_words(r, midsurface.REASONS)
        shell = {**no_shell(code, r["text"]), "status": "refused", "reason": r}
    else:
        shell = {k: mid[k] for k in ("status", "face_count", "edges", "free_edges", "junction_edges", "area", "thickness", "thickness_table",
                                     "volume", "shell_volume", "mass_delta_percent")}
        shell["offered"] = mid["status"] == "shell"
        shell["faces"] = [{**{k: f[k] for k in ("index", "type", "thickness", "area")}, "origin_faces": tags(f["origin_faces"])} for f in mid["faces"]]
        shell["reason"] = None
        if mid.get("reason"):
            r = mid["reason"]
            shell["reason"] = {"code": r["code"], "faces": tags(r["faces"]), "count": r["count"], "numbers": r.get("numbers") or {}}
            if r.get("detail"):
                shell["reason"]["detail"] = r["detail"]
            shell["reason"]["text"] = reason_words(shell["reason"], midsurface.REASONS)
        shell["digest"] = digest
    out["shell"] = shell
    out["entities_listed"] = listed
    out["summary"] = summary_words(out)
    return out


def analyse_solid(solid: Any, seconds_left: float) -> tuple[dict[str, Any], dict[str, Any] | None, str | None]:
    """(wall report, mid-surface report or None for a body that is not a sheet, digest of the mid-surface or None),
    all in the kernel's local numbers. Loads OCP."""
    from ..geometry_kernel import midsurface, thinwall

    walls = thinwall.analyse_body(solid)
    if walls["class"] != "sheet":
        return walls, None, None
    shape, mid = midsurface.build(solid, walls, budget_s=max(0.5, min(midsurface.BUDGET_S, seconds_left)))
    return walls, mid, (midsurface.brep_digest(shape) if shape is not None else None)


def summarize(bodies: list[dict[str, Any]], status: str = "done", **extra: Any) -> dict[str, Any]:
    """The report's `thin_wall` summary: {"status": "done" | "not_analysed", "classes": {"sheet", "mixed", "solid": body
    counts}, "analysed", "not_analysed", "shell_offered": bodies whose mid-surface came out as one stitched shell,
    "shell_refused": sheet bodies without one, "entities_not_listed", "api"} plus what the caller adds."""
    from ..geometry_kernel import KERNEL_API

    classes = {c: 0 for c in CLASS_WORDS}
    analysed = offered = refused = unlisted = 0
    for b in bodies:
        e = b.get("thin_wall") or {}
        if e.get("analysed"):
            analysed += 1
            classes[e["class"]] = classes.get(e["class"], 0) + 1
            unlisted += 0 if e.get("entities_listed", True) else 1
            if e["shell"]["offered"]:
                offered += 1
            elif e["class"] == "sheet":
                refused += 1
    return {"status": status, "classes": classes, "analysed": analysed, "not_analysed": len(bodies) - analysed, "shell_offered": offered,
            "shell_refused": refused, "entities_not_listed": unlisted, "api": KERNEL_API, **extra}


def none_analysed(bodies: list[dict[str, Any]], code: str, detail: str = "") -> dict[str, Any]:
    """No body was analysed, for one reason: every row says so; returns the summary."""
    for b in bodies:
        b["thin_wall"] = not_analysed(code, detail)
    return summarize(bodies, "not_analysed", reason=NOT_ANALYSED[code] + (f" ({detail})." if detail else ""))


def apply(bodies: list[dict[str, Any]], got: dict[str, Any] | None) -> dict[str, Any]:
    """Give every body row its entry from the result of the analysis ({"entries": {body tag: entry}, "seconds",
    "engine", "budget_s" when it ran out}) and return the summary."""
    if got is None:
        return none_analysed(bodies, "error", "the analysis returned nothing")
    for b in bodies:
        b["thin_wall"] = got["entries"].get(b["tag"]) or not_analysed("body_not_found")
    return summarize(bodies, **{k: v for k, v in got.items() if k != "entries"})


class Clock:
    """Shares BUDGET_S among the bodies of one import."""

    def __init__(self, budget_s: float = BUDGET_S):
        self.budget_s = budget_s
        self.used = 0.0
        self.ran_out = False

    def run(self, solid: Any, face_tag: Any) -> dict[str, Any]:
        if self.ran_out or self.used >= self.budget_s:
            self.ran_out = True
            return not_analysed("budget")
        t0 = time.monotonic()
        try:
            walls, mid, digest = analyse_solid(solid, self.budget_s - self.used)
            return entry(walls, mid, face_tag, digest)
        except Exception as e:   # one body must not cost the others their class
            return not_analysed("error", f"{type(e).__name__}: {e}")
        finally:
            self.used += time.monotonic() - t0

    def summary(self, engine: str) -> dict[str, Any]:
        out: dict[str, Any] = {"seconds": round(self.used, 3), "engine": engine}
        if self.ran_out:
            out["budget_s"] = self.budget_s
        return out


def analyse_prototypes(prep: Any, rows: dict[str, list[dict[str, Any]]], budget_s: float = BUDGET_S) -> dict[str, Any]:
    """Instanced path: analyse every prototype of a prepared assembly once and give every body row its `thin_wall`
    entry. Tags are the prototype's local numbers plus the body's offsets, as in instanced.topology_rows; nothing in
    an entry depends on where the instance sits. Returns the summary."""
    from ..geometry_kernel import _ocp as K

    clock = Clock(budget_s)
    reports: dict[int, Any] = {}
    for p, solid in prep.proto_shapes.items():
        if clock.ran_out or clock.used >= clock.budget_s:
            clock.ran_out = True
            reports[p] = "budget"
            continue
        t0 = time.monotonic()
        try:
            reports[p] = analyse_solid(solid, clock.budget_s - clock.used)
        except Exception as e:
            reports[p] = e
        clock.used += time.monotonic() - t0
    fo = prep.offsets["face"]
    for i, p in enumerate(prep.proto):
        body = rows["bodies"][i]
        report = reports[p]
        if isinstance(report, str):
            body["thin_wall"] = not_analysed(report)
        elif isinstance(report, Exception):
            body["thin_wall"] = not_analysed("error", f"{type(report).__name__}: {report}")
        else:
            f0 = int(fo[i])
            body["thin_wall"] = entry(report[0], report[1], lambda j, f0=f0: f0 + j, report[2])
    return summarize(rows["bodies"], prototypes=len(reports), **clock.summary(f"ocp {K.ocp_version()}"))
