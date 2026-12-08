"""Stacked (many-to-one) and revolved swept hexahedra (Wave B PR-B3).

A stacked body (plane caps at three or more levels along one axis: a stepped shaft, a flange with a hub, a ribbed or
pocketed plate) and a body of revolution whose section stays off the axis (a torus, a tapered ring) are meshed like
the one-to-one prisms of worker/hex_sweep.py, from one quad mesh moved through the body:

  section   the kernel gives the body's plane section (geometry_kernel/arrangement.py): for a stacked body the
            arrangement of all its caps moved onto one plane, for a revolve its meridian section. It comes with a
            classification table: where each vertex, edge and face of the section lies on the body's own B-Rep at
            every station of the sweep (every cap level and every interval between two levels; every angle with a
            vertex and every interval between two such angles).
  source    the section is quad-meshed once by the source ladder (worker/quad_source.py): rule-built structured
            meshes first, the gmsh rungs in a child process after that.
  sweep     stacked: the source is moved along the axis by exact translation, and a hexahedron is made for every
            quad and layer whose column is solid there (the table says so), so pockets and bosses come out as
            holes and steps of one conformal mesh. Revolve: the source is turned about the axis by exact rotation,
            a full turn closing on itself, a partial turn ending on its two plane ends.
  classify  every boundary node, quad and line gets its CAD vertex, edge or face from the table, by construction.
  verify    every boundary node is measured against the CAD entity it was put on; every face and edge of the body
            must be covered by elements (areas compared); no corner Jacobian may be negative. A body that fails
            keeps tetrahedra, with the reason.

The objects here answer to the same questions as hex_sweep.Swept (counts before the build, build, checks, the
arrays hex_sweep.write puts into the gmsh model), so everything after the source ladder is shared.

gmsh is imported inside the functions.
"""
from __future__ import annotations

import math
from typing import Any, Callable

import numpy as np

from . import hex_sweep, quad_source

MAX_TURN_PER_LAYER = math.radians(30.0)   # a revolved layer never turns further than this
COVER_RTOL = 0.10                         # a CAD face is covered when its quads add up to its area within this
MAX_PLANNED_HEXES = 20_000_000            # above this the connectivity is not built for counting (far over any cap)

REASON_TEXT = {
    "section": "Its plane section could not be built",
    "section_curve": "Its plane section has an edge that is neither straight nor circular, which swept hexahedra do not take yet",
    "section_class": "Its plane section does not divide the body into columns that are all solid or all void",
    "not_covered": "The swept mesh does not cover every face and edge of the body (an edge lies across the sweep)",
}
hex_sweep.REASON_TEXT.update(REASON_TEXT)


