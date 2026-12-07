"""Sweep topology analyser: which bodies can be meshed with swept hexahedra, and how (KERNEL_API 2, Wave B PR-B1).
Imports OCP: worker processes only.

Every body gets one class:

  one_to_one   a prism: planar caps at two levels normal to one axis, every other face a wall (ruled along the axis).
               One source side is swept to one target side.
  stacked      the same with caps at three or more levels (a stepped shaft, a flange with a hub, a pocketed plate):
               a many-to-one sweep along the axis.
  revolve      every face is a surface of revolution about one axis (or a plane through that axis, the two ends of a
               partial turn), and the section does not touch the axis.
  none         none of these; `reason` says why and names the faces in the way.

The tests are exact on elementary surfaces: a plane's normal, the axis of a cylinder, cone, torus or surface of
revolution and the direction of a surface of extrusion are read from the surface, never sampled (a thin rim has no
sample point inside its trimmed region, and a sampled normal of a 1 mm rim says nothing better than the plane does).
Free-form faces (B-splines, offsets) are sampled on a lattice inside their trimmed region; a body whose class rests on
sampled faces lists them in `sampled_faces`.

The verdict is geometric and necessary, not sufficient: the mesher still has to find a source quad mesh that clears
its quality bar (WAVE_B_PLAN.md section 3.3). The two verdicts are kept apart; this module only gives the first.

Plain data out. Faces and edges are numbered locally to the body, from 1, in kernel order (shapes.subshapes of the
solid): the caller maps them to its own tags. Nothing here depends on where the body sits: a rigid motion of the body
gives the same class, the same local numbers and the moved axis.
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np

from . import _ocp as K
from . import shapes

SWEEP_CLASSES = ("one_to_one", "stacked", "revolve", "none")
# Largest angle (radians) by which a face may miss "normal to the axis" or "parallel to the axis" and still count.
# Exact surfaces of a healthy CAD file miss by 1e-12 or less; 1e-6 over a 1 m part is one micron. The largest miss
# accepted is reported per body (max_deviation), so the mesher can decide what it tolerates.
ANGLE_TOL = 1e-6
SAMPLED_ANGLE_TOL = 1e-5     # the same for faces judged from sampled normals
LENGTH_TOL = 1e-7            # distances (cap levels, axis offsets), as a fraction of the body's diagonal
SAMPLES = 5                  # lattice of SAMPLES x SAMPLES uv points on a free-form face (4x finer when none falls inside)
# a round face across the sweep direction that turns at least this far about its own axis is a hole or a boss (a round
# imprint on a wall); one that turns less is a fillet, a rounded edge or one segment of a split hole
IMPRINT_MIN_TURN = math.pi * (1.0 - 1e-6)
MAX_LISTED = 20              # offending faces named in a reason (the count is always complete)
_CHUNK = 256                 # candidate axes tested per numpy block

_EXACT_ROUND = ("Cylinder", "Cone", "Torus", "Sphere", "SurfaceOfRevolution")
_TYPE = {"GeomAbs_Plane": "Plane", "GeomAbs_Cylinder": "Cylinder", "GeomAbs_Cone": "Cone", "GeomAbs_Sphere": "Sphere",
         "GeomAbs_Torus": "Torus", "GeomAbs_BezierSurface": "BezierSurface", "GeomAbs_BSplineSurface": "BSplineSurface",
         "GeomAbs_SurfaceOfRevolution": "SurfaceOfRevolution", "GeomAbs_SurfaceOfExtrusion": "SurfaceOfExtrusion",
         "GeomAbs_OffsetSurface": "OffsetSurface"}


def _xyz(v: Any) -> np.ndarray:
    return np.array([v.X(), v.Y(), v.Z()], dtype=float)


def canonical(d: Any) -> np.ndarray:
    """The unit vector along d whose largest component is positive (the first of them when several tie)."""
    d = np.asarray(d, dtype=float)
    d = d / np.linalg.norm(d)
    k = int(np.argmax(np.abs(d) >= np.abs(d).max() - 1e-12))
    return (-d if d[k] < 0 else d) + 0.0   # + 0.0: no negative zeros


def axis_label(d: Any, tol: float = 1e-6) -> str | None:
    """"X", "Y" or "Z" when the direction is a coordinate axis (either way), else None."""
    d = np.abs(np.asarray(d, dtype=float))
    k = int(np.argmax(d))
    return "XYZ"[k] if d[k] >= 1.0 - tol else None


class _Face:
    """What the analyser needs of one face. kind: "plane" (normal = outward normal, point on it), "cylinder" /
    "extrusion" (axis = the ruling direction; point on the cylinder's axis), "round" (cone, torus, sphere, surface of
    revolution: axis and a point on it), "free" (points and outward normals sampled inside the trimmed region)."""
    __slots__ = ("index", "type", "kind", "normal", "axis", "point", "points", "normals", "turn", "shape")

    def __init__(self, index: int, shape: Any):
        self.index = index
        self.shape = shape
        self.normal = self.axis = self.point = self.points = self.normals = None
        self.turn = 0.0
        f = K.as_face(shape)
        s = K.BRepAdaptor_Surface(f)
        self.type = _TYPE.get(K.enum_name(s.GetType()), "Surface")
        flip = -1.0 if f.Orientation() == K.TopAbs_REVERSED else 1.0
        if self.type == "Plane":
            pos = s.Plane().Position()
            # the surface normal is XDirection x YDirection: the main direction of a right-handed frame, its opposite
            # in a left-handed one
            self.normal = _xyz(pos.Direction()) * (1.0 if pos.Direct() else -1.0) * flip
            self.point = _xyz(pos.Location())
            self.kind = "plane"
        elif self.type == "Cylinder":
            ax = s.Cylinder().Axis()
            self.axis, self.point, self.kind = _xyz(ax.Direction()), _xyz(ax.Location()), "cylinder"
            self.turn = abs(s.LastUParameter() - s.FirstUParameter())
        elif self.type in ("Cone", "Torus"):
            ax = (s.Cone() if self.type == "Cone" else s.Torus()).Axis()
            self.axis, self.point, self.kind = _xyz(ax.Direction()), _xyz(ax.Location()), "round"
            self.turn = abs(s.LastUParameter() - s.FirstUParameter())
        elif self.type == "Sphere":
            sp = s.Sphere()
            self.axis, self.point, self.kind = _xyz(sp.Position().Direction()), _xyz(sp.Location()), "round"
            self.turn = abs(s.LastUParameter() - s.FirstUParameter())
        elif self.type == "SurfaceOfRevolution":
            ax = s.AxeOfRevolution()
            self.axis, self.point, self.kind = _xyz(ax.Direction()), _xyz(ax.Location()), "round"
            self.turn = abs(s.LastUParameter() - s.FirstUParameter())
            self.points, self.normals = _sample(f, s, flip)   # may still be a wall (a line revolved is a cylinder)
        elif self.type == "SurfaceOfExtrusion":
            self.axis, self.kind = _xyz(s.Direction()), "extrusion"
            self.points, self.normals = _sample(f, s, flip)   # for the revolve test
        else:
            self.kind = "free"
            self.points, self.normals = _sample(f, s, flip)


def _sample(face: Any, surface: Any, flip: float) -> tuple[np.ndarray, np.ndarray]:
    """(points, outward unit normals) at the uv lattice points that lie inside the trimmed face; empty arrays when no
    lattice point does, or the surface has no normal there."""
    u0, u1, v0, v1 = K.BRepTools.UVBounds_s(face)
    if not all(math.isfinite(x) for x in (u0, u1, v0, v1)):
        return np.zeros((0, 3)), np.zeros((0, 3))
    classifier = K.BRepClass_FaceClassifier()
    pts: list[np.ndarray] = []
    nrm: list[np.ndarray] = []
    for n in (SAMPLES, 4 * SAMPLES):
        for i in range(n):
            for j in range(n):
                u = u0 + (u1 - u0) * (i + 0.5) / n
                v = v0 + (v1 - v0) * (j + 0.5) / n
                classifier.Perform(face, K.gp_Pnt2d(u, v), 1e-9)
                if classifier.State() not in (K.TopAbs_IN, K.TopAbs_ON):
                    continue
                props = K.BRepLProp_SLProps(surface, u, v, 1, 1e-9)
                if not props.IsNormalDefined():
                    continue
                pts.append(_xyz(props.Value()))
                nrm.append(_xyz(props.Normal()) * flip)
        if pts:
            break
    return np.array(pts, dtype=float).reshape(-1, 3), np.array(nrm, dtype=float).reshape(-1, 3)


def _unique_directions(vectors: list[np.ndarray]) -> np.ndarray:
    """One canonical unit vector per direction (a vector and its opposite are one direction), in first-seen order."""
    out: list[np.ndarray] = []
    seen: dict[tuple[int, int, int], list[int]] = {}
    for v in vectors:
        c = canonical(v)
        key = tuple(int(round(x * 1e5)) for x in c)
        hit = False
        for dx in (-1, 0, 1):   # neighbours of the rounding cell, so directions on a cell border still meet
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    for k in seen.get((key[0] + dx, key[1] + dy, key[2] + dz), ()):
                        if 1.0 - (out[k] @ c) ** 2 <= ANGLE_TOL ** 2:
                            hit = True
        if not hit:
            seen.setdefault(key, []).append(len(out))
            out.append(c)
    return np.array(out, dtype=float).reshape(-1, 3)


def _levels(values: np.ndarray, tol: float) -> tuple[np.ndarray, list[float]]:
    """Cluster sorted positions that lie within tol of their neighbour: (level index per value, level positions)."""
    order = np.argsort(values, kind="stable")
    level = np.zeros(len(values), dtype=int)
    positions: list[float] = []
    members: list[float] = []
    k = -1
    last = -math.inf
    for i in order:
        v = float(values[i])
        if v - last > tol:
            if members:
                positions.append(float(np.mean(members)))
            members = []
            k += 1
        members.append(v)
        level[i] = k
        last = v
    if members:
        positions.append(float(np.mean(members)))
    return level, positions


class _Body:
    def __init__(self, solid: Any, diag: float | None = None):
        self.solid = solid
        self.faces = [_Face(i, f) for i, f in enumerate(shapes.subshapes(solid, "face"), start=1)]
        if diag is None:
            box = shapes.bbox(solid)
            diag = math.dist(box[:3], box[3:])
        self.diag = diag or 1.0
        self.tol = LENGTH_TOL * self.diag
        self.planes = [f for f in self.faces if f.kind == "plane"]
        self.rulings = [f for f in self.faces if f.kind in ("cylinder", "extrusion")]
        # judged from samples: free-form faces, and surfaces of revolution (a revolved line can be a wall)
        self.sampled = [f for f in self.faces if f.kind == "free" or f.type == "SurfaceOfRevolution"]
        self.never = [f for f in self.faces if f.kind == "round" and f.type != "SurfaceOfRevolution"]
        self.plane_n = np.array([f.normal for f in self.planes], dtype=float).reshape(-1, 3)
        self.plane_p = np.array([f.point for f in self.planes], dtype=float).reshape(-1, 3)
        self.ruling_a = np.array([f.axis for f in self.rulings], dtype=float).reshape(-1, 3)

    # ---- translation sweep ------------------------------------------------------------------------------------------
    def roles(self, d: np.ndarray) -> dict[str, Any]:
        """Every face as "cap", "wall" or offending for the axis d, with the largest angle accepted."""
        caps: list[tuple[_Face, float, float]] = []   # face, position along d, +1 (faces along d) or -1
        walls: list[_Face] = []
        bad: list[_Face] = []
        sampled: list[int] = []
        worst = 0.0
        for f in self.planes:
            c = float(f.normal @ d)
            sin2 = max(0.0, 1.0 - c * c)
            if sin2 <= ANGLE_TOL ** 2:
                caps.append((f, float(f.point @ d), 1.0 if c > 0 else -1.0))
                worst = max(worst, math.sqrt(sin2))
            elif c * c <= ANGLE_TOL ** 2:
                walls.append(f)
                worst = max(worst, abs(c))
            else:
                bad.append(f)
        for f in self.rulings:
            sin2 = max(0.0, 1.0 - float(f.axis @ d) ** 2)
            if sin2 <= ANGLE_TOL ** 2:
                walls.append(f)
                worst = max(worst, math.sqrt(sin2))
            else:
                bad.append(f)
        for f in self.sampled:
            if not len(f.normals):
                bad.append(f)
                continue
            c = f.normals @ d
            if float(np.max(np.abs(c))) <= SAMPLED_ANGLE_TOL:
                walls.append(f)
                sampled.append(f.index)
                worst = max(worst, float(np.max(np.abs(c))))
                continue
            sin2 = np.maximum(0.0, 1.0 - c * c)
            pos = f.points @ d
            if float(np.max(sin2)) <= SAMPLED_ANGLE_TOL ** 2 and float(np.ptp(pos)) <= self.tol and (np.all(c > 0) or np.all(c < 0)):
                # a planar face written as a free-form surface
                caps.append((f, float(np.mean(pos)), 1.0 if c[0] > 0 else -1.0))
                sampled.append(f.index)
                worst = max(worst, math.sqrt(float(np.max(sin2))))
            else:
                bad.append(f)
        bad += self.never
        return {"caps": caps, "walls": walls, "bad": bad, "sampled": sorted(sampled), "worst": worst}

    def sweep_candidates(self) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
        """(axes along which the body is a stack of prisms, best first; the best axis along which it is not, or None
        when the body has no plane, cylinder or extrusion to take an axis from)."""
        dirs = _unique_directions([f.normal for f in self.planes] + [f.axis for f in self.rulings])
        if not len(dirs):
            return [], None
        n_bad = np.full(len(dirs), len(self.never), dtype=np.int64)
        n_cap = np.zeros(len(dirs), dtype=np.int64)
        for start in range(0, len(dirs), _CHUNK):
            block = dirs[start:start + _CHUNK]
            sl = slice(start, start + len(block))
            if len(self.planes):
                c2 = (self.plane_n @ block.T) ** 2
                cap = (1.0 - c2) <= ANGLE_TOL ** 2
                wall = c2 <= ANGLE_TOL ** 2
                n_cap[sl] += cap.sum(axis=0)
                n_bad[sl] += (~(cap | wall)).sum(axis=0)
            if len(self.rulings):
                n_bad[sl] += ((1.0 - (self.ruling_a @ block.T) ** 2) > ANGLE_TOL ** 2).sum(axis=0)
        good: list[dict[str, Any]] = []
        worst_key: tuple[int, int, int] | None = None
        worst: dict[str, Any] | None = None
        for k in np.argsort(n_bad, kind="stable"):
            d = dirs[k]
            # the count so far is a lower bound (sampled faces are not in it): stop once it cannot beat the best miss
            if good and n_bad[k] > 0:
                break
            if worst_key is not None and not good and n_bad[k] > worst_key[0]:
                break
            r = self.roles(d)
            if not r["bad"]:
                cand = self._sweep(d, r)
                if cand is not None:
                    good.append(cand)
                    continue
            key = (len(r["bad"]) if r["bad"] else len(self.faces), -int(n_cap[k]), int(k))
            if worst_key is None or key < worst_key:
                worst_key, worst = key, {"axis": d, "bad": r["bad"], "caps": len(r["caps"]), "walls": len(r["walls"])}
        good.sort(key=lambda c: (len(c["cap_levels"]) != 2, len(c["cap_levels"]),
                                 not (len(c["source_faces"]) == 1 and len(c["target_faces"]) == 1), -round(c["length"] / self.diag, 9),
                                 c["_order"]))
        return good, (None if good else worst)

    def _sweep(self, d: np.ndarray, r: dict[str, Any]) -> dict[str, Any] | None:
        caps = r["caps"]
        if len(caps) < 2:
            return None
        level, positions = _levels(np.array([c[1] for c in caps]), self.tol)
        if len(positions) < 2:
            return None
        top = len(positions) - 1
        # a closed body ends in caps that face outwards: down at the lowest level, up at the highest
        if any(s > 0 for (_, _, s), lv in zip(caps, level) if lv == 0) or any(s < 0 for (_, _, s), lv in zip(caps, level) if lv == top):
            return None
        rows = [{"position": p, "faces_down": [], "faces_up": []} for p in positions]
        for (f, _, s), lv in zip(caps, level):
            rows[lv]["faces_up" if s > 0 else "faces_down"].append(f.index)
        for row in rows:
            row["faces_down"].sort()
            row["faces_up"].sort()
        stacked = len(positions) > 2
        return {
            "class": "stacked" if stacked else "one_to_one", "axis": [float(x) for x in d], "axis_point": None,
            "length": positions[-1] - positions[0], "angle": None,
            # one_to_one: the bottom and the top. stacked: every cap that faces down / up (several levels each)
            "source_faces": sorted(f.index for f, _, s in caps if s < 0),
            "target_faces": sorted(f.index for f, _, s in caps if s > 0),
            "side_faces": sorted(f.index for f in r["walls"]),
            "linking_edges": self.linking_lines(d),
            "cap_levels": rows, "sampled_faces": r["sampled"], "max_deviation": r["worst"], "touches_axis": None,
            "_order": tuple(-abs(x) for x in d),   # X before Y before Z among equals
        }

    def linking_lines(self, d: np.ndarray) -> list[int]:
        """Local indices of the straight edges parallel to d: the paths the corners of the source travel."""
        out = []
        for i, e in enumerate(shapes.subshapes(self.solid, "edge"), start=1):
            e = K.as_edge(e)
            if K.BRep_Tool.Degenerated_s(e):
                continue
            c = K.BRepAdaptor_Curve(e)
            if K.enum_name(c.GetType()) != "GeomAbs_Line":
                continue
            if 1.0 - float(_xyz(c.Line().Direction()) @ d) ** 2 <= ANGLE_TOL ** 2:
                out.append(i)
        return out

    # ---- revolve ----------------------------------------------------------------------------------------------------
    def revolve_candidates(self) -> list[dict[str, Any]]:
        """Axes about which every face is a surface of revolution (or a plane through the axis)."""
        # every cylinder, cone, torus and surface of revolution must share the axis, so the first of them gives the
        # only candidate. A body with spheres only turns about any line through their centre: try the normals of its
        # planes there (a hemisphere), then the sphere's own axis.
        lines: list[tuple[np.ndarray, np.ndarray]] = []
        first = next((f for f in self.faces if f.kind in ("cylinder", "round") and f.type != "Sphere"), None)
        if first is not None:
            lines.append((first.point, canonical(first.axis)))
        else:
            ball = next((f for f in self.faces if f.type == "Sphere"), None)
            if ball is not None:
                for d in list(_unique_directions([f.normal for f in self.planes[:8]])) + [canonical(ball.axis)]:
                    if not any(self._same_line(ball.point, d, p, a) for p, a in lines):
                        lines.append((ball.point, d))
        out = []
        for p0, d in lines:
            cand = self._revolve(p0, d)
            if cand is not None:
                out.append(cand)
        return out

    def _same_line(self, p: np.ndarray, d: np.ndarray, p0: np.ndarray, d0: np.ndarray) -> bool:
        if 1.0 - float(d @ d0) ** 2 > ANGLE_TOL ** 2:
            return False
        r = p - p0
        r = r - float(r @ d0) * d0
        return math.sqrt(float(r @ r)) <= self.tol

    def _revolve(self, p0: np.ndarray, d: np.ndarray) -> dict[str, Any] | None:
        turned: list[_Face] = []
        sectors: list[_Face] = []
        sampled: list[int] = []
        worst = 0.0
        for f in self.faces:
            if f.kind == "plane":
                c = float(f.normal @ d)
                sin2 = max(0.0, 1.0 - c * c)
                if sin2 <= ANGLE_TOL ** 2:                      # a disc or a ring normal to the axis
                    turned.append(f)
                    worst = max(worst, math.sqrt(sin2))
                elif c * c <= ANGLE_TOL ** 2 and abs(float((f.point - p0) @ f.normal)) <= self.tol:
                    sectors.append(f)                           # a plane through the axis: an end of a partial turn
                    worst = max(worst, abs(c))
                else:
                    return None
            elif f.type == "Sphere":
                if np.linalg.norm(np.cross(f.point - p0, d)) > self.tol:
                    return None
                turned.append(f)
            elif f.kind in ("cylinder", "round"):
                if not self._same_line(f.point, canonical(f.axis), p0, d):
                    return None
                turned.append(f)
                worst = max(worst, math.sqrt(max(0.0, 1.0 - float(f.axis @ d) ** 2)))
            else:
                # free-form or extruded: a surface of revolution has its normal in the plane of the axis and the point
                if f.points is None or not len(f.normals):
                    return None
                r = f.points - p0
                radial = r - np.outer(r @ d, d)
                rho = np.linalg.norm(radial, axis=1)
                keep = rho > self.tol
                if not np.any(keep):
                    return None
                out_of_plane = np.abs(np.einsum("ij,ij->i", f.normals[keep], np.cross(d, radial[keep]))) / rho[keep]
                if float(np.max(out_of_plane)) > SAMPLED_ANGLE_TOL:
                    return None
                turned.append(f)
                sampled.append(f.index)
                worst = max(worst, float(np.max(out_of_plane)))
        if not any(f.kind != "plane" for f in turned):
            return None   # only planes: no face that turns about the axis
        angle, ends = self._turn(p0, d, sectors, turned)
        if angle is None:
            return None
        edges = shapes.subshapes(self.solid, "edge")
        circles = []
        for i, e in enumerate(edges, start=1):
            e = K.as_edge(e)
            if K.BRep_Tool.Degenerated_s(e):
                continue
            c = K.BRepAdaptor_Curve(e)
            if K.enum_name(c.GetType()) != "GeomAbs_Circle":
                continue
            ax = c.Circle().Axis()
            if self._same_line(_xyz(ax.Location()), canonical(_xyz(ax.Direction())), p0, d):
                circles.append(i)
        return {
            "class": "revolve", "axis": [float(x) for x in d], "axis_point": [float(x) for x in p0 + ((self._centre() - p0) @ d) * d],
            "length": None, "angle": angle,
            "source_faces": sorted(f.index for f in ends[0]), "target_faces": sorted(f.index for f in ends[1]),
            "side_faces": sorted(f.index for f in turned), "linking_edges": circles, "cap_levels": [],
            "sampled_faces": sorted(sampled), "max_deviation": worst, "touches_axis": self._touches(p0, d, turned + sectors),
        }

    def _centre(self) -> np.ndarray:
        box = shapes.bbox(self.solid)
        return 0.5 * (np.array(box[:3]) + np.array(box[3:]))

    def _turn(self, p0: np.ndarray, d: np.ndarray, sectors: list[_Face], turned: list[_Face]) -> tuple[float | None, tuple[list[_Face], list[_Face]]]:
        """(angle of the turn in degrees, (faces at its start, faces at its end)); 360 without end faces. None when the
        end faces lie in more than two half-planes: the section then changes along the turn."""
        if not sectors:
            return 360.0, ([], [])
        ref = np.cross(d, [1.0, 0.0, 0.0] if abs(d[0]) < 0.9 else [0.0, 1.0, 0.0])
        ref /= np.linalg.norm(ref)
        other = np.cross(d, ref)

        def angles(points: np.ndarray) -> list[float]:
            r = points - p0
            radial = r - np.outer(r @ d, d)
            keep = np.linalg.norm(radial, axis=1) > self.tol
            return [float(a) for a in np.arctan2(radial[keep] @ other, radial[keep] @ ref)]

        def vertices(f: _Face) -> np.ndarray:
            return np.array([_xyz(K.BRep_Tool.Pnt_s(K.as_vertex(v))) for v in shapes.subshapes(f.shape, "vertex")], dtype=float).reshape(-1, 3)

        half: list[float] = []            # the half-planes the end faces lie in, as angles about the axis
        where: dict[int, list[int]] = {}
        for f in sectors:
            for a in angles(vertices(f)):
                k = next((k for k, h in enumerate(half) if abs(math.remainder(a - h, 2 * math.pi)) <= 1e-6), None)
                if k is None:
                    half.append(a)
                    k = len(half) - 1
                if k not in where.setdefault(f.index, []):
                    where[f.index].append(k)
        if len(half) != 2:
            return None, ([], [])
        # the material lies on the side of a face that turns about the axis: the angle of a point inside such a face
        inside = None
        for f in turned:
            if f.kind == "plane":
                continue
            s = K.BRepAdaptor_Surface(K.as_face(f.shape))
            mid = s.Value(0.5 * (s.FirstUParameter() + s.LastUParameter()), 0.5 * (s.FirstVParameter() + s.LastVParameter()))
            got = angles(_xyz(mid).reshape(1, 3))
            if got:
                inside = got[0]
                break
        if inside is None:
            return None, ([], [])
        a0, a1 = sorted(half)
        between = a0 < inside < a1
        start, end = (0, 1) if (half[0] < half[1]) == between else (1, 0)
        span = (a1 - a0) if between else (2 * math.pi - (a1 - a0))
        by = {k: [f for f in sectors if k in where.get(f.index, [])] for k in (0, 1)}
        return math.degrees(span), (by[start], by[end])

    def _touches(self, p0: np.ndarray, d: np.ndarray, faces: list[_Face]) -> bool:
        """Whether the body reaches the axis: a vertex on it, or a face normal to it that contains its point."""
        for v in shapes.subshapes(self.solid, "vertex"):
            r = _xyz(K.BRep_Tool.Pnt_s(K.as_vertex(v))) - p0
            if np.linalg.norm(r - (r @ d) * d) <= self.tol:
                return True
        for f in faces:
            if f.kind == "plane" and 1.0 - float(f.normal @ d) ** 2 <= ANGLE_TOL ** 2:
                hit = p0 + ((f.point - p0) @ d) * d
                face = K.as_face(f.shape)
                classifier = K.BRepClass_FaceClassifier(face, K.gp_Pnt(*map(float, hit)), max(self.tol, 1e-9))
                if classifier.State() in (K.TopAbs_IN, K.TopAbs_ON):
                    return True
            elif f.type == "Sphere":
                # a sphere centred on the axis meets it at its poles unless the trimmed face leaves them out; the
                # vertex test above finds a pole that is a vertex (the usual case)
                continue
        return False

    # ---- why not ----------------------------------------------------------------------------------------------------
    def reason(self, miss: dict[str, Any] | None, revolves: list[dict[str, Any]]) -> dict[str, Any]:
        touching = next((r for r in revolves if r["touches_axis"]), None)
        if touching is not None:
            return {"code": "revolve_touches_axis", "axis": touching["axis"], "axis_point": touching["axis_point"],
                    "face": None, "faces": [], "count": 0, "face_type": None}
        if miss is None:
            return {"code": "no_axis", "axis": None, "axis_point": None, "face": None, "faces": [], "count": 0, "face_type": None}
        d = miss["axis"]
        bad = list(miss["bad"])
        if not bad:
            # every face is a cap or a wall, but the caps do not close the body along this axis
            return {"code": "open_along_axis", "axis": [float(x) for x in d], "axis_point": None, "face": None, "faces": [],
                    "count": 0, "face_type": None}
        area = {f.index: shapes.mass_properties(f.shape, 2)["mass"] for f in bad[:10 * MAX_LISTED]}
        bad.sort(key=lambda f: (-round(area.get(f.index, 0.0) / self.diag ** 2, 9), f.index))
        first = bad[0]
        return {"code": self._code(first, d), "axis": [float(x) for x in d], "axis_point": None, "face": first.index,
                "faces": [f.index for f in bad[:MAX_LISTED]], "count": len(bad), "face_type": first.type}

    def _code(self, f: _Face, d: np.ndarray) -> str:
        if f.kind == "plane":
            return "inclined_face"
        if f.kind in ("cylinder", "round") and f.type != "SurfaceOfRevolution":
            if 1.0 - float(f.axis @ d) ** 2 <= ANGLE_TOL ** 2 or f.type == "Sphere":
                return "section_changes"           # a cone, torus or sphere on the sweep axis: the section is not constant
            return "round_imprint_on_wall" if f.turn >= IMPRINT_MIN_TURN else "round_face_across"
        if f.points is not None and not len(f.points):
            return "unsampled_face"
        return "freeform_face"


REASONS = {
    "round_imprint_on_wall": "a round face (a hole or a boss) runs across the sweep direction: a round imprint on a wall",
    "round_face_across": "a round face (a fillet, a rounded edge or a segment of a hole or boss) runs across the sweep "
                         "direction",
    "inclined_face": "a flat face is neither normal nor parallel to the sweep direction (a chamfer, a draft or a taper)",
    "section_changes": "a conical, toroidal or spherical face changes the cross-section along the sweep direction",
    "freeform_face": "a free-form face is not ruled along the sweep direction",
    "unsampled_face": "a free-form face could not be evaluated",
    "open_along_axis": "the flat end faces do not close the body along the sweep direction",
    "revolve_touches_axis": "the body is a solid of revolution whose section touches the axis (a revolved mesh would "
                            "collapse there)",
    "no_axis": "the body has no flat face, cylinder or extruded face to take a sweep direction from",
}


def analyse_body(solid: Any, diag: float | None = None) -> dict[str, Any]:
    """The sweep report of one body (plain data, local face and edge indices from 1):

    {"class": one of SWEEP_CLASSES, "analysed": True,
     "axis": unit vector | None, "axis_point": a point of the revolve axis | None, "length": sweep length | None,
     "angle": degrees of the turn | None,
     "source_faces", "target_faces": the two ends (one_to_one: the caps at the bottom and at the top; stacked: every
         cap that faces against / along the axis; revolve: the two end faces of a partial turn, empty for a full one),
     "side_faces": the walls (the faces swept out by the boundary of the source); revolve: every turned face,
     "linking_edges": straight edges parallel to the axis; revolve: the circles about it,
     "cap_levels": [{"position" along the axis, "faces_down", "faces_up"}] from the bottom up (sweeps only),
     "sampled_faces": faces judged from sampled normals, "max_deviation": largest angle (radians) by which an accepted
         face misses its exact role, "touches_axis": revolve only,
     "also": [{"class", "axis", "axis_point", "cap_levels": count, "length", "angle", "touches_axis"}]: the other ways
         the body could be swept (a cylinder is a prism and a solid of revolution),
     "reason": None, or for class "none" {"code" (a key of REASONS), "axis": the best sweep direction tried,
         "face": the largest face in the way, "faces": up to MAX_LISTED of them, "count", "face_type"},
     "faces": face count, "surface_types": {type: count}}

    Order of preference: one_to_one, then stacked (fewest cap levels), then revolve. Among equal axes the one whose
    ends are single faces, then the longest sweep, then X before Y before Z."""
    body = _Body(solid, diag)
    types: dict[str, int] = {}
    for f in body.faces:
        types[f.type] = types.get(f.type, 0) + 1
    sweeps, miss = body.sweep_candidates()
    revolves = body.revolve_candidates()
    usable = sweeps + [r for r in revolves if not r["touches_axis"]]
    if usable:
        best = usable[0]
        report = {k: v for k, v in best.items() if not k.startswith("_")}
        report["also"] = [{"class": c["class"], "axis": c["axis"], "axis_point": c["axis_point"], "cap_levels": len(c["cap_levels"]),
                           "length": c["length"], "angle": c["angle"], "touches_axis": c["touches_axis"]}
                          for c in sweeps[1:] + revolves if c is not best]
        report["reason"] = None
    else:
        report = {"class": "none", "axis": None, "axis_point": None, "length": None, "angle": None, "source_faces": [],
                  "target_faces": [], "side_faces": [], "linking_edges": [], "cap_levels": [], "sampled_faces": [],
                  "max_deviation": 0.0, "touches_axis": None, "also": [], "reason": body.reason(miss, revolves)}
    report.update(analysed=True, faces=len(body.faces), surface_types=dict(sorted(types.items())))
    return report


def sweeps(solid: Any, diag: float | None = None) -> list[dict[str, Any]]:
    """Every axis along which the body is a prism or a stack of prisms, as reports like analyse_body's (class
    one_to_one or stacked), best first. MultiZone-lite (decompose.py) picks among them the axis that suits a block's
    neighbours; analyse_body gives the first."""
    good, _ = _Body(solid, diag).sweep_candidates()
    out = []
    for c in good:
        report = {k: v for k, v in c.items() if not k.startswith("_")}
        report.update(also=[], reason=None, analysed=True)
        out.append(report)
    return out


def analyse_shape(shape: Any) -> list[dict[str, Any]]:
    """analyse_body of every body of the shape, in kernel order."""
    return [analyse_body(s) for s in shapes.subshapes(shape, "body")]


def moved(report: dict[str, Any], matrix: list[float]) -> dict[str, Any]:
    """The report of the same body placed by a rigid 3x4 matrix (row-major, x -> R x + t): the axis and the axis point
    move, the cap positions shift, the local face and edge numbers stay. The axis is not made canonical again, so
    source and target stay the faces they are on the prototype."""
    a = np.array(matrix, dtype=float).reshape(3, 4)
    r, t = a[:, :3], a[:, 3]
    out = dict(report)

    def turn(v: Any) -> list[float] | None:
        # components within round-off of zero are zero: a quarter turn of Z is (0, 0, -1), not (-2e-16, -1e-16, -1)
        return None if v is None else [0.0 if abs(x) < 1e-12 else float(x) for x in r @ np.asarray(v, dtype=float)]

    out["axis"] = turn(report["axis"])
    if report.get("axis_point") is not None:
        out["axis_point"] = [float(x) for x in r @ np.asarray(report["axis_point"], dtype=float) + t]
    if report["axis"] is not None and report["cap_levels"]:
        shift = float(t @ np.asarray(out["axis"]))
        out["cap_levels"] = [{**row, "position": row["position"] + shift} for row in report["cap_levels"]]
    out["also"] = [{**c, "axis": turn(c["axis"]),
                    "axis_point": None if c.get("axis_point") is None else [float(x) for x in r @ np.asarray(c["axis_point"], dtype=float) + t]}
                   for c in report.get("also", [])]
    if report.get("reason"):
        reason = dict(report["reason"])
        reason["axis"] = turn(reason.get("axis"))
        if reason.get("axis_point") is not None:
            reason["axis_point"] = [float(x) for x in r @ np.asarray(reason["axis_point"], dtype=float) + t]
        out["reason"] = reason
    return out
