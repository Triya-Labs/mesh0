"""Instanced meshing of large assemblies (Wave A, PR-A3): every repeated body is meshed once and its mesh is copied
onto the other bodies of the same shape.

The instanced import (worker/instanced.py, PR-A2) loads one compound of all bodies into gmsh, every copy being its
prototype's shape under a rigid motion, with the entities of a copy numbered in its prototype's order. This module
decides which bodies are meshed (plan), hides the others from gmsh while it meshes (hide), and then writes the mesh
of every meshed body onto its copies inside the gmsh model (copy_meshes): nodes moved by the rigid motion, new node
and element tags, every node and element classified on the copy's own vertex, edge, face or volume. Everything after
that (quality, element sets per body, named selections, surfaces, the deck, the .msh master, the viewer buffers) reads
the gmsh model as it always did and so holds every instance.

What is copied and what is not:
* A body is a copy only when its placement is proven here again: the same number of faces, edges and vertices as the
  body it copies, the same face-edge and edge-vertex connections entity for entity, a rotation matrix that is a
  proper rotation (determinant +1, so orientation is kept and no element is mirrored), and every vertex within
  POSITION_RTOL of the moved vertex. A body that fails any of these is meshed on its own and named in the report.
* Controls: a sizing or inflation control (or a virtual face) on any body of a family acts on the body that is
  meshed, so on all of them. A body listed in settings.instancing.unique ("make unique") leaves its family: it is
  meshed on its own, with only the controls set on itself.
* A body a refinement region reaches is meshed on its own (a region is fixed in space, so it does not act the same on
  every placement). The bodies of a family that carries prism inflation layers are meshed one by one, with the
  control applied to each (extruded layers replace the body's volume, which a copy cannot follow).
* Sizes are evaluated where the meshed body stands: a local size on one body grades into its own family only.
* Touching instances are not joined (bodies of a large assembly are meshed independently, as before); the deck's
  coincident-node check reports them as it did.

This module imports gmsh only inside its functions.
"""
from __future__ import annotations

import time
from typing import Any, Callable, Iterable

import numpy as np

ROTATION_TOL = 1e-9     # |R R^T - I| and |det R - 1| of a placement
POSITION_RTOL = 1e-8    # vertex of a copy vs the moved vertex of its source, as a fraction of the model diagonal
REASON_UNIQUE = "made unique"
REASON_REGION = "inside a refinement region"
REASON_PLACEMENT = "its placement is not a proper rigid motion"
REASON_TOPOLOGY = "its entities are not numbered like its prototype's"
REASON_POSITION = "its vertices are not where its prototype's are moved to"


def as_matrix(m: Iterable[float]) -> np.ndarray:
    """A 3x4 placement (row-major: rotation | translation)."""
    return np.asarray(list(m), dtype=float).reshape(3, 4)


def is_rigid(m: np.ndarray, tol: float = ROTATION_TOL) -> bool:
    """Whether the 3x4 matrix is a proper rigid motion: an orthonormal rotation with determinant +1 (a mirror image
    has -1 and would turn every element inside out)."""
    r = m[:, :3]
    return bool(np.abs(r @ r.T - np.eye(3)).max() <= tol and abs(float(np.linalg.det(r)) - 1.0) <= tol)


def relative(source: np.ndarray, target: np.ndarray) -> np.ndarray:
    """The motion that carries a body placed by `source` onto the body placed by `target` (both prototype -> body)."""
    rs, ts = source[:, :3], source[:, 3]
    rt, tt = target[:, :3], target[:, 3]
    r = rt @ rs.T
    return np.hstack([r, (tt - r @ ts)[:, None]])


def moved(points: np.ndarray, m: np.ndarray) -> np.ndarray:
    return points @ m[:, :3].T + m[:, 3]


