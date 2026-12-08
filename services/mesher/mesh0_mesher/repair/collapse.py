"""Surgery on a patch: the three operators that remove a failing tetrahedron made by the surface mesh itself.

  collapse  a short edge between two boundary nodes becomes one node (an element standing on a strip or step far
            smaller than itself). CAD vertex nodes are kept before curve nodes, curve nodes before face nodes.
            Cost: the node that goes moves by the edge length.
  snap      a boundary node that lies on the opposite edge of a skin triangle (three nodes on one line: two CAD edges
            lying on top of each other, each with its own row of nodes): the edge is split at that node. No node
            moves. Cost: the distance of the node from the edge (the surface shifts by that much).
  peel      a flat element with two or three faces on one CAD face is removed; its other faces become the skin of that
            face (the diagonal is swapped). No cost.

A step is kept only if no element it writes is inverted, the allowed move holds and fewer elements of those it touches
are targets (with the same number: the worst one improves). Candidates of an element are tried smallest cost first.
Nothing outside the patch is touched: a node on the patch's interface or on a locked CAD face is never removed and no
locked triangle is deleted or added. After the last step the whole patch is checked (every inner face used twice, the
skin closed and classified, no inverted element); a patch that fails the check is returned unchanged.

numpy only: no gmsh, no scipy, no mmgpy. `repair_patch` is the entry point (repair/loop.py calls it per patch).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

import numpy as np

from .metrics import TET_EDGES, TET_FACES, tet_edge_lengths, tet_edge_ratio, tet_sicn, tet_volume
from .patch import INTERFACE, ON_EDGE_RATIO, Patch
from .spec import RepairSpec

OPERATORS = ("collapse", "snap", "peel")
# an edge is a collapse candidate when it is below this fraction of the longest edge of its element
SHORT_EDGE = 0.3
# a node is a snap candidate when its distance from the opposite edge is below this fraction of that edge
CAP_HEIGHT = ON_EDGE_RATIO
# an element written by a step may be this flat on the wrong side (round-off of a zero-volume element in a chain of
# flat elements); the final check of the patch still refuses any element with no volume
FLAT_SLACK = 1e-9
MAX_PASSES = 8

RANK_INSIDE, RANK_FACE, RANK_CURVE, RANK_CORNER = 0, 1, 2, 3


def _key(*nodes: int) -> tuple[int, ...]:
    return tuple(sorted(nodes))


@dataclass
class SurgeryResult:
    """The patch after surgery, in the patch's own node numbering (no node is added or moved)."""
    changed: bool
    tets: np.ndarray                         # (m, 4)
    tris: np.ndarray                         # (s, 3) CAD triangles of the patch skin, oriented as the model's were
    tri_face: np.ndarray                     # (s,)
    edges: np.ndarray                        # (e, 2) one row per CAD curve an edge lies on
    edge_curve: np.ndarray                   # (e,)
    steps: list[dict[str, Any]] = field(default_factory=list)       # every step kept, in order
    refused: dict[str, int] = field(default_factory=dict)           # reason -> count, of the elements left as targets
    merged_corners: list[tuple[int, int]] = field(default_factory=list)   # (node that went, node it became): CAD vertices
    largest_move: float = 0.0
    note: str = ""

    def count(self, name: str) -> int:
        return sum(1 for s in self.steps if s["op"] == name)


