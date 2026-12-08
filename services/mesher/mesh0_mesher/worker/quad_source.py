"""Source quad meshes of swept bodies (Wave B PR-B2): the ladder of docs/qa-audit/WAVE_B_PLAN.md section 4.

A swept hex mesh is its source quad mesh moved along the sweep axis, so the corner angles of the source quads are the
corner angles of the hexes: the source decides the scaled Jacobian. Measured in the plan (section 3.3), gmsh's
unstructured quad meshers alone do not carry the hex gate, so the rungs are tried in this order and the first whose
mesh is all quads and clears the source bar (SOURCE_MIN_SJ, SOURCE_MEDIAN_SJ) is used:

  1. sources built by rule, in this module, with no mesher (repeatable to the bit):
       mapped   a four-sided face, by transfinite interpolation of its four edges
       grid     faces whose straight edges are parallel to two perpendicular directions (a rectangle, an L, T or U
                section, a plate with rectangular windows), by completing their vertices into a grid; every round
                hole gets a square cell of that grid, meshed as four blocks between the circle and the square (a
                bar with a cross hole, a perforated plate)
       polar    a ring between two concentric circles: rings times sectors
       disc     a full disc: a block core with curved sides and four blocks out to the circle
  2. quasi_structured  gmsh Algorithm 11. It hangs on more than one thread, is not repeatable and can run for minutes,
                so it only ever runs in a child process (this module's command line), on one thread, under a time
                budget, never in deterministic mode and never on a face with prescribed edge divisions (it doubles
                them). A job has one such process (`Children`): it reads the geometry once and meshes each request
                in a fork of itself, so an assembly is not read again for every body.
                All gmsh rungs of a job together have JOB_BUDGET_S of meshing time: once it is used up, a body that
                still needs one keeps tetrahedra and says so (`source_budget`).
  3. full_quad  gmsh's simple full-quad recombination, with every boundary edge given an even division count first
                (it raises "1D mesh cannot be divided by 2" otherwise). Also in the child process, on one thread, so
                the worker's own gmsh state is never touched: repeatable.
  4. graded_quad  (Wave C PR-C6) for the sources the two rungs above leave below the bar. Two things were measured
                on them: (a) an edge of the source far shorter than the element size (a 0.05 mm riser beside 2.5 mm
                elements) gets its two divisions with nothing between the two sizes, because the even division
                counts of rung 3 are spread evenly along every edge and the job's minimum size stops any grading:
                the quad that joins them has a 12 degree corner; (b) the full-quad recombination pairs two triangles
                into a quad that has two of its edges on a smooth part of the boundary, and after the subdivision
                that quad has a corner of 160 degrees or more. This rung asks gmsh for triangles of twice the size,
                with a size that grows away from every short edge at the job's growth rate (down to half the edge:
                the short edge gets two divisions, as in rung 3), pairs the triangles into quads itself (never the
                pair in (b)), lets gmsh subdivide every element once (all quads; the new boundary nodes go on the
                CAD curve) and smooths the result if that is better. Child process, one thread: repeatable. Not on a
                face with prescribed edge divisions (the subdivision doubles them).

Every rung returns corner positions and quads; `finish` then does the same for all of them: quads turned
counter-clockwise about the sweep direction, every boundary node and element edge classified onto its CAD vertex or
edge (and checked: every CAD edge is covered from end to end), mid-side nodes for quadratic elements put on the CAD
curve (boundary) or kept as the rule made them (interior), and the corner scaled Jacobian measured.

gmsh is imported inside the functions; the module itself needs numpy only.
"""
from __future__ import annotations

import math
import os
import pickle
import subprocess
import sys
import tempfile
import time
from typing import Any, Callable

import numpy as np

SOURCE_MIN_SJ = 0.35       # source bar: smallest corner scaled Jacobian of the source quads (the B-HEX gate numbers)
SOURCE_MEDIAN_SJ = 0.85    # and the median over the quads
STRUCTURED = ("mapped", "grid", "polar", "disc", "rings")
CHILD_RUNGS = ("quasi_structured", "full_quad", "graded_quad")
RUNGS = STRUCTURED + CHILD_RUNGS
RUNG_WORDS = {"mapped": "mapped four-sided face", "grid": "rectilinear grid", "polar": "polar rings", "disc": "disc with a block core",
              "rings": "concentric rings",
              "quasi_structured": "quasi-structured quads (gmsh Algorithm 11)", "full_quad": "full-quad recombination",
              "graded_quad": "graded quads from paired triangles"}
# the rules of blocks of a partition (worker/hex_blocks.py), which are not rungs of the ladder
BLOCK_RULE_WORDS = {"grid": "rectilinear grid", "triangle": "three-block triangle"}
ALG11_BUDGET_S = 30.0      # per body, meshing time only; MESH0_SWEEP_ALG11_BUDGET_S overrides
ALG11_BUDGET_ENV = "MESH0_SWEEP_ALG11_BUDGET_S"
FULL_QUAD_BUDGET_S = 120.0
JOB_BUDGET_S = 600.0       # all gmsh rungs of one job together, meshing time only; MESH0_SWEEP_SOURCES_BUDGET_S overrides.
JOB_BUDGET_ENV = "MESH0_SWEEP_SOURCES_BUDGET_S"   # An assembly has hundreds of shapes: the rung budgets alone bound nothing
MATCH_RTOL = 1e-8          # a source node is on a CAD vertex / edge: distance as a fraction of the model diagonal
GRADED_GROWTH = (1.1, 1.5)     # graded_quad: the job's growth rate is kept inside this range
GRADED_PAIR_MIN = 0.5      # graded_quad: two triangles become a quad when its smallest corner sine is at least this
GRADED_SMOOTH_COS = -0.42  # graded_quad: two boundary edges that meet at more than 115 degrees are a smooth boundary there
GRADED_SMOOTHING = 5       # graded_quad: Laplace passes over the interior nodes (kept only when the mesh is better for them)
HOLE_BLOCK, HOLE_BLOCK_MIN, HOLE_BLOCK_MAX = 2.0, 1.25, 3.0     # half side of the square around a round hole, in radii
DISC_CORE = 0.6            # corners of the disc's block core, as a fraction of the radius
DISC_BULGE = math.radians(15.0)   # the core's sides are arcs that leave their chord at this angle: 120 degree corners
MAX_SOURCE_QUADS = 2_000_000      # a structured rule never builds more than this (the part cap refuses far earlier)


def job_budget() -> float:
    try:
        return max(0.0, float(os.environ.get(JOB_BUDGET_ENV, JOB_BUDGET_S)))
    except ValueError:
        return JOB_BUDGET_S


class NotApplicable(Exception):
    """This rung's rule does not fit the source (the next rung is tried)."""


class SourceError(Exception):
    """The rung produced a mesh that cannot be used (the next rung is tried)."""


def alg11_budget() -> float:
    try:
        return max(0.01, float(os.environ.get(ALG11_BUDGET_ENV, ALG11_BUDGET_S)))
    except ValueError:
        return ALG11_BUDGET_S


# ----------------------------------------------------------------------------------------------
# the source faces as plane geometry
# ----------------------------------------------------------------------------------------------
class Edge:
    """One CAD edge of the source faces in the source plane."""

    def __init__(self, tag: int, origin: np.ndarray, eu: np.ndarray, ev: np.ndarray):
        import gmsh

        self.tag = tag
        self.type = gmsh.model.getType(1, tag)
        down = [int(v) for v in gmsh.model.getAdjacencies(1, tag)[1]]
        self.vertices = (down[0], down[-1]) if down else (0, 0)
        self.closed = len(down) == 0 or down[0] == down[-1]
        lo, hi = gmsh.model.getParametrizationBounds(1, tag)
        self.u0, self.u1 = float(lo[0]), float(hi[0])
        self._frame = (origin, eu, ev)
        us = np.linspace(self.u0, self.u1, 129)
        pts = self.at(us)
        seg = np.linalg.norm(np.diff(pts, axis=0), axis=1)
        self._s = np.concatenate([[0.0], np.cumsum(seg)])
        self._us = us
        self.length = float(self._s[-1])
        self.exact = self.type in ("Line", "Circle")     # their parameter runs with the arc length
        if self.type == "Circle":
            self.length = abs(self.u1 - self.u0) * float(np.linalg.norm(pts[0] - self.centre(pts)))
        elif self.type == "Line":
            self.length = float(np.linalg.norm(pts[-1] - pts[0]))
        self.p0, self.p1 = pts[0], pts[-1]

    def centre(self, pts: np.ndarray | None = None) -> np.ndarray:
        """Centre of the circle through three points of the edge (meaningful for circles)."""
        if pts is None:
            pts = self.at(np.linspace(self.u0, self.u1, 129))
        a, b, c = pts[0], pts[43], pts[86]
        d = 2.0 * (a[0] * (b[1] - c[1]) + b[0] * (c[1] - a[1]) + c[0] * (a[1] - b[1]))
        if abs(d) < 1e-300:
            raise NotApplicable("a circle edge is degenerate")
        ux = ((a @ a) * (b[1] - c[1]) + (b @ b) * (c[1] - a[1]) + (c @ c) * (a[1] - b[1])) / d
        uy = ((a @ a) * (c[0] - b[0]) + (b @ b) * (a[0] - c[0]) + (c @ c) * (b[0] - a[0])) / d
        return np.array([ux, uy])

    def at(self, us: Any) -> np.ndarray:
        """Plane coordinates of the edge at parameters us."""
        import gmsh

        o, eu, ev = self._frame
        xyz = np.asarray(gmsh.model.getValue(1, self.tag, [float(u) for u in np.atleast_1d(us)]), dtype=float).reshape(-1, 3) - o
        return np.stack([xyz @ eu, xyz @ ev], axis=1)

    def fractions(self, t: np.ndarray, forward: bool = True) -> np.ndarray:
        """Plane coordinates at arc-length fractions t in [0, 1] from the start (forward) or the end of the edge."""
        t = np.asarray(t, dtype=float)
        if not forward:
            t = 1.0 - t
        if self.exact:
            us = self.u0 + (self.u1 - self.u0) * t
        else:
            us = np.interp(t * self._s[-1], self._s, self._us)
        return self.at(us)


class Geometry:
    """The source faces of one body, in a plane frame whose third axis is the sweep direction."""

    def __init__(self, faces: list[int], axis: Any, diag: float, deviation: float = 0.0):
        """deviation: the stated deviation of a tolerant recipe step on this body (worker/hex_sweep.py tolerant_bodies):
        its edges end up to that far from their vertices, so a source node is on a CAD vertex or edge within it."""
        import gmsh

        self.faces = [int(f) for f in faces]
        self.diag = float(diag)
        self.tol = MATCH_RTOL * self.diag + float(deviation)
        self.en = np.asarray(axis, dtype=float) / float(np.linalg.norm(axis))
        k = int(np.argmin(np.abs(self.en)))
        self.eu = np.cross(self.en, np.eye(3)[k])
        self.eu /= np.linalg.norm(self.eu)
        self.ev = np.cross(self.en, self.eu)
        self.face_edges: dict[int, list[int]] = {}
        tags: list[int] = []
        for f in self.faces:
            es = sorted({abs(int(t)) for _, t in gmsh.model.getBoundary([(2, f)], combined=False, oriented=False, recursive=False)})
            self.face_edges[f] = es
            tags += es
        tags = sorted(set(tags))
        vtags = sorted({int(v) for e in tags for v in gmsh.model.getAdjacencies(1, e)[1]})
        self.vertex_xyz = {v: np.asarray(gmsh.model.getValue(0, v, []), dtype=float) for v in vtags}
        if not vtags:
            raise NotApplicable("the source faces have no vertex")
        self.origin = self.vertex_xyz[vtags[0]].copy()
        self.edges = {e: Edge(e, self.origin, self.eu, self.ev) for e in tags}
        self.vertices = {v: self.plane(p) for v, p in self.vertex_xyz.items()}
        self.edge_faces = {e: [f for f in self.faces if e in self.face_edges[f]] for e in tags}
        self.area = {f: float(gmsh.model.occ.getMass(2, f)) for f in self.faces}

    def plane(self, xyz: np.ndarray) -> np.ndarray:
        d = np.asarray(xyz, dtype=float) - self.origin
        return np.stack([d @ self.eu, d @ self.ev], axis=-1)

    def space(self, xy: np.ndarray) -> np.ndarray:
        xy = np.asarray(xy, dtype=float)
        return self.origin + xy[..., :1] * self.eu + xy[..., 1:2] * self.ev

    def loops(self, face: int) -> list[list[tuple[int, bool]]]:
        """The boundary loops of a face, the outer one first: each a closed chain of (edge, forward)."""
        left = set(self.face_edges[face])
        loops: list[list[tuple[int, bool]]] = []
        while left:
            e = min(left)
            left.discard(e)
            ed = self.edges[e]
            loop = [(e, True)]
            start, at = ed.vertices
            while at != start:
                nxt = [x for x in left if at in self.edges[x].vertices and not self.edges[x].closed]
                if len(nxt) != 1:
                    raise NotApplicable("the boundary loops of the source face cannot be followed")
                x = nxt[0]
                left.discard(x)
                fwd = self.edges[x].vertices[0] == at
                loop.append((x, fwd))
                at = self.edges[x].vertices[1] if fwd else self.edges[x].vertices[0]
            loops.append(loop)
        loops.sort(key=lambda lp: -abs(self.loop_area(lp)))
        return loops

    def loop_points(self, loop: list[tuple[int, bool]], per_edge: int = 24) -> np.ndarray:
        t = np.linspace(0.0, 1.0, per_edge, endpoint=False)
        return np.concatenate([self.edges[e].fractions(t, fwd) for e, fwd in loop])

    def loop_area(self, loop: list[tuple[int, bool]]) -> float:
        p = self.loop_points(loop)
        q = np.roll(p, -1, axis=0)
        return 0.5 * float(np.sum(p[:, 0] * q[:, 1] - q[:, 0] * p[:, 1]))