class Plan:
    """Which bodies are meshed and which receive a copy (plain data; see plan())."""

    def __init__(self) -> None:
        self.source: dict[int, int] = {}            # every body in the mesh -> the body whose mesh it carries (itself when meshed)
        self.route: dict[int, int] = {}             # body of a repeated shape -> the body a control on it acts on
        self.alone: set[int] = set()                # bodies taken out of their family (unique, region, failed proof)
        self.copies: dict[int, list[int]] = {}      # meshed body -> the bodies that receive its mesh (ascending)
        self.motion: dict[int, np.ndarray] = {}     # copy -> 3x4 motion from its source
        self.family: dict[int, int] = {}            # every body -> the prototype body of its shape (the import's table)
        self.one_by_one: set[int] = set()           # families (prototype tags) meshed body by body (prism layers)
        self.entities: dict[int, dict[int, np.ndarray]] = {}   # body -> {2: face tags, 1: edge tags, 0: vertex tags}, ascending
        self.owner: dict[int, dict[int, tuple[int, int]]] = {2: {}, 1: {}, 0: {}}   # dim -> tag -> (body, local index)
        self.detached: list[dict[str, Any]] = []    # [{"body", "reason"}] bodies taken out of their family
        self.hidden: set[int] = set()               # volumes gmsh must not mesh (the copies)
        self.seconds: dict[str, float] = {}
        self.copied: dict[str, int] = {"bodies": 0, "nodes": 0, "elements": 0}

    # ---- what the rest of the job asks ----
    def count(self, body: int) -> int:
        """Bodies that carry the mesh of this meshed body (itself included)."""
        return 1 + len(self.copies.get(int(body), ()))

    def counts(self) -> dict[int, int]:
        return {b: 1 + len(c) for b, c in self.copies.items()}

    def bodies_of(self, body: int) -> list[int]:
        return [int(body)] + list(self.copies.get(int(body), ()))

    def meshed(self) -> list[int]:
        return sorted(b for b, s in self.source.items() if b == s)

    def meshed_faces(self) -> list[int]:
        return sorted(int(f) for b in self.meshed() for f in self.entities[b][2])

    def targets(self, dim: int, tag: int) -> list[int]:
        """Where a control on entity (dim, tag) acts: the same entity of the body that is meshed for it, or, in a
        family meshed one by one, that entity of every body of the family. An entity of no known body is returned
        as it is."""
        if dim == 3:
            body, local = int(tag), 0
        else:
            body, local = self.owner[dim].get(int(tag), (None, 0))
        if body not in self.route:
            return [int(tag)]
        if self.family[body] in self.one_by_one and body not in self.alone:
            bodies = [b for b in sorted(self.source) if self.family[b] == self.family[body] and b not in self.alone]
        else:
            bodies = [self.route[body]]
        return [b if dim == 3 else int(self.entities[b][dim][local]) for b in bodies]

    def summary(self) -> dict[str, Any]:
        """The instancing block of the mesh summary."""
        meshed = self.meshed()
        return {"enabled": True, "bodies": len(self.source), "meshed_bodies": len(meshed),
                "copied_bodies": len(self.source) - len(meshed), "families": len(self.copies),
                "largest_family": max((1 + len(c) for c in self.copies.values()), default=1),
                "detached": [dict(d) for d in self.detached],
                "copied_nodes": int(self.copied["nodes"]), "copied_elements": int(self.copied["elements"]),
                "seconds": {k: round(v, 3) for k, v in self.seconds.items()}}


def body_entities(bodies: Iterable[int]) -> tuple[dict[int, dict[int, np.ndarray]], dict[int, np.ndarray], dict[int, np.ndarray]]:
    """Faces, edges and vertices of every body ({body: {2, 1, 0: ascending tags}}), and the edges of every face and
    the vertices of every edge (ascending tags)."""
    import gmsh

    out: dict[int, dict[int, np.ndarray]] = {}
    face_edges: dict[int, np.ndarray] = {}
    edge_vertices: dict[int, np.ndarray] = {}
    for b in bodies:
        faces = np.unique(np.abs(np.asarray(gmsh.model.getAdjacencies(3, int(b))[1], dtype=np.int64)))
        edges: list[np.ndarray] = []
        for f in faces:
            e = np.unique(np.abs(np.asarray(gmsh.model.getAdjacencies(2, int(f))[1], dtype=np.int64)))
            face_edges[int(f)] = e
            edges.append(e)
        edge_tags = np.unique(np.concatenate(edges)) if edges else np.zeros(0, dtype=np.int64)
        verts: list[np.ndarray] = []
        for e in edge_tags:
            if int(e) not in edge_vertices:
                edge_vertices[int(e)] = np.unique(np.abs(np.asarray(gmsh.model.getAdjacencies(1, int(e))[1], dtype=np.int64)))
            verts.append(edge_vertices[int(e)])
        out[int(b)] = {2: faces, 1: edge_tags, 0: np.unique(np.concatenate(verts)) if verts else np.zeros(0, dtype=np.int64)}
    return out, face_edges, edge_vertices


