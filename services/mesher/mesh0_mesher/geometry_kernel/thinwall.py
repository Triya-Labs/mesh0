"""Wall analysis: which faces of a body are the two sides of a thin wall, how thick the wall is, and whether the body
as a whole is sheet-like (KERNEL_API 4, Wave D PR-D1; the pairs of bends: PR-D2, KERNEL_API 5). Imports OCP: worker processes only.

Method. Points on a fixed lattice in each face's parameter domain (inside the trimmed region, on the exact surface,
never on a display triangle) are sent into the body along the inward normal; the first face met is the opposite side.
Two faces are a pair when enough of these rays join them and the two normals are opposite within 20 degrees. The
thickness of a pair is taken from the surfaces where both are elementary (two parallel planes, two coaxial cylinders,
cones of one opening angle or tori, two concentric spheres) and is exact there; otherwise it is the median of the ray
lengths, with the spread reported.

A pair is a wall only against its own faces: the thickness must be at most THIN_RATIO of the width of the overlap
(twice the overlap area over the perimeter of the smaller face). Without that rule the two ends of a tube pair up over
its whole length, and a square bar reads as two crossing walls.

Every body gets one class:

  sheet   walls make up nearly all of the body (their volume, thickness x overlap area, is at least SHEET_SHARE of
          the body's volume)
  mixed   the body has walls and a substantial part that is not a wall
  solid   no wall pair

The class is geometric. Whether a mid-surface comes out as one stitched shell is a second verdict (midsurface.py).

Plain data out. Faces are numbered locally to the body, from 1, in kernel order (shapes.subshapes of the solid); the
caller maps them to its own tags. Nothing here depends on where the body sits: a rigid motion gives the same report.
Deterministic: the lattice is fixed, nothing is random and nothing depends on a tessellation.
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np

from . import _ocp as K
from . import shapes

WALL_CLASSES = ("sheet", "mixed", "solid")
ANTI_DOT = math.cos(math.radians(160.0))   # the two normals of a pair are opposite within 20 degrees
THIN_RATIO = 0.5              # thickness of a wall <= THIN_RATIO x the width of the overlap of its two faces
MIN_SHARE = 0.1               # a pair needs at least this share of the rays of one of its faces ...
MIN_RAYS = 2                  # ... and this many rays in all
SHEET_SHARE = 0.75            # wall volume / body volume from which a body is a sheet
CONSTANT_SPREAD = 0.01        # a wall whose thickness varies by more than 1 % is not of constant thickness
RAYS_PER_BODY = 3000          # lattice points of one body, shared among its faces
LATTICE_MIN, LATTICE_MAX = 3, 10   # lattice of n x n parameter points per face (finer when too few fall inside)
START_OFFSET = 1e-6           # a ray starts this far inside the body (fraction of the diagonal); added back to its length
PARALLEL_TOL = 1e-9           # exact pairs: the planes are parallel, the axes are one line
EXACT_SURFACES = ("Plane", "Cylinder", "Cone", "Sphere", "Torus")

REASONS = {
    "no_wall_pair": "no two faces of the body are the opposite sides of a thin wall",
    "walls_are_part": "the walls found are only a part of the body",
    "no_volume": "the body has no volume",
}


def _xyz(v: Any) -> np.ndarray:
    return np.array([v.X(), v.Y(), v.Z()], dtype=float)


class _Face:
    """One face: its surface, area, perimeter (seams left out) and the lattice points with outward normals."""
    __slots__ = ("index", "face", "surface", "type", "area", "perimeter", "flip", "points", "normals", "weights")

    def __init__(self, index: int, shape: Any):
        self.index = index
        self.face = K.as_face(shape)
        self.surface = K.BRepAdaptor_Surface(self.face)
        self.type = K.enum_name(self.surface.GetType()).replace("GeomAbs_", "")
        self.flip = -1.0 if self.face.Orientation() == K.TopAbs_REVERSED else 1.0
        self.area = shapes.mass_properties(self.face, 2)["mass"]
        self.perimeter = 0.0
        seen = K.shape_map()
        twice = K.shape_map()
        ex = K.TopExp_Explorer(self.face, K.TopAbs_EDGE)
        while ex.More():
            e = ex.Current()
            (twice if seen.Contains(e) else seen).Add(e)
            ex.Next()
        for i in range(1, seen.Extent() + 1):
            e = seen.FindKey(i)
            if not twice.Contains(e):     # a seam bounds nothing
                self.perimeter += shapes.mass_properties(K.as_edge(e), 1)["mass"]
        self.points = self.normals = self.weights = None

    def normal_at(self, u: float, v: float) -> np.ndarray | None:
        """Outward unit normal at (u, v); None where the surface has none."""
        pr = K.BRepLProp_SLProps(self.surface, float(u), float(v), 1, 1e-9)
        if not pr.IsNormalDefined():
            return None
        return _xyz(pr.Normal()) * self.flip

    def sample(self, n: int) -> None:
        """Lattice points inside the trimmed face: n x n cell centres of the parameter box, twice and four times as
        fine when fewer than four fall inside. The weight of a point is the area its cell stands for."""
        u0, u1, v0, v1 = K.BRepTools.UVBounds_s(self.face)
        pts: list[np.ndarray] = []
        nrm: list[np.ndarray] = []
        wgt: list[float] = []
        if all(math.isfinite(x) for x in (u0, u1, v0, v1)):
            classifier = K.BRepClass_FaceClassifier()
            for m in (n, 2 * n, 4 * n):
                pts, nrm, wgt = [], [], []
                for i in range(m):
                    for j in range(m):
                        u = u0 + (u1 - u0) * (i + 0.5) / m
                        v = v0 + (v1 - v0) * (j + 0.5) / m
                        classifier.Perform(self.face, K.gp_Pnt2d(u, v), 1e-9)
                        if classifier.State() != K.TopAbs_IN:
                            continue
                        p, du, dv = K.gp_Pnt(), K.gp_Vec(), K.gp_Vec()
                        self.surface.D1(u, v, p, du, dv)
                        w = float(np.linalg.norm(np.cross(_xyz(du), _xyz(dv))))
                        nn = self.normal_at(u, v)
                        if nn is None or w <= 0.0:
                            continue
                        pts.append(_xyz(p))
                        nrm.append(nn)
                        wgt.append(w)
                if len(pts) >= 4:
                    break
        self.points = np.array(pts).reshape(-1, 3)
        self.normals = np.array(nrm).reshape(-1, 3)
        self.weights = np.array(wgt, dtype=float)


def _exact(a: _Face, b: _Face, diag: float) -> tuple[float, float | None] | None:
    """(distance between the two surfaces, mid radius of curvature or None) when both are elementary surfaces at a
    constant distance from each other; None otherwise."""
    if a.type != b.type or a.type not in EXACT_SURFACES:
        return None
    sa, sb = a.surface, b.surface
    if a.type == "Plane":
        pa, pb = sa.Plane(), sb.Plane()
        na, nb = _xyz(pa.Axis().Direction()), _xyz(pb.Axis().Direction())
        if np.linalg.norm(np.cross(na, nb)) > PARALLEL_TOL:
            return None
        return abs(float((_xyz(pb.Location()) - _xyz(pa.Location())) @ na)), None
    if a.type == "Sphere":
        ga, gb = sa.Sphere(), sb.Sphere()
        if np.linalg.norm(_xyz(ga.Location()) - _xyz(gb.Location())) > PARALLEL_TOL * diag:
            return None
        return abs(ga.Radius() - gb.Radius()), 0.5 * (ga.Radius() + gb.Radius())
    ga = getattr(sa, a.type)()
    gb = getattr(sb, b.type)()
    da, db = _xyz(ga.Axis().Direction()), _xyz(gb.Axis().Direction())
    oa, ob = _xyz(ga.Axis().Location()), _xyz(gb.Axis().Location())
    if np.linalg.norm(np.cross(da, db)) > PARALLEL_TOL or np.linalg.norm(np.cross(ob - oa, da)) > PARALLEL_TOL * diag:
        return None
    if a.type == "Cylinder":
        return abs(ga.Radius() - gb.Radius()), 0.5 * (ga.Radius() + gb.Radius())
    if a.type == "Cone":
        if abs(abs(ga.SemiAngle()) - abs(gb.SemiAngle())) > PARALLEL_TOL:
            return None
        shift = float((_xyz(gb.Apex()) - _xyz(ga.Apex())) @ da)
        return abs(shift) * abs(math.sin(ga.SemiAngle())), None
    # torus: one centre, one major radius
    if abs(float((ob - oa) @ da)) > PARALLEL_TOL * diag or abs(ga.MajorRadius() - gb.MajorRadius()) > PARALLEL_TOL * diag:
        return None
    return abs(ga.MinorRadius() - gb.MinorRadius()), 0.5 * (ga.MinorRadius() + gb.MinorRadius())


def neighbours(solid: Any) -> dict[int, set[int]]:
    """{local face number: the faces that share an edge with it}."""
    faces = shapes.subshapes(solid, "face")
    index = K.shape_map()
    for f in faces:
        index.Add(f)
    anc = K.ancestor_map()
    K.TopExp.MapShapesAndAncestors_s(solid, K.TopAbs_EDGE, K.TopAbs_FACE, anc)
    out: dict[int, set[int]] = {k: set() for k in range(1, len(faces) + 1)}
    for i in range(1, anc.Extent() + 1):
        ids = sorted({index.FindIndex(f) for f in anc.FindFromIndex(i)})
        for a in ids:
            out[a].update(b for b in ids if b != a)
    return out


def analyse_body(solid: Any, diag: float | None = None, max_rays: int = RAYS_PER_BODY) -> dict[str, Any]:
    """The wall report of one body (plain data, local face numbers from 1):

    {"class": one of WALL_CLASSES, "analysed": True,
     "thickness": the one wall thickness of the body, or None when it has none or several,
     "walls": [{"thickness", "spread", "pairs", "area", "exact"}] one row per distinct thickness, thinnest first,
     "pairs": [{"faces": [a, b], "thickness", "spread" ((max - min) / thickness of the ray lengths; 0 for an exact
         pair), "exact": taken from the two surfaces, "surface": surface type of the pair or "Mixed", "area": overlap
         area (from the rays), "width": 2 x area / perimeter of the smaller face, "radius": mid radius of a curved
         exact pair or None, "bend": True on the cylinder pair of a bend between walls, which may be narrower than it
         is thick}], by face number,
     "paired_share": area of the faces that is one side of a wall / area of the body,
     "wall_volume_share": sum of thickness x overlap area / volume,
     "wall_over_diagonal": largest wall thickness / diagonal (None without a wall),
     "edge_faces": faces without a partner that join the two sides of a wall (rims, hole walls),
     "unpaired_faces": every other face without a partner,
     "reason": None for a sheet, else {"code" (a key of REASONS), "faces": the unpaired faces, "count"},
     "diagonal", "volume", "area", "faces", "rays"}"""
    box = shapes.bbox(solid)
    diag = float(diag or math.dist(box[:3], box[3:]) or 1.0)
    faces = [_Face(k, f) for k, f in enumerate(shapes.subshapes(solid, "face"), start=1)]
    index = K.shape_map()
    for f in faces:
        index.Add(f.face)
    n = int(min(LATTICE_MAX, max(LATTICE_MIN, round(math.sqrt(max_rays / max(len(faces), 1))))))
    for f in faces:
        f.sample(n)
    volume = shapes.mass_properties(solid, 3)["mass"]
    area = float(sum(f.area for f in faces))

    inter = K.IntCurvesFace_ShapeIntersector()
    inter.Load(solid, 1e-7)
    off = START_OFFSET * diag
    hits: dict[tuple[int, int], list[tuple[float, float]]] = {}   # (from, to) -> [(weight, distance)]
    rays = 0
    for f in faces:
        for p, nn, w in zip(f.points, f.normals, f.weights):
            rays += 1
            start = p - nn * off
            inter.Perform(K.gp_Lin(K.gp_Pnt(*start), K.gp_Dir(*(-nn))), 0.0, 2.0 * diag)
            best = None
            for j in range(1, inter.NbPnt() + 1):
                d = inter.WParameter(j)
                if d > 1e-7 * diag and (best is None or d < best[0]):
                    best = (d, j)
            if best is None:
                continue
            d, j = best
            g = index.FindIndex(inter.Face(j))
            if g < 1 or g == f.index:
                continue
            ng = faces[g - 1].normal_at(inter.UParameter(j), inter.VParameter(j))
            if ng is None or float(ng @ nn) > ANTI_DOT:
                continue
            hits.setdefault((f.index, g), []).append((float(w), float(d + off)))

    pairs: list[dict[str, Any]] = []
    bends: list[dict[str, Any]] = []
    for (a, b) in sorted({(min(k), max(k)) for k in hits}):
        fa, fb = faces[a - 1], faces[b - 1]
        ab, ba = hits.get((a, b), []), hits.get((b, a), [])
        if len(ab) + len(ba) < MIN_RAYS:
            continue
        sa = sum(w for w, _ in ab) / float(fa.weights.sum()) if ab else 0.0
        sb = sum(w for w, _ in ba) / float(fb.weights.sum()) if ba else 0.0
        if max(sa, sb) < MIN_SHARE:
            continue
        seen = [x for x in (sa * fa.area, sb * fb.area) if x > 0.0]
        overlap = float(sum(seen) / len(seen))
        dist = np.array([d for _, d in ab + ba])
        median = float(np.median(dist))
        exact = _exact(fa, fb, diag)
        if exact is not None and abs(exact[0] - median) > 1e-3 * median + 1e-6 * diag:
            exact = None   # e.g. two parallel faces of one plane direction that the rays join at an angle
        t = exact[0] if exact is not None else median
        small = fa if fa.area <= fb.area else fb
        width = 2.0 * overlap / small.perimeter if small.perimeter > 0 else 0.0
        if t <= 0.0:
            continue
        row = {"faces": [a, b], "thickness": float(t), "spread": 0.0 if exact is not None else float((dist.max() - dist.min()) / t),
               "exact": exact is not None, "surface": fa.type if fa.type == fb.type else "Mixed", "area": overlap,
               "width": float(width), "radius": None if exact is None or exact[1] is None else float(exact[1]),
               "_shares": (sa, sb)}
        if t <= THIN_RATIO * width:
            pairs.append(row)
        elif exact is not None and fa.type == "Cylinder":
            bends.append(row)       # too narrow for a wall of its own: a bend, if walls of its thickness run into it

    # a bend of sheet metal: the two coaxial cylinders between two walls. Its faces are narrower than the wall is thick
    # at the usual radii, so the thin test above cannot see it; it is a wall when each of its two faces runs on into
    # a side of a wall of the same thickness (or of another bend that does)
    near = neighbours(solid)
    while bends:
        sides_of: dict[int, list[float]] = {}
        for p in pairs:
            for k in p["faces"]:
                sides_of.setdefault(k, []).append(p["thickness"])
        took = [p for p in bends if all(any(abs(t - p["thickness"]) <= 1e-6 * p["thickness"] for g in near[k] - set(p["faces"])
                                            for t in sides_of.get(g, [])) for k in p["faces"])]
        if not took:
            break
        for p in took:
            p["bend"] = True
        pairs += took
        bends = [p for p in bends if not p.get("bend")]
    pairs.sort(key=lambda p: p["faces"])

    paired: dict[int, float] = {}
    for p in pairs:
        (a, b), (sa, sb) = p["faces"], p.pop("_shares")
        paired[a] = paired.get(a, 0.0) + sa
        paired[b] = paired.get(b, 0.0) + sb
    edge_faces = sorted(k for k in near if k not in paired and any(set(p["faces"]) <= near[k] for p in pairs))
    unpaired = sorted(k for k in near if k not in paired and k not in edge_faces)

    walls: list[dict[str, Any]] = []
    for p in sorted(pairs, key=lambda p: p["thickness"]):
        row = next((w for w in walls if abs(w["thickness"] - p["thickness"]) <= 1e-9 * max(p["thickness"], w["thickness"])), None)
        if row is None:
            row = {"thickness": p["thickness"], "spread": 0.0, "pairs": 0, "area": 0.0, "exact": True}
            walls.append(row)
        row["pairs"] += 1
        row["area"] += p["area"]
        row["spread"] = max(row["spread"], p["spread"])
        row["exact"] = row["exact"] and p["exact"]
    wall_volume = sum(p["thickness"] * p["area"] for p in pairs)
    share = wall_volume / volume if volume > 0 else 0.0
    if volume <= 0:
        cls, code = "solid", "no_volume"
    elif not pairs:
        cls, code = "solid", "no_wall_pair"
    elif share < SHEET_SHARE:
        cls, code = "mixed", "walls_are_part"
    else:
        cls, code = "sheet", None
    return {"class": cls, "analysed": True, "thickness": walls[0]["thickness"] if len(walls) == 1 else None, "walls": walls, "pairs": pairs,
            "paired_share": float(sum(faces[k - 1].area * min(s, 1.0) for k, s in paired.items()) / area) if area > 0 else 0.0,
            "wall_volume_share": float(share),
            "wall_over_diagonal": float(max(w["thickness"] for w in walls) / diag) if walls else None,
            "edge_faces": edge_faces, "unpaired_faces": unpaired,
            "reason": None if code is None else {"code": code, "faces": unpaired[:20], "count": len(unpaired)},
            "diagonal": diag, "volume": float(volume), "area": area, "faces": len(faces), "rays": rays}


def analyse_shape(shape: Any) -> list[dict[str, Any]]:
    """analyse_body of every body of the shape, in kernel order."""
    return [analyse_body(s) for s in shapes.subshapes(shape, "body")]
