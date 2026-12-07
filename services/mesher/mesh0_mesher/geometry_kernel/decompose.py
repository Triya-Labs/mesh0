"""MultiZone-lite (Wave B PR-B4): cut a body that has no sweep direction into blocks that each have one. New plain
data, KERNEL_API 3 (the sweep entry of a body can be of class "blocks"). Imports OCP: worker processes only.

  cut_planes(solid)   the cut candidates: at every straight concave edge between two flat faces, the two planes that
                      continue those faces into the body.
  decompose(solid)    the search: a piece without a sweep direction is cut by the candidate plane after which the
                      fewest pieces are left without one (then the fewest pieces, then the smallest cut), piece by
                      piece, to a depth limit and inside a time budget. The pieces are then fused into one partition
                      with shared faces (a general fuse: a block face that is part of its neighbour's face is
                      imprinted there), and every block gets its sweep report, the plane section its sweep starts
                      from (arrangement.stacked) and the place of each of its faces, edges and vertices on the body
                      it was cut from.

Scope ("lite"): plane cuts at straight concave edges only, and blocks that are prisms or stacks of prisms: a body
with a face that is neither a plane, a cylinder nor an extrusion (a cone, a sphere, a torus, a free-form face) is not
searched, because a plane cut leaves that face on some block. That answer costs nothing, which matters on imports
with hundreds of such bodies or one large free-form body. A round boss on a wall, a nozzle on a vessel or a fillet
in the corner has no such edge, or pieces that still have no sweep direction: the body then keeps its class "none"
and the answer says which piece is in the way and why.

A block's sweep axis is chosen among all the axes the analyser finds for it (sweep.sweeps): the first along which
every vertex of the block lies at a cap level, so that what a neighbour imprints on the block lies on its caps and
not across a wall.

Nothing is trusted from IsDone(): the partition is judged by its result (the volumes add up, every block is a valid
solid, every block face is found on the body or shared with another block).
"""
from __future__ import annotations

import math
import time
from typing import Any

import numpy as np

from . import _ocp as K
from . import arrangement, shapes, sweep
from .sweep import LENGTH_TOL

MAX_DEPTH = 3            # cuts in a row on one piece
MAX_BLOCKS = 16          # more blocks than this is not a "lite" partition
MAX_CANDIDATES = 16      # cut planes tried on one piece, the ones through the longest concave edges first
BUDGET_S = 5.0           # the search of one body
VOLUME_RTOL = 1e-9       # the blocks add up to the body
PARALLEL_TOL = 1e-9

BLOCK_FACES = ("GeomAbs_Plane", "GeomAbs_Cylinder", "GeomAbs_SurfaceOfExtrusion")   # what a face of a prism can be

REASONS = {
    "no_cut": "it has no straight concave edge between flat faces to cut at",
    "face_type": "it has a face that no block could be swept along or end on",
    "piece_not_sweepable": "after the cuts found, a piece still has no sweep direction",
    "depth": "it needs more cuts in a row than the limit",
    "too_many_blocks": "the cuts found give more blocks than the limit",
    "budget": "the time budget of the cut search ran out",
    "partition_failed": "the blocks could not be joined into one partition with shared faces",
    "block_axis": "a block has no sweep direction along which its neighbours touch it on its ends only",
    "section": "the plane section of a block could not be built",
}


class DecomposeError(ValueError):
    def __init__(self, code: str, detail: str = ""):
        super().__init__(code)
        self.code, self.detail = code, detail


def _xyz(p: Any) -> np.ndarray:
    return np.array([p.X(), p.Y(), p.Z()], dtype=float)


def _volume(shape: Any) -> float:
    return float(shapes.mass_properties(shape, 3)["mass"])


def _plane(face: Any) -> tuple[np.ndarray, np.ndarray] | None:
    """(a point, the outward normal) of a flat face, or None."""
    s = K.BRepAdaptor_Surface(face)
    if K.enum_name(s.GetType()) != "GeomAbs_Plane":
        return None
    pln = s.Plane()
    n = _xyz(pln.Axis().Direction()) * (1.0 if pln.Direct() else -1.0)
    if face.Orientation() == K.TopAbs_REVERSED:
        n = -n
    return _xyz(pln.Location()), n


