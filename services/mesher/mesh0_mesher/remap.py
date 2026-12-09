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
is flagged `outdated`, so the user can re-pick them.

Defeaturing (server only) adds a step before these rules. The kernel records what became of every entity it changed
(geometry_kernel/defeature.py): a reference to an entity that was removed gets the status "removed" (and is kept in
`unresolved`, so it comes back if the defeature step is switched off); a reference to an entity that was modified is
moved to what it became, and only then matched by the rules above. Everything here works on plain JSON dicts so that the Python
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


def fingerprints(topo: dict[str, Any] | None, dim: int) -> dict[int, dict[str, Any]]:
    """The fingerprint of every entity of one dimension, by tag, in one pass (fingerprint_of indexes the whole report
    for every call, which is minutes for a choice on every body of a large assembly)."""
    return {int(e["tag"]): _entity_fingerprint(dim, e) for e in (topo or {}).get(_LISTS[dim], [])}


def match_fingerprint(topo: dict[str, Any], dim: int, fp: dict[str, Any] | None) -> int | None:
    """The tag of the one entity of `topo` that a fingerprint describes (type compared loosely, so a fingerprint
    written by the kernel fits); None when there is none or more than one."""
    if not fp:
        return None
    idx = _Index(topo)
    want = _loose_type(fp.get("type"))
    hits = [t for t, f in idx.by_dim.get(dim, {}).items() if _loose_type(f.get("type")) == want
            and same_entity({**fp, "type": f.get("type")}, f, idx.diag)]
    if len(hits) > 1:
        c = fp.get("centroid") or []
        hits.sort(key=lambda t: math.dist(idx.by_dim[dim][t].get("centroid") or c, c))
        d0 = math.dist(idx.by_dim[dim][hits[0]].get("centroid") or c, c)
        d1 = math.dist(idx.by_dim[dim][hits[1]].get("centroid") or c, c)
        return hits[0] if d0 < 0.5 * d1 else None
    return hits[0] if hits else None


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


def _coincides(a: dict[str, Any], b: dict[str, Any] | None, diag: float) -> bool:
    """The same entity, not a look-alike near it: the centres agree to 1e-6 of the diagonal (the caller has already
    compared type and size). Two entities that share a centre, such as concentric cylinders, both coincide."""
    if not b or len(a.get("centroid") or []) != 3 or len(b.get("centroid") or []) != 3:
        return False
    return math.dist(a["centroid"], b["centroid"]) <= 1e-6 * diag


def _loose_type(t: Any) -> str:
    """Type names without their spelling differences between gmsh and the kernel ("BSpline surface", "BSplineSurface")."""
    return re.sub(r"(surface|curve|\s+)", "", str(t or "").lower())


class _History:
    """The defeature history of one import: rows {"old_fp", "status": "removed" | "modified", "new_fp": [...]} per
    entity kind, in the units of the new geometry."""

    def __init__(self, history: dict[str, Any] | None, diag: float, ratio: float = 1.0):
        """ratio: scale of the geometry the fingerprints are compared in, over the scale the history was recorded at."""
        self.rows = {3: (history or {}).get("body", []), 2: (history or {}).get("face", []), 1: (history or {}).get("edge", []),
                     0: (history or {}).get("vertex", [])}
        if ratio != 1.0:
            self.rows = {dim: [{**row, "old_fp": scale_fingerprint(row.get("old_fp"), dim, ratio),
                                "new_fp": [scale_fingerprint(n, dim, ratio) for n in row.get("new_fp") or []]} for row in rows]
                         for dim, rows in self.rows.items()}
        self.diag = diag

    def __bool__(self) -> bool:
        return any(self.rows.values())

    def find(self, dim: int, fp: dict[str, Any] | None) -> dict[str, Any] | None:
        """The row of the entity fp describes: the nearest one whose type, centre and size fit; None when none does."""
        if not fp or len(fp.get("centroid") or []) != 3:
            return None
        best, best_d = None, 0.0
        size = float(fp.get("size") or 0.0)
        for row in self.rows.get(dim, []):
            old = row.get("old_fp") or {}
            c = old.get("centroid") or []
            if len(c) != 3 or _loose_type(old.get("type")) != _loose_type(fp.get("type")):
                continue
            d = math.dist(c, fp["centroid"])
            if d > CENTROID_TOL * self.diag:
                continue
            so = float(old.get("size") or 0.0)
            if abs(so - size) > SIZE_TOL * max(abs(so), abs(size)):
                continue
            if best is None or d < best_d:
                best, best_d = row, d
        return best

    def origins(self, dim: int, fp: dict[str, Any] | None) -> list[dict[str, Any]]:
        """The entities of the source that became the entity fp describes (the history read backwards): the old
        fingerprints of every "modified" row with a successor of that type, centre and size."""
        if not fp or len(fp.get("centroid") or []) != 3:
            return []
        size = float(fp.get("size") or 0.0)
        out = []
        for row in self.rows.get(dim, []):
            for n in row.get("new_fp") or []:
                c = n.get("centroid") or []
                sn = float(n.get("size") or 0.0)
                if (len(c) == 3 and _loose_type(n.get("type")) == _loose_type(fp.get("type")) and math.dist(c, fp["centroid"]) <= CENTROID_TOL * self.diag
                        and abs(sn - size) <= SIZE_TOL * max(abs(sn), abs(size))):
                    if row.get("old_fp"):
                        out.append(row["old_fp"])
                    break
        return out