class Candidate:
    """A stacked or revolve body that may be swept: its section in the gmsh model's tags.

    kind "stacked" | "revolve"; geo: the section as a quad_source.PlaneGeometry; stations: how many; tables[d]:
    (dims, tags) arrays [entity, station] for the section's vertices (d = 0), edges (1) and faces (2): the CAD entity
    of the body each lies on there (dim 0, 1, 2 with its gmsh tag; 3 = inside the body; -1 = outside)."""

    def __init__(self, body: int, entry: dict[str, Any], diag: float):
        import gmsh

        self.body = int(body)
        self.entry = entry
        data = entry.get("section")
        if data is None:
            raise hex_sweep.Refused("section", str(entry.get("section_error") or "the geometry kernel gave no section"))
        self._read(data, diag)
        faces = hex_sweep._faces_of(self.body)
        edges = sorted({e for f in faces for e in hex_sweep._edges_of(f)})
        vertices = sorted({v for e in edges for v in hex_sweep._vertices_of(e)})
        self.body_faces, self.body_edges, self.body_vertices = faces, edges, vertices
        vxyz = {v: np.asarray(gmsh.model.getValue(0, v, []), dtype=float) for v in vertices}
        tol = hex_sweep.MATCH_RTOL * diag
        vmap: dict[int, int] = {}
        for local, p in (data.get("body_vertices") or {}).items():
            hit = [v for v in vertices if np.linalg.norm(vxyz[v] - np.asarray(p, dtype=float)) <= tol]
            if len(hit) != 1:
                raise hex_sweep.Refused("not_analysed", "a vertex of the body was not found again in the model")
            vmap[int(local)] = hit[0]
        self.tables: list[tuple[np.ndarray, np.ndarray]] = []
        allowed = {1: set(edges), 2: set(faces)}
        for key in ("vertex_class", "edge_class", "face_class"):
            rows = data[key]
            dims = np.full((len(rows), self.stations), -1, dtype=np.int64)
            tags = np.zeros((len(rows), self.stations), dtype=np.int64)
            for i, row in enumerate(rows):
                for s, (dim, num) in enumerate(row):
                    dim, num = int(dim), int(num)
                    if dim == 0:
                        num = vmap[num]
                    elif dim in (1, 2) and num not in allowed[dim]:
                        raise hex_sweep.Refused("not_analysed", "an entity of the section is not part of this body in the model")
                    elif dim == 3:
                        num = self.body
                    dims[i, s], tags[i, s] = dim, num
            self.tables.append((dims, tags))
        # where the elements go: the same entities (a block of a partition puts them on the body it was cut from)
        self.on = self.tables
        self._finish()

    def _read(self, data: dict[str, Any], diag: float) -> None:
        """The section as plane geometry."""
        self.data = data
        self.kind = str(data["kind"])
        self.diag = float(diag)
        self.geo = quad_source.PlaneGeometry(data, diag)
        curves = self.geo.curves()
        if curves:
            raise hex_sweep.Refused("section_curve", f"{len(curves)} of {len(self.geo.edges)} edges, the first of type "
                                                     f"{data['edges'][curves[0] - 1].get('curve_type', 'curve')}")
        self.stations = int(data["stations"])

    def _finish(self) -> None:
        """The sweep's stations and the checks on the tables (self.tables: the body or block the section is of)."""
        data = self.data
        if self.kind == "stacked":
            self.axis = np.asarray(data["en"], dtype=float)
            self.levels = np.asarray(data["levels"], dtype=float)
            self.intervals = len(self.levels) - 1
            self.spans = np.diff(self.levels)
            self.length = float(self.levels[-1] - self.levels[0])
        else:
            self.axis = np.asarray(data["eu"], dtype=float)
            self.breaks = np.asarray(data["breaks"], dtype=float)
            self.full = bool(data["full"])
            self.intervals = len(self.breaks) if self.full else len(self.breaks) - 1
            nxt = np.concatenate([self.breaks[1:], [self.breaks[0] + 2.0 * math.pi]]) if self.full else self.breaks[1:]
            self.spans = nxt - self.breaks[: self.intervals]
            self.turn = float(self.spans.sum())
            self.radius = float(max(abs(v[1]) for v in data["vertices"])) if data["vertices"] else 0.0
            for e in data["edges"]:
                if e["kind"] == "circle":   # an arc of the section can bulge past its ends
                    self.radius = max(self.radius, float(e["centre"][1]) + float(e["radius"]))
            self.length = self.turn * self.radius
        # a section entity that is on an edge of the body between two stations means an edge across the sweep
        for d, (dims, _) in enumerate(self.tables):
            inside = dims[:, 1::2]
            if ((inside == 0) | ((inside == 1) & (d > 0))).any():
                raise hex_sweep.Refused("wall_imprint", "an edge of the body runs across the sweep between two stations")
        solid = self.tables[2][0][:, 1::2] == 3
        if not solid.any(axis=1).all() or not solid.any(axis=0).all():
            raise hex_sweep.Refused("section_class", "a face of the section is solid nowhere, or an interval holds no solid")
        if ((self.tables[2][0][:, 1::2] != 3) & (self.tables[2][0][:, 1::2] != -1)).any():
            raise hex_sweep.Refused("section_class", "a face of the section lies on the body's boundary between two stations")

    def solid(self) -> np.ndarray:
        """[section face, interval]: whether the column is solid there."""
        return self.tables[2][0][:, 1::2] == 3


