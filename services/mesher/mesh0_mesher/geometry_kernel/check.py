"""Validity report of a shape, body by body (KERNEL_API 1). Imports OCP: worker processes only.

Two independent checks:

* BRepCheck_Analyzer: is the B-Rep well formed (closed shells, consistent orientation, edges on their surfaces,
  wires that do not cross themselves)? Cheap.
* Self-interference (BOPAlgo, through BRepAlgoAPI_Check): do faces of one body pass through each other? BRepCheck
  does not see that (corpus part F01 passes BRepCheck). It intersects face pairs, so it runs body by body under a
  wall-clock budget; bodies it did not reach are counted in "self_intersection_skipped", never reported as clean.

Faces of different bodies that touch or overlap are not a defect of either body; that is the interface check's job.
"""
from __future__ import annotations

import time
from typing import Any

from . import _ocp as K
from . import shapes

# a body with more faces than this is not checked for self-interference (face-pair intersections grow fast)
SELF_INTERSECTION_MAX_FACES = 2000
MAX_LISTED = 20


def _invalid_parts(analyzer: Any, body: Any, face_index: Any) -> dict[str, Any]:
    """What BRepCheck objects to in one body: counts per entity kind, the kernel indices of the invalid faces and
    the status of shells that are open or badly oriented."""
    out: dict[str, Any] = {"counts": {}, "faces": [], "shells": []}
    for kind in ("shell", "face", "wire", "edge", "vertex"):
        bad = [s for s in shapes.subshapes(body, kind) if not analyzer.IsValid(s)]
        if bad:
            out["counts"][kind] = len(bad)
        if kind == "face":
            out["faces"] = sorted(face_index.FindIndex(f) for f in bad)[:MAX_LISTED]
    for sh in shapes.subshapes(body, "shell"):
        chk = K.BRepCheck_Shell(K.as_shell(sh))
        for status in (chk.Closed(False), chk.Orientation(False)):
            name = K.enum_name(status)
            if name != "BRepCheck_NoError" and name not in out["shells"]:
                out["shells"].append(name)
    return out


def _self_intersections(body: Any, face_index: Any) -> list[int]:
    """Kernel indices of the faces of a body that take part in a self-interference (empty: none found)."""
    chk = K.BRepAlgoAPI_Check(body, False, True)   # no small-edge test, self-interference test
    if chk.IsValid():
        return []
    faces: set[int] = set()
    for res in chk.Result():
        for s in list(res.GetFaultyShapes1()) + list(res.GetFaultyShapes2()):
            if s.ShapeType() == K.TopAbs_FACE and face_index.Contains(s):
                faces.add(face_index.FindIndex(s))
    return sorted(faces) or [0]   # [0]: reported invalid without naming a face


def check_shape(shape: Any, self_intersection: bool = True, budget_s: float = 20.0) -> dict[str, Any]:
    """Check every body of the shape (the shape itself as one part when it has no bodies).

    Returns {"valid": every checked body passed both checks, "bodies": number of bodies, "checked": bodies checked
    with BRepCheck (all of them), "invalid": [{"index" (kernel body index, 0 for a shape without bodies),
    "brepcheck": bool, "problems": {"counts": {kind: n}, "faces": [kernel face indices], "shells": [status names]},
    "self_intersecting": bool | None (None: not checked), "self_intersecting_faces": [kernel face indices]}],
    "self_intersection_checked", "self_intersection_skipped" (over the face limit or out of budget), "seconds"}.
    """
    t0 = time.monotonic()
    face_index = K.shape_map()
    for f in shapes.subshapes(shape, "face"):
        face_index.Add(f)
    bodies = shapes.subshapes(shape, "body")
    parts = list(enumerate(bodies, start=1)) or [(0, shape)]
    invalid: list[dict[str, Any]] = []
    si_checked = si_skipped = 0
    for index, body in parts:
        analyzer = K.BRepCheck_Analyzer(body)
        ok = bool(analyzer.IsValid())
        entry: dict[str, Any] = {"index": index, "brepcheck": ok, "problems": {"counts": {}, "faces": [], "shells": []},
                                 "self_intersecting": None, "self_intersecting_faces": []}
        if not ok:
            entry["problems"] = _invalid_parts(analyzer, body, face_index)
        if self_intersection and index > 0:
            if shapes.count(body, "face") > SELF_INTERSECTION_MAX_FACES or time.monotonic() - t0 > budget_s:
                si_skipped += 1
            else:
                si_checked += 1
                try:
                    hit = _self_intersections(body, face_index)
                except Exception:  # pragma: no cover - the checker itself failed on this body: not checked
                    si_checked -= 1
                    si_skipped += 1
                    hit = None
                if hit is not None:
                    entry["self_intersecting"] = bool(hit)
                    entry["self_intersecting_faces"] = [f for f in hit if f > 0][:MAX_LISTED]
        if not ok or entry["self_intersecting"]:
            invalid.append(entry)
    return {"valid": not invalid, "bodies": len(bodies), "checked": len(parts), "invalid": invalid,
            "self_intersection_checked": si_checked, "self_intersection_skipped": si_skipped,
            "seconds": round(time.monotonic() - t0, 3)}


def check_warnings(report: dict[str, Any], names: list[str] | None = None) -> list[str]:
    """User-facing warnings for a check_shape report: one line per invalid body (the first ten, then a count), and
    one line when the self-interference check did not reach every body. names[k - 1] is the name of body k. Face
    numbers stay in the report (they are kernel indices, which later import steps can renumber)."""
    out: list[str] = []

    def label(index: int) -> str:
        # "of the file": the kernel's body index, counted on the shape as read. Healing, duplicate removal and
        # fragmenting can renumber bodies afterwards.
        if index == 0:
            return "The geometry"
        name = names[index - 1] if names and index <= len(names) else ""
        return f"Body {index} of the file" + (f" ({name})" if name else "")

    for e in report["invalid"][:10]:
        why = []
        if not e["brepcheck"]:
            counts = e["problems"]["counts"]
            detail = ", ".join(f"{n} {kind}{'' if n == 1 else ('es' if kind == 'vertex' else 's')}".replace("vertexes", "vertices")
                               for kind, n in counts.items())
            shells = ", ".join(s.replace("BRepCheck_", "") for s in e["problems"]["shells"])
            why.append("fails OpenCASCADE's validity check (BRepCheck"
                       + (f": invalid {detail}" if detail else "") + (f"; shell status {shells}" if shells else "") + ")")
        if e["self_intersecting"]:
            why.append("intersects itself")
        out.append(f"{label(e['index'])} {' and '.join(why)}. Meshing it may fail or give a wrong volume.")
    if len(report["invalid"]) > 10:
        out.append(f"{len(report['invalid']) - 10} more bodies fail the geometry check.")
    if report["self_intersection_skipped"]:
        n = report["self_intersection_skipped"]
        out.append(f"The self-intersection check did not cover {n} of {report['bodies']} "
                   f"{'body' if report['bodies'] == 1 else 'bodies'} (time budget or more than "
                   f"{SELF_INTERSECTION_MAX_FACES:,} faces); {'it is' if n == 1 else 'they are'} not known to be clean.")
    return out
