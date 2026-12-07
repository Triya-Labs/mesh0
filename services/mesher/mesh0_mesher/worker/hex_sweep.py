"""One-to-one swept hexahedra (Wave B PR-B2): "Hex" means swept. Stacked and revolved bodies (PR-B3) go through the same
analyse, decide, source, count, hide, build, write and guard steps, with their own sweeper: worker/hex_stacked.py.

A body the sweep analyser calls one_to_one (a prism: planar ends at two levels, every other face a wall along the
axis) is meshed by moving a quad mesh of its source end along the axis, layer by layer, by exact translation:
C3D8 or C3D20 by construction, nothing extruded by gmsh and no new CAD (plan section 4). The job goes like this:

  analyse     the sweep classes of the model in gmsh, from the OCP kernel in a helper child (worker/sweep_report.py)
  decide      per body: swept, or tetrahedra with the reason (decision D2: never subdivision). The analyser's verdict
              is geometric; the mesher adds its own (a shared face, ends divided differently, a wall divided across
              the sweep, no source mesh that clears the quality bar, nodes off the CAD) and keeps the two apart.
  source      the quad mesh of the source end (worker/quad_source.py, structured rules first)
  count       source quads times layers: the estimate and the per-part cap are exact, before any 3D work
  hide        swept bodies are hidden from gmsh, which meshes everything else as it always did
  build       nodes and elements as arrays; every boundary node, quad and line is classified onto its CAD vertex,
              edge or face by construction (source vertex -> linking edge, source edge -> wall face, source face ->
              target face), then every boundary node is measured against the CAD entity it was put on
  write       one MSH file merged into the gmsh model, as instanced meshing writes its copies; everything after that
              (quality, sets, surfaces, deck, .msh, viewer buffers) reads the model as before
  guard       quadratic hexes that would be invalid with curved edges are straightened and counted

Sizes: the global maximum size, body sizing, face and edge sizing on the source and target ends, and on walls and
linking edges for the layers (an edge-division control on a linking edge sets the layer count exactly). What a sweep
cannot honour (refinement regions, inflation, vertex sizing, proximity) is reported per control, never dropped
silently.

gmsh is imported inside the functions.
"""
from __future__ import annotations

import math
import os
import tempfile
import time
from typing import Any, Callable

import numpy as np

from . import quad_source

MATCH_RTOL = 1e-7        # a target vertex / edge is the moved source vertex / edge: fraction of the model diagonal
NODE_RTOL = 1e-7         # a swept boundary node is on its CAD entity: above this the body is not swept
MAX_LAYER_GROWTH = 4      # the most the layer count is multiplied by to keep the shortest source edge inside MAX_ASPECT
MAX_ASPECT = 8.0         # layer height over source element size, and the reverse: sizes are limited to stay inside
HEX20_MIN_DETJ = 0.0     # a quadratic hex is valid when det J > 0 at all 27 lattice points
NODES_PER_HEX = {1: 1.0, 2: 4.0}   # swept meshes: one corner node, and three mid-side nodes, per hex (large meshes)

SWEPT_CLASSES = ("one_to_one", "stacked", "revolve")   # the sweep classes that are meshed with hexahedra

REASON_TEXT = {
    "not_analysed": "Its sweep class was not analysed",
    "class_none": "The sweep analysis found no sweep direction",
    "format_iges": "IGES geometry is meshed with tetrahedra: swept hexahedra need STEP or BREP geometry",
    "format_mesh": "A body from a mesh file has no CAD faces to sweep between",
    "instanced": "Swept hexahedra are not available yet for assemblies meshed by instances",
    "shared": "It shares a face, edge or vertex with another body: swept hexahedra are not available yet for bodies that are joined to others",
    "virtual_topology": "A virtual face or edge is set on it",
    "source_not_plane": "Its source face is not a plane across the sweep direction",
    "ends_differ": "Its two end faces are divided differently, so the source mesh cannot be carried onto the target face",
    "wall_split": "A wall is divided across the sweep direction",
    "wall_imprint": "A wall carries an edge that neither bounds an end face nor runs along the sweep",
    "no_source": "No quad mesh of its source face clears the quality bar",
    "off_cad": "The swept nodes do not lie on its CAD faces",
    "invalid": "The swept mesh has inverted elements",
}

STRAIGHTENED_WARNING = ("{n:,} swept quadratic {what} would be invalid with curved mid-side nodes and use straight edges "
                        "instead ({pct:.2g}% of {total:,} swept); all other elements follow the curved geometry.")

SERENDIPITY_WARNING = ("Swept hexahedra are 20-node (serendipity) elements: the 27-node setting does not act on swept bodies.")

# what the worker remembers between the attempts of one job (the model is read again for a retry and is the same)
CACHE: dict[str, Any] = {}


