"""Keep mesh controls attached when the geometry changes (twin of apps/web/src/engine/remap.ts).

gmsh numbers entities in import order, so a re-heal with other settings or a replaced CAD file can hand the same
face a different tag, or give its old tag to another face. Every reference a control makes therefore carries a
fingerprint (type, centroid, size, bounding box) taken from the topology report when the reference was made. After
each geometry reload the references are matched again:

1. same tag and the fingerprint still fits            -> kept
2. otherwise exactly one entity of the same dimension and type whose centroid lies within 0.1 % of the model
   diagonal and whose size (volume, area, length) is within 1 %   -> remapped to that entity
3. two or more such entities                         -> ambiguous
4. none                                              -> unmatched

Unmatched and ambiguous references are not dropped: they move to the control's `unresolved` list and the control
is flagged `outdated`, so the user can re-pick them. Everything here works on plain JSON dicts so that the Python
service and the TypeScript engine produce identical results (tests/remap.test.ts checks this).
"""
from __future__ import annotations

import copy
import hashlib
import math
import re
from typing import Any

CENTROID_TOL = 1e-3  # fraction of the model diagonal
SIZE_TOL = 0.01  # relative

_LISTS = {3: "bodies", 2: "faces", 1: "edges", 0: "vertices"}


def _center(bb: list[float]) -> list[float]:
    return [(bb[0] + bb[3]) / 2, (bb[1] + bb[4]) / 2, (bb[2] + bb[5]) / 2]


def _entity_fingerprint(dim: int, e: dict[str, Any]) -> dict[str, Any]:
    if dim == 3:
        bb = list(e.get("bbox") or [])
        c = list(e.get("centroid") or [])
        if not any(c) and bb:
            c = _center(bb)
        return {"type": "Volume", "centroid": c, "size": float(e.get("volume") or 0.0), "bbox": bb}
    if dim == 2:
        bb = list(e.get("bbox") or [])
        return {"type": e.get("type", ""), "centroid": list(e.get("centroid") or (_center(bb) if bb else [])), "size": float(e.get("area") or 0.0), "bbox": bb}
    if dim == 1:
        bb = list(e.get("bbox") or [])
        return {"type": e.get("type", ""), "centroid": list(e.get("centroid") or (_center(bb) if bb else [])), "size": float(e.get("length") or 0.0), "bbox": bb}
    xyz = list(e.get("xyz") or [])
    return {"type": "Point", "centroid": xyz, "size": 0.0, "bbox": xyz + xyz}


class _Index:
    """Fingerprints of one topology report, by dimension and tag."""

    def __init__(self, topo: dict[str, Any] | None):
        self.diag = float((topo or {}).get("diagonal") or 1.0)
        self.by_dim: dict[int, dict[int, dict[str, Any]]] = {}
        for dim, key in _LISTS.items():
            self.by_dim[dim] = {int(e["tag"]): _entity_fingerprint(dim, e) for e in (topo or {}).get(key, [])}

    def get(self, dim: int, tag: int) -> dict[str, Any] | None:
        return self.by_dim.get(dim, {}).get(tag)


def fingerprint_of(topo: dict[str, Any], dim: int, tag: int) -> dict[str, Any] | None:
    return _Index(topo).get(dim, tag)


def same_entity(a: dict[str, Any], b: dict[str, Any], diag: float) -> bool:
    """True when fingerprint b describes the entity a described (see module doc for the tolerances)."""
    if a.get("type") != b.get("type"):
        return False
    ca, cb = a.get("centroid") or [], b.get("centroid") or []
    if len(ca) != 3 or len(cb) != 3:
        return False
    if math.dist(ca, cb) > CENTROID_TOL * diag:
        return False
    sa, sb = float(a.get("size") or 0.0), float(b.get("size") or 0.0)
    return abs(sa - sb) <= SIZE_TOL * max(abs(sa), abs(sb))


def match_ref(dim: int, tag: int, fp: dict[str, Any] | None, new: _Index) -> tuple[str, int | None, list[int]]:
    """(status, new tag, candidates) for one reference. Without a fingerprint only the tag can be checked."""
    ents = new.by_dim.get(dim, {})
    if fp is None:
        return ("kept", tag, []) if tag in ents else ("unmatched", None, [])
    same = ents.get(tag)
    if same is not None and same_entity(fp, same, new.diag):
        return "kept", tag, []
    cands = [t for t, f in ents.items() if same_entity(fp, f, new.diag)]
    if len(cands) == 1:
        return "remapped", cands[0], []
    if len(cands) > 1:
        return "ambiguous", None, sorted(cands)
    return "unmatched", None, []


def scale_fingerprint(fp: dict[str, Any] | None, dim: int, r: float) -> dict[str, Any] | None:
    """The fingerprint of the same entity after a uniform scale by r about the origin (a unit / scale change)."""
    if fp is None or r == 1.0:
        return fp
    return {**fp, "centroid": [c * r for c in fp.get("centroid") or []], "bbox": [c * r for c in fp.get("bbox") or []],
            "size": float(fp.get("size") or 0.0) * r ** dim}