# ----------------------------------------------------------------------------------------------
# sizes
# ----------------------------------------------------------------------------------------------
def sizes_for(settings: Any, cand: Candidate, hmax: float, hmin: float) -> tuple[quad_source.Sizes, list[dict[str, Any]], list[str]]:
    """(the source sizes on the section's own faces and edges, the layer rule of every interval {"h", "divisions"},
    one sentence per control a sweep cannot honour on this body). A sizing control on a cap acts on the section faces
    under it, one on a wall on the section edges it stands on and on the layers of its intervals, one on an edge of a
    cap on its section edge, one on an edge along the sweep (a linking edge; a circle about the axis of a revolve) on
    the layers of its interval: its division count sets them exactly."""
    from .sizing import curvature_angle

    gs = settings.global_settings
    h = float(hmax)
    face: dict[int, float] = {}
    edge: dict[int, float] = {}
    divisions: dict[int, int] = {}
    axis_h = [[float(hmax)] for _ in range(cand.intervals)]
    layer_div: list[list[int]] = [[] for _ in range(cand.intervals)]
    notes: list[str] = []
    (vd, vt), (ed, et), (fd, ft) = cand.on     # the CAD entities of the body (a block: of the body it was cut from)
    for c in settings.sizing_controls:
        if not c.enabled or not c.entities:
            continue
        size = max(float(c.element_size), hmin * 0.1)
        for ent in c.entities:
            if c.kind == "body" and ent.dim == 3 and ent.tag == cand.body:
                h = min(h, size)
                for a in axis_h:
                    a.append(size)
            elif c.kind == "face" and ent.dim == 2 and ent.tag in cand.body_faces:
                for i in np.nonzero(((fd == 2) & (ft == ent.tag)).any(axis=1))[0]:        # a cap (an end of a partial turn)
                    face[int(i) + 1] = min(face.get(int(i) + 1, size), size)
                on = (ed == 2) & (et == ent.tag)                                           # a wall (a turned face)
                for i in np.nonzero(on.any(axis=1))[0]:
                    edge[int(i) + 1] = min(edge.get(int(i) + 1, size), size)
                for k in np.nonzero(on[:, 1::2].any(axis=0))[0]:
                    axis_h[int(k)].append(size)
            elif c.kind == "edge" and ent.dim == 1 and ent.tag in cand.body_edges:
                n = int(c.num_divisions) if c.num_divisions and c.num_divisions > 0 else 0
                for i in np.nonzero(((ed == 1) & (et == ent.tag)).any(axis=1))[0]:         # an edge of a cap
                    if n:
                        divisions[int(i) + 1] = max(divisions.get(int(i) + 1, 0), n)
                    else:
                        edge[int(i) + 1] = min(edge.get(int(i) + 1, size), size)
                along = np.nonzero(((vd == 1) & (vt == ent.tag))[:, 1::2].any(axis=0))[0]   # an edge along the sweep
                if n and len(along):
                    # over several intervals the divisions are shared out by length
                    total = float(cand.spans[along].sum())
                    for k in along:
                        layer_div[int(k)].append(max(1, int(round(n * float(cand.spans[k]) / total))))
                    if len(along) > 1:
                        notes.append(f"Sizing '{c.name}': edge {ent.tag} of swept body {cand.body} runs through {len(along)} intervals of "
                                     f"the sweep; its {n} divisions are shared between them by length.")
                else:
                    for k in along:
                        axis_h[int(k)].append(size)
            elif c.kind == "vertex" and ent.dim == 0 and ent.tag in cand.body_vertices:
                notes.append(f"Sizing '{c.name}' (vertex {ent.tag}) is not applied to swept body {cand.body}: a sweep has no size grading around a point.")
    for k, asked in enumerate(layer_div):
        if len(set(asked)) > 1:
            notes.append(f"Edge-division controls on swept body {cand.body} ask for different layer counts in one interval "
                         f"({', '.join(map(str, sorted(set(asked))))}): {max(asked)} layers are used.")
    notes += hex_sweep.unsupported_notes(settings, cand.body, set(cand.body_faces), hmax, hmin)
    per_turn = max(4, int(round(360.0 / curvature_angle(gs)))) if gs.capture_curvature else 0
    rules = [{"h": min(axis_h[k]), "divisions": max(layer_div[k]) if layer_div[k] else None} for k in range(cand.intervals)]
    return quad_source.Sizes(h, face, edge, divisions, per_turn), rules, notes


def layer_counts(cand: Candidate, rules: list[dict[str, Any]], per_turn: int, source_size: float, source_min: float = 0.0,
                 min_aspect: float = hex_sweep.MAX_ASPECT) -> tuple[list[int], bool]:
    """(layers of every interval, whether a count was changed to keep the element aspect ratio)."""
    out, changed = [], False
    for k, rule in enumerate(rules):
        span = float(cand.spans[k])
        length = span if cand.kind == "stacked" else span * cand.radius
        n, why = hex_sweep.layer_count(length, rule, source_size, source_min, min_aspect)
        changed = changed or bool(why)
        if cand.kind == "revolve" and not rule["divisions"]:
            n = max(n, int(math.ceil(span / MAX_TURN_PER_LAYER - 1e-9)))
            if per_turn:
                n = max(n, int(math.ceil(per_turn * span / (2.0 * math.pi) - 1e-9)))
        out.append(int(n))
    if cand.kind == "revolve" and cand.full and sum(out) < 3:
        out[0] += 3 - sum(out)       # a closed turn needs three layers to be a ring at all
    return out, changed