class Refused(Exception):
    """The mesher's verdict on one body: it is not swept, and why."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(code)
        self.code = code
        self.detail = detail

    def text(self) -> str:
        detail = self.detail.strip().rstrip(".")
        return REASON_TEXT.get(self.code, self.code) + (f": {detail[0].lower()}{detail[1:]}" if detail else "") + "."


# ----------------------------------------------------------------------------------------------
# analysis: the sweep classes of the model in gmsh
# ----------------------------------------------------------------------------------------------
def start_helper(source_path: str) -> Any:
    """The child that loads the OCP kernel while the geometry is read. Call it before gmsh is initialised."""
    from . import sweep_report
    from .geometry_io import CAD_FORMATS, detect_format

    if "entries" in CACHE or detect_format(source_path) not in CAD_FORMATS:
        return None
    try:
        return sweep_report.Helper()
    except Exception:
        return None


def analyse(notes: dict[str, Any], diag: float, helper: Any = None, log: Callable[..., None] | None = None) -> dict[int, dict[str, Any]]:
    """{body tag: sweep entry} for the bodies now in the gmsh model (the entries of the topology report)."""
    import gmsh

    from . import sweep_report
    from .geometry_worker import _center, _mass

    if "entries" in CACHE:
        if helper is not None:
            helper.cancel()
        return CACHE["entries"]
    t0 = time.time()
    bodies, face_tags, edge_tags = [], set(), set()
    for _, t in gmsh.model.getEntities(3):
        fs = sorted({abs(int(x[1])) for x in gmsh.model.getBoundary([(3, t)], combined=False, oriented=False, recursive=False)})
        es = sorted({abs(int(x[1])) for x in gmsh.model.getBoundary([(2, f) for f in fs], combined=False, oriented=False, recursive=False)})
        bodies.append({"tag": int(t), "volume": _mass(3, t), "centroid": _center(3, t), "face_tags": fs, "edge_tags": es})
        face_tags.update(fs)
        edge_tags.update(es)
    rows = {"bodies": bodies,
            "faces": [{"tag": f, "area": _mass(2, f), "centroid": _center(2, f)} for f in sorted(face_tags)],
            "edges": [{"tag": e, "length": _mass(1, e), "centroid": _center(1, e)} for e in sorted(edge_tags)]}
    try:
        summary = sweep_report.GmshModelJob(rows, diag, notes, None, helper, sections=True).finish()
    except Exception as e:   # never fails the job: the bodies then keep tetrahedra, with the reason
        for b in bodies:
            b["sweep"] = sweep_report.not_analysed("error", f"{type(e).__name__}: {e}")
        summary = {"status": "not_analysed"}
    entries = {b["tag"]: b.get("sweep") or sweep_report.not_analysed("body_not_found") for b in bodies}
    CACHE["entries"] = entries
    CACHE["analysis_seconds"] = round(time.time() - t0, 3)
    if log:
        classes = summary.get("classes") or {}
        log(f"Sweep analysis: {', '.join(f'{n} {c}' for c, n in classes.items() if n) or 'no body analysed'} ({CACHE['analysis_seconds']:.2f} s)")
    return entries


# ----------------------------------------------------------------------------------------------
# the mesher's own verdict: can this body's source be carried to its target entity by entity
# ----------------------------------------------------------------------------------------------
class Topology:
    """How the entities of a one-to-one body correspond along the sweep (all tags are the gmsh model's)."""

    body: int
    axis: np.ndarray               # unit, from the source end to the target end
    length: float
    source_faces: list[int]
    target_faces: list[int]
    side_faces: list[int]
    top_face: dict[int, int]       # source face -> target face
    top_edge: dict[int, int]       # source edge -> target edge
    top_vertex: dict[int, int]     # source vertex -> target vertex
    side_of_edge: dict[int, int]   # source edge -> the wall it sweeps, 0 for an edge between two source faces
    link_of_vertex: dict[int, tuple[int, int]]   # source vertex -> (1, linking edge) | (2, wall) | (3, body)
    linking_edges: list[int]


def _faces_of(body: int) -> list[int]:
    import gmsh

    return sorted({abs(int(t)) for _, t in gmsh.model.getBoundary([(3, body)], combined=False, oriented=False, recursive=False)})


def _edges_of(face: int) -> list[int]:
    import gmsh

    return sorted({abs(int(t)) for _, t in gmsh.model.getBoundary([(2, face)], combined=False, oriented=False, recursive=False)})


def _vertices_of(edge: int) -> list[int]:
    import gmsh

    return [int(v) for v in gmsh.model.getAdjacencies(1, edge)[1]]


def _edge_mid(edge: int) -> np.ndarray:
    import gmsh

    lo, hi = gmsh.model.getParametrizationBounds(1, edge)
    return np.asarray(gmsh.model.getValue(1, edge, [0.5 * (float(lo[0]) + float(hi[0]))]), dtype=float)


def joined(body: int) -> bool:
    """Whether the body shares a face, an edge or a vertex with another body."""
    import gmsh

    faces = _faces_of(body)
    mine = set(faces)
    for f in faces:
        if len(gmsh.model.getAdjacencies(2, f)[0]) > 1:
            return True
    edges = sorted({e for f in faces for e in _edges_of(f)})
    for e in edges:
        if not {int(f) for f in gmsh.model.getAdjacencies(1, e)[0]} <= mine:
            return True
    mine_e = set(edges)
    for v in sorted({v for e in edges for v in _vertices_of(e)}):
        if not {int(e) for e in gmsh.model.getAdjacencies(0, v)[0]} <= mine_e:
            return True
    return False


def topology(body: int, entry: dict[str, Any], diag: float) -> Topology:
    """The correspondence of a one_to_one body's entities along its sweep, or Refused with the reason."""
    import gmsh

    t = Topology()
    t.body = int(body)
    t.axis = np.asarray(entry["axis"], dtype=float)
    t.axis /= np.linalg.norm(t.axis)
    t.length = float(entry["length"])
    t.source_faces = sorted(int(f) for f in entry["source_faces"])
    t.target_faces = sorted(int(f) for f in entry["target_faces"])
    if not entry.get("entities_listed", True) or not t.source_faces or not t.target_faces:
        raise Refused("not_analysed", "its end faces could not be matched to the model")
    faces = _faces_of(body)
    t.side_faces = [f for f in faces if f not in t.source_faces and f not in t.target_faces]
    if not set(t.source_faces) | set(t.target_faces) <= set(faces):
        raise Refused("not_analysed", "its end faces are not faces of this body")
    tol = MATCH_RTOL * diag
    for f in t.source_faces:
        if gmsh.model.getType(2, f) != "Plane":
            raise Refused("source_not_plane", f"face {f}")
    src_edges = sorted({e for f in t.source_faces for e in _edges_of(f)})
    tgt_edges = sorted({e for f in t.target_faces for e in _edges_of(f)})
    src_vertices = sorted({v for e in src_edges for v in _vertices_of(e)})
    tgt_vertices = sorted({v for e in tgt_edges for v in _vertices_of(e)})
    xyz = {v: np.asarray(gmsh.model.getValue(0, v, []), dtype=float) for v in set(src_vertices) | set(tgt_vertices)}
    # the sweep runs from the source end to the target end
    lift = t.length * t.axis
    if src_vertices and tgt_vertices:
        span = float((xyz[tgt_vertices[0]] - xyz[src_vertices[0]]) @ t.axis)
        if span < 0:
            lift = -lift
            t.axis = -t.axis
    if len(src_vertices) != len(tgt_vertices) or len(src_edges) != len(tgt_edges) or len(t.source_faces) != len(t.target_faces):
        raise Refused("ends_differ", f"{len(t.source_faces)} face(s), {len(src_edges)} edge(s) and {len(src_vertices)} vertices on one end, "
                                     f"{len(t.target_faces)}, {len(tgt_edges)} and {len(tgt_vertices)} on the other")
    t.top_vertex = {}
    left = set(tgt_vertices)
    for v in src_vertices:
        hit = [w for w in left if np.linalg.norm(xyz[w] - xyz[v] - lift) <= tol]
        if len(hit) != 1:
            raise Refused("ends_differ", f"vertex {v} has no partner on the target end")
        t.top_vertex[v] = hit[0]
        left.discard(hit[0])
    t.top_edge = {}
    left_e = set(tgt_edges)
    tgt_mid = {e: _edge_mid(e) for e in tgt_edges}
    for e in src_edges:
        want = sorted(t.top_vertex[v] for v in _vertices_of(e))
        m = _edge_mid(e) + lift
        hit = [w for w in left_e if sorted(_vertices_of(w)) == want and np.linalg.norm(tgt_mid[w] - m) <= tol]
        if len(hit) != 1:
            raise Refused("ends_differ", f"edge {e} has no partner on the target end")
        t.top_edge[e] = hit[0]
        left_e.discard(hit[0])
    t.top_face = {}
    left_f = set(t.target_faces)
    for f in t.source_faces:
        want_e = sorted(t.top_edge[e] for e in _edges_of(f))
        hit = [w for w in left_f if _edges_of(w) == want_e]
        if len(hit) != 1:
            raise Refused("ends_differ", f"face {f} has no partner on the target end")
        t.top_face[f] = hit[0]
        left_f.discard(hit[0])
    # walls: every source edge sweeps one wall (or the inside, between two source faces)
    src_set, tgt_set, side_set = set(t.source_faces), set(t.target_faces), set(t.side_faces)
    t.side_of_edge = {}
    for e in src_edges:
        up = {int(f) for f in gmsh.model.getAdjacencies(1, e)[0]}
        walls = sorted(up - src_set)
        if not walls:
            if len(up & src_set) != 2:
                raise Refused("wall_split", f"edge {e} bounds no wall")
            t.side_of_edge[e] = 0
            continue
        if len(walls) != 1 or walls[0] not in side_set:
            raise Refused("wall_split", f"edge {e} bounds {len(walls)} walls")
        if walls[0] not in {int(f) for f in gmsh.model.getAdjacencies(1, t.top_edge[e])[0]}:
            raise Refused("wall_split", f"the wall on edge {e} does not reach the target end")
        t.side_of_edge[e] = walls[0]
    # linking edges: a source vertex is carried along one edge to its partner, or inside a wall, or inside the body
    src_edge_set, tgt_edge_set = set(src_edges), set(tgt_edges)
    t.link_of_vertex = {}
    t.linking_edges = []
    for v in src_vertices:
        others = sorted({int(e) for e in gmsh.model.getAdjacencies(0, v)[0]} - src_edge_set)
        if not others:
            walls = sorted({t.side_of_edge[e] for e in src_edges if v in _vertices_of(e)} - {0})
            if len(walls) > 1:
                raise Refused("wall_split", f"vertex {v} lies between two walls with no edge along the sweep")
            t.link_of_vertex[v] = (2, walls[0]) if walls else (3, t.body)
            continue
        if len(others) != 1 or sorted(_vertices_of(others[0])) != sorted((v, t.top_vertex[v])):
            raise Refused("wall_split", f"the edge leaving vertex {v} does not reach the target end")
        k = others[0]
        if np.linalg.norm(_edge_mid(k) - xyz[v] - 0.5 * lift) > tol:
            raise Refused("wall_split", f"edge {k} is not straight along the sweep")
        t.link_of_vertex[v] = (1, k)
        t.linking_edges.append(k)
    # walls carry nothing else
    allowed = src_edge_set | tgt_edge_set | set(t.linking_edges)
    for f in t.side_faces:
        extra = [e for e in _edges_of(f) if e not in allowed]
        if extra:
            raise Refused("wall_imprint", f"edge {extra[0]} on face {f}")
    if set(t.top_face.values()) != tgt_set:
        raise Refused("ends_differ")
    return t


# ----------------------------------------------------------------------------------------------
# sizes: what of the settings acts on a swept body
# ----------------------------------------------------------------------------------------------
def body_sizes(settings: Any, topo: Topology, hmax: float, hmin: float) -> tuple[quad_source.Sizes, dict[str, Any], list[str]]:
    """(the source sizes, the layer rule {"h": size along the axis, "divisions": exact count or None}, one sentence
    per control that a sweep cannot honour on this body)."""
    from .sizing import curvature_angle

    gs = settings.global_settings
    h = float(hmax)
    face: dict[int, float] = {}
    edge: dict[int, float] = {}
    divisions: dict[int, int] = {}
    axis_h = [h]
    layer_div: list[int] = []
    notes: list[str] = []
    src_of_top_face = {v: k for k, v in topo.top_face.items()}
    src_of_top_edge = {v: k for k, v in topo.top_edge.items()}
    edges_of_wall: dict[int, list[int]] = {}
    for e, w in topo.side_of_edge.items():
        if w:
            edges_of_wall.setdefault(w, []).append(e)
    body_faces = set(topo.source_faces) | set(topo.target_faces) | set(topo.side_faces)
    body_edges = set(topo.side_of_edge) | set(src_of_top_edge) | set(topo.linking_edges)
    body_vertices = set(topo.top_vertex) | set(topo.top_vertex.values())
    for c in settings.sizing_controls:
        if not c.enabled or not c.entities:
            continue
        size = max(float(c.element_size), hmin * 0.1)
        for ent in c.entities:
            if c.kind == "body" and ent.dim == 3 and ent.tag == topo.body:
                h = min(h, size)
                axis_h.append(size)
            elif c.kind == "face" and ent.dim == 2 and ent.tag in body_faces:
                f = src_of_top_face.get(ent.tag, ent.tag)
                if f in topo.top_face:
                    face[f] = min(face.get(f, size), size)
                else:   # a wall: its layers and the source edge it grows from
                    axis_h.append(size)
                    for e in edges_of_wall.get(ent.tag, []):
                        edge[e] = min(edge.get(e, size), size)
            elif c.kind == "edge" and ent.dim == 1 and ent.tag in body_edges:
                e = src_of_top_edge.get(ent.tag, ent.tag)
                if e in topo.side_of_edge:
                    if c.num_divisions and c.num_divisions > 0:
                        divisions[e] = max(divisions.get(e, 0), int(c.num_divisions))
                    else:
                        edge[e] = min(edge.get(e, size), size)
                elif c.num_divisions and c.num_divisions > 0:
                    layer_div.append(int(c.num_divisions))
                else:
                    axis_h.append(size)
            elif c.kind == "vertex" and ent.dim == 0 and ent.tag in body_vertices:
                notes.append(f"Sizing '{c.name}' (vertex {ent.tag}) is not applied to swept body {topo.body}: a sweep has no size grading around a point.")
    if len(set(layer_div)) > 1:
        notes.append(f"Edge-division controls on the linking edges of swept body {topo.body} ask for different layer counts "
                     f"({', '.join(map(str, sorted(set(layer_div))))}): {max(layer_div)} layers are used.")
    notes += unsupported_notes(settings, topo.body, body_faces, hmax, hmin)
    per_turn = max(4, int(round(360.0 / curvature_angle(gs)))) if gs.capture_curvature else 0
    sizes = quad_source.Sizes(h, face, edge, divisions, per_turn)
    return sizes, {"h": min(axis_h), "divisions": max(layer_div) if layer_div else None}, notes


def unsupported_notes(settings: Any, body: int, body_faces: set[int], hmax: float, hmin: float) -> list[str]:
    """One sentence per refinement region, inflation control and proximity setting that reaches a swept body: a sweep
    cannot honour them, and says so."""
    import gmsh

    from .sizing import region_boxes

    notes: list[str] = []
    bb = gmsh.model.getBoundingBox(3, body)
    for r in region_boxes(settings, hmax, hmin):
        if all(bb[k] <= r["box"][k + 3] and bb[k + 3] >= r["box"][k] for k in range(3)):
            notes.append(f"Refinement region '{r['name']}' is not applied to swept body {body}: a swept mesh takes its sizes from "
                         "its source face and its layers.")
    for c in settings.inflation_controls:
        if c.enabled and any((e.dim == 3 and e.tag == body) or (e.dim == 2 and e.tag in body_faces) for e in c.entities):
            notes.append(f"Inflation '{c.name}' is not applied to swept body {body}: swept hexahedra carry no inflation layers.")
    if settings.global_settings.capture_proximity:
        notes.append(f"Proximity refinement is not applied to swept body {body}.")
    return notes


def layer_count(length: float, rule: dict[str, Any], source_size: float, source_min: float = 0.0) -> tuple[int, str | None]:
    """(layers, why the count differs from length / size, or None). source_size is the mean quad edge of the source and
    source_min its shortest: the layer height stays under MAX_ASPECT times the mean without limit, and under MAX_ASPECT
    times the shortest edge as far as MAX_LAYER_GROWTH times the layers allows (a source refined round a small hole must
    not multiply the whole body's element count without bound)."""
    if rule["divisions"]:
        return int(rule["divisions"]), None
    n = base = max(1, int(round(length / rule["h"])))
    if source_size > 0 and length / n > MAX_ASPECT * source_size:
        n = int(math.ceil(length / (MAX_ASPECT * source_size) - 1e-9))
    if source_min > 0 and length / n > MAX_ASPECT * source_min:
        n = min(int(math.ceil(length / (MAX_ASPECT * source_min) - 1e-9)), MAX_LAYER_GROWTH * n)
    return n, ("aspect" if n != base else None)


# ----------------------------------------------------------------------------------------------
# the swept mesh of one body, as arrays
# ----------------------------------------------------------------------------------------------
class Swept:
    """One body ready to build: its topology, its source and its layers. Counts are exact before build()."""

    def __init__(self, topo: Topology, source: quad_source.Source, layers: int, order: int):
        self.topo, self.source, self.layers, self.order = topo, source, int(layers), int(order)
        nc, nm = len(source.xyz), len(source.mid_xyz)
        self.elements = len(source.quads) * self.layers
        self.nodes = (self.layers + 1) * nc if order == 1 else (self.layers + 1) * (nc + nm) + self.layers * nc
        self.report: dict[str, Any] = {}

    # ---- node ids (0-based, local to the body) ----
    def _a(self, j: Any, i: Any) -> Any:      # corner node i at level j
        return np.asarray(j) * len(self.source.xyz) + np.asarray(i)

    def _b(self, j: Any, m: Any) -> Any:      # source mid node m at level j
        return (self.layers + 1) * len(self.source.xyz) + np.asarray(j) * len(self.source.mid_xyz) + np.asarray(m)

    def _c(self, j: Any, i: Any) -> Any:      # corner node i half way between levels j and j + 1
        return (self.layers + 1) * (len(self.source.xyz) + len(self.source.mid_xyz)) + np.asarray(j) * len(self.source.xyz) + np.asarray(i)

    def _lift(self, dim: np.ndarray, tag: np.ndarray, where: str) -> tuple[np.ndarray, np.ndarray]:
        """The CAD entity of source nodes (dim, tag) at the bottom, at the top, or between the ends."""
        t = self.topo
        if where == "bottom":
            return dim.astype(np.int64), tag.astype(np.int64)
        out_d, out_t = np.empty(len(dim), dtype=np.int64), np.empty(len(dim), dtype=np.int64)
        for d in (0, 1, 2):
            for g in np.unique(tag[dim == d]):
                sel = (dim == d) & (tag == g)
                if where == "top":
                    nd, nt = d, (t.top_vertex, t.top_edge, t.top_face)[d][int(g)]
                elif d == 0:
                    nd, nt = t.link_of_vertex[int(g)]
                elif d == 1:
                    w = t.side_of_edge[int(g)]
                    nd, nt = (2, w) if w else (3, t.body)
                else:
                    nd, nt = 3, t.body
                out_d[sel], out_t[sel] = nd, nt
        return out_d, out_t

    def build(self) -> None:
        """Nodes (xyz, dim, tag) and elements [(dim, tag, gmsh type, node ids (E, n))] of the body."""
        s, t, n, quad = self.source, self.topo, self.layers, self.order == 2
        nc = len(s.xyz)
        z = t.length * np.arange(n + 1) / n
        z[-1] = t.length
        parts_xyz, parts_dim, parts_tag = [], [], []

        def level_class(dim: np.ndarray, tag: np.ndarray, levels: int) -> tuple[np.ndarray, np.ndarray]:
            lo, mid, hi = self._lift(dim, tag, "bottom"), self._lift(dim, tag, "between"), self._lift(dim, tag, "top")
            d = np.concatenate([lo[0]] + [mid[0]] * (levels - 2) + [hi[0]])
            g = np.concatenate([lo[1]] + [mid[1]] * (levels - 2) + [hi[1]])
            return d, g

        parts_xyz.append((s.xyz[None, :, :] + z[:, None, None] * t.axis).reshape(-1, 3))
        d, g = level_class(s.node_dim, s.node_tag, n + 1)
        parts_dim.append(d)
        parts_tag.append(g)
        if quad:
            parts_xyz.append((s.mid_xyz[None, :, :] + z[:, None, None] * t.axis).reshape(-1, 3))
            d, g = level_class(s.mid_dim, s.mid_tag, n + 1)
            parts_dim.append(d)
            parts_tag.append(g)
            zh = 0.5 * (z[:-1] + z[1:])
            parts_xyz.append((s.xyz[None, :, :] + zh[:, None, None] * t.axis).reshape(-1, 3))
            d, g = self._lift(s.node_dim, s.node_tag, "between")
            parts_dim.append(np.tile(d, n))
            parts_tag.append(np.tile(g, n))
        self.xyz = np.concatenate(parts_xyz)
        self.node_dim = np.concatenate(parts_dim)
        self.node_tag = np.concatenate(parts_tag)
        assert len(self.xyz) == self.nodes

        el: list[tuple[int, int, int, np.ndarray]] = []
        J = np.arange(n)[:, None]
        q, qm = s.quads, s.quad_mids
        # hexahedra, gmsh node order (types 5 and 17)
        cols = [self._a(J, q[:, k]) for k in range(4)] + [self._a(J + 1, q[:, k]) for k in range(4)]
        if quad:
            cols += [self._b(J, qm[:, 0]), self._b(J, qm[:, 3]), self._c(J, q[:, 0]), self._b(J, qm[:, 1]), self._c(J, q[:, 1]),
                     self._b(J, qm[:, 2]), self._c(J, q[:, 2]), self._c(J, q[:, 3]),
                     self._b(J + 1, qm[:, 0]), self._b(J + 1, qm[:, 3]), self._b(J + 1, qm[:, 1]), self._b(J + 1, qm[:, 2])]
        self.hexes = np.stack([np.broadcast_to(c, (n, len(q))).reshape(-1) for c in cols], axis=1)
        el.append((3, t.body, 17 if quad else 5, self.hexes))
        # the two ends: the source faces seen from outside (against the sweep), the target faces along it
        for f in t.source_faces:
            sel = s.quad_face == f
            bottom = [self._a(0, q[sel][:, k]) for k in (0, 3, 2, 1)] + ([self._b(0, qm[sel][:, k]) for k in (3, 2, 1, 0)] if quad else [])
            top = [self._a(n, q[sel][:, k]) for k in (0, 1, 2, 3)] + ([self._b(n, qm[sel][:, k]) for k in (0, 1, 2, 3)] if quad else [])
            el.append((2, f, 16 if quad else 3, np.stack(bottom, axis=1)))
            el.append((2, t.top_face[f], 16 if quad else 3, np.stack(top, axis=1)))
        # edges of the two ends, and the walls: one quad per boundary line and layer, normal out of the body
        for e, wall in t.side_of_edge.items():
            sel = s.line_edge == e
            a, b, m = s.lines[sel][:, 0], s.lines[sel][:, 1], s.line_mid[sel]
            el.append((1, e, 8 if quad else 1, np.stack([self._a(0, a), self._a(0, b)] + ([self._b(0, m)] if quad else []), axis=1)))
            el.append((1, t.top_edge[e], 8 if quad else 1, np.stack([self._a(n, a), self._a(n, b)] + ([self._b(n, m)] if quad else []), axis=1)))
            if not wall:   # an edge between two source faces sweeps the inside of the body
                continue
            cols = [self._a(J, a), self._a(J, b), self._a(J + 1, b), self._a(J + 1, a)]
            if quad:
                cols += [self._b(J, m), self._c(J, b), self._b(J + 1, m), self._c(J, a)]
            el.append((2, wall, 16 if quad else 3, np.stack([np.broadcast_to(c, (n, len(a))).reshape(-1) for c in cols], axis=1)))
        # vertices and linking edges
        for v, (ld, lt) in t.link_of_vertex.items():
            i = int(np.nonzero((s.node_dim == 0) & (s.node_tag == v))[0][0])
            el.append((0, v, 15, np.array([[self._a(0, i)]], dtype=np.int64)))
            el.append((0, t.top_vertex[v], 15, np.array([[self._a(n, i)]], dtype=np.int64)))
            if ld == 1:
                j = np.arange(n)
                cols = [self._a(j, i), self._a(j + 1, i)] + ([self._c(j, i)] if quad else [])
                el.append((1, lt, 8 if quad else 1, np.stack(cols, axis=1)))
        self.elements_by_entity = el

    # ---- checks ----
    def cad_deviation(self) -> float:
        """Largest distance of a boundary node from the CAD vertex, edge or face it is classified on."""
        import gmsh

        worst = 0.0
        key = self.node_dim * (int(self.node_tag.max()) + 1) + self.node_tag
        for k in np.unique(key[self.node_dim < 3]):
            sel = np.nonzero(key == k)[0]
            d, g = int(self.node_dim[sel[0]]), int(self.node_tag[sel[0]])
            p = self.xyz[sel]
            if d == 0:
                dist = np.linalg.norm(p - np.asarray(gmsh.model.getValue(0, g, []), dtype=float), axis=1)
            else:
                close = np.asarray(gmsh.model.getClosestPoint(d, g, p.ravel().tolist())[0], dtype=float).reshape(-1, 3)
                dist = np.linalg.norm(close - p, axis=1)
            worst = max(worst, float(dist.max()))
        return worst

    def volume(self) -> float:
        return float(hex_volumes(self.xyz, self.hexes).sum())

    def corner_jacobian(self) -> np.ndarray:
        from .quality import hex_corner_scaled_jacobian

        return hex_corner_scaled_jacobian(self.hexes[:, :8], self.xyz)


_GAUSS3 = np.polynomial.legendre.leggauss(3)
_XI20 = np.array([[-1, -1, -1], [1, -1, -1], [1, 1, -1], [-1, 1, -1], [-1, -1, 1], [1, -1, 1], [1, 1, 1], [-1, 1, 1],
                  [0, -1, -1], [-1, 0, -1], [-1, -1, 0], [1, 0, -1], [1, -1, 0], [0, 1, -1], [1, 1, 0], [-1, 1, 0],
                  [0, -1, 1], [-1, 0, 1], [1, 0, 1], [0, 1, 1]], dtype=float)   # gmsh hex20 node order


def _dn20(x: float, y: float, z: float) -> np.ndarray:
    """Derivatives (20, 3) of the serendipity shape functions at (x, y, z), gmsh node order."""
    d = np.zeros((20, 3))
    for i, (a, b, c) in enumerate(_XI20):
        if i < 8:
            f = (1 + a * x) * (1 + b * y) * (1 + c * z)
            g = a * x + b * y + c * z - 2
            d[i] = [0.125 * (a * (1 + b * y) * (1 + c * z) * g + f * a), 0.125 * (b * (1 + a * x) * (1 + c * z) * g + f * b),
                    0.125 * (c * (1 + a * x) * (1 + b * y) * g + f * c)]
        elif a == 0:
            d[i] = [-0.5 * x * (1 + b * y) * (1 + c * z), 0.25 * (1 - x * x) * b * (1 + c * z), 0.25 * (1 - x * x) * (1 + b * y) * c]
        elif b == 0:
            d[i] = [0.25 * a * (1 - y * y) * (1 + c * z), -0.5 * y * (1 + a * x) * (1 + c * z), 0.25 * (1 + a * x) * (1 - y * y) * c]
        else:
            d[i] = [0.25 * a * (1 + b * y) * (1 - z * z), 0.25 * (1 + a * x) * b * (1 - z * z), -0.5 * z * (1 + a * x) * (1 + b * y)]
    return d


def _dn8(x: float, y: float, z: float) -> np.ndarray:
    d = np.zeros((8, 3))
    for i, (a, b, c) in enumerate(_XI20[:8]):
        d[i] = [0.125 * a * (1 + b * y) * (1 + c * z), 0.125 * b * (1 + a * x) * (1 + c * z), 0.125 * c * (1 + a * x) * (1 + b * y)]
    return d


def hex_volumes(xyz: np.ndarray, hexes: np.ndarray) -> np.ndarray:
    """Volume of every hex (gmsh node order, 8 or 20 nodes) by 3 x 3 x 3 Gauss integration of det J: exact for
    trilinear hexes and for the quadratic hexes a sweep makes."""
    dn = _dn20 if hexes.shape[1] == 20 else _dn8
    X = xyz[hexes]
    g, w = _GAUSS3
    vol = np.zeros(len(hexes))
    for i, x in enumerate(g):
        for j, y in enumerate(g):
            for k, zz in enumerate(g):
                vol += w[i] * w[j] * w[k] * np.linalg.det(np.einsum("na,enb->eab", dn(x, y, zz), X))
    return vol


def hex20_min_detj(xyz: np.ndarray, hexes: np.ndarray) -> np.ndarray:
    """Smallest det J over the 27 points of a 3 x 3 x 3 lattice (corners, mid-edges, face centres, centre) of each
    quadratic hex, divided by the element's mean det J. <= 0: the element is invalid."""
    X = xyz[hexes]
    out = np.full(len(hexes), np.inf)
    for x in (-1.0, 0.0, 1.0):
        for y in (-1.0, 0.0, 1.0):
            for z in (-1.0, 0.0, 1.0):
                out = np.minimum(out, np.linalg.det(np.einsum("na,enb->eab", _dn20(x, y, z), X)))
    mean = hex_volumes(xyz, hexes) / 8.0
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(mean > 0, out / mean, -1.0)


# ----------------------------------------------------------------------------------------------
# the plan of one job
# ----------------------------------------------------------------------------------------------
class Plan:
    """Which bodies of the job are swept, with their meshes, and why the others are not."""

    def __init__(self, order: int):
        self.order = int(order)
        self.rows: dict[int, dict[str, Any]] = {}     # every body -> its report row
        self.swept: dict[int, Swept] = {}
        self.hidden: set[int] = set()                 # volumes gmsh must not mesh (the swept bodies)
        self.warnings: list[str] = []
        self.seconds: dict[str, float] = {}
        self.written = False

    # the per-part cap and instancing ask these of an "instances" object
    def counts(self) -> dict[int, int]:
        return {}

    def elements(self) -> int:
        return sum(s.elements for s in self.swept.values())

    def nodes(self) -> int:
        return sum(s.nodes for s in self.swept.values())

    def refuse(self, body: int, code: str, text: str, **extra: Any) -> None:
        self.rows[int(body)] = {"tag": int(body), "method": "tet", "hex_fraction": 0.0, "reason": {"code": code, "text": text}, **extra}

    def fallback_warnings(self, labels: dict[int, str]) -> list[str]:
        """No silent fallback (decision D2): one line per reason for the bodies of a hex job that get tetrahedra."""
        groups: dict[str, list[int]] = {}
        for b in sorted(self.rows):
            if self.rows[b]["method"] != "sweep":
                groups.setdefault(self.rows[b]["reason"]["code"], []).append(b)
        out = []
        for code, bodies in groups.items():
            names = [labels.get(b, f"Body {b}") for b in bodies]
            if len(bodies) == 1:
                out.append(f"{names[0]} is meshed with tetrahedra, not swept hexahedra. {self.rows[bodies[0]]['reason']['text']}")
            else:
                shown = ", ".join(names[:5]) + (f" and {len(names) - 5} more" if len(names) > 5 else "")
                out.append(f"{len(bodies)} bodies are meshed with tetrahedra, not swept hexahedra ({shown}). "
                           f"{REASON_TEXT.get(code, code)}. The reason for each body is in the per-body table.")
        return out

    def hide(self) -> None:
        import gmsh

        self.hidden = set(self.swept)
        if self.hidden:
            gmsh.model.setVisibility([(3, b) for b in sorted(self.hidden)], 0, recursive=True)
            gmsh.option.setNumber("Mesh.MeshOnlyVisible", 1)

    def summary(self) -> dict[str, Any]:
        """The `hex` block of the mesh summary."""
        swept = [r for r in self.rows.values() if r["method"] == "sweep"]
        el = sum(r.get("elements", 0) for r in swept)
        return {"method": "auto", "bodies": len(self.rows), "swept_bodies": len(swept), "tet_bodies": len(self.rows) - len(swept),
                "swept_elements": int(el), "swept_nodes": int(sum(r.get("nodes", 0) for r in swept)),
                "seconds": {k: round(v, 3) for k, v in self.seconds.items()}}


def decide(entries: dict[int, dict[str, Any]], notes: dict[str, Any], settings: Any, diag: float, instanced: bool,
           order: int) -> tuple[Plan, list[Topology]]:
    """The plan with a row for every body that is not swept, and the topologies of the bodies that may be."""
    import gmsh

    plan = Plan(order)
    fmt = str(notes.get("format") or "")
    vt_faces = {int(t) for vt in settings.virtual_topology if vt.dim == 2 for t in vt.tags}
    vt_edges = {int(t) for vt in settings.virtual_topology if vt.dim == 1 for t in vt.tags}
    cands: list[Topology] = []
    for _, body in gmsh.model.getEntities(3):
        entry = entries.get(int(body))
        base = {"class": (entry or {}).get("class"), "sweep_summary": (entry or {}).get("summary")}
        try:
            if notes.get("source_kind") != "cad":
                raise Refused("format_mesh")
            if fmt in (".iges", ".igs"):
                raise Refused("format_iges")
            if instanced:
                raise Refused("instanced")
            if entry is None or not entry.get("analysed"):
                raise Refused("not_analysed", str(((entry or {}).get("reason") or {}).get("text") or "").rstrip("."))
            if entry["class"] not in SWEPT_CLASSES:
                why = str((entry.get("reason") or {}).get("text") or "").rstrip(".")
                raise Refused("class_" + entry["class"], why if entry["class"] == "none" else "")
            faces = _faces_of(int(body))
            if vt_faces & set(faces) or vt_edges & {e for f in faces for e in _edges_of(f)}:
                raise Refused("virtual_topology")
            if joined(int(body)):
                raise Refused("shared")
            if entry["class"] == "one_to_one":
                cands.append(topology(int(body), entry, diag))
            else:   # stacked and revolve bodies are swept from their kernel section (worker/hex_stacked.py)
                from . import hex_stacked

                cands.append(hex_stacked.Candidate(int(body), entry, diag))
        except Refused as r:
            plan.refuse(int(body), r.code, r.text(), **base)
    return plan, cands


def over_cap(sw: "Swept", cap_tets: int | None) -> bool:
    from . import part_cap

    return bool(cap_tets) and (sw.elements > cap_tets or sw.nodes > part_cap.node_cap(int(cap_tets), sw.order, "tetrahedral"))


def mesh_sources(plan: Plan, cands: list[Topology], settings: Any, inp: dict[str, Any], diag: float, hmax: float, hmin: float,
                 deterministic: bool, log: Callable[..., None], scratch: str | None = None, build: bool = True,
                 cap_tets: int | None = None) -> None:
    """Run the source ladder for every candidate: plan.swept gets the bodies with a source, plan.rows a row for all.
    build: also build each body's mesh and check it against the CAD (a mesh job; an estimate only counts). A body over
    the per-part cap (cap_tets) is not built: the job stops on it."""
    import gmsh

    t0 = time.time()
    child_settings = quad_source.sweep_settings(settings)
    for topo in cands:
        if not isinstance(topo, Topology):
            from . import hex_stacked

            hex_stacked.mesh_source(plan, topo, settings, diag, hmax, hmin, deterministic, log, scratch, build, cap_tets)
            continue
        sizes, rule, notes = body_sizes(settings, topo, hmax, hmin)
        # thin bodies: the source is not coarser than MAX_ASPECT layer heights
        n0, _ = layer_count(topo.length, rule, 0.0)
        limited = None
        if sizes.h > MAX_ASPECT * topo.length / n0:
            sizes.h = MAX_ASPECT * topo.length / n0
            limited = "source size limited to keep the element aspect ratio under " + f"{MAX_ASPECT:g}"

        def child(rung: str, topo: Topology = topo) -> dict[str, Any]:
            budget = quad_source.alg11_budget() if rung == "quasi_structured" else quad_source.FULL_QUAD_BUDGET_S
            return quad_source.run_child(quad_source.child_request(inp, child_settings, diag, topo.source_faces, rung), budget, scratch)

        src, tried = quad_source.build((topo.source_faces, topo.axis, diag), sizes, child, deterministic, None)
        base = {"tag": topo.body, "class": "one_to_one", "axis": [float(x) for x in topo.axis], "length": topo.length,
                "source_faces": list(topo.source_faces), "target_faces": list(topo.target_faces), "rungs": tried}
        for row in tried:
            if row.get("timeout"):
                plan.warnings.append(f"Body {topo.body}: {quad_source.RUNG_WORDS[row['rung']]} gave no source mesh within its time budget; "
                                     "the next method was used.")
        if src is None:
            best = [f"{quad_source.RUNG_WORDS.get(r['rung'], r['rung'])}: {r.get('why', r['status'])}" for r in tried
                    if r["status"] in ("below_bar", "failed")]
            r = Refused("no_source", "; ".join(best)[:400])
            plan.refuse(topo.body, r.code, r.text(), **base)
            continue
        layers, why = layer_count(topo.length, rule, src.mean_size(), src.min_edge())
        sw = Swept(topo, src, layers, plan.order)
        notes += [f"Body {topo.body}: {n}." for n in src.notes]
        # what was asked of the source edges and what they got
        got = src.edge_counts()
        for e, want in sizes.divisions.items():
            if got.get(e) != want:
                notes.append(f"Body {topo.body}: edge {e} has {got.get(e)} divisions, not the {want} asked for "
                             f"(the {quad_source.RUNG_WORDS[src.rung]} source needs it).")
        sw.report = {**base, "method": "sweep", "hex_fraction": 1.0, "layers": layers, "source_rung": src.rung,
                     "source_quads": int(len(src.quads)), "source_scaled_jacobian": {"min": round(src.sj_min, 4), "median": round(src.sj_median, 4)},
                     "elements": sw.elements, "nodes": sw.nodes, "size_limits": [x for x in (limited, "layer height limited to keep the element aspect ratio under "
                                                                                              f"{MAX_ASPECT:g}" if why else None) if x],
                     "controls_not_applied": notes}
        if build and not over_cap(sw, cap_tets):
            # built now, while the body can still fall back to tetrahedra: every boundary node is measured against
            # the CAD entity it was classified on
            sw.build()
            dev = sw.cad_deviation()
            sw.report["cad_deviation"] = dev
            sw.report["cad_deviation_relative"] = dev / diag
            if dev > NODE_RTOL * diag:
                r = Refused("off_cad", f"up to {dev:.3g} away")
                plan.refuse(topo.body, r.code, r.text(), **base)
                continue
            vol = sw.volume()
            cad = float(gmsh.model.occ.getMass(3, topo.body))
            sw.report["volume"] = vol
            sw.report["volume_error"] = (vol - cad) / cad if cad > 0 else None
            if (sw.corner_jacobian() <= 0).any():
                r = Refused("invalid")
                plan.refuse(topo.body, r.code, r.text(), **base)
                continue
        plan.swept[topo.body] = sw
        plan.rows[topo.body] = sw.report
        plan.warnings += notes
        log(f"Sweep: body {topo.body} along {_axis_words(topo.axis)}, {quad_source.RUNG_WORDS[src.rung]} source of {len(src.quads):,} quads "
            f"(corner scaled Jacobian min {src.sj_min:.3f}, median {src.sj_median:.3f}) x {layers} layers = {sw.elements:,} hexahedra")
    for body, row in plan.rows.items():
        if row["method"] != "sweep":
            log(f"Sweep: body {body} keeps tetrahedra. {row['reason']['text']}")
    plan.seconds["sources"] = time.time() - t0


def _axis_words(axis: np.ndarray) -> str:
    from .sweep_report import direction_words

    return direction_words([abs(float(x)) if abs(abs(float(x)) - 1.0) < 1e-6 else float(x) for x in axis])


def cap_rows(plan: Plan, cap_tets: int, hmax: float, hmin: float, names: dict[int, str] | None = None) -> list[dict[str, Any]]:
    """Rows (worker/part_cap.message) for the swept bodies over the per-part cap: at most cap_tets hexahedra, and the
    nodes a tet mesh of cap_tets elements of this order would have."""
    from . import part_cap

    cap = int(cap_tets)
    ncap = part_cap.node_cap(cap, plan.order, "tetrahedral")
    rows = []
    for body, sw in plan.swept.items():
        if sw.elements <= cap and sw.nodes <= ncap:
            continue
        f = max(part_cap.fit_factor(sw.elements, cap), part_cap.fit_factor(sw.nodes, ncap))
        rows.append({"body": int(body), "name": (names or {}).get(int(body)), "elements": int(sw.elements), "nodes": int(sw.nodes),
                     "cap": cap, "node_cap": ncap, "hex": True, "swept": True, "factor": f, "max_size": hmax * f, "min_size": hmin * f})
    rows.sort(key=lambda r: -r["elements"])
    return rows


def write(plan: Plan, diag: float, log: Callable[..., None], warnings: list[str], scratch: str | None = None) -> None:
    """Merge the swept bodies (built and checked by mesh_sources) into the gmsh model as one MSH file, then run the
    Jacobian guard on quadratic hexes."""
    import gmsh

    from . import high_order, instancing

    t0 = time.time()
    if not plan.swept:
        return
    stale = []
    for body in plan.swept:
        faces = _faces_of(body)
        edges = sorted({e for f in faces for e in _edges_of(f)})
        stale += [(3, body)] + [(2, f) for f in faces] + [(1, e) for e in edges] + [(0, v) for v in sorted({v for e in edges for v in _vertices_of(e)})]
    t1 = time.time()
    # gmsh gives every model vertex a node even when hidden: empty the swept bodies before their mesh is written
    gmsh.model.mesh.clear(sorted(set(stale), reverse=True))
    first_node = next_node = int(gmsh.model.mesh.getMaxNodeTag()) + 1
    first_elem = next_elem = int(gmsh.model.mesh.getMaxElementTag()) + 1
    node_blocks: list[bytes] = []
    elem_blocks: list[bytes] = []
    n_nodes = n_elems = 0
    for body in sorted(plan.swept):
        sw = plan.swept[body]
        key = sw.node_dim * (int(sw.node_tag.max()) + 1) + sw.node_tag
        order = np.argsort(key, kind="stable")
        bounds = np.nonzero(np.diff(key[order]))[0] + 1
        for sel in np.split(order, bounds):
            node_blocks.append(instancing._msh_block((int(sw.node_dim[sel[0]]), int(sw.node_tag[sel[0]]), 0), len(sel),
                                                     (sel + next_node).astype(np.uint64), np.ascontiguousarray(sw.xyz[sel])))
        for dim, tag, et, conn in sw.elements_by_entity:
            if not len(conn):
                continue
            rows = np.empty((len(conn), conn.shape[1] + 1), dtype=np.uint64)
            rows[:, 0] = np.arange(next_elem, next_elem + len(conn), dtype=np.uint64)
            rows[:, 1:] = conn + next_node
            elem_blocks.append(instancing._msh_block((dim, tag, et), len(conn), rows))
            next_elem += len(conn)
            n_elems += len(conn)
        sw.first_node = next_node
        next_node += sw.nodes
        n_nodes += sw.nodes
    fd, path = tempfile.mkstemp(suffix=".msh", prefix="mesh0_sweep_", dir=scratch)
    os.close(fd)
    try:
        instancing.merge_msh(path, node_blocks, elem_blocks, n_nodes, n_elems, first_node, first_elem, "Swept meshing")
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    instancing.show_all()
    plan.hidden = set()
    plan.written = True
    plan.seconds["write"] = time.time() - t1
    if plan.order == 2:
        # the Jacobian guard: quadratic hexes that are invalid with curved edges get straight ones, and are counted
        t2 = time.time()
        total = 0
        for body in sorted(plan.swept):
            res = high_order.straighten_invalid(3, None, volumes=[body])
            plan.swept[body].report["straightened"] = int(res["straightened"])
            plan.swept[body].report["invalid_left"] = int(res["invalid_left"])
            total += int(res["straightened"])
        if total:
            warnings.append(STRAIGHTENED_WARNING.format(n=total, what="hexahedron" if total == 1 else "hexahedra",
                                                        pct=100.0 * total / max(plan.elements(), 1), total=plan.elements()))
        plan.seconds["guard"] = time.time() - t2
    log(f"Swept meshing: {len(plan.swept):,} bod{'y' if len(plan.swept) == 1 else 'ies'}, {plan.elements():,} hexahedra, {plan.nodes():,} nodes "
        f"written into the model ({time.time() - t0:.2f} s)")
