"""Share topology per body group (twin of apps/web/src/engine/groups.ts).

By default every body is fragmented against every other one, so touching bodies share faces and the mesh is conformal
across them. With body groups (HealingSettings.body_groups) only the bodies of one group are fragmented together;
bodies in no group form one more group. Touching bodies of different groups keep their own coincident faces, are
meshed independently (non-conformal), and are found again here as tie pairs: the mesh job writes a *SURFACE for each
side and a *TIE per pair in the CalculiX deck.

A group names its bodies by tag and fingerprint, made on the topology report of the previous import. They are looked up
again with the matcher of remap.py before fragmenting, which does not change the volume or centre of touching bodies.
"""
from __future__ import annotations

from typing import Any

import gmsh

UNGROUPED = "Ungrouped"


def active_groups(healing: Any) -> list[dict[str, Any]]:
    """The groups that take effect: conformal assembly on and at least one group with a body."""
    groups = [g if isinstance(g, dict) else g.model_dump() for g in (getattr(healing, "body_groups", None) or [])]
    if not getattr(healing, "conformal_assembly", True):
        return []
    return [g for g in groups if g.get("bodies")]


def partition(groups: list[dict[str, Any]], scale: float, warnings: list[str]) -> list[dict[str, Any]]:
    """[{name, volumes}] in the current (not yet fragmented) model: one entry per group with a body found, then the
    bodies in no group. A body claimed by two groups stays in the first."""
    from .operations import resolve_body

    vols = sorted(t for _, t in gmsh.model.getEntities(3))
    owner: dict[int, int] = {}
    parts: list[dict[str, Any]] = []
    for g in groups:
        ratio = scale / float(g.get("scale") or 1.0)
        found: list[int] = []
        missing = 0
        for ref in g.get("bodies", []):
            status, tag, _ = resolve_body(ref, ratio)
            if tag is None:
                missing += 1
                continue
            if tag in owner:
                if owner[tag] != len(parts):
                    warnings.append(f"Body group '{g.get('name', 'Group')}': body {tag} is already in group '{parts[owner[tag]]['name']}'.")
                continue
            owner[tag] = len(parts)
            found.append(tag)
        if missing:
            warnings.append(f"Body group '{g.get('name', 'Group')}': {missing} bod{'y' if missing == 1 else 'ies'} not found in this geometry.")
        if found:
            parts.append({"name": g.get("name", "Group"), "volumes": sorted(found)})
    rest = [t for t in vols if t not in owner]
    if rest:
        parts.append({"name": UNGROUPED, "volumes": rest})
    return parts


def fragment_parts(parts: list[dict[str, Any]], warnings: list[str]) -> None:
    """Fragment the bodies of each part together; part["volumes"] becomes the bodies they turned into."""
    occ = gmsh.model.occ
    for p in parts:
        vols = p["volumes"]
        if len(vols) < 2:
            continue
        try:
            _, out_map = occ.fragment([(3, vols[0])], [(3, t) for t in vols[1:]])
            occ.synchronize()
            p["volumes"] = sorted({t for m in out_map for d, t in m if d == 3})
        except Exception as e:  # pragma: no cover - depends on geometry
            warnings.append(f"Could not share topology in group '{p['name']}': {e}")


def _bbox_gap(a: list[float], b: list[float]) -> float:
    return max(max(a[k] - b[k + 3], b[k] - a[k + 3]) for k in range(3))


def _faces(v: int) -> list[int]:
    return sorted({abs(t) for _, t in gmsh.model.getBoundary([(3, v)], combined=False, oriented=False, recursive=False)})


def _plane_normal(f: int) -> list[float] | None:
    """Unit normal of a planar face (its natural orientation), or None for any other surface type."""
    try:
        if gmsh.model.getType(2, f) != "Plane":
            return None
        c = gmsh.model.occ.getCenterOfMass(2, f)
        uv = gmsh.model.getParametrization(2, f, list(c))
        n = [float(v) for v in gmsh.model.getNormal(f, list(uv))[:3]]
    except Exception:  # pragma: no cover - depends on the geometry
        return None
    norm = sum(v * v for v in n) ** 0.5
    return [v / norm for v in n] if norm > 1e-300 else None


def _can_share_area(na: list[float] | None, nb: list[float] | None) -> bool:
    """Two faces can touch over an area only where they are tangent: two planes must be parallel (their outward normals
    antiparallel; the natural orientation is not the outward one, so the sign is not checked). Curved faces are always
    tested."""
    if na is None or nb is None:
        return True
    return abs(sum(x * y for x, y in zip(na, nb))) >= 1 - 1e-6


def _common_measure(dim: int, a: int, b: int) -> float:
    """Length (dim 1) or area (dim 2) two entities have in common. occ.intersect returns nothing for coplanar faces
    (gmsh 4.15), so this fragments the pair with its inputs kept: the pieces listed under both inputs in the output map
    are the common region. The fragment results are removed again, so the model and its tags do not change."""
    if a == b:
        return _occ_mass(dim, a)
    occ = gmsh.model.occ
    try:
        out, out_map = occ.fragment([(dim, a)], [(dim, b)], removeObject=False, removeTool=False)
    except Exception:  # pragma: no cover - boolean failures depend on the geometry
        return 0.0
    in_a = {t for d, t in (out_map[0] if out_map else []) if d == dim}
    in_b = {t for d, t in (out_map[1] if len(out_map) > 1 else []) if d == dim}
    total = sum(_occ_mass(dim, t) for t in in_a & in_b)
    made = [(d, t) for d, t in out if (d, t) not in ((dim, a), (dim, b))]
    if made:
        try:
            occ.remove(made, recursive=True)
        except Exception:  # pragma: no cover
            pass
    return total