# ----------------------------------------------------------------------------------------------
# the swept mesh of one body, as arrays
# ----------------------------------------------------------------------------------------------
class Sweep:
    """One stacked or revolved body ready to build. `elements` and `nodes` are exact before build()."""

    def __init__(self, cand: Candidate, source: quad_source.Source, layers: list[int], order: int,
                 positions: list[np.ndarray] | None = None):
        """positions (blocks of a partition): for every interval the place of each of its node levels, from its first
        to its last (layers + 1 values, measured from the first station); None: the layers of an interval are equal."""
        self.cand, self.source, self.order = cand, source, int(order)
        self.per_interval = [int(n) for n in layers]
        self.layers = int(sum(self.per_interval))
        self.wrap = cand.kind == "revolve" and cand.full
        self.n_levels = self.layers if self.wrap else self.layers + 1
        self.report: dict[str, Any] = {}
        # stations of the node levels and of the layers; where the levels are (heights, or angles from the first break)
        level_station, layer_station, where = [], [], []
        start = 0.0
        for k, n in enumerate(self.per_interval):
            span = float(cand.spans[k])
            for i in range(n):
                level_station.append(2 * k if i == 0 else 2 * k + 1)
                layer_station.append(2 * k + 1)
                where.append(start + span * i / n if positions is None else float(positions[k][i]))
            start += span
        if not self.wrap:
            level_station.append(2 * cand.intervals)
            where.append(start)
        self.level_station = np.asarray(level_station, dtype=np.int64)
        self.layer_station = np.asarray(layer_station, dtype=np.int64)
        self.where = np.asarray(where, dtype=float)
        self.where_end = start
        # which (layer, quad) holds a hexahedron
        solid = cand.solid()                                                  # [face, interval]
        self.mask = solid[source.quad_face - 1][:, self.layer_station // 2].T   # [layer, quad]
        self.elements = int(self.mask.sum())
        if self.elements > MAX_PLANNED_HEXES:
            self.nodes = int(self.elements * hex_sweep.NODES_PER_HEX[self.order])
            self.hexes = None
        else:
            self._connect()

    # ---- node ids on the full lattice (0-based), as hex_sweep.Swept numbers them ----
    def _a(self, j: Any, i: Any) -> Any:      # corner node i at level j
        return (np.asarray(j) % self.n_levels) * len(self.source.xyz) + np.asarray(i)

    def _b(self, j: Any, m: Any) -> Any:      # source mid node m at level j
        return self.n_levels * len(self.source.xyz) + (np.asarray(j) % self.n_levels) * len(self.source.mid_xyz) + np.asarray(m)

    def _c(self, j: Any, i: Any) -> Any:      # corner node i half way through layer j
        return self.n_levels * (len(self.source.xyz) + len(self.source.mid_xyz)) + np.asarray(j) * len(self.source.xyz) + np.asarray(i)

    def _connect(self) -> None:
        s, quad = self.source, self.order == 2
        J, Q = np.nonzero(self.mask)
        q, qm = s.quads[Q], s.quad_mids[Q]
        cols = [self._a(J, q[:, k]) for k in range(4)] + [self._a(J + 1, q[:, k]) for k in range(4)]
        if quad:
            cols += [self._b(J, qm[:, 0]), self._b(J, qm[:, 3]), self._c(J, q[:, 0]), self._b(J, qm[:, 1]), self._c(J, q[:, 1]),
                     self._b(J, qm[:, 2]), self._c(J, q[:, 2]), self._c(J, q[:, 3]),
                     self._b(J + 1, qm[:, 0]), self._b(J + 1, qm[:, 3]), self._b(J + 1, qm[:, 1]), self._b(J + 1, qm[:, 2])]
        lattice = np.stack(cols, axis=1)
        self.used = np.unique(lattice)
        self.nodes = int(len(self.used))
        self.hexes = np.searchsorted(self.used, lattice)

    def _compact(self, lattice: np.ndarray) -> np.ndarray:
        idx = np.searchsorted(self.used, lattice)
        idx = np.minimum(idx, len(self.used) - 1)
        if (self.used[idx] != lattice).any():
            raise hex_sweep.Refused("section_class", "a boundary element uses a node no hexahedron has")
        return idx

    def _place(self, pts: np.ndarray, where: np.ndarray) -> np.ndarray:
        """Source points (N, 3) at every station position in `where`: (len(where), N, 3)."""
        c = self.cand
        if c.kind == "stacked":
            return pts[None, :, :] + where[:, None, None] * c.axis
        uv = c.geo.plane(pts)                                   # along the axis, away from it
        ang = c.breaks[0] + where
        ex, ey = np.asarray(c.data["ex"], dtype=float), np.asarray(c.data["ey"], dtype=float)
        radial = np.cos(ang)[:, None, None] * ex + np.sin(ang)[:, None, None] * ey
        return c.geo.origin + uv[None, :, 0:1] * c.axis + uv[None, :, 1:2] * radial

    def _lookup(self, dim: np.ndarray, tag: np.ndarray, station: np.ndarray, on: bool = False) -> tuple[np.ndarray, np.ndarray]:
        """The CAD class of source entities (dim, tag from 1) at stations: arrays of the common broadcast shape.
        on: the entity the elements are put on (cand.on) instead of the entity of the swept shape itself (cand.tables);
        the two differ for a block of a partition only."""
        dim, tag, station = np.broadcast_arrays(dim, tag, station)
        out_d = np.full(dim.shape, -1, dtype=np.int64)
        out_t = np.zeros(dim.shape, dtype=np.int64)
        for d in (0, 1, 2):
            sel = dim == d
            if sel.any():
                dims, tags = (self.cand.on if on else self.cand.tables)[d]
                out_d[sel] = dims[tag[sel] - 1, station[sel]]
                out_t[sel] = tags[tag[sel] - 1, station[sel]]
        return out_d, out_t

    def build(self) -> None:
        """Nodes (xyz, node_dim, node_tag) and elements [(dim, tag, gmsh type, node ids (E, n))] of the body."""
        s, quad, body = self.source, self.order == 2, self.cand.body
        nc, nm, L, N = len(s.xyz), len(s.mid_xyz), self.layers, self.n_levels
        if self.hexes is None:
            raise hex_sweep.Refused("invalid", "the body is far over the element cap")
        # ---- nodes on the full lattice, then only the ones a hexahedron uses ----
        half = np.concatenate([self.where[1:], [self.where_end]])
        half = 0.5 * (self.where[:L] + half[:L])
        parts_xyz = [self._place(s.xyz, self.where).reshape(-1, 3)]
        dims = [self._lookup(s.node_dim[None, :], s.node_tag[None, :], self.level_station[:, None], True)]
        shape = [self._lookup(s.node_dim[None, :], s.node_tag[None, :], self.level_station[:, None])[0]]
        if quad:
            parts_xyz += [self._place(s.mid_xyz, self.where).reshape(-1, 3), self._place(s.xyz, half).reshape(-1, 3)]
            dims += [self._lookup(s.mid_dim[None, :], s.mid_tag[None, :], self.level_station[:, None], True),
                     self._lookup(s.node_dim[None, :], s.node_tag[None, :], self.layer_station[:, None], True)]
            shape += [self._lookup(s.mid_dim[None, :], s.mid_tag[None, :], self.level_station[:, None])[0],
                      self._lookup(s.node_dim[None, :], s.node_tag[None, :], self.layer_station[:, None])[0]]
        else:
            # the lattice numbers of mid-side nodes exist but no linear hexahedron uses them
            parts_xyz.append(np.zeros((N * nm + L * nc, 3)))
            dims.append((np.full(N * nm + L * nc, 3, dtype=np.int64), np.zeros(N * nm + L * nc, dtype=np.int64)))
            shape.append(np.full(N * nm + L * nc, 3, dtype=np.int64))
        xyz = np.concatenate(parts_xyz)
        node_dim = np.concatenate([d.reshape(-1) for d, _ in dims])
        node_tag = np.concatenate([t.reshape(-1) for _, t in dims])
        self.xyz, self.node_dim, self.node_tag = xyz[self.used], node_dim[self.used], node_tag[self.used]
        # on the boundary of the swept shape itself (a block: also on its cuts, where the next block shares the node)
        self.on_shape = np.concatenate([d.reshape(-1) for d in shape])[self.used] < 3
        if (self.node_dim < 0).any():
            raise hex_sweep.Refused("section_class", f"{int((self.node_dim < 0).sum())} nodes of solid columns lie outside the body")
        self.node_tag[self.node_dim == 3] = body

        el: list[tuple[int, int, int, np.ndarray]] = [(3, body, 17 if quad else 5, self.hexes)]

        def add(dim: int, tags: np.ndarray, gmsh_type: int, lattice: np.ndarray) -> None:
            conn = self._compact(lattice)
            for t in np.unique(tags):
                el.append((dim, int(t), gmsh_type, conn[tags == t]))

        # ---- caps: a quad at a level with a hexahedron on one side only ----
        q, qm = s.quads, s.quad_mids
        below = np.zeros((N, len(q)), dtype=bool)
        above = np.zeros((N, len(q)), dtype=bool)
        above[:L] = self.mask
        if self.wrap:
            below[:] = np.roll(self.mask, 1, axis=0)
        else:
            below[1:] = self.mask
        J, Q = np.nonzero(above != below)
        if len(J):
            up = below[J, Q]                                     # the body is below: the cap faces along the sweep
            d, _ = self._lookup(np.full(len(J), 2), s.quad_face[Q], self.level_station[J])
            if (d != 2).any():
                raise hex_sweep.Refused("section_class", "an end of a column does not lie on a face of the body")
            d, t = self._lookup(np.full(len(J), 2), s.quad_face[Q], self.level_station[J], True)
            order = np.where(up[:, None], np.array([0, 1, 2, 3]), np.array([0, 3, 2, 1]))
            cols = [self._a(J, np.take_along_axis(q[Q], order, axis=1)[:, k]) for k in range(4)]
            if quad:
                morder = np.where(up[:, None], np.array([0, 1, 2, 3]), np.array([3, 2, 1, 0]))
                cols += [self._b(J, np.take_along_axis(qm[Q], morder, axis=1)[:, k]) for k in range(4)]
            add(2, t[d == 2], 16 if quad else 3, np.stack(cols, axis=1)[d == 2])   # not on a cut: no face of the body there

        # ---- walls: an element edge of the source on a section edge, with a hexahedron on one side only ----
        left, right = self._line_quads()
        a, b, m, e = s.lines[:, 0], s.lines[:, 1], s.line_mid, s.line_edge
        has_l = self.mask[:, left]                                               # [layer, line]
        has_r = np.where(right[None, :] >= 0, self.mask[:, np.maximum(right, 0)], False)
        J, K = np.nonzero(has_l != has_r)
        if len(J):
            d, _ = self._lookup(np.full(len(J), 1), e[K], self.layer_station[J])
            if (d != 2).any():
                raise hex_sweep.Refused("section_class", "a side of a column does not lie on a face of the body")
            d, t = self._lookup(np.full(len(J), 1), e[K], self.layer_station[J], True)
            first = np.where(has_l[J, K], a[K], b[K])            # the quad runs with the element edge when the body is on its left
            second = np.where(has_l[J, K], b[K], a[K])
            cols = [self._a(J, first), self._a(J, second), self._a(J + 1, second), self._a(J + 1, first)]
            if quad:
                cols += [self._b(J, m[K]), self._c(J, second), self._b(J + 1, m[K]), self._c(J, first)]
            add(2, t[d == 2], 16 if quad else 3, np.stack(cols, axis=1)[d == 2])

        # ---- edges of the body across the sweep: element edges of the source on a section edge, at a level ----
        present = np.zeros((N, len(a)), dtype=bool)
        present[:L] |= has_l | has_r
        if self.wrap:
            present |= np.roll(has_l | has_r, 1, axis=0)
        else:
            present[1:] |= has_l | has_r
        d, t = self._lookup(np.ones((1, len(a)), dtype=np.int64), e[None, :], self.level_station[:, None], True)
        J, K = np.nonzero(present & (d == 1))
        if len(J):
            cols = [self._a(J, a[K]), self._a(J, b[K])] + ([self._b(J, m[K])] if quad else [])
            add(1, t[J, K], 8 if quad else 1, np.stack(cols, axis=1))

        # ---- edges of the body along the sweep, and its vertices: the nodes of the source on a section vertex ----
        on_vertex = np.nonzero(s.node_dim == 0)[0]
        lattice_used = np.zeros(N * (nc + nm) + L * nc, dtype=bool)
        lattice_used[self.used] = True
        if len(on_vertex):
            v = s.node_tag[on_vertex]
            d, t = self._lookup(np.zeros((1, len(v)), dtype=np.int64), v[None, :], self.layer_station[:, None], True)
            J, K = np.nonzero(d == 1)
            keep = lattice_used[self._a(J, on_vertex[K])] & lattice_used[self._a(J + 1, on_vertex[K])]
            J, K = J[keep], K[keep]
            if len(J):
                cols = [self._a(J, on_vertex[K]), self._a(J + 1, on_vertex[K])] + ([self._c(J, on_vertex[K])] if quad else [])
                add(1, t[J, K], 8 if quad else 1, np.stack(cols, axis=1))
            d, t = self._lookup(np.zeros((1, len(v)), dtype=np.int64), v[None, :], self.level_station[:, None], True)
            J, K = np.nonzero(d == 0)
            keep = lattice_used[self._a(J, on_vertex[K])]
            J, K = J[keep], K[keep]
            if len(J):
                add(0, t[J, K], 15, self._a(J, on_vertex[K]).reshape(-1, 1))
        self.elements_by_entity = el

    def _line_quads(self) -> tuple[np.ndarray, np.ndarray]:
        """(the quad on the left of every source line, the quad on its right or -1)."""
        s = self.source
        n = len(s.xyz)
        q = s.quads
        directed = (q * n + np.roll(q, -1, axis=1)).reshape(-1)          # edge k of quad e runs q[e, k] -> q[e, k + 1]
        owner = np.repeat(np.arange(len(q)), 4)
        order = np.argsort(directed, kind="stable")
        keys = directed[order]

        def find(code: np.ndarray) -> np.ndarray:
            pos = np.minimum(np.searchsorted(keys, code), len(keys) - 1)
            return np.where(keys[pos] == code, owner[order][pos], -1)

        left = find(s.lines[:, 0] * n + s.lines[:, 1])
        right = find(s.lines[:, 1] * n + s.lines[:, 0])
        if (left < 0).any():
            raise hex_sweep.Refused("section_class", "a boundary line of the source bounds no quad")
        return left, right

    # ---- checks ----
    def cad_deviation(self) -> float:
        return hex_sweep.Swept.cad_deviation(self)   # type: ignore[arg-type]

    def volume(self) -> float:
        return float(hex_sweep.hex_volumes(self.xyz, self.hexes).sum())

    def corner_jacobian(self) -> np.ndarray:
        from .quality import hex_corner_scaled_jacobian

        return hex_corner_scaled_jacobian(self.hexes[:, :8], self.xyz)

    def coverage(self) -> str | None:
        """None when every face, edge and vertex of the body carries elements and every face's quads add up to its
        area; else what is not covered."""
        import gmsh

        c = self.cand
        area: dict[int, float] = {}
        lines, points = set(), set()
        for dim, tag, _, conn in self.elements_by_entity:
            if dim == 2:
                p = self.xyz[conn[:, :4]]
                area[tag] = area.get(tag, 0.0) + float(0.5 * np.linalg.norm(np.cross(p[:, 2] - p[:, 0], p[:, 3] - p[:, 1]), axis=1).sum())
            elif dim == 1:
                lines.add(tag)
            elif dim == 0:
                points.add(tag)
        for f in c.body_faces:
            want = float(gmsh.model.occ.getMass(2, f))
            if f not in area:
                return f"face {f} carries no element"
            if abs(area[f] - want) > COVER_RTOL * want:
                return f"the elements on face {f} cover {area[f]:.6g} of its {want:.6g}"
        for e in c.body_edges:
            if e not in lines and float(gmsh.model.occ.getMass(1, e)) > hex_sweep.MATCH_RTOL * c.diag:
                return f"edge {e} carries no element"
        for v in c.body_vertices:
            if v not in points:
                return f"vertex {v} carries no node"
        return None


# ----------------------------------------------------------------------------------------------
# one candidate through the source ladder
# ----------------------------------------------------------------------------------------------
def mesh_source(plan: Any, cand: Candidate, settings: Any, diag: float, hmax: float, hmin: float, deterministic: bool,
                log: Callable[..., None], section: Callable[[dict[str, Any], str], dict[str, Any]], build: bool,
                cap_tets: int | None) -> None:
    """hex_sweep.mesh_sources for one stacked or revolve body: plan.swept gets it when a source clears the bar and the
    built mesh passes its checks, plan.rows its row either way. section(request, rung): a gmsh rung on the kernel
    section, in the job's child process and within its budgets."""
    import gmsh

    sizes, rules, notes = sizes_for(settings, cand, hmax, hmin)
    # thin intervals: the source is not coarser than MAX_ASPECT layer heights, as far as MAX_LAYER_GROWTH allows
    n0, _ = layer_counts(cand, rules, sizes.per_turn, 0.0)
    thinnest = min((float(cand.spans[k]) * (cand.radius if cand.kind == "revolve" else 1.0)) / n0[k] for k in range(cand.intervals))
    limits: list[str] = []
    asked_h = float(sizes.h)
    # the levels thin enough to hold the source size down (reported when the body comes out many times a tet mesh)
    thin = []
    for k in range(cand.intervals):
        length = float(cand.spans[k]) * (cand.radius if cand.kind == "revolve" else 1.0)
        if asked_h > hex_sweep.MAX_ASPECT * length / n0[k]:
            row = {"interval": k + 1, "of": cand.intervals, "thickness": length, "layers": int(n0[k])}
            if cand.kind == "stacked":
                row.update({"from": float(cand.levels[k] - cand.levels[0]), "to": float(cand.levels[k + 1] - cand.levels[0])})
            thin.append(row)
    if sizes.h > hex_sweep.MAX_ASPECT * thinnest:
        sizes.h = max(hex_sweep.MAX_ASPECT * thinnest, sizes.h / hex_sweep.MAX_LAYER_GROWTH)
        limits.append(f"source size limited to keep the element aspect ratio under {hex_sweep.MAX_ASPECT:g}")

    def child(rung: str) -> dict[str, Any]:
        return section(quad_source.section_request(cand.geo, sizes, hmin), rung)

    counted: dict[int, Sweep] = {}     # the sweeps made to count a source, by id(source): not made twice

    def over(source: quad_source.Source) -> bool:
        try:
            n1, _ = layer_counts(cand, rules, sizes.per_turn, source.mean_size(), source.min_edge(), hex_sweep.min_aspect_of(source))
            counted[id(source)] = Sweep(cand, source, n1, plan.order)
            return hex_sweep.over_cap(counted[id(source)], cap_tets)
        except hex_sweep.Refused:
            return False

    # a body that may be over the cap is counted with the quick rung first (finding B6-5)
    first = quad_source.count_first(float(sum(cand.geo.area.values())), sizes.h, int(sum(n0)), plan.order, cap_tets)
    src, tried = quad_source.build(cand.geo, sizes, child, deterministic, None, over_cap=over if first else None)
    entry = cand.entry
    base = {"tag": cand.body, "class": cand.kind, "axis": [float(x) for x in cand.axis], "rungs": tried,
            "source_faces": list(entry.get("source_faces") or []), "target_faces": list(entry.get("target_faces") or []),
            "section": {"faces": len(cand.geo.faces), "edges": len(cand.geo.edges), "stations": cand.stations}}
    if cand.kind == "stacked":
        base.update(length=cand.length, cap_levels=len(cand.levels))
    else:
        base.update(angle=math.degrees(cand.turn), axis_point=[float(x) for x in cand.geo.origin])
    for row in tried:
        if row.get("timeout"):
            plan.warnings.append(f"Body {cand.body}: {quad_source.RUNG_WORDS[row['rung']]} gave no source mesh within its time budget; "
                                 "the next method was used.")

    def refuse(code: str, detail: str = "") -> None:
        r = hex_sweep.Refused(code, detail)
        plan.refuse(cand.body, r.code, r.text(), **base)

    if src is None:
        r = hex_sweep.no_source(tried)
        return refuse(r.code, r.detail)
    layers, changed = layer_counts(cand, rules, sizes.per_turn, src.mean_size(), src.min_edge(), hex_sweep.min_aspect_of(src))
    if changed and src.rung != "graded_quad":
        limits.append(f"layer height limited to keep the element aspect ratio under {hex_sweep.MAX_ASPECT:g}")
    tallest = max((float(cand.spans[k]) * (cand.radius if cand.kind == "revolve" else 1.0)) / layers[k] for k in range(cand.intervals))
    try:
        hex_sweep.check_needles(src, tallest)
    except hex_sweep.Refused as r:
        return refuse(r.code, r.detail)
    graded = hex_sweep.graded_note(src, tallest)
    if graded:
        limits.append(graded)
    try:
        sw = counted.get(id(src))
        if sw is None or sw.per_interval != [int(n) for n in layers]:
            sw = Sweep(cand, src, layers, plan.order)
    except hex_sweep.Refused as r:
        return refuse(r.code, r.detail)
    notes += [f"Body {cand.body}: {n}." for n in src.notes]
    got = src.edge_counts()
    for e, want in sizes.divisions.items():
        if got.get(e) != want:
            notes.append(f"Body {cand.body}: an edge of its section has {got.get(e)} divisions, not the {want} asked for "
                         f"(the {quad_source.RUNG_WORDS[src.rung]} source needs it).")
    sw.report = {**base, "method": "sweep", "hex_fraction": 1.0, "layers": sw.layers, "layers_per_interval": list(sw.per_interval),
                 "source_rung": src.rung, "source_quads": int(len(src.quads)),
                 "source_scaled_jacobian": {"min": round(src.sj_min, 4), "median": round(src.sj_median, 4)},
                 "elements": sw.elements, "nodes": sw.nodes, "size_limits": limits, "controls_not_applied": notes}
    if build and not hex_sweep.over_cap(sw, cap_tets):
        try:
            sw.build()
        except hex_sweep.Refused as r:
            return refuse(r.code, r.detail)
        dev = sw.cad_deviation()
        sw.report["cad_deviation"] = dev
        sw.report["cad_deviation_relative"] = dev / diag
        if dev > hex_sweep.NODE_RTOL * diag:
            return refuse("off_cad", f"up to {dev:.3g} away")
        missing = sw.coverage()
        if missing:
            return refuse("not_covered", missing)
        vol = sw.volume()
        cad = float(gmsh.model.occ.getMass(3, cand.body))
        sw.report["volume"] = vol
        sw.report["volume_error"] = (vol - cad) / cad if cad > 0 else None
        if (sw.corner_jacobian() <= 0).any():
            return refuse("invalid")
    plan.swept[cand.body] = sw
    plan.rows[cand.body] = sw.report
    plan.warnings += notes
    along = hex_sweep._axis_words(cand.axis)
    if thin:
        def words(t: dict[str, Any]) -> str:
            where = f", from {t['from']:.4g} to {t['to']:.4g} along {along}" if "from" in t else f" of arc about {along}"
            return f"level {t['interval']} of {t['of']} ({t['thickness']:.3g} thick{where})"

        cause = (f"The thin {'levels' if len(thin) > 1 else 'level'} that {'cause' if len(thin) > 1 else 'causes'} it: "
                 f"{'; '.join(words(t) for t in thin[:4])}{' and more' if len(thin) > 4 else ''}. The source size is held to "
                 f"{sizes.h:.3g} to keep the element aspect ratio under {hex_sweep.MAX_ASPECT:g}.")
    elif float(src.min_edge()) < asked_h / hex_sweep.MAX_ASPECT:
        cause = f"Its section carries a feature that needs quads down to {float(src.min_edge()):.3g} across, and every layer repeats them."
    else:
        cause = "Its sizing controls ask for it."
    dense = hex_sweep.dense_note(sw.report, f"Body {cand.body}", cand.body, asked_h, cause)
    if dense:
        sw.report["thin_levels"] = thin
        plan.warnings.append(dense)
    what = (f"stacked along {hex_sweep._axis_words(cand.axis)}, {len(cand.levels)} cap levels" if cand.kind == "stacked"
            else f"revolved about {hex_sweep._axis_words(cand.axis)}" + ("" if cand.full else f" through {math.degrees(cand.turn):.4g} degrees"))
    log(f"Sweep: body {cand.body} {what}, {quad_source.RUNG_WORDS[src.rung]} source of {len(src.quads):,} quads "
        f"(corner scaled Jacobian min {src.sj_min:.3f}, median {src.sj_median:.3f}) x {sw.layers} layers = {sw.elements:,} hexahedra")