class PlaneEdge:
    """One edge of a kernel section (geometry_kernel/arrangement.py) in the section plane: a straight line or an arc
    of a circle, by its formula. The same interface as Edge; its parameter is the arc length (line) or the angle
    (circle). Any other curve has type "Curve" and no formula: the rules and the ladder do not take it."""

    def __init__(self, tag: int, row: dict[str, Any]):
        self.tag = tag
        self.kind = row["kind"]
        self.type = {"line": "Line", "circle": "Circle"}.get(self.kind, "Curve")
        self.vertices = (int(row["v"][0]) + 1, int(row["v"][1]) + 1)
        self.closed = bool(row["closed"])
        self.p0, self.p1 = np.asarray(row["p0"], dtype=float), np.asarray(row["p1"], dtype=float)
        self.exact = True
        if self.kind == "line":
            self.length = float(np.linalg.norm(self.p1 - self.p0))
            self.u0, self.u1 = 0.0, self.length
            self._d = (self.p1 - self.p0) / max(self.length, 1e-300)
        elif self.kind == "circle":
            self._c = np.asarray(row["centre"], dtype=float)
            self.radius = float(row["radius"])
            self.u0, self.u1 = float(row["a0"]), float(row["a0"]) + float(row["turn"])
            self.length = self.radius * abs(self.u1 - self.u0)
        else:
            pts = np.asarray(row["points"], dtype=float)
            self.length = float(np.linalg.norm(np.diff(pts, axis=0), axis=1).sum())
            self.u0, self.u1 = 0.0, self.length

    def centre(self, pts: np.ndarray | None = None) -> np.ndarray:
        if self.kind != "circle":
            raise NotApplicable("an edge of the source is not a circle")
        return self._c.copy()

    def at(self, us: Any) -> np.ndarray:
        us = np.atleast_1d(np.asarray(us, dtype=float))
        if self.kind == "line":
            return self.p0 + us[:, None] * self._d
        if self.kind == "circle":
            return self._c + self.radius * np.stack([np.cos(us), np.sin(us)], axis=1)
        raise NotApplicable("an edge of the source is neither straight nor circular")

    def fractions(self, t: np.ndarray, forward: bool = True) -> np.ndarray:
        t = np.asarray(t, dtype=float)
        if not forward:
            t = 1.0 - t
        out = self.at(self.u0 + (self.u1 - self.u0) * t)
        # the ends exactly, whatever the rounding of sin and cos
        out[t == 0.0] = self.p0
        out[t == 1.0] = self.p1
        return out

    def _along(self, xy: np.ndarray) -> np.ndarray:
        """Angle travelled from the start of the arc to each point, in [0, 2 pi)."""
        d = xy - self._c
        sign = 1.0 if self.u1 >= self.u0 else -1.0
        t = (sign * (np.arctan2(d[:, 1], d[:, 0]) - self.u0)) % (2.0 * math.pi)
        t[t > 2.0 * math.pi - 1e-9] = 0.0      # the start itself, a rounding error before it
        return t

    def distance(self, xy: np.ndarray) -> np.ndarray:
        """Distance of plane points from the edge (its own extent, not the whole line or circle)."""
        xy = np.asarray(xy, dtype=float).reshape(-1, 2)
        if self.kind == "line":
            s = np.clip((xy - self.p0) @ self._d, 0.0, self.length)
            return np.linalg.norm(xy - (self.p0 + s[:, None] * self._d), axis=1)
        if self.kind == "circle":
            on = np.abs(np.linalg.norm(xy - self._c, axis=1) - self.radius)
            if self.closed:
                return on
            ends = np.minimum(np.linalg.norm(xy - self.p0, axis=1), np.linalg.norm(xy - self.p1, axis=1))
            return np.where(self._along(xy) <= abs(self.u1 - self.u0) + 1e-12, on, ends)
        raise NotApplicable("an edge of the source is neither straight nor circular")

    def mids(self, a: np.ndarray, b: np.ndarray) -> np.ndarray:
        """Points of the edge half way between plane points a and b (M, 2) that lie on it."""
        if self.kind == "line":
            return 0.5 * (a + b)
        ta, tb = self._along(a), self._along(b)
        if self.closed:
            # the seam is both the start and the end of a closed circle: take the short way round
            two_pi = 2.0 * math.pi
            far = np.abs(ta - tb) > math.pi
            ta, tb = np.where(far & (ta < tb), ta + two_pi, ta), np.where(far & (tb < ta), tb + two_pi, tb)
        sign = 1.0 if self.u1 >= self.u0 else -1.0
        ang = self.u0 + sign * 0.5 * (ta + tb)
        return self._c + self.radius * np.stack([np.cos(ang), np.sin(ang)], axis=1)


class PlaneGeometry(Geometry):
    """The faces of a kernel section (the cap arrangement of a stacked body, the meridian section of a revolved one)
    as the source of a sweep. Faces, edges and vertices are numbered from 1 in the section's own order; the sweeper
    carries them onto the body's CAD entities with the section's classification table (worker/hex_stacked.py)."""

    def __init__(self, section: dict[str, Any], diag: float):
        self.section = section
        self.diag = float(diag)
        self.tol = MATCH_RTOL * self.diag
        self.origin = np.asarray(section["origin"], dtype=float)
        self.eu, self.ev, self.en = (np.asarray(section[k], dtype=float) for k in ("eu", "ev", "en"))
        self.faces = list(range(1, len(section["faces"]) + 1))
        self.edges = {j + 1: PlaneEdge(j + 1, row) for j, row in enumerate(section["edges"])}
        self.vertices = {i + 1: np.asarray(xy, dtype=float) for i, xy in enumerate(section["vertices"])}
        self.vertex_xyz = {v: self.space(xy) for v, xy in self.vertices.items()}
        self._loops = {f: [[(int(e) + 1, bool(fwd)) for e, fwd in loop] for loop in section["faces"][f - 1]["loops"]] for f in self.faces}
        self.face_edges = {f: sorted({e for loop in self._loops[f] for e, _ in loop}) for f in self.faces}
        self.edge_faces = {e: [f for f in self.faces if e in self.face_edges[f]] for e in self.edges}
        self.area = {f: float(section["faces"][f - 1]["area"]) for f in self.faces}
        if not self.vertices:
            raise NotApplicable("the source faces have no vertex")

    def curves(self) -> list[int]:
        """The edges that are neither straight nor circular."""
        return [e for e, ed in self.edges.items() if ed.type == "Curve"]

    def loops(self, face: int) -> list[list[tuple[int, bool]]]:
        return sorted(self._loops[face], key=lambda lp: -abs(self.loop_area(lp)))


class Sizes:
    """Element sizes on the source: the default h, a size per source face and edge, exact division counts per edge
    and the least number of segments on a full circle (0: no curvature rule)."""

    def __init__(self, h: float, face: dict[int, float] | None = None, edge: dict[int, float] | None = None,
                 divisions: dict[int, int] | None = None, per_turn: int = 0):
        self.pin: Any = None       # blocks of one partition (worker/intervals.py): the grid lines and counts they share
        self.h = float(h)
        self.face = dict(face or {})
        self.edge = dict(edge or {})
        self.divisions = dict(divisions or {})
        self.per_turn = int(per_turn)

    def face_size(self, geo: Geometry, face: int) -> float:
        return min(self.h, self.face.get(face, self.h))

    def edge_size(self, geo: Geometry, edge: int) -> float:
        return min([self.h, self.edge.get(edge, self.h)] + [self.face.get(f, self.h) for f in geo.edge_faces.get(edge, [])])

    def count(self, geo: Geometry, edge: int, turn: float = 0.0) -> tuple[int, bool]:
        """(divisions of the edge, whether they are prescribed). turn: the angle the edge turns through (circles)."""
        if edge in self.divisions:
            return max(1, int(self.divisions[edge])), True
        n = max(1, int(round(geo.edges[edge].length / self.edge_size(geo, edge))))
        if turn > 0 and self.per_turn:
            n = max(n, int(math.ceil(self.per_turn * turn / (2.0 * math.pi) - 1e-9)))
        return n, False


# ----------------------------------------------------------------------------------------------
# rule-built sources. Each returns (xy (N, 2), quads (Q, 4), mids (Q, 4), face tag per quad)
# ----------------------------------------------------------------------------------------------
class _Builder:
    """Nodes by key, quadratic quads as (corners, edge mid nodes 01 12 23 30)."""

    def __init__(self) -> None:
        self.key: dict[Any, int] = {}
        self.xy: list[Any] = []
        self.quads: list[tuple[int, int, int, int]] = []
        self.mids: list[tuple[int, int, int, int]] = []
        self.face: list[int] = []

    def node(self, key: Any, xy: Any) -> int:
        i = self.key.get(key)
        if i is None:
            i = self.key[key] = len(self.xy)
            self.xy.append(xy() if callable(xy) else xy)
        return i

    def cell(self, at: Callable[[int, int], int], i: int, j: int, face: int) -> None:
        """The quad of lattice cell (i, j) on a lattice of twice the element resolution (at(a, b) gives node ids)."""
        a, b = 2 * i, 2 * j
        self.quads.append((at(a, b), at(a + 2, b), at(a + 2, b + 2), at(a, b + 2)))
        self.mids.append((at(a + 1, b), at(a + 2, b + 1), at(a + 1, b + 2), at(a, b + 1)))
        self.face.append(face)

    def arrays(self) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        return (np.asarray(self.xy, dtype=float).reshape(-1, 2), np.asarray(self.quads, dtype=np.int64).reshape(-1, 4),
                np.asarray(self.mids, dtype=np.int64).reshape(-1, 4), np.asarray(self.face, dtype=np.int64))


def _coons(B: np.ndarray, R: np.ndarray, T: np.ndarray, L: np.ndarray) -> np.ndarray:
    """Transfinite interpolation of four boundary curves: B(s) and T(s) with s along the first index, L(t) and R(t)
    with t along the second; B[0] = L[0], B[-1] = R[0], T[0] = L[-1], T[-1] = R[-1]. Returns (len(B), len(L), 2)."""
    s = np.linspace(0.0, 1.0, len(B))[:, None, None]
    t = np.linspace(0.0, 1.0, len(L))[None, :, None]
    c00, c10, c01, c11 = B[0], B[-1], T[0], T[-1]
    return ((1 - t) * B[:, None, :] + t * T[:, None, :] + (1 - s) * L[None, :, :] + s * R[None, :, :]
            - ((1 - s) * (1 - t) * c00 + s * (1 - t) * c10 + (1 - s) * t * c01 + s * t * c11))


def _turn(geo: Geometry, edge: int) -> float:
    ed = geo.edges[edge]
    return abs(ed.u1 - ed.u0) if ed.type == "Circle" else 0.0


def _paired(geo: Geometry, sizes: Sizes, a: int, b: int, notes: list[str]) -> int:
    """One division count for two opposite edges of a mapped face."""
    (na, pa), (nb, pb) = sizes.count(geo, a, _turn(geo, a)), sizes.count(geo, b, _turn(geo, b))
    if pa and pb and na != nb:
        notes.append(f"edges {a} and {b} are opposite sides of a mapped face and take the same number of divisions: "
                     f"{max(na, nb)} (asked: {na} and {nb})")
        return max(na, nb)
    if pa or pb:
        return na if pa else nb
    return max(na, nb)


def mapped(geo: Geometry, sizes: Sizes, notes: list[str]) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    if len(geo.faces) != 1:
        raise NotApplicable("several source faces")
    f = geo.faces[0]
    loops = geo.loops(f)
    if len(loops) != 1 or len(loops[0]) != 4:
        raise NotApplicable("the source face is not four-sided")
    side = loops[0]
    if any(geo.edges[e].closed for e, _ in side):
        raise NotApplicable("the source face is not four-sided")
    nu = _paired(geo, sizes, side[0][0], side[2][0], notes)
    nv = _paired(geo, sizes, side[1][0], side[3][0], notes)
    if nu * nv > MAX_SOURCE_QUADS:
        raise NotApplicable("too many source quads")
    s, t = np.linspace(0, 1, 2 * nu + 1), np.linspace(0, 1, 2 * nv + 1)
    B = geo.edges[side[0][0]].fractions(s, side[0][1])
    R = geo.edges[side[1][0]].fractions(t, side[1][1])
    T = geo.edges[side[2][0]].fractions(s, not side[2][1])
    L = geo.edges[side[3][0]].fractions(t, not side[3][1])
    P = _coons(B, R, T, L)
    b = _Builder()

    def at(i: int, j: int) -> int:
        return b.node((i, j), P[i, j])

    for j in range(nv):
        for i in range(nu):
            b.cell(at, i, j, f)
    return b.arrays()


def _cluster(values: np.ndarray, tol: float) -> np.ndarray:
    v = np.sort(np.asarray(values, dtype=float))
    keep = [v[0]]
    for x in v[1:]:
        if x - keep[-1] > tol:
            keep.append(x)
    return np.asarray(keep)


def _inside(points: np.ndarray, polygon: np.ndarray) -> np.ndarray:
    """Even-odd test of points (M, 2) against a closed polygon (K, 2)."""
    x, y = points[:, 0], points[:, 1]
    inside = np.zeros(len(points), dtype=bool)
    q = np.roll(polygon, -1, axis=0)
    for (x0, y0), (x1, y1) in zip(polygon, q):
        if y0 == y1:
            continue
        hit = ((y0 > y) != (y1 > y)) & (x < (x1 - x0) * (y - y0) / (y1 - y0) + x0)
        inside ^= hit
    return inside


def _holes(geo: Geometry) -> tuple[list[tuple[int, list[tuple[int, bool]]]], list[tuple[int, np.ndarray, float, list[int]]]]:
    """The loops of the source faces as ([(face, loop of straight edges)], [(face, centre, radius, edges of a full
    circle)]). A loop of straight edges may also hold quarter circles (rounded corners: grid() checks them). Raises
    NotApplicable for any other loop."""
    straight, holes = [], []
    for f in geo.faces:
        for loop in geo.loops(f):
            if all(geo.edges[e].type == "Line" for e, _ in loop):
                straight.append((f, loop))
            elif any(geo.edges[e].type == "Line" for e, _ in loop) and all(
                    geo.edges[e].type == "Line" or (geo.edges[e].type == "Circle" and abs(_turn(geo, e) - 0.5 * math.pi) < 1e-9) for e, _ in loop):
                straight.append((f, loop))
            else:
                try:
                    c, r = _circle_loop(geo, loop)
                except NotApplicable:
                    raise NotApplicable("an edge of the source is neither straight nor part of a round hole") from None
                holes.append((f, c, r, [e for e, _ in loop]))
    return straight, holes