def concave_edges(solid: Any, diag: float) -> list[dict[str, Any]]:
    """The straight edges of the solid at which two flat faces meet with the material on the reflex side:
    [{"edge": local number, "mid", "length", "planes": [(point, normal) of each of its two faces]}].

    Read from the topology alone (no point is classified against the solid, which is slow on a body with free-form
    faces): seen from outside, a face lies to the left of its boundary, so n x t points from an edge into its face
    (n: the outward normal, t: the edge's direction in that face). The edge is concave when that direction of one
    face points out of the other face."""
    index = K.shape_map()
    for e in shapes.subshapes(solid, "edge"):
        index.Add(e)
    sides: dict[int, list[tuple[np.ndarray, np.ndarray, np.ndarray]]] = {}     # edge: (point, outward normal, into the face)
    curved: set[int] = set()
    fx = K.TopExp_Explorer(solid, K.TopAbs_FACE)
    while fx.More():
        face = K.as_face(fx.Current())
        fx.Next()
        plane = _plane(face)
        ex = K.TopExp_Explorer(face, K.TopAbs_EDGE)
        while ex.More():
            e = K.as_edge(ex.Current())
            ex.Next()
            i = index.FindIndex(e)
            if plane is None or K.BRep_Tool.Degenerated_s(e):
                curved.add(i)
                continue
            c = K.BRepAdaptor_Curve(e)
            if K.enum_name(c.GetType()) != "GeomAbs_Line":
                curved.add(i)
                continue
            d = c.Line().Direction()
            t = np.array([d.X(), d.Y(), d.Z()]) * (-1.0 if e.Orientation() == K.TopAbs_REVERSED else 1.0)
            sides.setdefault(i, []).append((plane[0], plane[1], np.cross(plane[1], t)))
    found = []
    for i in sorted(sides):
        if i in curved or len(sides[i]) != 2:
            continue
        (_, n1, into1), (_, n2, into2) = sides[i]
        if abs(abs(float(n1 @ n2)) - 1.0) < PARALLEL_TOL:
            continue
        if float(into1 @ n2) > PARALLEL_TOL and float(into2 @ n1) > PARALLEL_TOL:
            c = K.BRepAdaptor_Curve(K.as_edge(index.FindKey(i)))
            a, b = c.FirstParameter(), c.LastParameter()
            p = _xyz(c.Value(0.5 * (a + b)))
            found.append({"edge": i, "mid": p, "length": abs(b - a), "planes": [(p, n1), (p, n2)]})
    return found


def cut_planes(solid: Any, diag: float | None = None) -> list[dict[str, Any]]:
    """The cut candidates of a solid: [{"point", "normal" (unit, largest component positive), "edges": the concave
    edges (local numbers) the plane starts from, "length": their total length}], the longest first."""
    if diag is None:
        box = shapes.bbox(solid)
        diag = math.dist(box[:3], box[3:])
    tol = LENGTH_TOL * diag
    planes: list[dict[str, Any]] = []
    for row in concave_edges(solid, diag):
        for p, n in row["planes"]:
            n = sweep.canonical(n)
            for q in planes:
                if abs(abs(float(q["normal"] @ n)) - 1.0) < PARALLEL_TOL and abs(float((q["point"] - p) @ n)) <= tol:
                    if row["edge"] not in q["edges"]:
                        q["edges"].append(row["edge"])
                        q["length"] += row["length"]
                    break
            else:
                planes.append({"point": p, "normal": n, "edges": [row["edge"]], "length": row["length"]})
    planes.sort(key=lambda q: -q["length"])
    return planes