def _same_topology(a: dict[int, np.ndarray], b: dict[int, np.ndarray], face_edges: dict[int, np.ndarray],
                   edge_vertices: dict[int, np.ndarray]) -> bool:
    """Whether bodies a and b have the same connections entity for entity (by position in their ascending tags)."""
    if any(len(a[d]) != len(b[d]) for d in (2, 1, 0)):
        return False
    for fa, fb in zip(a[2], b[2]):
        ea, eb = face_edges[int(fa)], face_edges[int(fb)]
        if len(ea) != len(eb) or not np.array_equal(np.searchsorted(a[1], ea), np.searchsorted(b[1], eb)):
            return False
    for ea, eb in zip(a[1], b[1]):
        va, vb = edge_vertices[int(ea)], edge_vertices[int(eb)]
        if len(va) != len(vb) or not np.array_equal(np.searchsorted(a[0], va), np.searchsorted(b[0], vb)):
            return False
    return True


def _vertex_xyz(tags: np.ndarray) -> np.ndarray:
    import gmsh

    return np.array([gmsh.model.getValue(0, int(t), []) for t in tags], dtype=float).reshape(-1, 3)


def plan(table: dict[str, Any], diag: float, keep: Iterable[int] | None = None, unique: Iterable[int] = (),
         regions: list[dict[str, Any]] | None = None, layered: Iterable[tuple[int, int]] = (),
         log: Callable[[str], None] | None = None) -> Plan | None:
    """Decide which bodies are meshed and which are copies. Call it on the model as imported (every body present).

    table: the instance table of the prepared geometry ({"prototype": [tag of the prototype of body i + 1],
    "matrix": [3x4 prototype -> body]}). keep: the bodies that are meshed at all (settings.bodies; None = all).
    unique: bodies made unique. regions: [{"name", "box": [xmin, ymin, zmin, xmax, ymax, zmax]}] refinement regions
    with their transition; a body whose box meets one is meshed on its own. layered: (dim, tag) of the entities of
    enabled prism-layer inflation controls; their families are meshed body by body.
    Returns None when there is nothing to copy (every body is then meshed as before)."""
    import gmsh

    t0 = time.monotonic()
    proto = [int(p) for p in table.get("prototype") or []]
    matrices = [as_matrix(m) for m in table.get("matrix") or []]
    present = sorted(int(t) for _, t in gmsh.model.getEntities(3))
    if len(proto) != len(present) or present != list(range(1, len(proto) + 1)) or len(matrices) != len(proto):
        if log:
            log(f"Instanced meshing off: the instance table lists {len(proto)} bodies, the model has {len(present)}")
        return None
    kept = set(present) if keep is None else {int(b) for b in keep} & set(present)
    p = Plan()
    p.family = {b: proto[b - 1] for b in present}
    sizes: dict[int, int] = {}
    for b in kept:
        sizes[p.family[b]] = sizes.get(p.family[b], 0) + 1
    if not any(n > 1 for n in sizes.values()):
        return None
    placed: dict[int, int] = {}
    for b in present:
        placed[p.family[b]] = placed.get(p.family[b], 0) + 1
    # the bodies of every shape that is placed more than once and meshed at least once (also the bodies left out of
    # the mesh: a control on one of them acts on its family); entities are needed for these and for nothing else
    repeated = [b for b in present if placed[p.family[b]] > 1 and p.family[b] in sizes]
    p.entities, face_edges, edge_vertices = body_entities(repeated)
    for b in repeated:
        for d in (2, 1, 0):
            for i, t in enumerate(p.entities[b][d]):
                p.owner[d][int(t)] = (b, i)

    def detach(body: int, reason: str) -> None:
        if body not in p.alone:
            p.alone.add(body)
            if body in kept:
                p.detached.append({"body": body, "reason": reason})

    for b in unique:
        if int(b) in p.entities:
            detach(int(b), REASON_UNIQUE)
    for r in regions or []:
        lo, hi = np.asarray(r["box"][:3], dtype=float), np.asarray(r["box"][3:], dtype=float)
        for b in repeated:
            if b in p.alone or b not in kept:
                continue
            bb = gmsh.model.getBoundingBox(3, b)
            if all(bb[k] <= hi[k] and bb[k + 3] >= lo[k] for k in range(3)):
                detach(b, f"{REASON_REGION} ('{r.get('name', '')}')")
    for dim, tag in layered:
        body = int(tag) if dim == 3 else (p.owner.get(dim, {}).get(int(tag)) or (None,))[0]
        if body in p.entities and body not in p.alone:
            p.one_by_one.add(p.family[body])

    tol = POSITION_RTOL * diag
    xyz: dict[int, np.ndarray] = {}
    for fam in sorted(sizes):
        members = [b for b in repeated if p.family[b] == fam and b in kept and b not in p.alone]
        if fam in p.one_by_one or len(members) < 2:
            continue
        ok = []
        for b in members:
            if is_rigid(matrices[b - 1]):
                ok.append(b)
            else:
                detach(b, REASON_PLACEMENT)
        if len(ok) < 2:
            continue
        src = ok[0]
        xyz[src] = _vertex_xyz(p.entities[src][0])
        for b in ok[1:]:
            m = relative(matrices[src - 1], matrices[b - 1])
            if not _same_topology(p.entities[src], p.entities[b], face_edges, edge_vertices):
                detach(b, REASON_TOPOLOGY)
                continue
            if len(xyz[src]) and float(np.abs(moved(xyz[src], m) - _vertex_xyz(p.entities[b][0])).max()) > tol:
                detach(b, REASON_POSITION)
                continue
            p.copies.setdefault(src, []).append(b)
            p.motion[b] = m
    p.source = {b: b for b in kept}
    for src, cs in p.copies.items():
        for b in cs:
            p.source[b] = src
    # where a control acts: on the body meshed for the family. A body left out of the mesh (settings.bodies) passes
    # its controls on to its family; a body taken out of its family keeps them to itself
    for b in repeated:
        if b in kept:
            p.route[b] = p.source[b]
        elif b not in p.alone:
            first = [m for m in repeated if p.family[m] == p.family[b] and m in kept and m not in p.alone]
            p.route[b] = p.source[first[0]] if first else b
    p.hidden = {b for cs in p.copies.values() for b in cs}
    p.seconds["plan"] = time.monotonic() - t0
    if not p.copies and not p.one_by_one:
        return None
    return p