def grid(geo: Geometry, sizes: Sizes, notes: list[str]) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Rectilinear faces as a lattice of cells. A round hole sits in a square cell of its own, meshed as four blocks
    between the circle and the sides of the square (the classic plate-with-a-hole mesh)."""
    straight, holes = _holes(geo)
    edges = [e for e in geo.edges.values() if e.type == "Line"]
    if not edges:
        raise NotApplicable("the source has no straight edge")
    if any(e.tag in sizes.divisions for _, _, _, es in holes for e in map(geo.edges.get, es)):
        raise NotApplicable("divisions are prescribed on a round hole")
    d0 = edges[0].p1 - edges[0].p0
    ex = d0 / np.linalg.norm(d0)
    ey = np.array([-ex[1], ex[0]])
    horizontal: dict[int, bool] = {}
    for e in edges:
        d = (e.p1 - e.p0) / max(e.length, 1e-300)
        if abs(d @ ey) < 1e-9:
            horizontal[e.tag] = True
        elif abs(d @ ex) < 1e-9:
            horizontal[e.tag] = False
        else:
            raise NotApplicable("the edges of the source are not parallel to two perpendicular directions")
    tol = 1e-9 * geo.diag
    pts = {v: np.array([p @ ex, p @ ey]) for v, p in geo.vertices.items()}
    corners = [pts[v] for e in edges for v in e.vertices]
    # rounded corners: a quarter circle that leaves its two neighbours along the grid directions, with the face on
    # the side of its centre. The corner it rounds is a point of the grid; the quarter disc is meshed as three blocks
    fillets: list[dict[str, Any]] = []
    polygons: list[tuple[int, np.ndarray]] = []
    for f, loop in straight:
        poly = []
        outer = loop is geo.loops(f)[0] or loop == geo.loops(f)[0]
        arcs = []
        for e, fwd in loop:
            ed = geo.edges[e]
            start, end = (ed.p0, ed.p1) if fwd else (ed.p1, ed.p0)
            poly.append(np.array([start @ ex, start @ ey]))
            if ed.type != "Circle":
                continue
            if e in sizes.divisions:
                raise NotApplicable("divisions are prescribed on a rounded corner")
            c = ed.centre()
            c, a, b_ = np.array([c @ ex, c @ ey]), np.array([start @ ex, start @ ey]), np.array([end @ ex, end @ ey])
            r = float(np.linalg.norm(a - c))
            da, db = (a - c) / r, (b_ - c) / r
            if not ((abs(abs(da[0]) - 1) < 1e-9 and abs(abs(db[1]) - 1) < 1e-9) or (abs(abs(da[1]) - 1) < 1e-9 and abs(abs(db[0]) - 1) < 1e-9)):
                raise NotApplicable("a rounded corner does not meet the grid directions")
            corner = a + b_ - c
            poly.append(corner)
            arcs.append({"face": f, "edge": e, "centre": c, "radius": r, "corner": corner})
            corners += [corner, c]
        poly_a = np.asarray(poly)
        for arc in arcs:
            if bool(_inside(arc["centre"][None, :], poly_a)[0]) != outer:
                raise NotApplicable("a rounded inside corner has no rule in the grid")
        fillets += arcs
        polygons.append((f, poly_a))
    xs = _cluster(np.array([p[0] for p in corners]), tol)
    ys = _cluster(np.array([p[1] for p in corners]), tol)
    # a square around every hole: out to the nearest lattice line or half way to the next hole when that is close,
    # twice the radius otherwise
    centres_h = [np.array([c @ ex, c @ ey]) for _, c, _, _ in holes]
    half: list[float] = []
    pin = sizes.pin
    for k, (_, _, r, _) in enumerate(holes):
        c = centres_h[k]
        if pin is None:
            reach = min(float(np.abs(xs - c[0]).min()), float(np.abs(ys - c[1]).min()))
        else:
            # a block of a partition carries the vertices its neighbours imprint, far from the hole: the square may
            # reach as far as the nearest edge itself (lines that then run through it make it a block of several cells)
            reach = math.inf
            for e in edges:
                (a0, a1), k_along = sorted((pts[e.vertices[0]], pts[e.vertices[1]]), key=lambda q: q[0 if horizontal[e.tag] else 1]), 0 if horizontal[e.tag] else 1
                gap = max(a0[k_along] - c[k_along], c[k_along] - a1[k_along], 0.0)
                reach = min(reach, max(abs(a0[1 - k_along] - c[1 - k_along]), gap))
            for fl in fillets:
                reach = min(reach, float(np.abs(fl["corner"] - c).max()), float(np.abs(fl["centre"] - c).max()))
        for o, c2 in enumerate(centres_h):
            if o != k:
                reach = min(reach, 0.5 * float(np.abs(c2 - c).max()))
        if reach < HOLE_BLOCK_MIN * r:
            raise NotApplicable("a round hole is too close to an edge or to another hole for a block around it")
        half.append(reach if reach <= HOLE_BLOCK_MAX * r else HOLE_BLOCK * r)
    if holes:
        xs = _cluster(np.concatenate([xs] + [[c[0] - a, c[0] + a] for c, a in zip(centres_h, half)]), tol)
        ys = _cluster(np.concatenate([ys] + [[c[1] - a, c[1] + a] for c, a in zip(centres_h, half)]), tol)
    if pin is not None:
        # the lines its neighbours need run through this block as well: one lattice for all blocks of a partition
        xs = _cluster(np.concatenate([xs, pin.lines(geo, ex, float(xs[0]), float(xs[-1]))]), tol)
        ys = _cluster(np.concatenate([ys, pin.lines(geo, ey, float(ys[0]), float(ys[-1]))]), tol)
    hole_cell: dict[tuple[int, int], int] = {}
    # blocks of several cells: a hole whose block other lines of the grid run through, and every rounded corner
    wide: dict[int, tuple[int, int, int, int]] = {}
    block_cell: dict[tuple[int, int], tuple[str, int]] = {}
    for k, (c, a) in enumerate(zip(centres_h, half)):
        i0, i1 = int(np.argmin(np.abs(xs - (c[0] - a)))), int(np.argmin(np.abs(xs - (c[0] + a))))
        j0, j1 = int(np.argmin(np.abs(ys - (c[1] - a)))), int(np.argmin(np.abs(ys - (c[1] + a))))
        if i1 != i0 + 1 or j1 != j0 + 1:
            wide[k] = (i0, i1, j0, j1)
            for i in range(i0, i1):
                for j in range(j0, j1):
                    if (i, j) in block_cell:
                        raise NotApplicable("the blocks around two round holes overlap")
                    block_cell[(i, j)] = ("hole", k)
            continue
        hole_cell[(i0, j0)] = k
    for k, fl in enumerate(fillets):
        ic, io = int(np.argmin(np.abs(xs - fl["centre"][0]))), int(np.argmin(np.abs(xs - fl["corner"][0])))
        jc, jo = int(np.argmin(np.abs(ys - fl["centre"][1]))), int(np.argmin(np.abs(ys - fl["corner"][1])))
        fl["index"] = (ic, io, jc, jo)
        for i in range(min(ic, io), max(ic, io)):
            for j in range(min(jc, jo), max(jc, jo)):
                if (i, j) in block_cell or (i, j) in hole_cell:
                    raise NotApplicable("a rounded corner and the block around a round hole overlap")
                block_cell[(i, j)] = ("fillet", k)

    def spans(e: Edge, lines: np.ndarray, k: int) -> tuple[int, int]:
        a, b = sorted((pts[e.vertices[0]][k], pts[e.vertices[1]][k]))
        return int(np.argmin(np.abs(lines - a))), int(np.argmin(np.abs(lines - b)))

    def counts(lines: np.ndarray, k: int, along: bool) -> list[int]:
        out = []
        cover = [(e, spans(e, lines, k)) for e in edges if horizontal[e.tag] == along]
        for i in range(len(lines) - 1):
            width = lines[i + 1] - lines[i]
            over = [(e, sp) for e, sp in cover if sp[0] <= i and sp[1] >= i + 1]
            h = min([sizes.face_size(geo, f) for f in geo.faces] + [sizes.edge_size(geo, e.tag) for e, _ in over])
            n = max(1, int(round(width / h)))
            exact = sorted({sizes.divisions[e.tag] for e, sp in over if e.tag in sizes.divisions and sp[1] - sp[0] == 1})
            shared = [e.tag for e, sp in over if e.tag in sizes.divisions and sp[1] - sp[0] > 1]
            if exact:
                n = max(1, int(exact[-1]))
                if len(exact) > 1:
                    notes.append(f"parallel edges across one strip of the grid ask for different divisions ({', '.join(map(str, exact))}): {n} used")
            elif shared:
                e = geo.edges[shared[0]]
                n = max(1, int(round(sizes.divisions[e.tag] * width / e.length)))
            out.append(n)
        return out

    nx, ny = counts(xs, 0, True), counts(ys, 1, False)
    if pin is not None:
        nx = [max(n, pin.count(geo, ex, float(xs[i]), float(xs[i + 1]))) for i, n in enumerate(nx)]
        ny = [max(n, pin.count(geo, ey, float(ys[j]), float(ys[j + 1]))) for j, n in enumerate(ny)]
    fixed_x = [any(e.tag in sizes.divisions for e in edges if horizontal[e.tag] and spans(e, xs, 0)[0] <= i < spans(e, xs, 0)[1]) for i in range(len(nx))]
    fixed_y = [any(e.tag in sizes.divisions for e in edges if not horizontal[e.tag] and spans(e, ys, 1)[0] <= j < spans(e, ys, 1)[1]) for j in range(len(ny))]
    # a quarter of each circle faces one side of its square: the side takes at least the circle's divisions, and an
    # even number when a vertex of the circle faces its middle
    seam: dict[int, list[float]] = {}
    for (i, j), k in hole_cell.items():
        f, _, r, es = holes[k]
        hq = min([sizes.face_size(geo, f)] + [sizes.edge_size(geo, e) for e in es])
        nq = max(1, int(round(0.5 * math.pi * r / hq)), int(math.ceil(sizes.per_turn / 4.0 - 1e-9)) if sizes.per_turn else 1)
        c = centres_h[k]
        seam[k] = sorted({round(math.atan2(pts[v][1] - c[1], pts[v][0] - c[0]) % (2.0 * math.pi), 12) for e in es for v in geo.edges[e].vertices})
        for n, fixed, idx, sides in ((nx, fixed_x, i, (0.5, 1.5)), (ny, fixed_y, j, (0.0, 1.0))):
            if not fixed[idx]:
                n[idx] = max(n[idx], nq)
                middle = any(min(abs(a - m * math.pi), abs(a - m * math.pi - 2.0 * math.pi)) < 1e-9 for a in seam[k] for m in sides)
                if middle and n[idx] % 2:
                    n[idx] += 1
    def widen(n: list[int], fixed: list[bool], lines: np.ndarray, lo: int, hi: int, least: int) -> None:
        """At least `least` divisions over the strips lo..hi - 1: the widest strip that is free takes the rest."""
        short = least - sum(n[lo:hi])
        free = [i for i in range(lo, hi) if not fixed[i]]
        if short > 0 and free:
            n[max(free, key=lambda i: lines[i + 1] - lines[i])] += short

    for k, (i0, i1, j0, j1) in wide.items():
        f, _, r, es = holes[k]
        hq = min([sizes.face_size(geo, f)] + [sizes.edge_size(geo, e) for e in es])
        nq = max(1, int(round(0.5 * math.pi * r / hq)), int(math.ceil(sizes.per_turn / 4.0 - 1e-9)) if sizes.per_turn else 1)
        widen(nx, fixed_x, xs, i0, i1, nq)
        widen(ny, fixed_y, ys, j0, j1, nq)
        c = centres_h[k]
        seam[k] = sorted({round(math.atan2(pts[v][1] - c[1], pts[v][0] - c[0]) % (2.0 * math.pi), 12) for e in es for v in geo.edges[e].vertices})
    for fl in fillets:
        ic, io, jc, jo = fl["index"]
        (i0, i1), (j0, j1) = sorted((ic, io)), sorted((jc, jo))
        hq = min(sizes.face_size(geo, fl["face"]), sizes.edge_size(geo, fl["edge"]))
        nq = max(2, int(round(0.5 * math.pi * fl["radius"] / hq)), int(math.ceil(sizes.per_turn / 4.0 - 1e-9)) if sizes.per_turn else 2)
        # two divisions at least on each straight side (one in the core, one out to the arc); the arc gets what is left
        # of both sides after the blocks out to it: enough for its own size
        widen(nx, fixed_x, xs, i0, i1, 2)
        widen(ny, fixed_y, ys, j0, j1, 2)
        for _ in range(2 * nq):
            na, nb = sum(nx[i0:i1]), sum(ny[j0:j1])
            if na + nb - 2 * max(1, min(na, nb) // 2) >= nq:
                break
            if (xs[i1] - xs[i0]) / na >= (ys[j1] - ys[j0]) / nb:
                widen(nx, fixed_x, xs, i0, i1, na + 1)
            else:
                widen(ny, fixed_y, ys, j0, j1, nb + 1)
        if min(sum(nx[i0:i1]), sum(ny[j0:j1])) < 2:
            raise NotApplicable("prescribed divisions leave a rounded corner fewer than two divisions on a side")
    rings = {k: max(1, int(round((half[k] - holes[k][2]) / sizes.face_size(geo, holes[k][0])))) for k in list(hole_cell.values()) + list(wide)}
    if sum(nx) * sum(ny) + sum(2 * (nx[i] + ny[j]) * rings[k] for (i, j), k in hole_cell.items()) > MAX_SOURCE_QUADS:
        raise NotApplicable("too many source quads")
    # which coarse cells belong to which source face
    cx, cy = 0.5 * (xs[:-1] + xs[1:]), 0.5 * (ys[:-1] + ys[1:])
    centres = np.array([[x, y] for y in cy for x in cx])
    owner = np.zeros(len(centres), dtype=np.int64)
    area = 0.0
    for f in geo.faces:
        inside = np.zeros(len(centres), dtype=bool)
        for lf, poly in polygons:
            if lf == f:
                inside ^= _inside(centres, poly)
        if np.any(owner[inside]):
            raise NotApplicable("the source faces overlap in the plane")
        owner[inside] = f
    for (i, j), k in hole_cell.items():
        if owner[j * (len(xs) - 1) + i] != holes[k][0]:
            raise NotApplicable("a circle of the source is not a hole in its face")
    for (i, j), (what, k) in block_cell.items():
        if owner[j * (len(xs) - 1) + i] != (holes[k][0] if what == "hole" else fillets[k]["face"]):
            raise NotApplicable("a circle of the source is not a hole in its face" if what == "hole" else "a rounded corner is not a corner of its face")
    widths = np.outer(np.diff(ys), np.diff(xs)).ravel()
    area = (float(widths[owner > 0].sum()) - sum(math.pi * r * r for _, _, r, _ in holes)
            - sum((1.0 - 0.25 * math.pi) * fl["radius"] ** 2 for fl in fillets))
    total = sum(geo.area.values())
    if abs(area - total) > (1e-6 if holes or fillets else 1e-9) * max(total, 1e-300):
        raise NotApplicable("the grid cells do not add up to the source faces")
    # fine lattice lines (twice the element resolution)
    def lattice(lines: np.ndarray, n: list[int]) -> tuple[np.ndarray, np.ndarray]:
        vals, first = [lines[0]], [0]
        for i, k in enumerate(n):
            vals += list(lines[i] + (lines[i + 1] - lines[i]) * np.arange(1, 2 * k + 1) / (2 * k))
            vals[-1] = lines[i + 1]
            first.append(first[-1] + 2 * k)
        return np.asarray(vals), np.asarray(first)

    if pin is not None:
        pin.record(geo, ex, xs, nx)
        pin.record(geo, ey, ys, ny)
    X, fx = lattice(xs, nx)
    Y, fy = lattice(ys, ny)
    b = _Builder()

    def at(i: int, j: int) -> int:
        return b.node((i, j), X[i] * ex + Y[j] * ey)

    for cj in range(len(ys) - 1):
        for ci in range(len(xs) - 1):
            f = int(owner[cj * (len(xs) - 1) + ci])
            if not f:
                continue
            if (ci, cj) in hole_cell:
                k = hole_cell[(ci, cj)]
                _hole_block(b, at, k, f, centres_h[k], holes[k][2], seam[k], (fx[ci], fx[ci + 1], fy[cj], fy[cj + 1]), rings[k], X, Y, ex, ey)
                continue
            if (ci, cj) in block_cell:
                continue
            for j in range(ny[cj]):
                for i in range(nx[ci]):
                    b.cell(at, fx[ci] // 2 + i, fy[cj] // 2 + j, f)

    def xy(i: int, j: int) -> np.ndarray:
        return X[i] * ex + Y[j] * ey

    for k, (i0, i1, j0, j1) in wide.items():
        a0, a1, b0, b1 = fx[i0], fx[i1], fy[j0], fy[j1]
        border = ([(i, b0) for i in range(a0, a1)] + [(a1, j) for j in range(b0, b1)]
                  + [(i, b1) for i in range(a1, a0, -1)] + [(a0, j) for j in range(b1, b0, -1)])
        c = centres_h[k][0] * ex + centres_h[k][1] * ey
        turn = math.atan2(ex[1], ex[0])     # the seam angles are measured from the first grid direction
        _hole_ring(b, ("wide", k), holes[k][0], c, holes[k][2], [a + turn for a in seam[k]], [(at(i, j), xy(i, j)) for i, j in border],
                   [0, a1 - a0, a1 - a0 + b1 - b0, 2 * (a1 - a0) + b1 - b0], rings[k])
    for k, fl in enumerate(fillets):
        ic, io, jc, jo = fl["index"]
        side_a = [(i, fy[jc]) for i in range(fx[ic], fx[io] + (1 if io > ic else -1), 1 if io > ic else -1)]
        side_b = [(fx[ic], j) for j in range(fy[jc], fy[jo] + (1 if jo > jc else -1), 1 if jo > jc else -1)]
        _quarter_disc(b, ("fillet", k), fl["face"], fl["centre"][0] * ex + fl["centre"][1] * ey, fl["radius"],
                      [(at(i, j), xy(i, j)) for i, j in side_a], [(at(i, j), xy(i, j)) for i, j in side_b])
    return b.arrays()


def triangle(geo: Geometry, sizes: Sizes, notes: list[str]) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """A right-angled triangle (the section of a gusset) as three mapped blocks that meet at one inner point: one at
    the right angle and one at each of the other two corners. The two perpendicular sides take the lines and counts
    of the lattice the blocks of a partition share (sizes.pin), the third side what is left: with n1 and n2 divisions
    on the perpendicular sides and k of each given to the corner blocks, it has n1 + n2 - 2 k. Only used for blocks
    (worker/hex_blocks.py): it is not a rung of the ladder."""
    if len(geo.faces) != 1:
        raise NotApplicable("several source faces")
    f = geo.faces[0]
    loops = geo.loops(f)
    if len(loops) != 1 or len(loops[0]) != 3 or any(geo.edges[e].type != "Line" for e, _ in loops[0]):
        raise NotApplicable("the source face is not a triangle")
    loop = loops[0]
    ends = [((geo.edges[e].p0, geo.edges[e].p1) if fwd else (geo.edges[e].p1, geo.edges[e].p0)) for e, fwd in loop]
    right = None
    for i in range(3):          # the corner between side i - 1 and side i
        u, v = ends[i][1] - ends[i][0], ends[i - 1][0] - ends[i - 1][1]
        if abs(float(u @ v)) <= 1e-9 * float(np.linalg.norm(u) * np.linalg.norm(v)):
            right = i
    if right is None:
        raise NotApplicable("the triangle has no right angle")
    R, P, Q = ends[right][0], ends[right][1], ends[right - 1][0]     # counter-clockwise or clockwise: R, P, Q in loop order
    h = sizes.face_size(geo, f)
    pin = sizes.pin

    def side(a: np.ndarray, b_: np.ndarray, edge: int) -> np.ndarray:
        """The fine lattice points (twice the element resolution) from a to b_ along a perpendicular side."""
        length = float(np.linalg.norm(b_ - a))
        e = (b_ - a) / length
        lo = float(a @ e)
        cuts = np.concatenate([[lo], pin.lines(geo, e, lo, lo + length) if pin is not None else [], [lo + length]])
        hs = min(h, sizes.edge_size(geo, edge))
        n = [max(1, int(round((cuts[i + 1] - cuts[i]) / hs)), pin.count(geo, e, float(cuts[i]), float(cuts[i + 1])) if pin is not None else 0)
             for i in range(len(cuts) - 1)]
        if sum(n) < 2:
            n[int(np.argmax(np.diff(cuts)))] += 2 - sum(n)
        if pin is not None:
            pin.record(geo, e, cuts, n)
        t = [0.0]
        for i, k in enumerate(n):
            t += list((cuts[i] - lo) + (cuts[i + 1] - cuts[i]) * np.arange(1, 2 * k + 1) / (2 * k))
        t[-1] = length
        return a + np.asarray(t)[:, None] * e

    A = side(R, P, loop[right][0])
    B = side(R, Q, loop[right - 1][0])
    n1, n2 = (len(A) - 1) // 2, (len(B) - 1) // 2
    k = max(1, min(n1, n2) // 2)
    i, j = n1 - k, n2 - k                       # divisions of the block at the right angle along A and along B
    n3 = i + j
    H = P + (Q - P) * np.linspace(0.0, 1.0, 2 * n3 + 1)[:, None]      # the third side, from P to Q
    Sx, Sz, Sh = A[2 * i], B[2 * j], H[2 * j]
    # the inner point: where the lines from the three side points would meet best (their mean)
    O = (Sx + Sz + Sh) / 3.0

    def line(a: np.ndarray, b_: np.ndarray, n: int) -> np.ndarray:
        return a + (b_ - a) * np.linspace(0.0, 1.0, 2 * n + 1)[:, None]

    sx_o, sz_o, o_sh = line(Sx, O, j), line(Sz, O, i), line(O, Sh, k)
    one = _coons(A[: 2 * i + 1], sx_o, sz_o, B[: 2 * j + 1])              # s along A, t along B
    two = _coons(A[2 * i:], H[: 2 * j + 1], o_sh, sx_o)                   # s from Sx to P, t towards the third side
    three = _coons(sz_o, o_sh, H[::-1][: 2 * i + 1], B[2 * j:])           # s from B towards the inner point, t out to Q
    b = _Builder()

    # the lines from the side points to the inner point belong to two blocks each: one key per point
    def k_sxo(t: int) -> Any:
        return ("a", 2 * i) if t == 0 else ("o",) if t == 2 * j else ("sxo", t)

    def k_szo(s_: int) -> Any:
        return ("b", 2 * j) if s_ == 0 else ("o",) if s_ == 2 * i else ("szo", s_)

    def k_osh(u: int) -> Any:
        return ("o",) if u == 0 else ("h", 2 * j) if u == 2 * k else ("osh", u)

    def at1(s_: int, t: int) -> int:
        return b.node(("a", s_) if t == 0 else ("b", t) if s_ == 0 else k_sxo(t) if s_ == 2 * i else k_szo(s_) if t == 2 * j else (1, s_, t), one[s_, t])

    def at2(s_: int, t: int) -> int:
        return b.node(("a", 2 * i + s_) if t == 0 else k_sxo(t) if s_ == 0 else ("h", t) if s_ == 2 * k else k_osh(s_) if t == 2 * j else (2, s_, t), two[s_, t])

    def at3(s_: int, t: int) -> int:
        return b.node(k_szo(s_) if t == 0 else ("b", 2 * j + t) if s_ == 0 else k_osh(t) if s_ == 2 * i else ("h", 2 * n3 - s_) if t == 2 * k else (3, s_, t), three[s_, t])

    for t in range(j):
        for s_ in range(i):
            b.cell(at1, s_, t, f)
    for t in range(j):
        for s_ in range(k):
            b.cell(at2, s_, t, f)
    for t in range(k):
        for s_ in range(i):
            b.cell(at3, s_, t, f)
    return b.arrays()


def _quarter_disc(b: _Builder, key: Any, face: int, c: np.ndarray, r: float, side_a: list[tuple[int, np.ndarray]],
                  side_b: list[tuple[int, np.ndarray]]) -> None:
    """A quarter disc (a rounded corner) as three blocks: a core at the centre c and one block from each of its two
    far sides out to the arc. side_a, side_b: (node, plane position) of the lattice points on the two straight
    sides, from the centre out to the ends of the arc; an odd number each (every second one is a corner of an
    element), at least five."""
    na, nb = (len(side_a) - 1) // 2, (len(side_b) - 1) // 2
    m = max(1, min(na, nb) // 2)
    p, q = na - m, nb - m                       # divisions of the core along side a and along side b
    A = np.array([xy for _, xy in side_a], dtype=float)
    B = np.array([xy for _, xy in side_b], dtype=float)
    D = c + 0.78 * ((A[2 * p] - c) + (B[2 * q] - c))
    ang_a = math.atan2(A[-1][1] - c[1], A[-1][0] - c[0])
    ang_b = ang_a + (((math.atan2(B[-1][1] - c[1], B[-1][0] - c[0]) - ang_a + math.pi) % (2.0 * math.pi)) - math.pi)

    def arc(t: np.ndarray) -> np.ndarray:        # from the end of side a (t = 0) to the end of side b (t = 1)
        ang = ang_a + (ang_b - ang_a) * np.asarray(t, dtype=float)
        return c + r * np.stack([np.cos(ang), np.sin(ang)], axis=1)

    split = q / (p + q)                          # the arc from side a to M faces the core's side of q divisions
    M = arc(np.array([split]))[0]

    def line(P: np.ndarray, Q: np.ndarray, n: int) -> np.ndarray:
        t = np.linspace(0.0, 1.0, 2 * n + 1)[:, None]
        return P + (Q - P) * t

    a_to_d, b_to_d, d_to_m = line(A[2 * p], D, q), line(B[2 * q], D, p), line(D, M, m)
    core = _coons(A[: 2 * p + 1], a_to_d, b_to_d, B[: 2 * q + 1])
    arc_a = arc(np.linspace(0.0, split, 2 * q + 1))
    arc_b = arc(np.linspace(1.0, split, 2 * p + 1))
    one = _coons(A[2 * p:], arc_a, d_to_m, a_to_d)        # s: out along side a, t: towards the line D - M
    two = _coons(B[2 * q:], arc_b, d_to_m, b_to_d)        # s: out along side b, t: towards the line D - M

    def core_at(i: int, j: int) -> int:
        if j == 0:
            return side_a[i][0]
        if i == 0:
            return side_b[j][0]
        return b.node((key, "c", i, j), core[i, j])

    def one_at(s_: int, t: int) -> int:
        if t == 0:
            return side_a[2 * p + s_][0]
        if s_ == 0:
            return core_at(2 * p, t)
        if t == 2 * q:
            return b.node((key, "dm", s_), d_to_m[s_])
        return b.node((key, "a", s_, t), arc_a[t] if s_ == 2 * m else one[s_, t])

    def two_at(s_: int, t: int) -> int:
        if t == 0:
            return side_b[2 * q + s_][0]
        if s_ == 0:
            return core_at(t, 2 * q)
        if t == 2 * p:
            return b.node((key, "dm", s_), d_to_m[s_])
        return b.node((key, "b", s_, t), arc_b[t] if s_ == 2 * m else two[s_, t])

    for j in range(q):
        for i in range(p):
            b.cell(core_at, i, j, face)
    for t in range(q):
        for s_ in range(m):
            b.cell(one_at, s_, t, face)
    for t in range(p):
        for s_ in range(m):
            b.cell(two_at, s_, t, face)


def _hole_block(b: _Builder, at: Callable[[int, int], int], k: int, face: int, c: np.ndarray, r: float, seam: list[float],
                box: tuple[int, int, int, int], rings: int, X: np.ndarray, Y: np.ndarray, ex: np.ndarray, ey: np.ndarray) -> None:
    """The cells between a circle and the square lattice cell around it: stations run counter-clockwise round the
    square from its lower left corner, each joined to the circle by a straight radial line (the corners of the square
    by its diagonals); the vertices of the circle are stations."""
    i0, i1, j0, j1 = box
    outer = ([(i, j0) for i in range(i0, i1)] + [(i1, j) for j in range(j0, j1)]
             + [(i, j1) for i in range(i1, i0, -1)] + [(i0, j) for j in range(j1, j0, -1)])
    side = [0, i1 - i0, i1 - i0 + j1 - j0, 2 * (i1 - i0) + j1 - j0, 2 * (i1 - i0) + 2 * (j1 - j0)]
    theta = np.zeros(len(outer))
    two_pi = 2.0 * math.pi
    for q in range(4):
        a0 = (1.25 + 0.5 * q) * math.pi
        n = side[q + 1] - side[q]                     # fine steps of this side, even
        # the angle each station of the side is seen at from the centre: the lines to the circle are radial
        seen = np.array([a0 + ((math.atan2(Y[J] - c[1], X[I] - c[0]) - a0 + 1e-12) % two_pi) - 1e-12 for I, J in outer[side[q]:side[q + 1]]])
        kx, ky = [a0], [a0]
        for a in seam:
            t = ((a - a0) % two_pi) / (0.5 * math.pi)
            if 1e-9 < t < 1.0 - 1e-9:
                # a vertex of the circle: the nearest corner station of the side is moved onto it
                at_ = min(max(2 * int(np.argmin(np.abs(seen[::2] - (a0 + t * 0.5 * math.pi)))), 2), n - 2)
                kx.append(float(seen[at_]))
                ky.append(a0 + t * 0.5 * math.pi)
        kx.append(a0 + 0.5 * math.pi)
        ky.append(a0 + 0.5 * math.pi)
        order = np.argsort(kx)
        kx, ky = [kx[i] for i in order], [ky[i] for i in order]
        if any(x1 <= x0 or y1 <= y0 for x0, x1, y0, y1 in zip(kx, kx[1:], ky, ky[1:])):
            raise NotApplicable("the vertices of a round hole are too close together for its block")
        theta[side[q]:side[q + 1]] = np.interp(seen, kx, ky)
    m = len(outer)

    def node(a: int, j: int) -> int:   # a: station, j: outwards
        a %= m
        I, J = outer[a]
        if j == 2 * rings:
            return at(I, J)
        inner = c + r * np.array([math.cos(theta[a]), math.sin(theta[a])])
        p = inner + (np.array([X[I], Y[J]]) - inner) * j / (2 * rings)
        return b.node(("hole", k, a, j), p[0] * ex + p[1] * ey)

    for j in range(rings):
        for a in range(m // 2):
            b.cell(node, a, j, face)


def _circle_loop(geo: Geometry, loop: list[tuple[int, bool]]) -> tuple[np.ndarray, float]:
    """(centre, radius) when every edge of the loop is an arc of one circle."""
    es = [geo.edges[e] for e, _ in loop]
    if any(e.type != "Circle" for e in es):
        raise NotApplicable("a loop of the source face is not a circle")
    c = es[0].centre()
    r = float(np.linalg.norm(es[0].p0 - c))
    tol = 1e-9 * geo.diag
    for e in es:
        pts = e.at(np.linspace(e.u0, e.u1, 5))
        if np.abs(np.linalg.norm(pts - c, axis=1) - r).max() > tol:
            raise NotApplicable("a loop of the source face is not one circle")
    if abs(sum(_turn(geo, e.tag) for e in es) - 2.0 * math.pi) > 1e-9:
        raise NotApplicable("a loop of the source face is not a full circle")
    return c, r


def _angles(geo: Geometry, loops: list[list[tuple[int, bool]]], c: np.ndarray) -> np.ndarray:
    """Angles (ascending, in [first, first + 2 pi)) of the vertices of circle loops about c."""
    out = []
    for loop in loops:
        for e, _ in loop:
            for v in geo.edges[e].vertices:
                d = geo.vertices[v] - c
                out.append(math.atan2(d[1], d[0]))
    a = np.sort(np.asarray(out))
    keep = [a[0]]
    for x in a[1:]:
        if x - keep[-1] > 1e-9:
            keep.append(x)
    if len(keep) > 1 and keep[-1] - keep[0] > 2.0 * math.pi - 1e-9:
        keep.pop()
    return np.asarray(keep)


def _arc_edges(geo: Geometry, loop: list[tuple[int, bool]], c: np.ndarray) -> list[tuple[Edge, float, float]]:
    """(edge, the angle its arc starts at going counter-clockwise, the angle it turns through) per arc of a circle loop."""
    out = []
    for e, _ in loop:
        ed = geo.edges[e]
        turn = _turn(geo, e)
        p = ed.at([ed.u0, ed.u0 + 0.25 * (ed.u1 - ed.u0), ed.u1]) - c
        ccw = p[0, 0] * p[1, 1] - p[0, 1] * p[1, 0] > 0 if turn < 3.9 * math.pi / 2 else \
            (math.atan2(p[1, 1], p[1, 0]) - math.atan2(p[0, 1], p[0, 0])) % (2.0 * math.pi) < math.pi
        start = p[0] if ccw else p[2]
        out.append((ed, math.atan2(start[1], start[0]), turn))
    return out


def _sector_counts(geo: Geometry, sizes: Sizes, loops: list[list[tuple[int, bool]]], c: np.ndarray, radius: float,
                   breaks: np.ndarray, h: float, notes: list[str]) -> list[int]:
    """Divisions of every angular interval between consecutive break angles."""
    arcs = [a for loop in loops for a in _arc_edges(geo, loop, c)]
    two_pi = 2.0 * math.pi
    out = []
    for k, a in enumerate(breaks):
        width = (breaks[(k + 1) % len(breaks)] - a) % two_pi or two_pi
        mid = a + 0.5 * width
        over = [(ed, turn) for ed, start, turn in arcs if (mid - start) % two_pi < turn]
        hk = min([h] + [sizes.edge_size(geo, ed.tag) for ed, _ in over])
        n = max(1, int(round(width * radius / hk)))
        if sizes.per_turn:
            n = max(n, int(math.ceil(sizes.per_turn * width / two_pi - 1e-9)))
        asked = sorted({max(1, int(round(sizes.divisions[ed.tag] * width / turn))) for ed, turn in over if ed.tag in sizes.divisions})
        if asked:
            n = asked[-1]
            if len(asked) > 1:
                notes.append(f"the circles of the source ask for different divisions over one sector ({', '.join(map(str, asked))}): {n} used")
        out.append(n)
    return out


def polar(geo: Geometry, sizes: Sizes, notes: list[str]) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    if len(geo.faces) != 1:
        raise NotApplicable("several source faces")
    f = geo.faces[0]
    loops = geo.loops(f)
    if len(loops) != 2:
        raise NotApplicable("the source face is not a ring")
    (c0, ro), (c1, ri) = _circle_loop(geo, loops[0]), _circle_loop(geo, loops[1])
    if np.linalg.norm(c0 - c1) > 1e-9 * geo.diag or ri >= ro:
        raise NotApplicable("the two circles of the source face are not concentric")
    h = sizes.face_size(geo, f)
    breaks = _angles(geo, loops, c0)
    nt = _sector_counts(geo, sizes, loops, c0, ro, breaks, h, notes)
    nr = max(1, int(round((ro - ri) / h)))
    if nr * sum(nt) > MAX_SOURCE_QUADS:
        raise NotApplicable("too many source quads")
    two_pi = 2.0 * math.pi
    theta: list[float] = []
    for k, a in enumerate(breaks):
        width = (breaks[(k + 1) % len(breaks)] - a) % two_pi or two_pi
        theta += [a + width * i / (2 * nt[k]) for i in range(2 * nt[k])]
    m = len(theta)
    b = _Builder()

    def at(i: int, j: int) -> int:   # i: around, j: outwards
        i %= m
        r = ri + (ro - ri) * j / (2 * nr)
        return b.node((i, j), c0 + r * np.array([math.cos(theta[i]), math.sin(theta[i])]))

    for j in range(nr):
        for i in range(m // 2):
            b.cell(at, i, j, f)
    return b.arrays()


def disc(geo: Geometry, sizes: Sizes, notes: list[str]) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    if len(geo.faces) != 1:
        raise NotApplicable("several source faces")
    f = geo.faces[0]
    loops = geo.loops(f)
    if len(loops) != 1:
        raise NotApplicable("the source face is not a disc")
    c, R = _circle_loop(geo, loops[0])
    h = sizes.face_size(geo, f)
    breaks = _angles(geo, loops, c)
    two_pi = 2.0 * math.pi
    n = max(1, int(round(0.5 * math.pi * R / min([h] + [sizes.edge_size(geo, e) for e, _ in loops[0]]))))
    if sizes.per_turn:
        n = max(n, int(math.ceil(sizes.per_turn / 4.0 - 1e-9)))
    asked = [sizes.divisions[e] * two_pi / _turn(geo, e) for e, _ in loops[0] if e in sizes.divisions]
    if asked:
        n = max(1, int(math.ceil(max(asked) / 4.0 - 1e-9)))
        if abs(4 * n - max(asked)) > 1e-9:
            notes.append(f"the disc source takes a multiple of four divisions around its circle: {4 * n} (asked: {max(asked):g})")
    theta0 = float(breaks[0])
    step = two_pi / (8 * n)       # lattice step around the circle (twice the element resolution)
    for a in breaks[1:]:
        k = (a - theta0) / (2 * step)
        if abs(k - round(k)) > 1e-7:
            raise NotApplicable("the vertices of the circle do not fall on the nodes of a disc mesh")
    m = max(1, int(round(0.46 * R / h)))
    if (n * n + 4 * n * m) > MAX_SOURCE_QUADS:
        raise NotApplicable("too many source quads")
    corners = [c + DISC_CORE * R * np.array([math.cos(theta0 + k * math.pi / 2), math.sin(theta0 + k * math.pi / 2)]) for k in range(4)]

    def side(k: int, s: np.ndarray) -> np.ndarray:
        """The core's side k, an arc from corner k to corner k + 1 that bulges outwards, at fractions s."""
        A, B = corners[k], corners[(k + 1) % 4]
        chord = B - A
        L = float(np.linalg.norm(chord))
        t = chord / L
        mid = 0.5 * (A + B)
        out = (mid - c) / np.linalg.norm(mid - c)
        rho = 0.5 * L / math.sin(DISC_BULGE)
        centre = mid - rho * math.cos(DISC_BULGE) * out
        psi = (2.0 * np.asarray(s, dtype=float) - 1.0) * DISC_BULGE
        P = centre + rho * (np.cos(psi)[:, None] * out + np.sin(psi)[:, None] * t)
        P[0], P[-1] = A, B
        return P

    s = np.linspace(0.0, 1.0, 2 * n + 1)
    S = [side(k, s) for k in range(4)]
    core = _coons(S[0], S[1], S[2][::-1], S[3][::-1])
    b = _Builder()

    def core_at(i: int, j: int) -> int:
        return b.node(("c", i, j), core[i, j])

    def rim(g: int) -> tuple[int, int]:
        """Core lattice index of the core boundary point number g (counted around, twice the element resolution)."""
        g %= 8 * n
        k, a = divmod(g, 2 * n)
        return ((a, 0), (2 * n, a), (2 * n - a, 2 * n), (0, 2 * n - a))[k]

    def ring_at(g: int, r: int) -> int:   # g: around, r: outwards from the core
        g %= 8 * n
        if r == 0:
            return core_at(*rim(g))
        i, j = rim(g)
        tau = r / (2 * m)
        ang = theta0 + g * step
        return b.node(("o", g, r), (1 - tau) * core[i, j] + tau * (c + R * np.array([math.cos(ang), math.sin(ang)])))

    for j in range(n):
        for i in range(n):
            b.cell(core_at, i, j, f)
    for r in range(m):
        for g in range(4 * n):
            b.cell(ring_at, g, r, f)
    return b.arrays()