def split(solid: Any, point: Any, normal: Any, diag: float) -> list[Any]:
    """The pieces of a solid cut by a plane (one piece: the plane does not divide it)."""
    pln = K.gp_Pln(K.gp_Pnt(*map(float, point)), K.gp_Dir(*map(float, normal)))
    tool = K.BRepBuilderAPI_MakeFace(pln, -2.0 * diag, 2.0 * diag, -2.0 * diag, 2.0 * diag).Face()
    sp = K.BRepAlgoAPI_Splitter()
    args, tools = K.List_TopoDS_Shape(), K.List_TopoDS_Shape()
    args.Append(solid)
    tools.Append(tool)
    sp.SetArguments(args)
    sp.SetTools(tools)
    sp.SetRunParallel(False)
    sp.Build()
    try:
        result = sp.Shape()
    except Exception:
        return [solid]
    if result is None or result.IsNull():
        return [solid]
    pieces = [K.as_solid(s) for s in shapes.subshapes(result, "body")]
    if len(pieces) < 2:
        return [solid]
    total, whole = sum(_volume(s) for s in pieces), _volume(solid)
    if abs(total - whole) > 1e-7 * whole:
        return [solid]
    return pieces


def fuse(pieces: list[Any]) -> list[Any]:
    """The pieces as one partition: touching pieces share their common faces, edges and vertices (a face that is part
    of a neighbour's face is imprinted there). Returns the solids of the partition in the order of the pieces."""
    if len(pieces) == 1:
        return list(pieces)
    builder = K.BOPAlgo_Builder()
    builder.SetRunParallel(False)
    for s in pieces:
        builder.AddArgument(s)
    builder.Perform()
    if builder.HasErrors():
        raise DecomposeError("partition_failed", "the general fuse reported an error")
    out = []
    for s in pieces:
        images = list(builder.Modified(s))
        if not images:
            out.append(s)          # nothing touched it
        elif len(images) == 1 and images[0].ShapeType() == K.TopAbs_SOLID:
            out.append(K.as_solid(images[0]))
        else:
            raise DecomposeError("partition_failed", "a block was divided by its neighbours")
    return out


def _axis_report(block: Any, diag: float) -> dict[str, Any] | None:
    """The sweep report of a block along the first axis for which every vertex of the block lies at a cap level."""
    tol = LENGTH_TOL * diag
    vertices = np.array([_xyz(K.BRep_Tool.Pnt_s(K.as_vertex(v))) for v in shapes.subshapes(block, "vertex")]).reshape(-1, 3)
    for report in sweep.sweeps(block):
        levels = np.array([row["position"] for row in report["cap_levels"]], dtype=float)
        pos = vertices @ np.asarray(report["axis"], dtype=float)
        if len(pos) == 0 or float(np.abs(pos[:, None] - levels[None, :]).min(axis=1).max()) <= 10.0 * tol:
            return report
    return None


def _search(solid: Any, diag: float, depth: int, deadline: float, cuts: list[dict[str, Any]], locate_edge: Any) -> list[Any]:
    """The pieces of one solid that has no sweep direction (its own cuts are appended to `cuts`)."""
    if depth >= MAX_DEPTH:
        raise DecomposeError("depth", f"more than {MAX_DEPTH} cuts in a row")
    candidates = cut_planes(solid, diag)
    if not candidates:
        raise DecomposeError("no_cut" if depth == 0 else "piece_not_sweepable", "" if depth == 0 else _why(solid))
    best = None
    for cand in candidates[:MAX_CANDIDATES]:
        if time.monotonic() > deadline:
            raise DecomposeError("budget")
        pieces = split(solid, cand["point"], cand["normal"], diag)
        if len(pieces) < 2:
            continue
        classes = [sweep.analyse_body(p)["class"] for p in pieces]
        area = _cut_area(pieces, cand, diag)
        key = (sum(c == "none" for c in classes), len(pieces), round(area / (diag * diag), 9), -cand["length"])
        if best is None or key < best[0]:
            best = (key, cand, pieces, classes, area)
    if best is None:
        raise DecomposeError("no_cut" if depth == 0 else "piece_not_sweepable", "" if depth == 0 else _why(solid))
    _, cand, pieces, classes, area = best
    cuts.append({"point": [float(x) for x in cand["point"]], "normal": [float(x) for x in cand["normal"]],
                 "edges": sorted({locate_edge(solid, e) for e in cand["edges"]} - {0}), "pieces": len(pieces), "area": area,
                 "depth": depth})
    out = []
    for piece, cls in zip(pieces, classes):
        out += [piece] if cls != "none" else _search(piece, diag, depth + 1, deadline, cuts, locate_edge)
    return out


def _why(solid: Any) -> str:
    reason = sweep.analyse_body(solid).get("reason") or {}
    return str(sweep.REASONS.get(reason.get("code"), ""))