def map_settings(settings: Any, p: Plan) -> Any:
    """The settings with every sizing control, inflation control and virtual face moved onto the bodies that are
    meshed (Plan.targets). Named selections keep their entities: every instance has its own in the mesh."""

    def refs(ents: list[Any]) -> list[Any]:
        out: list[Any] = []
        seen: set[tuple[int, int]] = set()
        for e in ents:
            for t in p.targets(e.dim, e.tag):
                if (e.dim, t) not in seen:
                    seen.add((e.dim, t))
                    out.append(e if t == e.tag else e.model_copy(update={"tag": t, "fingerprint": None}))
        return out

    def same(a: list[Any], b: list[Any]) -> bool:
        return len(a) == len(b) and all(x is y for x, y in zip(a, b))

    upd: dict[str, Any] = {}
    for key in ("sizing_controls", "inflation_controls"):
        new = []
        changed = False
        for c in getattr(settings, key):
            ents = refs(c.entities)
            if same(ents, c.entities):
                new.append(c)
            else:
                new.append(c.model_copy(update={"entities": ents}))
                changed = True
        if changed:
            upd[key] = new
    vts, seen_vt, changed = [], set(), False
    for vt in settings.virtual_topology:
        tags = list(dict.fromkeys(t for tag in vt.tags for t in p.targets(vt.dim, tag)))
        key = (vt.dim, tuple(sorted(tags)))
        if key in seen_vt:
            changed = True     # the same virtual face set on two bodies of one family: once on the meshed body
            continue
        seen_vt.add(key)
        if tags != list(vt.tags):
            vt, changed = vt.model_copy(update={"tags": tags}), True
        vts.append(vt)
    if changed:
        upd["virtual_topology"] = vts
    return settings.model_copy(update=upd) if upd else settings


def hide(p: Plan | None) -> None:
    """Take the copies out of gmsh's sight: with Mesh.MeshOnlyVisible they are neither surface- nor volume-meshed.
    Bodies of an instanced import share no face, edge or vertex, so hiding a body with its boundary touches no other."""
    import gmsh

    if p is None or not p.hidden:
        return
    gmsh.model.setVisibility([(3, b) for b in sorted(p.hidden)], 0, recursive=True)
    gmsh.option.setNumber("Mesh.MeshOnlyVisible", 1)


def show_all() -> None:
    import gmsh

    gmsh.model.setVisibility(gmsh.model.getEntities(), 1)
    gmsh.option.setNumber("Mesh.MeshOnlyVisible", 0)