class Surgery:
    """A patch as dictionaries, with the three operators. Elements, skin triangles and curve edges are kept by their
    node sets; every skin triangle and curve edge keeps the node order the model gave it."""

    def __init__(self, patch: Patch, spec: RepairSpec, diagonal: float, is_target: Callable[[np.ndarray, np.ndarray], np.ndarray]):
        self.patch, self.spec, self.diagonal, self._is_target = patch, spec, float(diagonal), is_target
        self.xyz = patch.xyz
        self.tets: dict[int, tuple[int, ...]] = {i: tuple(t) for i, t in enumerate(patch.tets.tolist())}
        self._next = len(self.tets)
        self.node_tets: dict[int, set[int]] = {}
        for i, t in self.tets.items():
            for n in t:
                self.node_tets.setdefault(n, set()).add(i)
        # skin triangles: node set -> [nodes in the model's order, CAD face (INTERFACE for the patch's interface), locked]
        self.tri: dict[tuple[int, ...], list[Any]] = {}
        self.node_tris: dict[int, set[tuple[int, ...]]] = {}
        for t, f, locked in zip(patch.skin.tolist(), patch.skin_face.tolist(), patch.skin_locked.tolist()):
            self._add_tri(tuple(t), int(f), bool(locked))
        # curve edges: node pair -> {curve: nodes in the model's order}
        self.edge: dict[tuple[int, ...], dict[int, tuple[int, int]]] = {}
        self.node_edges: dict[int, set[tuple[int, ...]]] = {}
        for e, c in zip(patch.edges.tolist(), patch.edge_curve.tolist()):
            self._add_edge(tuple(e), int(c))
        n = len(self.xyz)
        self.rank = np.zeros(n, dtype=np.int8)
        cad = patch.skin[patch.skin_face != INTERFACE]
        if len(cad):
            self.rank[np.unique(cad)] = RANK_FACE
        if len(patch.edges):
            self.rank[np.unique(patch.edges)] = RANK_CURVE
        if len(patch.corners):
            self.rank[patch.corners] = RANK_CORNER
        # nodes of locked triangles (the interface of the patch, locked CAD faces): never removed
        self.frozen = np.zeros(n, dtype=bool)
        if patch.skin_locked.any():
            self.frozen[np.unique(patch.skin[patch.skin_locked])] = True
        # a patch is a set of elements: its skin may touch itself along an edge from the start. Such edges are
        # allowed to stay as they are; no step may make another one
        self._pinched = self._skin_edges_not_used_twice(set(self.tri))
        self.carried = np.zeros(n)          # how far the nodes merged into a node have come, at most
        self.steps: list[dict[str, Any]] = []
        self.merged_corners: list[tuple[int, int]] = []

    # ---- bookkeeping --------------------------------------------------------------------------------------------------
    def _add_tri(self, nodes: tuple[int, ...], face: int, locked: bool) -> None:
        k = _key(*nodes)
        self.tri[k] = [nodes, face, locked]
        for n in k:
            self.node_tris.setdefault(n, set()).add(k)

    def _del_tri(self, k: tuple[int, ...]) -> None:
        for n in k:
            self.node_tris[n].discard(k)
        del self.tri[k]

    def _add_edge(self, nodes: tuple[int, ...], curve: int) -> None:
        k = _key(*nodes)
        self.edge.setdefault(k, {}).setdefault(curve, (nodes[0], nodes[1]))
        for n in k:
            self.node_edges.setdefault(n, set()).add(k)

    def _del_edge(self, k: tuple[int, ...]) -> None:
        for n in k:
            self.node_edges[n].discard(k)
        del self.edge[k]

    @staticmethod
    def _skin_edges_not_used_twice(triangles: set[tuple[int, ...]]) -> set[tuple[int, int]]:
        if not triangles:
            return set()
        rows = np.asarray(sorted(triangles), dtype=np.int64)
        pairs, used = np.unique(np.concatenate([rows[:, [0, 1]], rows[:, [0, 2]], rows[:, [1, 2]]]), axis=0, return_counts=True)
        return {tuple(r) for r in pairs[used != 2].tolist()}

    def quality(self, tets: list[tuple[int, ...]]) -> np.ndarray:
        if not tets:
            return np.zeros(0)
        return tet_sicn(self.xyz, np.asarray(tets, dtype=np.int64))

    def targets(self, tets: list[tuple[int, ...]]) -> np.ndarray:
        if not tets:
            return np.zeros(0, dtype=bool)
        return self._is_target(self.xyz, np.asarray(tets, dtype=np.int64))

    def allowed_move(self, nodes: tuple[int, ...]) -> float:
        """The contract's largest move at these nodes: the local size is the median longest edge of the elements around."""
        ids: set[int] = set()
        for n in nodes:
            ids |= self.node_tets.get(n, set())
        if not ids:
            return 0.0
        lengths = tet_edge_lengths(self.xyz, np.asarray([self.tets[i] for i in ids], dtype=np.int64))
        return self.spec.allowed_move(float(np.median(lengths.max(axis=1))), self.diagonal)

    # ---- one step: elements, skin triangles and curve edges out and in; kept or refused ---------------------------------
    def _apply(self, name: str, gone: list[int], new: list[tuple[int, ...]], tri_del: list[tuple[int, ...]],
               tri_add: list[tuple[tuple[int, ...], int]], edge_del: list[tuple[int, ...]],
               edge_add: list[tuple[tuple[int, ...], int]], move: float, limit: float | None, **info: Any) -> str | None:
        """None when the step was kept, else the reason it was refused."""
        if limit is not None and move > limit:
            return "over the allowed move"
        if any(self.tri[k][2] for k in tri_del):
            return "a locked triangle would change"
        gone_set = set(gone)
        new_keys = [_key(*t) for t in new]
        if len(set(new_keys)) != len(new_keys):
            return "an element twice"
        nodes = {n for t in new for n in t}
        around = {_key(*self.tets[i]) for n in nodes for i in self.node_tets.get(n, ()) if i not in gone_set}
        if any(k in around for k in new_keys):
            return "an element twice"
        deleted = set(tri_del)
        add_keys = [_key(*t) for t, _ in tri_add]
        if len(set(add_keys)) != len(add_keys) or any(k in self.tri and k not in deleted for k in add_keys):
            return "the skin would fold"
        # every edge of a triangle that goes or comes must end with two skin triangles (or none): no pinch, no hole
        edges = {_key(k[x], k[y]) for k in list(deleted) + add_keys for x, y in ((0, 1), (0, 2), (1, 2))}
        for u, v in edges:
            n = sum(1 for k in self.node_tris.get(u, ()) if v in k and k not in deleted) + sum(1 for k in add_keys if u in k and v in k)
            if n not in (0, 2) and (u, v) not in self._pinched:
                return "the skin would not stay closed"
        old = [self.tets[i] for i in gone]
        q_old, q_new = self.quality(old), self.quality(new)
        if len(q_new) and q_new.min() < -FLAT_SLACK:
            return "an element would be inverted"
        bad_old, bad_new = int(self.targets(old).sum()), int(self.targets(new).sum())
        worst_old = float(q_old.min()) if len(q_old) else 1.0
        worst_new = float(q_new.min()) if len(q_new) else 1.0
        if not (bad_new < bad_old or (bad_new == bad_old and worst_new > worst_old)):
            return "not better"
        for i in gone:
            for n in self.tets[i]:
                self.node_tets[n].discard(i)
            del self.tets[i]
        for t in new:
            self.tets[self._next] = t
            for n in t:
                self.node_tets.setdefault(n, set()).add(self._next)
            self._next += 1
        for k in tri_del:
            self._del_tri(k)
        for t, f in tri_add:
            self._add_tri(t, f, False)
        for k in edge_del:
            self._del_edge(k)
        for e, c in edge_add:
            self._add_edge(e, c)
        volume_change = (float(tet_volume(self.xyz, np.asarray(new, dtype=np.int64)).sum()) if new else 0.0) \
            - (float(tet_volume(self.xyz, np.asarray(old, dtype=np.int64)).sum()) if old else 0.0)
        self.steps.append({"op": name, "targets_before": bad_old, "targets_after": bad_new, "worst_before": worst_old,
                           "worst_after": worst_new, "move": float(move), "elements_before": len(old),
                           "elements_after": len(new), "volume_change": volume_change, **info})
        return None

    def collapse(self, b: int, a: int, limit: float | None = None) -> str | None:
        """Node b becomes node a: the elements that hold both go, the others around b take a."""
        if self.frozen[b]:
            return "the node is locked"
        if self.rank[a] < self.rank[b]:
            return "a CAD vertex or curve node would leave its place"
        if self.rank[a] > RANK_INSIDE and self.rank[b] > RANK_INSIDE and not any(a in k for k in self.node_tris.get(b, ())):
            return "the edge is not on the surface"
        gone = sorted(self.node_tets[b])
        new = [tuple(a if n == b else n for n in self.tets[i]) for i in gone if a not in self.tets[i]]
        tri_del = sorted(self.node_tris.get(b, ()))
        tri_add = [(tuple(a if n == b else n for n in self.tri[k][0]), self.tri[k][1]) for k in tri_del if a not in k]
        edge_del = sorted(self.node_edges.get(b, ()))
        edge_add = [(tuple(a if n == b else n for n in nodes), c)
                    for k in edge_del if a not in k for c, nodes in self.edge[k].items()]
        move = float(np.linalg.norm(self.xyz[a] - self.xyz[b])) + float(self.carried[b])
        both_corners = self.rank[a] == RANK_CORNER and self.rank[b] == RANK_CORNER
        r = self._apply("collapse", gone, new, tri_del, tri_add, edge_del, edge_add, move, limit, nodes=(int(b), int(a)))
        if r is None:
            self.carried[a] = max(self.carried[a], move)
            if both_corners:
                self.merged_corners.append((int(b), int(a)))
        return r

    def snap(self, b: int, a: int, c: int, limit: float | None = None) -> str | None:
        """The edge a-c is split at the node b, which lies on it: every element, skin triangle and curve edge on a-c
        becomes two (one with a replaced by b, one with c replaced by b); those that hold all three go."""
        if self.frozen[a] and self.frozen[c]:
            return "the edge is locked"
        if _key(a, b, c) not in self.tri:
            return "not a skin triangle"
        ac = self.xyz[c] - self.xyz[a]
        s = float(np.clip((self.xyz[b] - self.xyz[a]) @ ac / (ac @ ac), 0.0, 1.0))
        move = float(np.linalg.norm(self.xyz[a] + s * ac - self.xyz[b]))
        gone = sorted(self.node_tets[a] & self.node_tets[c])
        new: list[tuple[int, ...]] = []
        for i in gone:
            t = self.tets[i]
            if b not in t:
                new.append(tuple(b if n == a else n for n in t))
                new.append(tuple(b if n == c else n for n in t))
        tri_del = sorted(k for k in self.node_tris.get(a, ()) if c in k)
        tri_add: list[tuple[tuple[int, ...], int]] = []
        for k in tri_del:
            if b not in k:
                nodes, face, _ = self.tri[k]
                tri_add.append((tuple(b if n == a else n for n in nodes), face))
                tri_add.append((tuple(b if n == c else n for n in nodes), face))
        edge_del = [k for k in (_key(a, c),) if k in self.edge]
        edge_add: list[tuple[tuple[int, ...], int]] = []
        for k in edge_del:
            for curve, nodes in self.edge[k].items():
                edge_add.append((tuple(b if n == nodes[1] else n for n in nodes), curve))
                edge_add.append((tuple(b if n == nodes[0] else n for n in nodes), curve))
        r = self._apply("snap", gone, new, tri_del, tri_add, edge_del, edge_add, move, limit, nodes=(int(b), int(a), int(c)))
        if r is None:
            if edge_del:
                self.rank[b] = max(self.rank[b], RANK_CURVE)
            self.rank[b] = max(self.rank[b], RANK_FACE)
        return r

    def peel(self, i: int) -> str | None:
        """Element i has two or three faces on one CAD face: it goes, and its other faces become skin of that face."""
        t = self.tets[i]
        faces = [tuple(t[j] for j in f) for f in TET_FACES]         # each seen from outside the element
        on = [f for f in faces if _key(*f) in self.tri]
        off = [f for f in faces if _key(*f) not in self.tri]
        if len(on) < 2:
            return "fewer than two faces on the skin"
        tags = {self.tri[_key(*f)][1] for f in on}
        if len(tags) != 1 or INTERFACE in tags:
            return "its skin faces are on different CAD faces"
        for x in range(len(on)):
            for y in range(x + 1, len(on)):
                if _key(*(set(on[x]) & set(on[y]))) in self.edge:
                    return "a CAD curve edge would vanish"
        face = tags.pop()
        # the model's triangles of this face run with or against the element's outward order: the new ones do the same
        first = on[0]
        model = self.tri[_key(*first)][0]
        same = _cyclic(model) == _cyclic(first)
        # seen from the elements that stay, the new skin faces point into the removed element
        tri_add = [((f[0], f[2], f[1]) if same else f, face) for f in off]
        return self._apply("peel", [i], [], [_key(*f) for f in on], tri_add, [], [], 0.0, None, nodes=tuple(int(n) for n in t))

    # ---- the loop over the targets of the patch --------------------------------------------------------------------------
    def candidates(self, t: tuple[int, ...]) -> list[tuple[float, int, int, int, int]]:
        """(cost, kind, b, a, c) of the element's steps: kind 0 collapse b -> a, kind 1 snap b onto a-c."""
        p = self.xyz[list(t)]
        lengths = np.array([np.linalg.norm(p[a] - p[b]) for a, b in TET_EDGES])
        longest = float(lengths.max())
        ratio = self.spec.max_edge_ratio
        out: set[tuple[float, int, int, int, int]] = set()
        for k in np.argsort(lengths)[:3]:
            if lengths[k] > SHORT_EDGE * longest and not (ratio is not None and longest > ratio * lengths[k]):
                break
            a, b = t[TET_EDGES[k][0]], t[TET_EDGES[k][1]]
            if self.rank[a] == RANK_INSIDE or self.rank[b] == RANK_INSIDE:
                continue
            if self.rank[a] >= self.rank[b]:
                out.add((float(lengths[k]), 0, b, a, -1))
            if self.rank[b] >= self.rank[a]:
                out.add((float(lengths[k]), 0, a, b, -1))
        for f in TET_FACES:
            tri = [t[x] for x in f]
            if _key(*tri) not in self.tri:
                continue
            for m in range(3):
                b, a, c = tri[m], tri[(m + 1) % 3], tri[(m + 2) % 3]
                ac = self.xyz[c] - self.xyz[a]
                s = float((self.xyz[b] - self.xyz[a]) @ ac / (ac @ ac))
                if not 0.0 < s < 1.0:
                    continue
                d = float(np.linalg.norm(self.xyz[a] + s * ac - self.xyz[b]))
                if d <= CAP_HEIGHT * float(np.linalg.norm(ac)):
                    out.add((d, 1, b, min(a, c), max(a, c)))
        return sorted(out)

    def run(self) -> dict[str, int]:
        """Work on the targets of the patch, worst first, until a pass keeps no step. Returns why the targets that are
        left were refused ({reason: count})."""
        refused: dict[int, str] = {}
        for _ in range(MAX_PASSES):
            made = 0
            refused = {}
            ids = list(self.tets)
            tets = [self.tets[i] for i in ids]
            quality, target = self.quality(tets), self.targets(tets)
            for j in np.argsort(quality, kind="stable"):
                if not target[j]:
                    continue
                i = ids[j]
                if i not in self.tets:
                    continue
                t = self.tets[i]
                if self.peel(i) is None:
                    made += 1
                    continue
                if not self.spec.surface_may_move:
                    refused[i] = "the contract allows no deviation from the CAD"
                    continue
                limit = self.allowed_move(t)
                reason = "no short boundary edge and no node on an opposite edge"
                done = False
                for cost, kind, b, a, c in self.candidates(t):
                    r = self.collapse(b, a, limit) if kind == 0 else self.snap(b, a, c, limit)
                    if r is None:
                        done = True
                        break
                    reason = r
                if done:
                    made += 1
                else:
                    refused[i] = reason
            if not made:
                break
        out: dict[str, int] = {}
        for i, reason in refused.items():
            if i in self.tets:
                out[reason] = out.get(reason, 0) + 1
        return out

    # ---- the result and its check ----------------------------------------------------------------------------------------
    def arrays(self) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """tets, CAD triangles with their faces, curve edges with their curves (interface triangles left out)."""
        tets = np.asarray(list(self.tets.values()), dtype=np.int64).reshape(-1, 4)
        cad = [(nodes, face) for nodes, face, _ in self.tri.values() if face != INTERFACE]
        tris = np.asarray([n for n, _ in cad], dtype=np.int64).reshape(-1, 3)
        tri_face = np.asarray([f for _, f in cad], dtype=np.int64)
        rows = [(nodes, curve) for per in self.edge.values() for curve, nodes in per.items()]
        edges = np.asarray([n for n, _ in rows], dtype=np.int64).reshape(-1, 2)
        edge_curve = np.asarray([c for _, c in rows], dtype=np.int64)
        return tets, tris, tri_face, edges, edge_curve

    def check(self) -> str | None:
        """None when the patch is a valid mesh that fits back, else what is wrong."""
        tets = np.asarray(list(self.tets.values()), dtype=np.int64).reshape(-1, 4)
        if len(tets) == 0:
            return "no element left"
        if (tet_volume(self.xyz, tets) <= 0).any():
            return "an element without volume"
        faces = np.sort(np.concatenate([tets[:, list(f)] for f in TET_FACES]), axis=1)
        uniq, count = np.unique(faces, axis=0, return_counts=True)
        if (count > 2).any():
            return "a face used by three elements"
        skin = {tuple(r) for r in uniq[count == 1].tolist()}
        if skin != set(self.tri):
            return "the skin and its triangles differ"
        if not self._skin_edges_not_used_twice(skin) <= self._pinched:
            return "the skin is not closed"
        on_skin = {_key(k[x], k[y]) for k in skin for x, y in ((0, 1), (0, 2), (1, 2))}
        if any(k not in on_skin for k in self.edge):
            return "a curve edge off the skin"
        original = {_key(*t) for t, locked in zip(self.patch.skin.tolist(), self.patch.skin_locked.tolist()) if locked}
        now = {k for k, v in self.tri.items() if v[2]}
        if original != now:
            return "a locked triangle changed"
        return None