def _cut_area(pieces: list[Any], cand: dict[str, Any], diag: float) -> float:
    """The area of the faces of the first piece that lie in the cut plane and were not there before: all its faces in
    the plane whose centre is inside the other pieces' union boundary is not needed; the faces in the plane that it
    shares with another piece."""
    tol = 10.0 * LENGTH_TOL * diag
    seen = K.shape_map()
    area = 0.0
    counted = K.shape_map()
    for k, piece in enumerate(pieces):
        for f in shapes.subshapes(piece, "face"):
            pl = _plane(K.as_face(f))
            if pl is None or abs(abs(float(pl[1] @ cand["normal"])) - 1.0) > PARALLEL_TOL or abs(float((pl[0] - cand["point"]) @ cand["normal"])) > tol:
                continue
            if seen.Contains(f):
                if not counted.Contains(f):
                    counted.Add(f)
                    area += float(shapes.mass_properties(f, 2)["mass"])
            else:
                seen.Add(f)
    return area


def decompose(solid: Any, sections: bool = True, budget_s: float = BUDGET_S, cuts: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """The partition of a body into sweepable blocks.

    cuts: given cut planes [{"point", "normal"}] to apply in this order instead of searching (a recorded partition).

    Returns {"status": "blocks" | "none", "reason": None | {"code" (a key of REASONS), "text"},
     "cuts": [{"point", "normal", "edges": the body's concave edges the cut starts from (local numbers), "pieces",
               "area", "depth"}],
     "blocks": [{"class", "axis", "length", "volume", "centroid", "bbox", "report": its sweep report (the block's own
                 face and edge numbers), "section": its plane section (arrangement.stacked; classes in the block's own
                 numbers), "on": {"faces", "edges", "vertices": [[dim, number] per block entity]: the body's vertex
                 (0), edge (1) or face (2) it lies on, or (3, 0): inside the body, on a cut},
                 "face_areas": the area of each face of the block, in the order of "on"["faces"]}],
     "interfaces": [{"blocks": [i, j], "area", "centroid", "sides": number of edges, "loop": [[x, y, z]] its outer
                     boundary, "faces": its number in each of the two blocks}],
     "body_vertices": {the body's vertex number: [x, y, z]} for the vertices named in "on",
     "volume_before", "volume_after", "seconds"}
    Numbers of the body's entities count from 1 in kernel order; block indices from 0."""
    t0 = time.monotonic()
    box = shapes.bbox(solid)
    diag = math.dist(box[:3], box[3:])
    tol = LENGTH_TOL * diag
    locator: Any = None
    out: dict[str, Any] = {"status": "none", "reason": None, "cuts": [], "blocks": [], "interfaces": [],
                           "volume_before": _volume(solid), "volume_after": None}

    def locate_edge(piece: Any, local: int) -> int:
        e = K.as_edge(shapes.subshapes(piece, "edge")[local - 1])
        c = K.BRepAdaptor_Curve(e)
        dim, num = locator.locate(_xyz(c.Value(0.5 * (c.FirstParameter() + c.LastParameter()))))
        return num if dim == 1 else 0

    try:
        if not cuts:
            for k, f in enumerate(shapes.subshapes(solid, "face"), 1):
                kind = K.enum_name(K.BRepAdaptor_Surface(K.as_face(f)).GetType())
                if kind not in BLOCK_FACES:
                    raise DecomposeError("face_type", f"face {k}, {kind.removeprefix('GeomAbs_')}")
        locator = arrangement._Locator(solid, tol)
        if cuts:
            pieces = [solid]
            for cut in cuts:
                nxt = []
                n = sweep.canonical(np.asarray(cut["normal"], dtype=float))
                p = np.asarray(cut["point"], dtype=float)
                # a recorded cut is placed again from the concave edge it was found at, when that edge is still there
                all_edges = shapes.subshapes(solid, "edge")
                for e in cut.get("edges") or []:
                    if 1 <= int(e) <= len(all_edges):
                        c = K.BRepAdaptor_Curve(K.as_edge(all_edges[int(e) - 1]))
                        p = _xyz(c.Value(0.5 * (c.FirstParameter() + c.LastParameter())))
                        break
                before = len(pieces)
                for piece in pieces:
                    nxt += split(piece, p, n, diag)
                out["cuts"].append({"point": [float(x) for x in p], "normal": [float(x) for x in n], "edges": [int(e) for e in cut.get("edges") or []],
                                    "pieces": len(nxt) - before + 1, "area": None, "depth": 0})
                pieces = nxt
            if len(pieces) < 2:
                raise DecomposeError("no_cut", "the recorded cuts do not divide the body")
        else:
            pieces = _search(solid, diag, 0, t0 + budget_s, out["cuts"], locate_edge)
        if len(pieces) > MAX_BLOCKS:
            raise DecomposeError("too_many_blocks", f"{len(pieces)} blocks")
        blocks = fuse(pieces)
        total = sum(_volume(b) for b in blocks)
        out["volume_after"] = total
        if abs(total - out["volume_before"]) > VOLUME_RTOL * out["volume_before"]:
            raise DecomposeError("partition_failed", f"the blocks add up to {total:.12g}, the body to {out['volume_before']:.12g}")
        for k, block in enumerate(blocks):
            if not K.BRepCheck_Analyzer(block).IsValid():
                raise DecomposeError("partition_failed", f"block {k + 1} is not a valid solid")
            report = _axis_report(block, diag)
            if report is None:
                cls = sweep.analyse_body(block)
                raise DecomposeError("piece_not_sweepable" if cls["class"] == "none" else "block_axis",
                                     f"block {k + 1}" + (f": {_why(block)}" if cls["class"] == "none" else ""))
            m = shapes.mass_properties(block, 3)
            row = {"class": report["class"], "axis": report["axis"], "length": report["length"], "volume": m["mass"],
                   "centroid": m["centroid"], "bbox": shapes.bbox(block), "report": report, "on": _on(block, locator),
                   "face_areas": [shapes.mass_properties(f, 2)["mass"] for f in shapes.subshapes(block, "face")]}
            if sections:
                try:
                    row["section"] = arrangement.stacked(block, report)
                except arrangement.SectionError as e:
                    raise DecomposeError("section", f"block {k + 1}: {e}") from None
            out["blocks"].append(row)
        out["interfaces"] = _interfaces(blocks, out["blocks"])
        used = sorted({n for row in out["blocks"] for d, n in row["on"]["vertices"] if d == 0})
        out["body_vertices"] = {int(k): [float(x) for x in locator.vertices[k - 1]] for k in used}
        out["status"] = "blocks"
    except DecomposeError as e:
        text = REASONS[e.code][0].upper() + REASONS[e.code][1:] + (f" ({e.detail})" if e.detail else "") + "."
        out["reason"] = {"code": e.code, "text": text}
        out["blocks"], out["interfaces"] = [], []
    out["seconds"] = round(time.monotonic() - t0, 3)
    return out


def _on(block: Any, locator: Any) -> dict[str, list[list[int]]]:
    """Where each face, edge and vertex of a block lies on the body it was cut from."""
    faces = [list(locator.locate(_face_point(K.as_face(f), 0.01 * locator.tol / LENGTH_TOL))) for f in shapes.subshapes(block, "face")]
    edges = []
    for e in shapes.subshapes(block, "edge"):
        e = K.as_edge(e)
        if K.BRep_Tool.Degenerated_s(e):
            edges.append([3, 0])
            continue
        c = K.BRepAdaptor_Curve(e)
        # not the middle: the middle of a seam or of a full circle can be a vertex of the body
        edges.append(list(locator.locate(_xyz(c.Value(c.FirstParameter() + 0.4142 * (c.LastParameter() - c.FirstParameter()))))))
    vertices = [list(locator.locate(_xyz(K.BRep_Tool.Pnt_s(K.as_vertex(v))))) for v in shapes.subshapes(block, "vertex")]
    return {"faces": faces, "edges": edges, "vertices": vertices}


def _face_point(face: Any, linear: float) -> np.ndarray:
    """A point of the face itself, away from its boundary: the surface at the centre, in its parameters, of the
    largest triangle of its triangulation (the centre of the triangle in space would lie off a curved face)."""
    par = K.IMeshTools_Parameters()
    par.Deflection = float(linear)
    par.Angle = 0.3
    par.InParallel = False
    K.BRepMesh_IncrementalMesh(face, par)
    loc = K.TopLoc_Location()
    tri = K.BRep_Tool.Triangulation_s(face, loc)
    if tri is None or tri.NbTriangles() == 0 or not tri.HasUVNodes():
        raise DecomposeError("partition_failed", "a face of a block could not be triangulated")
    uv = np.array([[tri.UVNode(i).X(), tri.UVNode(i).Y()] for i in range(1, tri.NbNodes() + 1)], dtype=float)
    pts = np.array([tri.Node(i).Coord() for i in range(1, tri.NbNodes() + 1)], dtype=float).reshape(-1, 3)
    idx = np.array([tri.Triangle(i).Get() for i in range(1, tri.NbTriangles() + 1)], dtype=np.int64).reshape(-1, 3) - 1
    p = pts[idx]
    k = int(np.argmax(np.linalg.norm(np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]), axis=1)))
    u, v = uv[idx[k]].mean(axis=0)
    return _xyz(K.BRepAdaptor_Surface(face).Value(float(u), float(v)))