def drop(p: Plan, bodies: Iterable[int]) -> list[int]:
    """Bodies removed from the model after planning (their surface mesh crosses itself): they and their copies get no
    mesh. Returns all bodies that go (the given ones and their copies)."""
    gone: list[int] = []
    for b in bodies:
        gone += p.bodies_of(int(b))
        for c in p.copies.pop(int(b), []):
            p.motion.pop(c, None)
            p.hidden.discard(c)
            p.source.pop(c, None)
        p.source.pop(int(b), None)
    return sorted(gone)


def _body_mesh(body: int, ents: dict[int, np.ndarray]) -> dict[str, Any]:
    """The mesh of one meshed body, entity by entity: nodes (tags, coordinates, parametric coordinates) and elements
    (type, tags, node tags) of its volume and of every face, edge and vertex, in local entity order."""
    import gmsh

    nodes, elements = [], []
    count = 0
    for dim, tags in ((0, ents[0]), (1, ents[1]), (2, ents[2]), (3, np.array([body]))):
        for local, tag in enumerate(tags):
            nt, xyz, par = gmsh.model.mesh.getNodes(dim, int(tag), includeBoundary=False, returnParametricCoord=True)
            nt = np.asarray(nt, dtype=np.int64)
            if len(nt):
                par = np.asarray(par, dtype=float)
                nodes.append((dim, local, nt, np.asarray(xyz, dtype=float).reshape(-1, 3),
                              par if dim in (1, 2) and len(par) == dim * len(nt) else np.zeros(0)))
            et, tg, nd = gmsh.model.mesh.getElements(dim, int(tag))
            for e, t, n in zip(et, tg, nd):
                if len(t):
                    elements.append((dim, local, int(e), len(t), np.asarray(n, dtype=np.int64)))
                    count += len(t)
    all_tags = np.sort(np.concatenate([n[2] for n in nodes])) if nodes else np.zeros(0, dtype=np.int64)
    return {"nodes": nodes, "elements": elements, "tags": all_tags, "element_count": count}


def _msh_block(header: tuple[int, int, int], count: int, *arrays: np.ndarray) -> bytes:
    return np.array(header, dtype=np.int32).tobytes() + np.array([count], dtype=np.uint64).tobytes() + b"".join(a.tobytes() for a in arrays)


def merge_msh(path: str, node_blocks: list[bytes], elem_blocks: list[bytes], nodes: int, elements: int, first_node: int,
              first_elem: int, who: str) -> None:
    """Write node and element blocks (_msh_block, by entity) as one binary MSH 4.1 file at path and merge it into the
    gmsh model: gmsh attaches every block to the entity it names and leaves the mesh that is there alone. The tags run
    from first_node / first_elem on, without gaps. Raises RuntimeError when the model does not hold exactly the new
    nodes and elements afterwards. who: the name the error speaks under."""
    import gmsh

    with open(path, "wb") as f:
        f.write(b"$MeshFormat\n4.1 1 8\n" + np.array([1], dtype=np.int32).tobytes() + b"\n$EndMeshFormat\n$Nodes\n")
        f.write(np.array([len(node_blocks), nodes, first_node, first_node + nodes - 1], dtype=np.uint64).tobytes())
        f.writelines(node_blocks)
        f.write(b"\n$EndNodes\n$Elements\n")
        f.write(np.array([len(elem_blocks), elements, first_elem, first_elem + elements - 1], dtype=np.uint64).tobytes())
        f.writelines(elem_blocks)
        f.write(b"\n$EndElements\n")
    before = (len(gmsh.model.mesh.getNodes()[0]), sum(len(t) for t in gmsh.model.mesh.getElements()[1]))
    gmsh.merge(path)
    # the reader does not refresh gmsh's tag lookups: without this the new elements are "unknown" to it
    gmsh.model.mesh.rebuildNodeCache(False)
    gmsh.model.mesh.rebuildElementCache(False)
    # number nodes and elements as gmsh does after it meshes (continuous, volume elements first): the .msh
    # master then carries the node and element numbers of the deck, as it does when no mesh is copied
    gmsh.model.mesh.renumberNodes()
    gmsh.model.mesh.renumberElements()
    after = (len(gmsh.model.mesh.getNodes()[0]), sum(len(t) for t in gmsh.model.mesh.getElements()[1]))
    if after != (before[0] + nodes, before[1] + elements):
        raise RuntimeError(f"{who}: the model holds {after[0] - before[0]:,} new nodes and {after[1] - before[1]:,} new "
                           f"elements after the merge, not the {nodes:,} and {elements:,} written.")