def _ref(dim: int, tag: int, fp: dict[str, Any] | None) -> dict[str, Any]:
    return {"dim": dim, "tag": tag, "fingerprint": fp}


def remap_settings(settings: dict[str, Any], old_topo: dict[str, Any] | None, new_topo: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Re-attach every entity reference in `settings` (a MeshSettings dict) to `new_topo`.

    Returns the updated settings and a report {counts, items}; items list every reference that did not keep its tag.
    """
    s = copy.deepcopy(settings)
    old, new = _Index(old_topo), _Index(new_topo)
    # a unit or scale change moves every entity: compare the old fingerprints scaled to the new geometry
    ratio = float(new_topo.get("scale_applied") or 1.0) / float((old_topo or {}).get("scale_applied") or 1.0) if old_topo else 1.0

    def prior(dim: int, fp: dict[str, Any] | None) -> dict[str, Any] | None:
        return scale_fingerprint(fp, dim, ratio)
    counts = {"kept": 0, "remapped": 0, "unmatched": 0, "ambiguous": 0}
    items: list[dict[str, Any]] = []

    def note(kind: str, owner: dict[str, Any], dim: int, tag: int, status: str, new_tag: int | None, cands: list[int]) -> None:
        counts[status] += 1
        if status != "kept":
            items.append({"owner_kind": kind, "owner_id": owner.get("id", ""), "owner_name": owner.get("name", ""), "dim": dim,
                          "old_tag": tag, "new_tag": new_tag, "status": status, "candidates": cands})

    def remap_refs(kind: str, owner: dict[str, Any], refs: list[dict[str, Any]], unresolved: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        out: list[dict[str, Any]] = []
        lost: list[dict[str, Any]] = []
        seen: set[tuple[int, int]] = set()
        # previously unresolved references come back when a later geometry matches them again
        for r, was_lost in [(r, False) for r in refs] + [(r, True) for r in unresolved]:
            dim, tag = int(r["dim"]), int(r["tag"])
            fp = r.get("fingerprint") or (None if was_lost else old.get(dim, tag))
            if was_lost and fp is None:
                lost.append(r)
                continue
            status, nt, cands = match_ref(dim, tag, prior(dim, fp), new)
            if was_lost and status in ("unmatched", "ambiguous"):
                lost.append(r)  # still lost: not reported again
                continue
            note(kind, owner, dim, tag, status, nt, cands)
            if nt is None:
                lost.append(_ref(dim, tag, prior(dim, fp)))
            elif (dim, nt) not in seen:
                seen.add((dim, nt))
                out.append(_ref(dim, nt, new.get(dim, nt)))
        return out, lost

    for kind, key in (("sizing", "sizing_controls"), ("inflation", "inflation_controls"), ("selection", "named_selections")):
        for c in s.get(key, []):
            c["entities"], c["unresolved"] = remap_refs(kind, c, c.get("entities", []), c.get("unresolved", []))
            c["outdated"] = len(c["unresolved"]) > 0

    for vt in s.get("virtual_topology", []):
        dim = int(vt.get("dim", 2))
        tags: list[int] = []
        lost_tags: list[int] = list(vt.get("unresolved", []))
        for t in vt.get("tags", []):
            status, nt, cands = match_ref(dim, int(t), prior(dim, old.get(dim, int(t))), new)
            note("virtual", vt, dim, int(t), status, nt, cands)
            if nt is None:
                lost_tags.append(int(t))
            elif nt not in tags:
                tags.append(nt)
        vt["tags"], vt["unresolved"] = tags, lost_tags
        vt["outdated"] = len(lost_tags) > 0

    if s.get("bodies"):
        owner = {"id": "bodies", "name": "Bodies to mesh"}
        kept_bodies: list[int] = []
        for t in s["bodies"]:
            status, nt, cands = match_ref(3, int(t), prior(3, old.get(3, int(t))), new)
            note("bodies", owner, 3, int(t), status, nt, cands)
            if nt is not None and nt not in kept_bodies:
                kept_bodies.append(nt)
        s["bodies"] = kept_bodies

    for bn in s.get("body_names", []):
        r = bn["entity"]
        dim, tag = int(r["dim"]), int(r["tag"])
        fp = r.get("fingerprint") or (None if bn.get("outdated") else old.get(dim, tag))
        if fp is None and bn.get("outdated"):
            continue
        status, nt, cands = match_ref(dim, tag, prior(dim, fp), new)
        if bn.get("outdated") and nt is None:
            continue
        note("body_name", {"id": f"body:{tag}", "name": bn.get("name", "")}, dim, tag, status, nt, cands)
        if nt is None:
            bn["entity"], bn["outdated"] = _ref(dim, tag, prior(dim, fp)), True
        else:
            bn["entity"], bn["outdated"] = _ref(dim, nt, new.get(dim, nt)), False

    # share-topology groups: their bodies follow the geometry like any reference; `scale` records the geometry they
    # now describe, so the next import can scale them (worker/groups.py)
    for g in (s.get("healing") or {}).get("body_groups", []):
        g["bodies"], g["unresolved"] = remap_refs("body_group", g, g.get("bodies", []), g.get("unresolved", []))
        g["outdated"] = len(g["unresolved"]) > 0
        g["scale"] = float(new_topo.get("scale_applied") or 1.0)

    # bodies made unique (instanced meshing) follow the geometry like any reference
    inst = s.get("instancing")
    if inst and (inst.get("unique") or inst.get("unresolved")):
        owner = {"id": "instancing", "name": "Bodies made unique"}
        inst["unique"], inst["unresolved"] = remap_refs("instancing", owner, inst.get("unique", []), inst.get("unresolved", []))
        inst["outdated"] = len(inst["unresolved"]) > 0

    # geometry operations find their body themselves when they are replayed (worker/operations.py); the new
    # topology says how that went
    status_of = {o.get("id"): o for o in new_topo.get("operations", [])}
    for op in s.get("operations", []):
        st = status_of.get(op.get("id"))
        if st is None or st.get("status") == "disabled":
            continue
        if op.get("kind", "split") != "split":
            # virtual-topology operations name no entity (they act on everything under their limit)
            op["outdated"] = st.get("status") == "failed"
            continue
        r = op.get("body") or {}
        dim, tag = int(r.get("dim", 3)), int(r.get("tag", -1))
        status = {"applied": "kept", "remapped": "remapped", "ambiguous": "ambiguous"}.get(st.get("status"), "unmatched")
        new_tag = st.get("body_tag") if status in ("kept", "remapped") else None
        note("operation", op, dim, tag, status, new_tag, list(st.get("candidates", [])))
        op["outdated"] = status not in ("kept", "remapped")
        if new_tag is not None:
            op["body"] = {**r, "tag": int(new_tag)}  # the fingerprint keeps describing the body before the split

    return s, {"counts": counts, "items": items}


def with_fingerprints(settings: dict[str, Any], topo: dict[str, Any]) -> dict[str, Any]:
    """Fill in the fingerprint of every reference that has none, from the topology it was made against."""
    idx = _Index(topo)

    def fill(r: dict[str, Any]) -> None:
        if not r.get("fingerprint"):
            r["fingerprint"] = idx.get(int(r["dim"]), int(r["tag"]))

    for key in ("sizing_controls", "inflation_controls", "named_selections"):
        for c in settings.get(key, []):
            for r in c.get("entities", []):
                fill(r)
    for bn in settings.get("body_names", []):
        if not bn.get("outdated"):
            fill(bn["entity"])
    for g in (settings.get("healing") or {}).get("body_groups", []):
        for r in g.get("bodies", []):
            fill(r)
    for r in (settings.get("instancing") or {}).get("unique", []):
        fill(r)
    return settings


# ---- geometry hash ------------------------------------------------------------------------------
def _num(v: Any) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return re.sub(r"e([+-])0*(\d)", r"e\1\2", format(float(v), ".14e"))
    return str(v)


def _op_key(op: dict[str, Any]) -> str:
    if op.get("kind", "split") in ("merge_faces", "collapse_edges"):
        limit = op.get("max_width") if op.get("kind") == "merge_faces" else op.get("max_length")
        return "|".join([str(op["kind"]), _num(bool(op.get("enabled", True))), _num(limit), _num(op.get("scale", 1.0))])
    fp = (op.get("body") or {}).get("fingerprint") or {}
    parts = [str(op.get("kind", "split")), _num(bool(op.get("enabled", True))), str(op.get("keep", "both")),
             ",".join(_num(v) for v in op.get("point", [])), ",".join(_num(v) for v in op.get("normal", [])),
             str((op.get("body") or {}).get("tag", "")), _num(fp.get("size", 0)), ",".join(_num(v) for v in fp.get("centroid", []))]
    return "|".join(parts)


def _group_key(g: dict[str, Any]) -> str:
    """A body group by the bodies it names (size and centroid, not tags, which a re-import may change)."""
    bodies = []
    for r in g.get("bodies", []):
        fp = r.get("fingerprint") or {}
        bodies.append(_num(fp.get("size", 0)) + "@" + ",".join(_num(v) for v in fp.get("centroid", [])) if fp else f"#{r.get('tag', '')}")
    return str(g.get("id", "")) + "|" + ";".join(sorted(bodies))


def geometry_hash(source: bytes, healing: dict[str, Any], operations: list[dict[str, Any]] | None = None) -> str:
    """sha256 of the source file, the healing settings and the geometry operations: equal hashes mean the same
    imported geometry."""
    h = hashlib.sha256(source)
    h.update(b"\0")
    # kernel "auto" is left out, so the hash of every geometry imported before the setting existed stays the same
    keys = [k for k in sorted(healing) if k != "body_groups" and not (k == "kernel" and healing[k] == "auto")]
    h.update(";".join(f"{k}={_num(healing[k])}" for k in keys).encode())
    groups = [g for g in healing.get("body_groups") or [] if g.get("bodies")]
    if groups:
        h.update(b"\0groups\0")
        h.update("\n".join(_group_key(g) for g in groups).encode())
    if operations:
        h.update(b"\0")
        h.update("\n".join(_op_key(o) for o in operations).encode())
    return h.hexdigest()
