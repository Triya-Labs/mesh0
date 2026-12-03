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


def _common_area(fa: int, fb: int) -> float:
    """Area two faces have in common (a 2D boolean whose inputs are kept and whose result is removed again)."""
    occ = gmsh.model.occ
    try:
        out, _ = occ.intersect([(2, fa)], [(2, fb)], removeObject=False, removeTool=False)
    except Exception:  # pragma: no cover - boolean failures depend on the geometry
        return 0.0
    area = 0.0
    for d, t in out:
        if d == 2:
            try:
                area += float(occ.getMass(2, t))
            except Exception:
                pass
    if out:
        occ.remove(out, recursive=True)
    return area


def find_ties(parts: list[dict[str, Any]], touch: float, diag: float) -> list[dict[str, Any]]:
    """Body pairs of different parts whose faces touch over an area: [{a, b, faces_a, faces_b, area, group_a,
    group_b}] with a < b, sorted. Faces that only meet along an edge or at a point are not ties."""
    group_of = {v: p["name"] for p in parts for v in p["volumes"]}
    vols = sorted(group_of)
    boxes = {v: list(gmsh.model.getBoundingBox(3, v)) for v in vols}
    fboxes: dict[int, list[float]] = {}
    faces_of: dict[int, list[int]] = {}
    min_area = 1e-10 * diag * diag
    ties: list[dict[str, Any]] = []
    for i, a in enumerate(vols):
        for b in vols[i + 1:]:
            if group_of[a] == group_of[b] or _bbox_gap(boxes[a], boxes[b]) > touch:
                continue
            for v in (a, b):
                if v not in faces_of:
                    faces_of[v] = _faces(v)
                    for f in faces_of[v]:
                        fboxes.setdefault(f, list(gmsh.model.getBoundingBox(2, f)))
            fa_set: set[int] = set()
            fb_set: set[int] = set()
            area = 0.0
            for fa in faces_of[a]:
                for fb in faces_of[b]:
                    if _bbox_gap(fboxes[fa], fboxes[fb]) > touch:
                        continue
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
            if fa_set:
                ties.append({"a": a, "b": b, "faces_a": sorted(fa_set), "faces_b": sorted(fb_set), "area": area,
                             "group_a": group_of[a], "group_b": group_of[b]})
    gmsh.model.occ.synchronize()
    return ties


def apply_groups(groups: list[dict[str, Any]], scale: float, touch: float, diag: float, warnings: list[str], log) -> dict[str, Any]:
    """Fragment per group and find the tie pairs between groups. Returns {groups: [{name, volumes}], ties}."""
    parts = partition(groups, scale, warnings)
    fragment_parts(parts, warnings)
    ties = find_ties(parts, touch, diag)
    log(f"Shared topology in {len(parts)} group(s); {len(ties)} tied interface(s) between groups")
    return {"groups": parts, "ties": ties}