def _interfaces(blocks: list[Any], rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The faces two blocks share."""
    owner: dict[int, tuple[int, Any]] = {}
    seen = K.shape_map()
    out = []
    for k, block in enumerate(blocks):
        for j, f in enumerate(shapes.subshapes(block, "face")):
            if seen.Contains(f):
                other, _ = owner[seen.FindIndex(f)]
                face = K.as_face(f)
                wire = K.BRepTools.OuterWire_s(face)
                loop = []
                ex = K.BRepTools_WireExplorer(K.as_wire(wire), face)
                while ex.More():
                    loop.append([float(x) for x in _xyz(K.BRep_Tool.Pnt_s(ex.CurrentVertex()))])
                    ex.Next()
                m = shapes.mass_properties(face, 2)
                out.append({"blocks": [other, k], "area": m["mass"], "centroid": m["centroid"], "sides": len(shapes.subshapes(face, "edge")),
                            "loop": loop, "faces": [owner[seen.FindIndex(f)][1], j + 1]})
            else:
                seen.Add(f)
                owner[seen.FindIndex(f)] = (k, j + 1)
    return out


def block_report(solid: Any) -> dict[str, Any] | None:
    """The sweep report of a body that is meshed as a block beside its neighbours (bodies of one share-topology group):
    along the first of its sweep axes for which every vertex lies at a cap level, so that what the neighbours imprint
    on it lies on its ends. None: no such axis."""
    box = shapes.bbox(solid)
    return _axis_report(solid, math.dist(box[:3], box[3:]))


def moved(partition: dict[str, Any], matrix: list[float]) -> dict[str, Any]:
    """The light data of a partition (cuts, blocks without sections, interfaces) of the same body placed by a rigid
    3x4 matrix (row-major, x -> R x + t)."""
    a = np.array(matrix, dtype=float).reshape(3, 4)
    r, t = a[:, :3], a[:, 3]

    def point(p: Any) -> list[float]:
        return [float(x) for x in r @ np.asarray(p, dtype=float) + t]

    def vector(v: Any) -> list[float]:
        return [0.0 if abs(x) < 1e-12 else float(x) for x in r @ np.asarray(v, dtype=float)]

    out = dict(partition)
    out["cuts"] = [{**c, "point": point(c["point"]), "normal": vector(c["normal"])} for c in partition.get("cuts", [])]
    out["blocks"] = []
    for b in partition.get("blocks", []):
        corners = np.array([[b["bbox"][i], b["bbox"][j + 1], b["bbox"][k + 2]] for i in (0, 3) for j in (0, 3) for k in (0, 3)], dtype=float) @ r.T + t
        out["blocks"].append({**b, "axis": vector(b["axis"]), "centroid": point(b["centroid"]),
                              "bbox": [float(x) for x in corners.min(axis=0)] + [float(x) for x in corners.max(axis=0)]})
    out["interfaces"] = [{**i, "centroid": point(i["centroid"]), "loop": [point(p) for p in i["loop"]]} for i in partition.get("interfaces", [])]
    return out