def _common_area(fa: int, fb: int) -> float:
    """Area two faces have in common."""
    return _common_measure(2, fa, fb)


def _occ_mass(dim: int, tag: int) -> float:
    try:
        return float(gmsh.model.occ.getMass(dim, tag))
    except Exception:  # pragma: no cover
        return 0.0


class _Cache:
    """Faces, face boxes and plane normals of the bodies looked at (the model does not change while they are used)."""

    def __init__(self) -> None:
        self.faces: dict[int, list[int]] = {}
        self.boxes: dict[int, list[float]] = {}
        self.normals: dict[int, list[float] | None] = {}

    def faces_of(self, v: int) -> list[int]:
        if v not in self.faces:
            self.faces[v] = _faces(v)
            for f in self.faces[v]:
                if f not in self.boxes:
                    self.boxes[f] = list(gmsh.model.getBoundingBox(2, f))
                    self.normals[f] = _plane_normal(f)
        return self.faces[v]


def contact_faces(a: int, b: int, touch: float, min_area: float, cache: _Cache | None = None) -> tuple[list[int], list[int], float]:
    """Faces of body a and of body b that touch over an area, and the common area. Shared faces (same tag) count once
    with their full area; coincident but separate faces count their common region."""
    cache = cache or _Cache()
    fa_set: set[int] = set()
    fb_set: set[int] = set()
    area = 0.0
    for fa in cache.faces_of(a):
        for fb in cache.faces_of(b):
            if _bbox_gap(cache.boxes[fa], cache.boxes[fb]) > touch or not _can_share_area(cache.normals[fa], cache.normals[fb]):
                continue
            if fa != fb:
                try:
                    if gmsh.model.occ.getDistance(2, fa, 2, fb)[0] > touch:
                        continue
                except Exception:  # pragma: no cover
                    continue
            common = _common_area(fa, fb)
            if common > min_area:
                fa_set.add(fa)
                fb_set.add(fb)
                area += common
    return sorted(fa_set), sorted(fb_set), area


def _edges(v: int) -> list[int]:
    faces = [(2, f) for f in _faces(v)]
    return sorted({abs(t) for _, t in gmsh.model.getBoundary(faces, combined=False, oriented=False, recursive=False)}) if faces else []


def common_edge_length(a: int, b: int, touch: float, min_length: float) -> tuple[float, list[int]]:
    """Length along which bodies a and b touch at edges (an edge-only, non-manifold contact): the edges they share, or
    coincident edges of both. Returns (length, edge tags of body a)."""
    ea, eb = _edges(a), _edges(b)
    boxes = {e: list(gmsh.model.getBoundingBox(1, e)) for e in set(ea) | set(eb)}
    length = 0.0
    tags: set[int] = set()
    for x in ea:
        for y in eb:
            if _bbox_gap(boxes[x], boxes[y]) > touch:
                continue
            if x != y:
                try:
                    if gmsh.model.occ.getDistance(1, x, 1, y)[0] > touch:
                        continue
                except Exception:  # pragma: no cover
                    continue
            common = _common_measure(1, x, y)
            if common > min_length:
                length += common
                tags.add(x)
    gmsh.model.occ.synchronize()
    return length, sorted(tags)


def body_contact_area(a: int, b: int, touch: float, diag: float) -> tuple[list[int], list[int], float]:
    """contact_faces for two bodies of the current (synchronized) model; the model is synchronized again afterwards."""
    res = contact_faces(a, b, touch, 1e-10 * diag * diag)
    gmsh.model.occ.synchronize()
    return res


def find_ties(parts: list[dict[str, Any]], touch: float, diag: float) -> list[dict[str, Any]]:
    """Body pairs of different parts whose faces touch over an area: [{a, b, faces_a, faces_b, area, group_a,
    group_b}] with a < b, sorted. Faces that only meet along an edge or at a point are not ties."""
    group_of = {v: p["name"] for p in parts for v in p["volumes"]}
    vols = sorted(group_of)
    boxes = {v: list(gmsh.model.getBoundingBox(3, v)) for v in vols}
    cache = _Cache()
    min_area = 1e-10 * diag * diag
    ties: list[dict[str, Any]] = []
    for i, a in enumerate(vols):
        for b in vols[i + 1:]:
            if group_of[a] == group_of[b] or _bbox_gap(boxes[a], boxes[b]) > touch:
                continue
            fa, fb, area = contact_faces(a, b, touch, min_area, cache)
            if fa:
                ties.append({"a": a, "b": b, "faces_a": fa, "faces_b": fb, "area": area,
                             "group_a": group_of[a], "group_b": group_of[b]})
    gmsh.model.occ.synchronize()
    return ties


def apply_groups(groups: list[dict[str, Any]], scale: float, touch: float, diag: float, warnings: list[str], log,
                 fragment_ungrouped: bool = True) -> dict[str, Any]:
    """Fragment per group and find the tie pairs between groups. Returns {groups: [{name, volumes}], ties}.

    fragment_ungrouped=False (large-assembly mode): the bodies in no group keep their own faces (each is meshed on its
    own) instead of being fragmented together; ties are still found."""
    parts = partition(groups, scale, warnings)
    fragment_parts([p for p in parts if fragment_ungrouped or p["name"] != UNGROUPED], warnings)
    ties = find_ties(parts, touch, diag)
    log(f"Shared topology in {len(parts)} group(s); {len(ties)} tied interface(s) between groups")
    return {"groups": parts, "ties": ties}