def copy_meshes(p: Plan, log: Callable[[str], None] | None = None, scratch: str | None = None) -> dict[str, int]:
    """Write the mesh of every meshed body onto its copies in the gmsh model, then make every body visible again.

    A copy gets one new node per node of its source (moved by the copy's motion, same parametric coordinates: the copy
    is the same shape under a location) and one new element per element, with the same node order, on the entity of
    the copy that corresponds to the source's. Node and element tags continue after the largest tags in the model.

    The copies enter gmsh as one MSH 4.1 file (binary, nodes and elements by entity) that is merged into the model:
    gmsh attaches every block to the entity it names and leaves the mesh that is there alone. Adding them through
    gmsh.model.mesh.addNodes / addElementsByType costs one rebuild of the whole model's node index per call (225
    microseconds per call on a 23,000-node model, growing with the model), which is hours on a large assembly.
    scratch: folder for that file (a temporary folder otherwise); the file is removed afterwards.
    Raises RuntimeError when a source's elements use a node that is not classified on the source body (the copy
    would then share nodes with another body), or when gmsh does not hold exactly the copied nodes and elements
    after the merge."""
    import os
    import tempfile

    import gmsh

    t0 = time.monotonic()
    # gmsh gives every model vertex its node even when the vertex is hidden: empty the copies before they are written,
    # or each would keep one node per vertex that no element uses (they would travel into the .msh file)
    stale = [(d, int(t)) for src in p.copies for b in p.copies[src] for d in (2, 1, 0) for t in p.entities[b][d]]
    stale += [(3, b) for src in p.copies for b in p.copies[src]]
    if stale:
        gmsh.model.mesh.clear(sorted(stale, reverse=True))
    first_node = next_node = int(gmsh.model.mesh.getMaxNodeTag()) + 1
    first_elem = next_elem = int(gmsh.model.mesh.getMaxElementTag()) + 1
    done = {"bodies": 0, "nodes": 0, "elements": 0}
    node_blocks: list[bytes] = []
    elem_blocks: list[bytes] = []
    for src in sorted(p.copies):
        mesh = _body_mesh(src, p.entities[src])
        own = mesh["tags"]
        for _, _, _, _, nd in mesh["elements"]:
            pos = np.clip(np.searchsorted(own, nd), 0, max(0, len(own) - 1))
            if not len(own) or not np.array_equal(own[pos], nd):
                raise RuntimeError(f"Instanced meshing: elements of body {src} use nodes that belong to another body; "
                                   "its copies cannot be written.")
        rank = [np.searchsorted(own, nt).astype(np.uint64) for _, _, nt, _, _ in mesh["nodes"]]
        conn = [np.searchsorted(own, nd).astype(np.uint64).reshape(n, -1) for _, _, _, n, nd in mesh["elements"]]
        for b in p.copies[src]:
            m, mine = p.motion[b], p.entities[b]
            for (dim, local, nt, xyz, par), r in zip(mesh["nodes"], rank):
                tag = b if dim == 3 else int(mine[dim][local])
                pos = moved(xyz, m)
                if len(par):
                    pos = np.hstack([pos, par.reshape(len(nt), dim)])
                node_blocks.append(_msh_block((dim, tag, 1 if len(par) else 0), len(nt), r + np.uint64(next_node), np.ascontiguousarray(pos)))
            for (dim, local, et, n, _), c in zip(mesh["elements"], conn):
                tag = b if dim == 3 else int(mine[dim][local])
                rows = np.empty((n, c.shape[1] + 1), dtype=np.uint64)
                rows[:, 0] = np.arange(next_elem, next_elem + n, dtype=np.uint64)
                rows[:, 1:] = c + np.uint64(next_node)
                elem_blocks.append(_msh_block((dim, tag, et), n, rows))
                next_elem += n
            next_node += len(own)
            done["bodies"] += 1
            done["nodes"] += len(own)
            done["elements"] += mesh["element_count"]
    if done["nodes"]:
        fd, path = tempfile.mkstemp(suffix=".msh", prefix="mesh0_copies_", dir=scratch)
        os.close(fd)
        try:
            merge_msh(path, node_blocks, elem_blocks, done["nodes"], done["elements"], first_node, first_elem, "Instanced meshing")
            del node_blocks, elem_blocks
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
    show_all()
    p.hidden = set()
    p.copied = done
    p.seconds["copy"] = time.monotonic() - t0
    if log:
        log(f"Instanced meshing: {len(p.copies):,} meshed bodies copied onto {done['bodies']:,} bodies of the same shape "
            f"({done['nodes']:,} nodes, {done['elements']:,} elements of all dimensions, {p.seconds['copy']:.1f} s)")
    return done
