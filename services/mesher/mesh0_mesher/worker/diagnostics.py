"""Plain-language diagnostics for a failed meshing job, read from gmsh's log.

Finds the failing entities (``surface 12``, ``curve 7``, ``volume 3``, the facet tag of an HXT/tetgen
"PLC Error", the faces of crossing triangles found by worker/intersect.py ("Self-intersection: surface A and
surface B at (x, y, z)"), the curve or surface being meshed when 1D/2D meshing stopped) and the kind of failure, and
suggests what to try. Pure text processing: the same rules run in the browser (apps/web/src/engine/diagnostics.ts)
and a parity test keeps the two identical.
"""
from __future__ import annotations

import re
from typing import Any, Iterable

DIMS = {"point": 0, "curve": 1, "surface": 2, "volume": 3}
ENTITY = re.compile(r"\b(point|curve|surface|volume)s?\s+(\d+)\b", re.IGNORECASE)
FACET = re.compile(r"^\s*Facet:\s*\[[^\]]*\]\s*#(\d+)")
POINT = re.compile(r"intersects? at point\s*\(\s*([-+0-9.eE]+)\s*,\s*([-+0-9.eE]+)\s*,\s*([-+0-9.eE]+)\s*\)")
SELF = re.compile(r"^Self-intersection: surface (\d+) and surface (\d+) at \(\s*([-+0-9.eE]+),\s*([-+0-9.eE]+),\s*([-+0-9.eE]+)\s*\)")
MESHING = re.compile(r"Meshing (curve|surface|volume) (\d+)\b")
PHASE = re.compile(r"^(Done meshing|Meshing) ([123])D\b")
FAILURE = re.compile(
    r"invalid boundary mesh|unable to recover|could not recover|no elements in|PLC Error|intersect|overlapping|"
    r"self-intersect|degenerate|mesh failed|meshing failed|impossible to mesh|failed to mesh",
    re.IGNORECASE,
)
MAX_ENTITIES = 20

MESSAGES = {
    "intersection": "The surface mesh intersects itself, so the volume between the faces cannot be filled.",
    "boundary_recovery": "The volume mesher could not recover part of the surface mesh.",
    "empty_volume": "A volume got no elements: its boundary is probably not closed (gaps or missing faces).",
    "slivers": "The volume mesh kept near-degenerate elements that could not be removed.",
    "surface": "Meshing stopped on a surface.",
    "curve": "Meshing stopped on a curve.",
    "volume": "The 3D mesher could not fill the volume.",
    "other": "Meshing failed.",
}
HINTS = {
    "intersection": "Usually a thin region or a near-overlapping face is meshed too coarsely, or the face itself is "
    "self-intersecting. Try another 3D algorithm, a local size on the faces, a higher defeature threshold, or healing.",
    "boundary_recovery": "Try the Delaunay or Frontal 3D algorithm, or a local size on the faces so neighbouring "
    "triangles have similar sizes.",
    "empty_volume": "Retry with geometry healing (sew faces, make solids) or raise the gap tolerance.",
    "slivers": "Try the Delaunay or Frontal 3D algorithm, or turn on mesh optimisation.",
    "surface": "Try another 2D algorithm, a local size on the surface, or a higher defeature threshold to remove "
    "small features.",
    "curve": "Very short or degenerate curves often cause this: raise the defeature threshold or retry with healing.",
    "volume": "Try another 3D algorithm, or retry with geometry healing.",
    "other": "Open the log for details, or retry with another 3D algorithm or with geometry healing.",
}


def _category(text: str, phase: int) -> str:
    t = text.lower()
    if "no elements in" in t or "is not closed" in t:
        return "empty_volume"
    if "unable to recover" in t or "could not recover" in t or "boundary recovery" in t:
        return "boundary_recovery"
    if "plc error" in t or "intersect" in t or "invalid boundary mesh" in t or "overlapping" in t:
        return "intersection"
    if "degenerate" in t:
        return "slivers"
    if phase == 1:
        return "curve"
    if phase == 2:
        return "surface"
    if phase == 3 or "3d" in t or "volume" in t:
        return "volume"
    return "other"


def diagnose(error: str | None, log: Iterable[tuple[str, str]]) -> dict[str, Any]:
    """``log`` is (level, text) pairs as stored on the job, gmsh's "Info :" prefixes already removed."""
    entities: list[dict[str, int]] = []
    seen: set[tuple[int, int]] = set()
    point: list[float] | None = None
    failures: list[str] = []
    phase = 0  # the gmsh meshing phase in progress (0 = none)
    current: tuple[int, int] | None = None  # the curve / surface being meshed

    def add(dim: int, tag: int) -> None:
        if tag > 0 and (dim, tag) not in seen and len(entities) < MAX_ENTITIES:
            seen.add((dim, tag))
            entities.append({"dim": dim, "tag": tag})

    for level, text in log:
        m = PHASE.match(text)
        if m:
            phase = 0 if m.group(1) == "Done meshing" else int(m.group(2))
            current = None
            continue
        m = MESHING.search(text)
        if m and level in ("info", "debug"):
            current = (DIMS[m.group(1).lower()], int(m.group(2)))
            continue
        m = FACET.match(text)
        if m:
            add(2, int(m.group(1)))
            continue
        m = SELF.match(text)
        if m:
            add(2, int(m.group(1)))
            add(2, int(m.group(2)))
            if point is None:
                point = [float(m.group(i)) for i in (3, 4, 5)]
            failures.append(text)
            continue
        m = POINT.search(text)
        if m and point is None:
            point = [float(m.group(i)) for i in (1, 2, 3)]
        if (level in ("error", "warning") or text.startswith("PLC Error")) and FAILURE.search(text):
            failures.append(text)
            for w, tag in ENTITY.findall(text):
                add(DIMS[w.lower()], int(tag))

    if error:
        failures.append(error)
        for w, tag in ENTITY.findall(error):
            add(DIMS[w.lower()], int(tag))
    if not entities and current is not None and phase in (1, 2):
        add(*current)

    category = "other"
    for text in failures:
        c = _category(text, phase)
        if c != "other":
            category = c
            if c not in ("volume", "curve", "surface"):
                break
    if category == "other" and phase:
        category = {1: "curve", 2: "surface", 3: "volume"}[phase]
    names = ["point", "curve", "surface", "volume"]
    where = ", ".join(f"{names[e['dim']]} {e['tag']}" for e in entities[:6]) + (" …" if len(entities) > 6 else "")
    message = MESSAGES[category] + (f" Failing entities: {where}." if entities else "")
    return {"message": message, "category": category, "entities": entities, "point": point, "hint": HINTS[category]}