def scale_fingerprint(fp: dict[str, Any] | None, dim: int, r: float) -> dict[str, Any] | None:
    """The fingerprint of the same entity after a uniform scale by r about the origin (a unit / scale change)."""
    if fp is None or r == 1.0:
        return fp
    return {**fp, "centroid": [c * r for c in fp.get("centroid") or []], "bbox": [c * r for c in fp.get("bbox") or []],
            "size": float(fp.get("size") or 0.0) * r ** dim}


def _ref(dim: int, tag: int, fp: dict[str, Any] | None) -> dict[str, Any]:
    return {"dim": dim, "tag": tag, "fingerprint": fp}


def remap_settings(settings: dict[str, Any], old_topo: dict[str, Any] | None, new_topo: dict[str, Any],
                   history: dict[str, Any] | None = None, previous_history: dict[str, Any] | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    """Re-attach every entity reference in `settings` (a MeshSettings dict) to `new_topo`.

    history: the defeature history of the import that made new_topo ({"body" | "face" | "edge" | "vertex": rows}, see
    geometry_kernel/defeature.py), when defeature steps ran. References follow it before the fingerprint rules.
    previous_history: the same for the import that made old_topo. A reference to an entity that the previous steps
    had modified, and that nothing matches now, is traced back to the entities of the source it came from and
    forward again (so removing or changing a defeature step does not lose the controls on the faces it had changed).

    Returns the updated settings and a report {counts, items}; items list every reference that did not keep its tag.
    """
    s = copy.deepcopy(settings)
    old, new = _Index(old_topo), _Index(new_topo)
    hist = _History(history, new.diag)
    # a unit or scale change moves every entity: compare the old fingerprints scaled to the new geometry
    ratio = float(new_topo.get("scale_applied") or 1.0) / float((old_topo or {}).get("scale_applied") or 1.0) if old_topo else 1.0
    before = _History(previous_history, new.diag, ratio)

    def prior(dim: int, fp: dict[str, Any] | None) -> dict[str, Any] | None:
        return scale_fingerprint(fp, dim, ratio)
    counts = {"kept": 0, "remapped": 0, "unmatched": 0, "ambiguous": 0}
    if hist or before:
        counts["removed"] = 0
    items: list[dict[str, Any]] = []

    def resolve(dim: int, tag: int, fp: dict[str, Any] | None) -> tuple[str, list[int], list[int]]:
        """(status, new tags, candidates) of one reference, through the defeature history first. A modified entity
        can have become more than one (a face cut in two): then every piece is returned."""
        done = forward(dim, tag, fp)
        if done is not None:
            return done
        status, nt, cands = match_ref(dim, tag, fp, new)
        if status == "ambiguous" and hist and fp:
            # the import ran defeature steps and this entity is in none of them, so it is exactly where it was: of
            # several look-alikes within the tolerances (the two sides of a thin wall), one coincides with it
            exact = [t for t in cands if _coincides(fp, new.get(dim, t), new.diag)]
            if len(exact) == 1:
                return ("kept" if exact[0] == tag else "remapped"), exact, []
        if nt is None and before:
            # an entity the previous steps had made: back to the source entities it came from, forward from each
            tags: list[int] = []
            gone = 0
            origins = before.origins(dim, fp)
            for ofp in origins:
                step = forward(dim, tag, ofp)
                if step is None:
                    _, t, _ = match_ref(dim, tag, {**ofp, "type": _new_type(dim, ofp)}, new)
                    step = ("remapped", [] if t is None else [t], [])
                gone += step[0] == "removed"
                tags.extend(t for t in step[1] if t not in tags)
            if tags:
                return ("kept" if tags == [tag] else "remapped"), tags, []
            if origins and gone == len(origins):
                return "removed", [], []
        return status, ([] if nt is None else [nt]), cands

    def forward(dim: int, tag: int, fp: dict[str, Any] | None) -> tuple[str, list[int], list[int]] | None:
        """The reference through the history of this import; None when the history does not cover the entity."""
        row = hist.find(dim, fp) if hist else None
        if row is None:
            return None
        if row.get("status") == "removed":
            return "removed", [], []
        tags: list[int] = []
        for nfp in row.get("new_fp") or []:
            _, nt, _ = match_ref(dim, tag, {**nfp, "type": _new_type(dim, nfp)}, new)
            if nt is not None and nt not in tags:
                tags.append(nt)
        return (("kept" if tags == [tag] else "remapped"), tags, []) if tags else None

    def _new_type(dim: int, nfp: dict[str, Any]) -> str:
        # the history names types as the kernel does; take the spelling of the new topology where they differ
        want = _loose_type(nfp.get("type"))
        for f in new.by_dim.get(dim, {}).values():
            if _loose_type(f.get("type")) == want:
                return f.get("type", "")
        return nfp.get("type", "")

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
            status, nts, cands = resolve(dim, tag, prior(dim, fp))
            if was_lost and status in ("unmatched", "ambiguous", "removed"):
                lost.append(r)  # still lost: not reported again
                continue
            note(kind, owner, dim, tag, status, nts[0] if nts else None, cands)
            if not nts:
                lost.append(_ref(dim, tag, prior(dim, fp)))
            for nt in nts:
                if (dim, nt) not in seen:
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
            status, nts, cands = resolve(dim, int(t), prior(dim, old.get(dim, int(t))))
            note("virtual", vt, dim, int(t), status, nts[0] if nts else None, cands)
            if not nts:
                lost_tags.append(int(t))
            for nt in nts:
                if nt not in tags:
                    tags.append(nt)
        vt["tags"], vt["unresolved"] = tags, lost_tags
        vt["outdated"] = len(lost_tags) > 0

    if s.get("bodies"):
        owner = {"id": "bodies", "name": "Bodies to mesh"}
        kept_bodies: list[int] = []
        for t in s["bodies"]:
            status, nts, cands = resolve(3, int(t), prior(3, old.get(3, int(t))))
            note("bodies", owner, 3, int(t), status, nts[0] if nts else None, cands)
            for nt in nts:
                if nt not in kept_bodies:
                    kept_bodies.append(nt)
        s["bodies"] = kept_bodies

    for bn in s.get("body_names", []):
        r = bn["entity"]
        dim, tag = int(r["dim"]), int(r["tag"])
        fp = r.get("fingerprint") or (None if bn.get("outdated") else old.get(dim, tag))
        if fp is None and bn.get("outdated"):
            continue
        status, nts, cands = resolve(dim, tag, prior(dim, fp))
        nt = nts[0] if nts else None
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

    # the mesh method chosen for single bodies (tetrahedra in a hex job, swept in a tet job) follows the geometry too
    for h in s.get("hex_methods") or []:
        owner = {"id": h.get("id", ""), "name": h.get("name") or ("Tetrahedra on bodies" if h.get("method") == "tet" else "Swept hexahedra on bodies")}
        h["bodies"], h["unresolved"] = remap_refs("hex_method", owner, h.get("bodies", []), h.get("unresolved", []))
        h["outdated"] = len(h["unresolved"]) > 0

    # solid or shell per body (Wave D) follows the geometry the same way
    for c in s.get("body_methods") or []:
        owner = {"id": c.get("id", ""), "name": c.get("name") or ("Shell on bodies" if c.get("method") == "shell" else "Solid on bodies")}
        c["bodies"], c["unresolved"] = remap_refs("body_method", owner, c.get("bodies", []), c.get("unresolved", []))
        c["outdated"] = len(c["unresolved"]) > 0

    # connections (Wave D PR-D6): the bolt of every accepted fastener group and the two bodies of every interface
    # choice follow the geometry like any reference. A bolt that moved in revised CAD is not where its fingerprint
    # says: it is taken up again as the nearest bolt of the same size among the fastener groups of the new import that
    # no choice names yet, when one is clearly the nearest (a moved hole pattern replays its bolts)
    conn = s.get("connections") or {}
    if conn.get("fasteners"):
        report = new_topo.get("fasteners") or {}
        group_bolts = [int(g["bolt"]) for g in report.get("groups") or []] if report.get("status") == "done" else []
        for c in conn["fasteners"]:
            owner = {"id": c.get("id", ""), "name": c.get("name") or "Idealised fasteners"}
            c["bolts"], c["unresolved"] = remap_refs("fastener", owner, c.get("bolts", []), c.get("unresolved", []))
        taken = {int(r["tag"]) for c in conn["fasteners"] for r in c.get("bolts", [])}
        for c in conn["fasteners"]:
            owner = {"id": c.get("id", ""), "name": c.get("name") or "Idealised fasteners"}
            still: list[dict[str, Any]] = []
            for r in c.get("unresolved", []):
                fp = r.get("fingerprint") or {}
                size, centre = float(fp.get("size") or 0.0), fp.get("centroid") or []
                near = []
                for t in group_bolts:
                    f = new.get(3, t)
                    if t in taken or not f or len(centre) != 3 or len(f.get("centroid") or []) != 3:
                        continue
                    if size > 0 and abs(float(f.get("size") or 0.0) - size) <= SIZE_TOL * size:
                        near.append((math.dist(f["centroid"], centre), t))
                near.sort()
                if near and (len(near) == 1 or near[0][0] < 0.5 * near[1][0]):
                    t = near[0][1]
                    taken.add(t)
                    c["bolts"].append(_ref(3, t, new.get(3, t)))
                    for it in reversed(items):   # the reference was reported as lost a moment ago: it is found
                        if it["owner_kind"] == "fastener" and it["owner_id"] == owner["id"] and it["old_tag"] == int(r["tag"]) and it["new_tag"] is None:
                            counts[it["status"]] -= 1
                            counts["remapped"] += 1
                            it.update(status="remapped", new_tag=t, candidates=[])
                            break
                    else:
                        note("fastener", owner, 3, int(r["tag"]), "remapped", t, [])
                else:
                    still.append(r)
            c["unresolved"] = still
            c["outdated"] = len(still) > 0
    for c in conn.get("interfaces") or []:
        # a side that is lost stays in its field with the fingerprint it had (and in `unresolved`), so it comes back
        # when a later geometry has the body again
        owner = {"id": c.get("id", ""), "name": c.get("name") or "Interface"}
        was_lost = {(int(r["dim"]), int(r["tag"])) for r in c.get("unresolved", [])}
        lost: list[dict[str, Any]] = []
        for key in ("body_a", "body_b"):
            r = c.get(key)
            if not r:
                continue
            tag = int(r["tag"])
            again = (3, tag) in was_lost
            fp = r.get("fingerprint") or (None if again else old.get(3, tag))
            status, nts, cands = ("unmatched", [], []) if fp is None else resolve(3, tag, prior(3, fp))
            if nts or not again:
                note("interface", owner, 3, tag, status, nts[0] if nts else None, cands)
            if nts:
                c[key] = _ref(3, nts[0], new.get(3, nts[0]))
            else:
                c[key] = _ref(3, tag, prior(3, fp))
                lost.append(c[key])
        c["unresolved"], c["outdated"] = lost, len(lost) > 0

    # recorded cuts into sweepable blocks: the concave edges each cut is placed from again, and the body. A body that
    # changed (a hole moved) is not found by its own fingerprint, but it is the one body that has the cut's edges. A
    # cut whose body is gone is outdated (not applied: the job searches for cuts itself); one that lost only its
    # edges is placed from its recorded point
    for c in s.get("partitions") or []:
        owner = {"id": c.get("id", ""), "name": c.get("name") or "Cut into blocks"}
        was_lost = bool(c.get("outdated"))
        lost_edges = [r for r in c.get("unresolved", []) if int(r.get("dim", 3)) == 1]
        c["edges"], gone_edges = remap_refs("partition", owner, c.get("edges", []), lost_edges)
        tags = {int(e["tag"]) for e in c["edges"]}
        having = [int(b["tag"]) for b in new_topo.get("bodies", []) if tags and tags <= set(b.get("edge_tags") or [])]
        ref = next((r for r in c.get("unresolved", []) if int(r.get("dim", 3)) == 3), c["body"]) if was_lost else c["body"]
        tag = int(ref["tag"])
        fp = ref.get("fingerprint") or (None if was_lost else old.get(3, tag))
        status, nts, cands = ("unmatched", [], []) if (was_lost and fp is None) else resolve(3, tag, prior(3, fp))
        if not nts and len(having) == 1:
            status, nts, cands = ("kept" if having[0] == tag else "remapped"), having, []
        if nts or not was_lost:
            note("partition", owner, 3, tag, status, nts[0] if nts else None, cands)
        if nts:
            c["body"] = _ref(3, nts[0], new.get(3, nts[0]))
        c["unresolved"] = ([] if nts else [_ref(3, tag, prior(3, fp))]) + gone_edges
        c["outdated"] = not nts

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

    # defeature steps were replayed by the kernel; its report says how each went
    step_of = {o.get("id"): o for o in (new_topo.get("defeature") or {}).get("steps", [])}
    for op in s.get("defeature_steps", []):
        st = step_of.get(op.get("id"))
        if st is not None and op.get("enabled", True):
            _remap_defeature(op, st, new_topo, note)

    return s, {"counts": counts, "items": items}


def _remap_defeature(op: dict[str, Any], st: dict[str, Any], new_topo: dict[str, Any], note) -> None:
    """A defeature step after its replay: flag it when nothing of it was found or removed; for a step that names its
    faces, report the faces that were not found and take over the signature of those found somewhere else (revised
    CAD), so the next replay finds them where they are now."""
    op["outdated"] = st.get("status") in ("not_found", "failed", "unsupported")
    refs = st.get("refs") or []
    faces = op.get("faces") or []
    if len(refs) != len(faces):
        return
    moved = False
    for face, r in zip(faces, refs):
        tag = int(face.get("tag") or -1)
        status = r.get("status", "unmatched")
        sig = r.get("signature")
        if op.get("feature", "faces") == "faces" and status != "kept":
            note("defeature", op, 2, tag, status if status in ("remapped", "ambiguous") else "unmatched", None, [])
        if sig and status in ("kept", "remapped"):
            if status == "remapped":
                face["fingerprint"] = {k: sig[k] for k in ("type", "centroid", "size", "bbox")}
                moved = True
            face["adjacency"] = sig.get("adjacency", "")
    if moved or not op.get("scale"):
        op["scale"] = float(new_topo.get("scale_applied") or 1.0)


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
    for h in settings.get("hex_methods") or []:
        for r in h.get("bodies", []):
            fill(r)
    for c in settings.get("body_methods") or []:
        for r in c.get("bodies", []):
            fill(r)
    conn = settings.get("connections") or {}
    for c in conn.get("fasteners") or []:
        for r in c.get("bolts", []):
            fill(r)
    for c in conn.get("interfaces") or []:
        if not c.get("outdated"):
            for key in ("body_a", "body_b"):
                if c.get(key):
                    fill(c[key])
    for c in settings.get("partitions") or []:
        if not c.get("outdated"):
            fill(c["body"])
            for r in c.get("edges", []):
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
    if op.get("kind") == "defeature":
        faces = []
        for f in op.get("faces") or []:
            fp = f.get("fingerprint") or {}
            faces.append(_num(fp.get("size", 0)) + "@" + ",".join(_num(v) for v in fp.get("centroid", [])))
        return "|".join(["defeature", _num(bool(op.get("enabled", True))), str(op.get("feature", "faces")), _num(op.get("max_size")),
                         str(op.get("engine", "auto")), _num(op.get("max_volume_change_percent", 0.5)), ";".join(sorted(faces))])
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