def _hole_ring(b: _Builder, key: Any, face: int, c: np.ndarray, r: float, seam: list[float], stations: list[tuple[int, np.ndarray]],
               corners: list[int], rings: int) -> None:
    """The cells between a round hole and the border of the block of lattice cells around it. stations: (node, plane
    position) of the lattice points on the border, counter-clockwise, an even number (every second one is a corner of
    an element); corners: the stations at the four corners of the block. Every station is joined to the circle by a
    straight line towards the centre; the vertices of the circle (seam: their angles about c) take the nearest
    station that is a corner of an element but not of the block."""
    m = len(stations)
    xy = np.array([p for _, p in stations], dtype=float)
    ang = np.unwrap(np.arctan2(xy[:, 1] - c[1], xy[:, 0] - c[0]))
    two_pi = 2.0 * math.pi
    if m < 8 or m % 2 or np.any(np.diff(ang) <= 0) or ang[-1] - ang[0] >= two_pi:
        raise NotApplicable("the block around a round hole is not seen in order from its centre")
    theta = ang.copy()
    moved: dict[int, float] = {}
    for a in seam:
        a = ang[0] + ((a - ang[0]) % two_pi)
        d = np.abs(((ang[::2] - a + math.pi) % two_pi) - math.pi)
        d[[k // 2 for k in corners if k % 2 == 0]] = np.inf
        if d.min() < 1e-9:
            continue
        k = 2 * int(np.argmin(d))
        if k in moved:
            raise NotApplicable("the vertices of a round hole are too close together for its block")
        moved[k] = a
    if moved:
        anchors = sorted(set(corners) | set(moved))
        kx = [ang[k] for k in anchors]
        ky = [moved.get(k, ang[k]) for k in anchors]
        ky = [y if abs(y - x) <= math.pi else y - two_pi * round((y - x) / two_pi) for x, y in zip(kx, ky)]
        kx.append(kx[0] + two_pi)
        ky.append(ky[0] + two_pi)
        if any(y1 <= y0 for y0, y1 in zip(ky, ky[1:])):
            raise NotApplicable("the vertices of a round hole are too close together for its block")
        shifted = np.where(ang < kx[0], ang + two_pi, ang)
        theta = np.interp(shifted, kx, ky)

    def node(a: int, j: int) -> int:   # a: station, j: outwards
        a %= m
        if j == 2 * rings:
            return stations[a][0]
        inner = c + r * np.array([math.cos(theta[a]), math.sin(theta[a])])
        return b.node((key, a, j), inner + (xy[a] - inner) * j / (2 * rings))

    for j in range(rings):
        for a in range(m // 2):
            b.cell(node, a, j, face)


def rings(geo: Geometry, sizes: Sizes, notes: list[str]) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Faces bounded by full circles about one centre (the caps of a stepped shaft, a flange with a hub and a bore):
    polar rings through all of them with the same divisions around, and a disc with a block core in the middle when
    the innermost face is a disc. A ring may carry round holes (a bolt circle): each sits in a block of the polar
    lattice, meshed like the hole blocks of the grid rule."""
    tol = 1e-9 * geo.diag
    two_pi = 2.0 * math.pi
    loops: list[tuple[int, np.ndarray, float, list[int], list[tuple[int, bool]]]] = []
    for f in geo.faces:
        for loop in geo.loops(f):
            try:
                c, r = _circle_loop(geo, loop)
            except NotApplicable:
                raise NotApplicable("a loop of the source is not a full circle") from None
            loops.append((f, c, r, [e for e, _ in loop], loop))
    c0 = max(loops, key=lambda t: t[2])[1]
    conc = [t for t in loops if np.linalg.norm(t[1] - c0) <= tol]
    holes = [t for t in loops if np.linalg.norm(t[1] - c0) > tol]
    if len(geo.faces) == 1 and not holes:
        raise NotApplicable("a single ring or disc")
    radii = _cluster(np.array([t[2] for t in conc]), tol)
    face_of: dict[int, int] = {}           # ring k (between radii[k - 1] and radii[k]; ring 0 is the disc) -> face
    for f in geo.faces:
        ks = sorted(int(np.argmin(np.abs(radii - t[2]))) for t in conc if t[0] == f)
        if not ((len(ks) == 1 and ks[0] == 0) or (len(ks) == 2 and ks[1] == ks[0] + 1)) or ks[-1] in face_of:
            raise NotApplicable("the source faces are not rings about one centre")
        face_of[ks[-1]] = f
    core = 0 in face_of
    if set(face_of) != set(range(0 if core else 1, len(radii))):
        raise NotApplicable("the source faces are not rings about one centre")
    ring_of = {f: k for k, f in face_of.items()}
    for k, f in face_of.items():
        want = math.pi * (radii[k] ** 2 - (radii[k - 1] ** 2 if k else 0.0)) - sum(math.pi * t[2] ** 2 for t in holes if t[0] == f)
        if abs(want - geo.area[f]) > 1e-6 * geo.area[f]:
            raise NotApplicable("a source face is not a ring with round holes")
    if any(e in sizes.divisions for t in holes for e in t[3]):
        raise NotApplicable("divisions are prescribed on a round hole")
    R = float(radii[-1])
    h = min(sizes.face_size(geo, f) for f in geo.faces)
    # the block of every hole: out to the edge of its ring or half way to the next hole when that is close, twice
    # the radius otherwise (the grid rule's numbers), as wide around as it is deep at the hole's centre
    polar_h = []
    for f, ch, a, es, _ in holes:
        if any(geo.edge_faces[e] != [f] for e in es) or ring_of[f] == 0:
            raise NotApplicable("a round hole is not inside one ring")
        d = ch - c0
        polar_h.append((float(np.linalg.norm(d)), math.atan2(d[1], d[0])))
    half: list[float] = []
    for k, (f, _, a, _, _) in enumerate(holes):
        rho, phi = polar_h[k]
        reach = min(rho - radii[ring_of[f] - 1], radii[ring_of[f]] - rho)
        for o, (rho2, phi2) in enumerate(polar_h):
            if o != k:
                dphi = abs(((phi2 - phi + math.pi) % two_pi) - math.pi)
                reach = min(reach, 0.5 * max(abs(rho2 - rho), rho * dphi))
        if reach < HOLE_BLOCK_MIN * a:
            raise NotApplicable("a round hole is too close to an edge or to another hole for a block around it")
        half.append(reach if reach <= HOLE_BLOCK_MAX * a else HOLE_BLOCK * a)
    base = _angles(geo, [t[4] for t in conc], c0)
    theta0 = float(base[0])

    def hole_spans(quantum: float | None) -> list[tuple[float, float]]:
        """(angle at which the block of every hole starts, its width), on the lattice of a disc core when there is one."""
        out = []
        for k, (_, _, a, _, _) in enumerate(holes):
            rho, phi = polar_h[k]
            delta = half[k] / rho
            if quantum is not None:
                pos = ((phi - theta0) % two_pi) / quantum
                if abs(2.0 * pos - round(2.0 * pos)) > 1e-7:
                    raise NotApplicable("a round hole does not sit on the lattice of the disc in the middle")
                on_line = abs(pos - round(pos)) <= 1e-7
                steps = max(1, math.ceil(delta / quantum - 1e-9)) if on_line else max(0, math.ceil(delta / quantum - 0.5 - 1e-9)) + 0.5
                delta = steps * quantum
            if (rho - half[k]) * delta < 1.1 * a:
                raise NotApplicable("a round hole is too close to the centre for a block around it")
            out.append((theta0 + ((phi - delta - theta0) % two_pi), 2.0 * delta))
        return out

    def breaks_of(spans: list[tuple[float, float]]) -> np.ndarray:
        vals = sorted([float(x) for x in base] + [theta0 + ((a + w * k - theta0) % two_pi) for a, w in spans for k in (0, 1)])
        keep = [vals[0]]
        for x in vals[1:]:
            if x - keep[-1] > 1e-9:
                keep.append(x)
        if len(keep) > 1 and keep[-1] - keep[0] > two_pi - 1e-9:
            keep.pop()
        return np.asarray(keep)

    quarter = [max(1, int(round(0.5 * math.pi * a / min([sizes.face_size(geo, f)] + [sizes.edge_size(geo, e) for e in es]))),
                   int(math.ceil(sizes.per_turn / 4.0 - 1e-9)) if sizes.per_turn else 1) for f, _, a, es, _ in holes]

    def sectors_of(breaks: np.ndarray, start: float, width: float) -> list[int]:
        first = int(np.argmin(np.abs(((breaks - start + math.pi) % two_pi) - math.pi)))
        out, got = [], 0.0
        while got < width - 1e-9:
            k = (first + len(out)) % len(breaks)
            got += (breaks[(k + 1) % len(breaks)] - breaks[k]) % two_pi or two_pi
            out.append(k)
            if len(out) > len(breaks):
                raise NotApplicable("the block around a round hole could not be placed")
        if abs(got - width) > 1e-7:
            raise NotApplicable("the block around a round hole could not be placed")
        return out

    if core:
        # the disc rule's lattice: 4 n equal divisions around, the vertices of every circle and the sides of every
        # hole block on it
        free = breaks_of(hole_spans(None))
        n = max(1, int(math.ceil(sum(_sector_counts(geo, sizes, [t[4] for t in conc], c0, R, free, h, notes)) / 4.0 - 1e-9)))
        for n in range(n, n + 25):
            quantum = two_pi / (4 * n)
            try:
                spans = hole_spans(quantum)
            except NotApplicable:
                continue
            breaks = breaks_of(spans)
            if np.abs((breaks - theta0) / quantum - np.round((breaks - theta0) / quantum)).max() > 1e-7:
                continue
            widths = [(breaks[(k + 1) % len(breaks)] - breaks[k]) % two_pi or two_pi for k in range(len(breaks))]
            nt = [int(round(w / quantum)) for w in widths]
            if all(sum(nt[s] for s in sectors_of(breaks, a, w)) >= quarter[k] for k, (a, w) in enumerate(spans)):
                break
        else:
            raise NotApplicable("the vertices of the circles and the round holes do not fall on the nodes of a disc mesh")
    else:
        spans = hole_spans(None)
        breaks = breaks_of(spans)
        nt = _sector_counts(geo, sizes, [t[4] for t in conc], c0, R, breaks, h, notes)
        widths = [(breaks[(k + 1) % len(breaks)] - breaks[k]) % two_pi or two_pi for k in range(len(breaks))]
        for k, (a, w) in enumerate(spans):
            over = sectors_of(breaks, a, w)
            short = quarter[k] - sum(nt[s] for s in over)
            if short > 0:
                nt[max(over, key=lambda s: widths[s])] += short
    # radial lattice: the circles, and the inner and outer side of every hole block
    rho = _cluster(np.concatenate([radii] + [[polar_h[k][0] - half[k], polar_h[k][0] + half[k]] for k in range(len(holes))]), tol)
    strip_face = []
    for p in range(len(rho) - 1):
        k = int(np.searchsorted(radii, 0.5 * (rho[p] + rho[p + 1])))
        strip_face.append(face_of[k])
    nr = [max(1, int(round((rho[p + 1] - rho[p]) / sizes.face_size(geo, strip_face[p])))) for p in range(len(rho) - 1)]
    cell_hole: dict[tuple[int, int], int] = {}
    blocks = []
    for k, (a, w) in enumerate(spans):
        over = sectors_of(breaks, a, w)
        p0 = int(np.argmin(np.abs(rho - (polar_h[k][0] - half[k]))))
        p1 = int(np.argmin(np.abs(rho - (polar_h[k][0] + half[k]))))
        short = quarter[k] - sum(nr[p0:p1])
        if short > 0:
            nr[max(range(p0, p1), key=lambda p: rho[p + 1] - rho[p])] += short
        for sct in over:
            for p in range(p0, p1):
                if (sct, p) in cell_hole:
                    raise NotApplicable("the blocks around two round holes overlap")
                cell_hole[(sct, p)] = k
        blocks.append((over, p0, p1))
    m_core = max(1, int(round(0.46 * radii[0] / sizes.face_size(geo, face_of[0])))) if core else 0
    if sum(nt) * (sum(nr) + m_core) + (sum(nt) // 4) ** 2 > MAX_SOURCE_QUADS:
        raise NotApplicable("too many source quads")
    theta: list[float] = []
    fi = [0]
    for k, a in enumerate(breaks):
        w = (breaks[(k + 1) % len(breaks)] - a) % two_pi or two_pi
        theta += [a + w * i / (2 * nt[k]) for i in range(2 * nt[k])]
        fi.append(fi[-1] + 2 * nt[k])
    G = len(theta)
    radial = [float(rho[0])]
    fj = [0]
    for p in range(len(rho) - 1):
        radial += [float(rho[p] + (rho[p + 1] - rho[p]) * i / (2 * nr[p])) for i in range(1, 2 * nr[p] + 1)]
        radial[-1] = float(rho[p + 1])
        fj.append(fj[-1] + 2 * nr[p])
    b = _Builder()

    def xy(i: int, j: int) -> np.ndarray:
        return c0 + radial[j] * np.array([math.cos(theta[i % G]), math.sin(theta[i % G])])

    def at(i: int, j: int) -> int:   # i: around, j: outwards
        return b.node((i % G, j), lambda: xy(i, j))

    if core:
        # the disc in the middle, as the disc rule builds it: a block core with bulged sides and four blocks around
        n, R0 = G // 8, float(radii[0])
        corners = [c0 + DISC_CORE * R0 * np.array([math.cos(theta0 + k * math.pi / 2), math.sin(theta0 + k * math.pi / 2)]) for k in range(4)]

        def side(k: int, t: np.ndarray) -> np.ndarray:
            A, B = corners[k], corners[(k + 1) % 4]
            chord = B - A
            L = float(np.linalg.norm(chord))
            mid = 0.5 * (A + B)
            out = (mid - c0) / np.linalg.norm(mid - c0)
            rad = 0.5 * L / math.sin(DISC_BULGE)
            centre = mid - rad * math.cos(DISC_BULGE) * out
            psi = (2.0 * np.asarray(t, dtype=float) - 1.0) * DISC_BULGE
            P = centre + rad * (np.cos(psi)[:, None] * out + np.sin(psi)[:, None] * chord / L)
            P[0], P[-1] = A, B
            return P

        t = np.linspace(0.0, 1.0, 2 * n + 1)
        S = [side(k, t) for k in range(4)]
        inner = _coons(S[0], S[1], S[2][::-1], S[3][::-1])

        def core_at(i: int, j: int) -> int:
            return b.node(("c", i, j), inner[i, j])

        def rim(g: int) -> tuple[int, int]:
            g %= 8 * n
            k, a = divmod(g, 2 * n)
            return ((a, 0), (2 * n, a), (2 * n - a, 2 * n), (0, 2 * n - a))[k]

        def ring_at(g: int, r: int) -> int:   # g: around, r: outwards from the core
            g %= 8 * n
            if r == 0:
                return core_at(*rim(g))
            if r == 2 * m_core:
                return at(g, 0)
            i, j = rim(g)
            tau = r / (2 * m_core)
            return b.node(("o", g, r), (1 - tau) * inner[i, j] + tau * xy(g, 0))

        for j in range(n):
            for i in range(n):
                b.cell(core_at, i, j, face_of[0])
        for r in range(m_core):
            for g in range(4 * n):
                b.cell(ring_at, g, r, face_of[0])
    for p in range(len(rho) - 1):
        for sct in range(len(breaks)):
            if (sct, p) in cell_hole:
                continue
            for j in range(nr[p]):
                for i in range(nt[sct]):
                    b.cell(at, fi[sct] // 2 + i, fj[p] // 2 + j, strip_face[p])
    for k, (over, p0, p1) in enumerate(blocks):
        f, ch, a, es, _ = holes[k]
        i0 = fi[over[0]]
        i1 = i0 + sum(2 * nt[sct] for sct in over)
        j0, j1 = fj[p0], fj[p1]
        border = ([(i0, j) for j in range(j0, j1)] + [(i, j1) for i in range(i0, i1)]
                  + [(i1, j) for j in range(j1, j0, -1)] + [(i, j0) for i in range(i1, i0, -1)])
        stations = [(at(i, j), xy(i, j)) for i, j in border]
        seam = sorted({round(math.atan2(geo.vertices[v][1] - ch[1], geo.vertices[v][0] - ch[0]) % two_pi, 12) for e in es for v in geo.edges[e].vertices})
        corner_at = [0, j1 - j0, j1 - j0 + i1 - i0, 2 * (j1 - j0) + i1 - i0]
        n_rings = max(1, int(round((half[k] - a) / sizes.face_size(geo, f))))
        _hole_ring(b, ("hole", k), f, ch, a, seam, stations, corner_at, n_rings)
    return b.arrays()


RULES: dict[str, Callable[[Geometry, Sizes, list[str]], tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]]] = {
    "mapped": mapped, "grid": grid, "polar": polar, "disc": disc, "rings": rings}


# ----------------------------------------------------------------------------------------------
# the finished source
# ----------------------------------------------------------------------------------------------
class Source:
    """A source mesh ready to sweep. Corner and mid-side nodes are numbered separately:
    xyz (Nc, 3), node_dim / node_tag (Nc,): the CAD vertex, edge or source face each corner node is on;
    quads (Q, 4) corner nodes, counter-clockwise about the sweep direction; quad_mids (Q, 4) mid nodes of the quad's
    edges 01, 12, 23, 30; quad_face (Q,);
    mid_xyz (Nm, 3), mid_dim / mid_tag (Nm,), mid_ends (Nm, 2): the corner nodes of the edge each mid node is on;
    lines (L, 2) corner nodes of the element edges on CAD edges, in the direction of the quad they bound (the quad
    is on their left), line_mid (L,), line_edge (L,), line_boundary (L,): False for an edge two source faces share."""

    rung: str = ""
    seconds: float = 0.0

    def __init__(self) -> None:
        self.notes: list[str] = []

    def quality(self) -> np.ndarray:
        return quad_scaled_jacobian(self.xyz, self.quads, self.axis)

    def mean_size(self) -> float:
        """Edge of the square with the mean quad area."""
        p = self.xyz[self.quads]
        area = 0.5 * np.linalg.norm(np.cross(p[:, 2] - p[:, 0], p[:, 3] - p[:, 1]), axis=1)
        return float(np.sqrt(area.mean()))

    def min_edge(self) -> float:
        """Shortest quad edge."""
        p = self.xyz[self.quads]
        return float(np.linalg.norm(p - np.roll(p, -1, axis=1), axis=2).min())

    def edge_counts(self) -> dict[int, int]:
        tags, n = np.unique(self.line_edge, return_counts=True)
        return {int(t): int(k) for t, k in zip(tags, n)}


def quad_scaled_jacobian(xyz: np.ndarray, quads: np.ndarray, axis: np.ndarray) -> np.ndarray:
    """Smallest corner scaled Jacobian of each planar quad: the sine of its corner angles, signed about the axis."""
    p = xyz[quads]
    out = np.full(len(quads), np.inf)
    for k in range(4):
        a = p[:, (k + 1) % 4] - p[:, k]
        b = p[:, (k - 1) % 4] - p[:, k]
        c = np.cross(a, b) @ axis
        scale = np.linalg.norm(a, axis=1) * np.linalg.norm(b, axis=1)
        with np.errstate(divide="ignore", invalid="ignore"):
            out = np.minimum(out, np.where(scale > 0, c / scale, 0.0))
    return out


def _curve_distance(edge: int, xyz: np.ndarray, geo: Geometry | None = None) -> np.ndarray:
    if not len(xyz):
        return np.zeros(0)
    if isinstance(geo, PlaneGeometry):
        return geo.edges[edge].distance(geo.plane(xyz))
    import gmsh

    close = np.asarray(gmsh.model.getClosestPoint(1, edge, xyz.ravel().tolist())[0], dtype=float).reshape(-1, 3)
    return np.linalg.norm(close - xyz, axis=1)


def _curve_mids(ed: Any, a: np.ndarray, b: np.ndarray, geo: Geometry | None = None) -> np.ndarray:
    """Points of the CAD edge half way (in its parameter) between points a and b (M, 3) that lie on it."""
    if isinstance(geo, PlaneGeometry):
        return geo.space(ed.mids(geo.plane(a), geo.plane(b)))
    import gmsh

    ua = np.asarray(gmsh.model.getParametrization(1, ed.tag, a.ravel().tolist()), dtype=float)
    ub = np.asarray(gmsh.model.getParametrization(1, ed.tag, b.ravel().tolist()), dtype=float)
    um = 0.5 * (ua + ub)
    mid = np.asarray(gmsh.model.getValue(1, ed.tag, um.tolist()), dtype=float).reshape(-1, 3)
    if ed.closed:
        # a closed curve gives its seam either end of the parameter range: take the half-way point on the short side
        period = ed.u1 - ed.u0
        alt_u = ed.u0 + (um - ed.u0 + 0.5 * period) % period
        alt = np.asarray(gmsh.model.getValue(1, ed.tag, alt_u.tolist()), dtype=float).reshape(-1, 3)
        chord = 0.5 * (a + b)
        swap = np.linalg.norm(alt - chord, axis=1) < np.linalg.norm(mid - chord, axis=1)
        mid[swap] = alt[swap]
    return mid


def finish(geo: Geometry, xy: np.ndarray, quads: np.ndarray, mids: np.ndarray | None, face: np.ndarray, rung: str,
           notes: list[str] | None = None, xyz: np.ndarray | None = None) -> Source:
    """Make a rung's output a Source (see the class): orientation, classification onto the CAD, mid-side nodes.
    xy: plane coordinates of the corner nodes (and of the rule's mid nodes when mids is given, in one array), or xyz
    for meshes that come from gmsh. Raises SourceError when the mesh does not cover the CAD boundary edge for edge."""
    if not len(quads):
        raise SourceError("no quads")
    pts = geo.space(xy) if xyz is None else np.asarray(xyz, dtype=float)
    # corner and mid nodes apart, corners first
    used = np.unique(quads)
    cid = np.full(len(pts), -1, dtype=np.int64)
    cid[used] = np.arange(len(used))
    corner_xyz = pts[used]
    q = cid[quads]
    # counter-clockwise about the sweep direction
    p = corner_xyz[q]
    area = 0.5 * (np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]) + np.cross(p[:, 2] - p[:, 0], p[:, 3] - p[:, 0])) @ geo.en
    flip = area < 0
    q[flip] = q[flip][:, [0, 3, 2, 1]]
    if mids is not None:
        mids = np.asarray(mids, dtype=np.int64).copy()
        mids[flip] = mids[flip][:, [3, 2, 1, 0]]
    total = float(np.abs(area).sum())
    want = sum(geo.area.values())
    if not 0.5 * want < total < 1.5 * want:   # chords under-cover a curved boundary a little; this catches a wrong source
        raise SourceError(f"the quads cover {total:.6g} of the source faces' {want:.6g}")
    # element edges: unique pairs, with the quads on each
    pairs = np.stack([q, np.roll(q, -1, axis=1)], axis=2).reshape(-1, 2)        # (4Q, 2) edge k of quad e at 4e + k
    key = np.sort(pairs, axis=1)
    uniq, inverse, counts = np.unique(key, axis=0, return_inverse=True, return_counts=True)
    inverse = inverse.ravel()
    if counts.max() > 2:
        raise SourceError("an element edge is shared by more than two quads")
    owner_face = np.repeat(face, 4)
    first = np.full(len(uniq), -1, dtype=np.int64)
    first[inverse[::-1]] = np.arange(len(pairs))[::-1]      # the first (quad, local edge) of every unique edge
    lo_face = np.full(len(uniq), np.iinfo(np.int64).max, dtype=np.int64)
    hi_face = np.full(len(uniq), -1, dtype=np.int64)
    np.minimum.at(lo_face, inverse, owner_face)
    np.maximum.at(hi_face, inverse, owner_face)
    on_cad = (counts == 1) | (lo_face != hi_face)
    cad_edges = np.nonzero(on_cad)[0]
    bnodes = np.unique(uniq[cad_edges])
    tol = geo.tol
    n_c = len(corner_xyz)
    node_dim = np.full(n_c, 2, dtype=np.int8)
    node_tag = np.zeros(n_c, dtype=np.int64)
    # interior nodes: the face of a quad that uses them
    node_tag[q.ravel()] = np.repeat(face, 4)
    # CAD vertices
    bxyz = corner_xyz[bnodes]
    for v, pv in geo.vertex_xyz.items():
        if not len(bnodes):
            raise SourceError("the source mesh has no boundary")
        d = np.linalg.norm(bxyz - pv, axis=1)
        k = int(np.argmin(d))
        if d[k] > tol:
            raise SourceError(f"no node on vertex {v}")
        node_dim[bnodes[k]], node_tag[bnodes[k]] = 0, v
    # CAD edges: which boundary nodes are on which edge
    pos = np.full(n_c, -1, dtype=np.int64)
    pos[bnodes] = np.arange(len(bnodes))
    on = {e: _curve_distance(e, bxyz, geo) <= tol for e in geo.edges}
    a, b = uniq[cad_edges, 0], uniq[cad_edges, 1]
    edge_of = np.zeros(len(cad_edges), dtype=np.int64)
    best = np.full(len(cad_edges), np.inf)
    chord_mid = 0.5 * (corner_xyz[a] + corner_xyz[b])
    for e, mask in on.items():
        both = mask[pos[a]] & mask[pos[b]]
        if not both.any():
            continue
        idx = np.nonzero(both)[0]
        want_faces = geo.edge_faces[e]
        # the edge must bound the face(s) of the quads on this element edge
        ok = np.array([(lo_face[cad_edges[i]] in want_faces) and (hi_face[cad_edges[i]] in want_faces) for i in idx])
        idx = idx[ok]
        if not len(idx):
            continue
        d = _curve_distance(e, chord_mid[idx], geo)
        better = d < best[idx]
        edge_of[idx[better]] = e
        best[idx[better]] = d[better]
    if (edge_of == 0).any():
        raise SourceError("an element edge on the boundary of the source lies on no CAD edge")
    free = node_dim[a] != 0
    node_dim[a[free]], node_tag[a[free]] = 1, edge_of[free]
    free = node_dim[b] != 0
    node_dim[b[free]], node_tag[b[free]] = 1, edge_of[free]
    # every CAD edge is covered from end to end: its element edges chain all its nodes
    for e, ed in geo.edges.items():
        n_edges = int((edge_of == e).sum())
        n_nodes = int(((node_dim == 1) & (node_tag == e)).sum())
        if n_edges == 0 or n_edges != n_nodes + (0 if ed.closed and ed.vertices[0] not in geo.vertex_xyz else 1):
            raise SourceError(f"edge {e} is not covered by the source mesh ({n_edges} element edges, {n_nodes} nodes)")
    # mid-side nodes: one per element edge
    n_m = len(uniq)
    if mids is not None:
        mid_xyz = np.zeros((n_m, 3))
        mid_xyz[inverse] = pts[mids.ravel()]
    else:
        mid_xyz = 0.5 * (corner_xyz[uniq[:, 0]] + corner_xyz[uniq[:, 1]])
    mid_dim = np.full(n_m, 2, dtype=np.int8)
    mid_tag = lo_face.copy()
    for e, ed in geo.edges.items():
        sel = cad_edges[edge_of == e]
        if len(sel):
            mid_xyz[sel] = _curve_mids(ed, corner_xyz[uniq[sel, 0]], corner_xyz[uniq[sel, 1]], geo)
            mid_dim[sel], mid_tag[sel] = 1, e
    src = Source()
    src.rung = rung
    src.axis = geo.en
    src.xyz, src.node_dim, src.node_tag = corner_xyz, node_dim, node_tag
    src.quads, src.quad_mids, src.quad_face = q, inverse.reshape(-1, 4), np.asarray(face, dtype=np.int64)
    src.mid_xyz, src.mid_dim, src.mid_tag, src.mid_ends = mid_xyz, mid_dim, mid_tag, uniq
    # lines in the direction of their (first) quad
    src.lines = pairs[first[cad_edges]]
    src.line_mid = cad_edges
    src.line_edge = edge_of
    src.line_boundary = counts[cad_edges] == 1
    sj = src.quality()
    src.sj_min, src.sj_median = float(sj.min()), float(np.median(sj))
    src.notes = list(notes or [])
    return src


COUNT_FIRST_MARGIN = 30.0   # the rough count is this many times under the real one at most (G02's engraved text: 9 times)
COUNT_FIRST_WHY = "the quick source is already over the per-part cap, which a finer source would not change"


def count_first(area: float, h: float, layers: int, order: int, cap_tets: int | None) -> bool:
    """Whether a body may be over the per-part cap: a rough count (source area over the square of the source size,
    times the layers) within COUNT_FIRST_MARGIN of it. For such a body the ladder runs its quick gmsh rung before the
    slow one (`build`, over_cap), so that the exact count, and with it the cap message, comes in the time of the
    quick rung and not after Algorithm 11's time budget (finding B6-5)."""
    if not cap_tets or h <= 0:
        return False
    from . import part_cap

    hexes = COUNT_FIRST_MARGIN * float(area) / (h * h) * max(1, int(layers))
    nodes = hexes * (1.0 if order == 1 else 4.0)
    return hexes > cap_tets or nodes > part_cap.node_cap(int(cap_tets), int(order), "tetrahedral")


def clears_bar(src: Source) -> bool:
    return src.sj_min >= SOURCE_MIN_SJ and src.sj_median >= SOURCE_MEDIAN_SJ


# ----------------------------------------------------------------------------------------------
# the gmsh rungs: child processes (this module's command line)
# ----------------------------------------------------------------------------------------------
REPLY = "mesh0-source "    # a line of a child that starts with this is an answer (anything else is gmsh talking)
CHILD_GRACE_S = 20.0       # a child enforces each budget itself; it is given up on this long after that


def child_request(inp: dict[str, Any], settings: Any, diag: float) -> dict[str, Any]:
    """What the child needs to read the geometry as this job did and mesh faces with this job's sizes."""
    return {"source_path": inp["source_path"], "route": inp.get("route"), "prepared_dir": inp.get("prepared_dir"),
            "settings": settings.model_dump(), "diag": float(diag)}


def section_request(geo: "PlaneGeometry", sizes: Sizes, hmin: float) -> dict[str, Any]:
    """What a child needs to mesh a kernel section: its BREP and this body's sizes."""
    return {"section_brep": geo.section["brep"], "h": float(sizes.h), "hmin": float(min(hmin, sizes.h)), "per_turn": int(sizes.per_turn)}


class _Child:
    """One child process of this module. With a request (child_request) it reads the job's geometry and size fields
    before it answers; without one it holds no model (kernel sections bring their own)."""

    def __init__(self, request: dict[str, Any] | None, scratch: str | None):
        self.request, self.scratch = request, scratch
        self.proc: subprocess.Popen | None = None
        self.files: list[str] = []
        self.dead: str | None = None      # why it cannot be used (it could not read the geometry)
        self.load_seconds = 0.0

    def _reply(self, timeout: float | None) -> dict[str, Any] | None:
        """The child's next answer; None when it ended or said nothing in time."""
        import json
        import select

        assert self.proc is not None and self.proc.stdout is not None
        end = None if timeout is None else time.time() + timeout
        while True:
            if end is not None:
                left = end - time.time()
                if left <= 0 or not select.select([self.proc.stdout], [], [], left)[0]:
                    return None
            line = self.proc.stdout.readline()
            if not line:
                return None
            if line.startswith(REPLY):
                return json.loads(line[len(REPLY):])

    def _start(self) -> None:
        t0 = time.time()
        args = [sys.executable, "-m", "mesh0_mesher.worker.quad_source"]
        if self.request is not None:
            fd, path = tempfile.mkstemp(suffix=".pkl", prefix="mesh0_source_", dir=self.scratch)
            self.files.append(path)
            with os.fdopen(fd, "wb") as fh:
                pickle.dump(self.request, fh, protocol=pickle.HIGHEST_PROTOCOL)
            args.append(path)
        env = dict(os.environ, OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1")
        self.proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1, env=env,
                                     cwd=os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
        ans = self._reply(None)           # reading the geometry has no budget here, as it has none in the job itself
        self.load_seconds += time.time() - t0
        if ans is None or ans.get("status") != "ready":
            self.dead = str((ans or {}).get("why") or "the source process ended while reading the geometry")[:300]
            self.stop()

    def stop(self) -> None:
        if self.proc is not None:
            try:
                self.proc.kill()
                self.proc.wait(timeout=10)
            except (OSError, subprocess.TimeoutExpired):
                pass
            for s in (self.proc.stdin, self.proc.stdout):
                try:
                    if s is not None:
                        s.close()
                except OSError:
                    pass
            self.proc = None

    def ask(self, message: dict[str, Any], budget_s: float) -> dict[str, Any]:
        import json

        if self.dead is None and (self.proc is None or self.proc.poll() is not None):
            self.stop()
            self._start()
        if self.dead is not None:
            return {"error": self.dead, "timeout": False}
        assert self.proc is not None and self.proc.stdin is not None
        fd, out = tempfile.mkstemp(suffix=".out", prefix="mesh0_source_", dir=self.scratch)
        os.close(fd)
        try:
            try:
                self.proc.stdin.write(json.dumps({**message, "budget": float(budget_s), "out": out}) + "\n")
                self.proc.stdin.flush()
                ans = self._reply(budget_s + CHILD_GRACE_S)
            except OSError:
                ans = None
            if ans is None:
                self.stop()               # the next request starts a new one
                return {"error": "the source process ended without an answer", "timeout": False}
            if ans["status"] == "timeout":
                return {"error": f"no result within its {budget_s:g} s budget", "timeout": True}
            if ans["status"] != "ok":
                return {"error": str(ans.get("why") or "failed")[:300], "timeout": False}
            with open(out, "rb") as fh:
                return pickle.load(fh)
        finally:
            for f in (out, out + ".tmp"):
                try:
                    os.unlink(f)
                except OSError:
                    pass

    def close(self) -> None:
        self.stop()
        for f in self.files:
            try:
                os.unlink(f)
            except OSError:
                pass
        self.files = []


class Children:
    """The gmsh rungs of one job. One child process reads the job's geometry once (it starts with the first request for
    faces of the model, so a job whose sources are all built by rule never pays for it) and meshes the faces of each
    request in a fork of itself, on one thread: every request starts from the model as it was read, as if it had a
    process of its own, a request over its budget is killed without the geometry being read again, and the budget is
    meshing time only (an assembly that takes longer to read than the budget would otherwise never get a source).
    The kernel sections of stacked and revolved bodies bring their own small model: they are meshed in forks of a
    second child that holds no geometry and never changes an option, so a section is meshed as in a fresh process
    whatever else the job holds."""

    def __init__(self, request: dict[str, Any], scratch: str | None = None):
        self.scratch = scratch
        self.model, self.blank = _Child(request, scratch), _Child(None, scratch)

    @property
    def proc(self) -> subprocess.Popen | None:
        """The process that holds the job's geometry (None before the first request and after close)."""
        return self.model.proc

    @property
    def load_seconds(self) -> float:
        """Time spent starting the children and reading the geometry (not part of any budget)."""
        return self.model.load_seconds + self.blank.load_seconds

    def ask(self, faces: list[int], rung: str, budget_s: float) -> dict[str, Any]:
        """Mesh faces of the job's model. Returns the child's answer ({"xyz", "quads", "face", "triangles", "seconds",
        "threads", "pid", "reader": the process that read the geometry}), or {"error": ..., "timeout": bool}."""
        return self.model.ask({"faces": [int(f) for f in faces], "rung": rung}, budget_s)

    def ask_section(self, request: dict[str, Any], rung: str, budget_s: float) -> dict[str, Any]:
        """Mesh a kernel section (section_request). Same answer; the faces are numbered in the section's order."""
        fd, path = tempfile.mkstemp(suffix=".pkl", prefix="mesh0_source_", dir=self.scratch)
        try:
            with os.fdopen(fd, "wb") as fh:
                pickle.dump(request, fh, protocol=pickle.HIGHEST_PROTOCOL)
            return self.blank.ask({"section": path, "rung": rung}, budget_s)
        finally:
            for f in (path, path + ".brep"):
                try:
                    os.unlink(f)
                except OSError:
                    pass

    def close(self) -> None:
        self.model.close()
        self.blank.close()


def sweep_settings(settings: Any) -> Any:
    """The settings whose sizes act on a swept body's source: no refinement regions, no inflation, no proximity (the
    job reports those as not applied), tetrahedral options for everything gmsh is asked."""
    gs = settings.global_settings.model_copy(update={"element_type": "tetrahedral", "capture_proximity": False, "deterministic": True})
    return settings.model_copy(update={"global_settings": gs, "refinement_regions": [], "inflation_controls": [],
                                       "virtual_topology": []})


def _child_main(request_path: str | None) -> None:
    """With a request: read the geometry and the size fields once. Then answer requests from stdin, one JSON object per
    line ({"faces" | "section", "rung", "budget", "out"}), each in a fork that is killed when its budget runs out."""
    import json

    import gmsh

    from ..models import MeshSettings
    from .geometry_io import init_gmsh, load_geometry
    from .scoped_controls import resolve_scoped_controls
    from .sizing import apply_global, build_fields

    def say(**answer: Any) -> None:
        sys.stdout.write(REPLY + json.dumps(answer) + "\n")
        sys.stdout.flush()

    try:
        init_gmsh(threads=1, verbosity=1)
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("source")
        if request_path is not None:
            with open(request_path, "rb") as fh:
                req = pickle.load(fh)
            settings = resolve_scoped_controls(MeshSettings.model_validate(req["settings"]))
            load_geometry(req["source_path"], settings.healing, log=lambda *a, **k: None, operations=settings.recipe_operations(),
                          route=req.get("route"), prepared_dir=req.get("prepared_dir"), threads=1)
            sizes = apply_global(settings.global_settings, req["diag"], True, settings)
            ents = {d: {t for _, t in gmsh.model.getEntities(d)} for d in range(4)}
            before = set(int(t) for t in gmsh.model.mesh.field.list())
            build_fields(settings, sizes["hmax"], sizes["hmin"], ents[2], ents[1], ents[3], ents[0], log=lambda *a, **k: None,
                         floor=sizes["floor"], hmin_free=sizes["hmin_free"])
            made = sorted(set(int(t) for t in gmsh.model.mesh.field.list()) - before)
            if made:     # build_fields sets its last field (the minimum of all the others) as the background
                BACKGROUND["field"] = made[-1]
            gmsh.model.setVisibility(gmsh.model.getEntities(), 0)
    except BaseException as e:  # noqa: BLE001 - whatever stopped the read is the answer to every request
        say(status="failed", why=f"{type(e).__name__}: {e}"[:300])
        return
    say(status="ready")
    for line in sys.stdin:
        if not line.strip():
            continue
        msg = json.loads(line)
        sys.stdout.flush()
        pid = os.fork()
        if pid == 0:
            code = 1
            try:
                _mesh_faces(msg.get("faces"), msg["rung"], msg["out"], msg.get("section"))
                code = 0
            except BaseException as e:  # noqa: BLE001 - reported to the job as this rung's failure
                try:
                    with open(msg["out"] + ".tmp", "wb") as fh:
                        pickle.dump({"error": f"{type(e).__name__}: {e}"[:300], "timeout": False}, fh)
                    os.replace(msg["out"] + ".tmp", msg["out"])
                    code = 0
                except OSError:
                    pass
            finally:
                os._exit(code)
        end, status = time.time() + float(msg["budget"]), None
        while status is None:
            done, st = os.waitpid(pid, os.WNOHANG)
            if done:
                status = "ok" if os.WIFEXITED(st) and os.WEXITSTATUS(st) == 0 else "failed"
            elif time.time() >= end:
                os.kill(pid, 9)
                os.waitpid(pid, 0)
                status = "timeout"
            else:
                time.sleep(0.005)
        say(status=status, why=None if status != "failed" else "the source mesher stopped without a result")


def _mesh_faces(faces: list[int] | None, rung: str, out_path: str, section_path: str | None = None) -> None:
    """In a fork of a child: quad-mesh faces of the job's model, or a kernel section, with this rung and write the
    answer."""
    import gmsh

    t0 = time.time()
    o = gmsh.option.setNumber
    if section_path is not None:
        # a kernel section (the cap arrangement of a stacked body, the meridian section of a revolve): its faces
        # are the whole model, in the section's order, and the sizes are the ones the parent worked out
        with open(section_path, "rb") as fh:
            req = pickle.load(fh)
        with open(section_path + ".brep", "wb") as fh:
            fh.write(req["section_brep"])
        try:
            gmsh.model.occ.importShapes(section_path + ".brep")
        finally:
            os.unlink(section_path + ".brep")
        gmsh.model.occ.synchronize()
        faces = sorted(int(t) for _, t in gmsh.model.getEntities(2))
        o("Mesh.MeshSizeMax", float(req["h"]))
        o("Mesh.MeshSizeMin", float(req["hmin"]))
        o("Mesh.MeshSizeFromCurvature", int(req.get("per_turn") or 0))
    else:
        faces = [int(f) for f in faces or []]
        gmsh.model.setVisibility([(2, f) for f in faces], 1, recursive=True)
    o("Mesh.MeshOnlyVisible", 1)
    o("Mesh.ElementOrder", 1)
    o("Mesh.RecombineAll", 1)
    o("Mesh.SubdivisionAlgorithm", 0)
    for k in ("General.NumThreads", "Mesh.MaxNumThreads1D", "Mesh.MaxNumThreads2D", "Mesh.MaxNumThreads3D"):
        o(k, 1)
    graded: dict[str, Any] | None = None
    if rung == "graded_quad":
        graded = _graded_quads(faces)
    elif rung == "quasi_structured":
        o("Mesh.Algorithm", 11)
        o("Mesh.QuadqsSizemapMethod", 0)     # or the mesh comes out finer than asked on small faces
    else:
        o("Mesh.Algorithm", 8)
        o("Mesh.RecombinationAlgorithm", 2)  # simple full-quad
        # it halves the 1D mesh first: every edge needs an even number of divisions
        gmsh.model.mesh.generate(1)
        edges = sorted({abs(int(t)) for f in faces for _, t in gmsh.model.getBoundary([(2, f)], combined=False, oriented=False, recursive=False)})
        counts = {e: int(sum(len(t) for t in gmsh.model.mesh.getElements(1, e)[1])) for e in edges}
        gmsh.model.mesh.clear()
        for e, n in counts.items():
            gmsh.model.mesh.setTransfiniteCurve(e, n + (n % 2) + 1)
    if graded is None:
        gmsh.model.mesh.generate(2)
    if rung == "full_quad" and any([int(e) for e in gmsh.model.mesh.getElements(2, f)[0]] != [3] for f in faces):
        # frontal quads left triangles (D01's plate with a hole) or no mesh at all (a disc with four divisions):
        # the Delaunay front does not
        gmsh.model.mesh.clear([(2, f) for f in faces])
        o("Mesh.Algorithm", 6)
        gmsh.model.mesh.generate(2)
    nt, xyz, _ = gmsh.model.mesh.getNodes()
    nt = np.asarray(nt, dtype=np.int64)
    lut = np.full(int(nt.max()) + 1 if len(nt) else 1, -1, dtype=np.int64)
    lut[nt] = np.arange(len(nt))
    quads, owner, triangles = [], [], 0
    for f in faces:
        et, _, en = gmsh.model.mesh.getElements(2, f)
        for e, n in zip(et, en):
            if int(e) == 3:
                qd = lut[np.asarray(n, dtype=np.int64)].reshape(-1, 4)
                quads.append(qd)
                owner.append(np.full(len(qd), f, dtype=np.int64))
            else:
                triangles += len(n) // 3
    res = {"xyz": np.asarray(xyz, dtype=float).reshape(-1, 3),
           "quads": np.concatenate(quads) if quads else np.zeros((0, 4), dtype=np.int64),
           "face": np.concatenate(owner) if owner else np.zeros(0, dtype=np.int64),
           "triangles": int(triangles), "seconds": round(time.time() - t0, 3),
           "threads": int(gmsh.option.getNumber("General.NumThreads")), "pid": os.getpid(), "reader": os.getppid()}
    if graded is not None:
        res["graded"] = graded
    with open(out_path + ".tmp", "wb") as fh:
        pickle.dump(res, fh, protocol=pickle.HIGHEST_PROTOCOL)
    os.replace(out_path + ".tmp", out_path)


def _corner_sines(p: np.ndarray) -> np.ndarray:
    """Sines (E, n) of the corners of plane polygons p (E, n, 2); positive at a convex corner of a counter-clockwise
    polygon."""
    a = np.roll(p, -1, axis=1) - p
    b = np.roll(p, 1, axis=1) - p
    c = a[..., 0] * b[..., 1] - a[..., 1] * b[..., 0]
    scale = np.linalg.norm(a, axis=2) * np.linalg.norm(b, axis=2)
    return np.where(scale > 0, c / np.where(scale > 0, scale, 1.0), 0.0)


def _plane_frame(face: int) -> tuple[np.ndarray, np.ndarray]:
    """Two unit vectors in the plane of a planar face."""
    import gmsh

    lo, hi = gmsh.model.getParametrizationBounds(2, face)
    n = np.asarray(gmsh.model.getNormal(face, [0.5 * (float(lo[0]) + float(hi[0])), 0.5 * (float(lo[1]) + float(hi[1]))]), dtype=float)
    eu = np.cross(n, np.eye(3)[int(np.argmin(np.abs(n)))])
    eu /= np.linalg.norm(eu)
    return eu, np.cross(n, eu)


def _pair_triangles(tri: np.ndarray, uv: np.ndarray) -> tuple[np.ndarray, np.ndarray, int]:
    """Pair the triangles (T, 3) of one face into quads, the best pair first. Returns (quads (Q, 4), the triangles
    left, edges flipped). A triangle with two of its edges on a smooth part of the boundary first gives its third edge
    to its neighbour (a flip), and no pair is made whose quad would have two edges on a smooth part of the boundary:
    after the subdivision either would be a quad with a corner near 180 degrees, whatever is done to the others."""
    t = np.asarray(tri, dtype=np.int64).copy()
    d1, d2 = uv[t[:, 1]] - uv[t[:, 0]], uv[t[:, 2]] - uv[t[:, 0]]
    turn = d1[:, 0] * d2[:, 1] - d1[:, 1] * d2[:, 0] < 0
    t[turn] = t[turn][:, [0, 2, 1]]          # counter-clockwise

    def key(a: int, b: int) -> tuple[int, int]:
        return (a, b) if a < b else (b, a)

    def edge_map() -> dict[tuple[int, int], list[tuple[int, int]]]:
        m: dict[tuple[int, int], list[tuple[int, int]]] = {}
        for i, tr in enumerate(t.tolist()):
            for k in range(3):
                m.setdefault(key(tr[k], tr[(k + 1) % 3]), []).append((i, k))
        return m

    def smooth(a: int, b: int, c: int) -> bool:
        """The boundary edges b-a and b-c do not make a real corner at b."""
        u, v = uv[a] - uv[b], uv[c] - uv[b]
        return float(u @ v) < GRADED_SMOOTH_COS * float(np.linalg.norm(u) * np.linalg.norm(v))

    flips = 0
    for _ in range(3):
        em, done, before = edge_map(), set(), flips
        for i, tr in enumerate(t.tolist()):
            if i in done:
                continue
            free = [len(em[key(tr[k], tr[(k + 1) % 3])]) == 1 for k in range(3)]
            if sum(free) != 2:
                continue
            k = free.index(False)                 # the inner edge runs a -> c; b is the node between the two boundary edges
            a, c, b = tr[k], tr[(k + 1) % 3], tr[(k + 2) % 3]
            if not smooth(a, b, c):
                continue
            (j, kj), = [x for x in em[key(a, c)] if x[0] != i]
            if j in done:
                continue
            d = int(t[j][(kj + 2) % 3])
            if _corner_sines(uv[[a, d, c, b]][None]).min() <= 0.05:
                continue                          # the flipped edge would leave the two triangles
            t[i], t[j] = [a, d, b], [d, c, b]
            done |= {i, j}
            flips += 1
        if flips == before:
            break
    em = edge_map()
    cand = []
    for us in em.values():
        if len(us) != 2:
            continue
        (i, ki), (j, kj) = us
        a, c, b, d = int(t[i][ki]), int(t[i][(ki + 1) % 3]), int(t[i][(ki + 2) % 3]), int(t[j][(kj + 2) % 3])
        quad = [a, d, c, b]
        q = float(_corner_sines(uv[quad][None]).min())
        if q < GRADED_PAIR_MIN:
            continue
        if any(len(em[key(quad[k - 1], quad[k])]) == 1 and len(em[key(quad[k], quad[(k + 1) % 4])]) == 1
               and smooth(quad[k - 1], quad[k], quad[(k + 1) % 4]) for k in range(4)):
            continue
        cand.append((-q, i, j, quad))
    cand.sort(key=lambda x: (x[0], x[1], x[2]))
    used = np.zeros(len(t), dtype=bool)
    quads = []
    for _, i, j, quad in cand:
        if not used[i] and not used[j]:
            used[i] = used[j] = True
            quads.append(quad)
    return np.asarray(quads, dtype=np.int64).reshape(-1, 4), t[~used], flips


def _graded_quads(faces: list[int]) -> dict[str, Any]:
    """The graded_quad rung, in a fork of a child, on the visible faces (see the module text). Leaves an all-quad mesh
    in the model, or raises. Returns what it did, for the rung's row."""
    import gmsh

    o, field = gmsh.option.setNumber, gmsh.model.mesh.field
    edges = sorted({abs(int(t)) for f in faces for _, t in gmsh.model.getBoundary([(2, f)], combined=False, oriented=False, recursive=False)})
    h = float(gmsh.option.getNumber("Mesh.MeshSizeMax"))
    growth = min(max(float(gmsh.option.getNumber("Mesh.SmoothRatio")), GRADED_GROWTH[0]), GRADED_GROWTH[1])
    # an edge shorter than two elements gets its two divisions, and the size grows away from it
    short = {e: 0.5 * length for e in edges for length in [float(gmsh.model.occ.getMass(1, e))] if 0.0 < 0.5 * length < h}
    info: dict[str, Any] = {"short_edges": len(short), "growth": growth}
    if short:
        classes: dict[int, list[int]] = {}
        for e, s0 in short.items():
            classes.setdefault(int(math.floor(2.0 * math.log2(s0))), []).append(e)
        terms = []
        for _, es in sorted(classes.items()):
            d = field.add("Distance")
            field.setNumbers(d, "CurvesList", es)
            field.setNumber(d, "Sampling", 20)
            m = field.add("MathEval")
            field.setString(m, "F", f"{min(short[e] for e in es)!r} + {growth - 1.0!r}*F{d}")
            terms.append(m)
        if BACKGROUND.get("field"):
            terms.append(int(BACKGROUND["field"]))
        mn = field.add("Min")
        field.setNumbers(mn, "FieldsList", terms)
        field.setAsBackgroundMesh(mn)
        o("Mesh.MeshSizeMin", min(float(gmsh.option.getNumber("Mesh.MeshSizeMin")), min(short.values())))
        info["smallest_size"] = min(short.values())
    o("Mesh.MeshSizeFactor", 2.0 * float(gmsh.option.getNumber("Mesh.MeshSizeFactor")))   # triangles of twice the size
    o("Mesh.RecombineAll", 0)
    o("Mesh.Algorithm", 8)
    gmsh.model.mesh.generate(2)
    flips = pairs = left = 0
    for f in faces:
        et, _, en = gmsh.model.mesh.getElements(2, f)
        tri = [np.asarray(n, dtype=np.int64).reshape(-1, 3) for e, n in zip(et, en) if int(e) == 2]
        if not tri or any(int(e) != 2 for e in et):
            raise SourceError(f"no triangles on face {f}")
        nt, xyz, _ = gmsh.model.mesh.getNodes(2, f, includeBoundary=True)
        nt = np.asarray(nt, dtype=np.int64)
        lut = np.full(int(nt.max()) + 1, -1, dtype=np.int64)
        lut[nt] = np.arange(len(nt))
        eu, ev = _plane_frame(f)
        xyz = np.asarray(xyz, dtype=float).reshape(-1, 3)
        quads, rest, n = _pair_triangles(lut[np.concatenate(tri)], np.stack([xyz @ eu, xyz @ ev], axis=1))
        gmsh.model.mesh.removeElements(2, f)
        if len(rest):
            gmsh.model.mesh.addElementsByType(f, 2, [], nt[rest].ravel())
        if len(quads):
            gmsh.model.mesh.addElementsByType(f, 3, [], nt[quads].ravel())
        flips, pairs, left = flips + n, pairs + len(quads), left + len(rest)
    o("Mesh.SecondOrderLinear", 0)
    o("Mesh.SubdivisionAlgorithm", 1)        # every quad into four, every triangle into three quads
    gmsh.model.mesh.refine()
    info.update(flips=flips, pairs=pairs, triangles_left=left)

    def worst() -> tuple[float, float]:
        low = []
        for f in faces:
            nt, xyz, _ = gmsh.model.mesh.getNodes(2, f, includeBoundary=True)
            nt = np.asarray(nt, dtype=np.int64)
            lut = np.full(int(nt.max()) + 1, -1, dtype=np.int64)
            lut[nt] = np.arange(len(nt))
            eu, ev = _plane_frame(f)
            xyz = np.asarray(xyz, dtype=float).reshape(-1, 3)
            uv = np.stack([xyz @ eu, xyz @ ev], axis=1)
            for e, n in zip(*gmsh.model.mesh.getElements(2, f)[::2]):
                if int(e) == 3:
                    low.append(np.abs(_corner_sines(uv[lut[np.asarray(n, dtype=np.int64)].reshape(-1, 4)])).min(axis=1))
        if not low:
            return 0.0, 0.0
        q = np.concatenate(low)
        return float(q.min()), float(np.median(q))

    if GRADED_SMOOTHING > 0:
        before = worst()
        keep = [gmsh.model.mesh.getNodes(2, f) for f in faces]
        gmsh.model.mesh.optimize("Laplace2D", niter=GRADED_SMOOTHING)
        after = worst()
        info["smoothed"] = after > before
        if not info["smoothed"]:             # the smoother only sees node positions, not the corners: take it back
            for tags, xyz, _ in keep:
                for t, p in zip(np.asarray(tags, dtype=np.int64).tolist(), np.asarray(xyz, dtype=float).reshape(-1, 3).tolist()):
                    gmsh.model.mesh.setNode(t, p, [])
    return info


BACKGROUND: dict[str, int] = {}     # in a child: the background size field of the job, when it has one


# ----------------------------------------------------------------------------------------------
# the ladder
# ----------------------------------------------------------------------------------------------
def build(geo_args: Any, sizes: Sizes, child: Callable[[str], dict[str, Any]] | None,
          deterministic: bool = False, log: Callable[[str], None] | None = None,
          over_cap: Callable[[Source], bool] | None = None) -> tuple[Source | None, list[dict[str, Any]]]:
    """Run the ladder for the source faces of one body. geo_args: (source faces, sweep direction, model diagonal[, the
    stated deviation of a tolerant recipe step on the body]), or the PlaneGeometry of a kernel section.
    child(rung) runs a gmsh rung in a child process and returns its answer, or {"skipped": why} when the job's time
    for these rungs is used up (None: no child rungs).
    over_cap(source): whether the body swept from this source is over the per-part cap. When given (see
    `count_first`), the quick gmsh rung runs before the slow one: a source of it that clears the bar and is over the
    cap is returned at once (the job stops on the cap whatever the source); otherwise the ladder goes on in its usual
    order and uses that rung's result where its turn comes, without running it again.
    Returns (the first source that clears the bar or None, one row per rung tried: {"rung", "status": "used" |
    "not_applicable" | "failed" | "below_bar" | "skipped", "why", "quads", "sj_min", "sj_median", "seconds",
    "timeout": over its own budget, "job_budget": skipped because the job's budget was used up})."""
    tried: list[dict[str, Any]] = []
    try:
        geo = geo_args if isinstance(geo_args, Geometry) else Geometry(*geo_args)
    except NotApplicable as e:
        return None, [{"rung": "geometry", "status": "failed", "why": str(e)}]
    early: tuple[dict[str, Any], Source | None] | None = None      # the quick rung, run before its turn (over_cap)
    for rung in RUNGS:
        t0 = time.time()
        row: dict[str, Any] = {"rung": rung}
        tried.append(row)
        notes: list[str] = []
        try:
            if rung in STRUCTURED:
                xy, quads, mids, face = RULES[rung](geo, sizes, notes)
                src = finish(geo, xy, quads, mids, face, rung, notes)
            elif rung == "full_quad" and early is not None:
                row.update(early[0])
                if early[1] is None:
                    continue
                src = early[1]
                row["status"] = "used"
                src.seconds = float(row.get("seconds") or 0.0)
                return src, tried
            else:
                if child is None:
                    row.update(status="skipped", why="no child process available")
                    continue
                if rung == "quasi_structured" and deterministic:
                    row.update(status="skipped", why="Algorithm 11 is not repeatable, so deterministic mode does not use it")
                    continue
                if rung == "quasi_structured" and any(e in sizes.divisions for e in geo.edges):
                    row.update(status="skipped", why="Algorithm 11 does not keep prescribed edge divisions")
                    continue
                if rung == "quasi_structured" and over_cap is not None:
                    quick, more = build(geo, sizes, child, True, None)       # deterministic: the quick rung, not this one
                    first = next((r for r in more if r["rung"] == "full_quad"), None)
                    if quick is not None and quick.rung == "full_quad" and over_cap(quick):
                        row.update(status="skipped", why=COUNT_FIRST_WHY)
                        tried.append(first)
                        return quick, tried
                    if first is not None and first.get("status") != "skipped":
                        early = ({**first, "ran_first": True}, quick if quick is not None and quick.rung == "full_quad" else None)
                        if quick is not None and quick.rung == "full_quad":
                            early[0].pop("status", None)
                if rung == "graded_quad" and any(e in sizes.divisions for e in geo.edges):
                    row.update(status="skipped", why="the subdivision of this rung does not keep prescribed edge divisions")
                    continue
                ans = child(rung)
                if "skipped" in ans:
                    row.update(status="skipped", why=ans["skipped"], job_budget=True)
                    continue
                if "error" in ans:
                    row.update(status="failed", why=ans["error"], timeout=bool(ans.get("timeout")), seconds=round(time.time() - t0, 3))
                    continue
                # where it ran, as the child reports it: never this process, never more than one thread
                row["child"] = {"separate_process": ans.get("pid") not in (None, os.getpid()), "threads": ans.get("threads"),
                                "seconds": ans.get("seconds")}
                if ans.get("graded"):
                    row["graded"] = ans["graded"]
                if ans["triangles"] or not len(ans["quads"]):
                    row.update(status="failed", why=f"{ans['triangles']} triangle(s) left in the source mesh" if ans["triangles"] else "no quads",
                               seconds=round(time.time() - t0, 3))
                    continue
                src = finish(geo, None, ans["quads"], None, ans["face"], rung, notes, xyz=ans["xyz"])
        except NotApplicable as e:
            row.update(status="not_applicable", why=str(e))
            continue
        except SourceError as e:
            row.update(status="failed", why=str(e), seconds=round(time.time() - t0, 3))
            continue
        row.update(quads=int(len(src.quads)), sj_min=round(src.sj_min, 4), sj_median=round(src.sj_median, 4), seconds=round(time.time() - t0, 3))
        if not clears_bar(src):
            row.update(status="below_bar", why=f"corner scaled Jacobian min {src.sj_min:.3f}, median {src.sj_median:.3f} "
                                              f"(needs {SOURCE_MIN_SJ:g} and {SOURCE_MEDIAN_SJ:g})")
            continue
        row["status"] = "used"
        src.seconds = time.time() - t0
        if log:
            log(f"Sweep source: {RUNG_WORDS[rung]}, {len(src.quads):,} quads, corner scaled Jacobian min {src.sj_min:.3f} / median {src.sj_median:.3f}")
        return src, tried
    return None, tried


if __name__ == "__main__":
    _child_main(sys.argv[1] if len(sys.argv) > 1 else None)