def _cyclic(t: tuple[int, ...]) -> tuple[int, ...]:
    """The triangle's nodes rotated so that the smallest comes first (keeps the sense of rotation)."""
    i = t.index(min(t))
    return t[i:] + t[:i]


def _unchanged(patch: Patch, note: str = "", refused: dict[str, int] | None = None) -> SurgeryResult:
    cad = patch.skin_face != INTERFACE
    return SurgeryResult(changed=False, tets=patch.tets, tris=patch.skin[cad], tri_face=patch.skin_face[cad], edges=patch.edges,
                         edge_curve=patch.edge_curve, note=note, refused=refused or {})


def target_mask(spec: RepairSpec) -> Callable[[np.ndarray, np.ndarray], np.ndarray]:
    """The contract's targets as a function of (xyz, tets): SICN at or below the minimum (or not a number), and with a
    maximum edge ratio the elements above it."""
    def mask(xyz: np.ndarray, tets: np.ndarray) -> np.ndarray:
        out = ~(tet_sicn(xyz, tets) > spec.min_sicn)
        if spec.max_edge_ratio is not None:
            out |= tet_edge_ratio(xyz, tets) > spec.max_edge_ratio
        return out
    return mask


def repair_patch(patch: Patch, spec: RepairSpec, diagonal: float) -> SurgeryResult:
    """Collapse, snap and peel on the patch. diagonal: of the body (for the contract's allowed move)."""
    surgery = Surgery(patch, spec, diagonal, target_mask(spec))
    refused = surgery.run()
    if not surgery.steps:
        return _unchanged(patch, refused=refused)
    problem = surgery.check()
    if problem is not None:
        return _unchanged(patch, note=f"the steps were dropped: {problem}", refused=refused)
    tets, tris, tri_face, edges, edge_curve = surgery.arrays()
    return SurgeryResult(changed=True, tets=tets, tris=tris, tri_face=tri_face, edges=edges, edge_curve=edge_curve,
                         steps=surgery.steps, refused=refused, merged_corners=surgery.merged_corners,
                         largest_move=max((s["move"] for s in surgery.steps), default=0.0))
