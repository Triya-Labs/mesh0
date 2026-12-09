"""Fastener recognition in assemblies (Wave D PR-D5, KERNEL_API 4): which bodies are bolts, screws, studs, nuts,
washers and threaded inserts, and which of them form a bolted joint. Imports OCP: worker processes only.

Three kinds of evidence, kept apart and reported per candidate:

name     the product name the CAD file gives the body ("Pan Head Screw DIN EN ISO 7045 - M3 x 6", "fastener_shcs_m3_8",
         "M3_45mm", "Hexagon Nut DIN 934"). Good evidence where the file comes from a standard-part library, absent on
         many files, never the rule.
shape    judged once per distinct shape (prototype), from the exact geometry: the body is a solid of revolution about
         one line as far as its mass goes (centre of mass on the line, equal transverse moments of inertia: a hexagon
         head or a cross recess keeps that, a bracket does not), and along that line it is
           bolt    a round shank and a wider head at one end,
           pin     one radius from end to end (studs, set screws, dowel pins, shafts),
           nut / washer / sleeve   a ring around a bore: thin (washer), about as high as its bore is wide (nut), or
                   longer (spacers, standoffs, threaded inserts).
         Shape alone is not usable: bearings are rings, shafts are pins and the copper via of a circuit board is a
         rivet (88 false hits on one real robot, about 157 on one motor drive).
context  judged per instance, in the assembly: what makes a bolt a bolt is the joint around it. Walking along the
         shank from under the head, the holes of the OTHER bodies that sit around it (coaxial, hole radius between 0.6
         and 2.0 shank radii) must
           1. start at the head: the first of them begins under the head, and it is narrower than the head (or than
              the washer under it), so something bears;
           2. follow one another without a gap, so that the preload has a closed path;
           3. belong to at least two bodies that are not washers: two clamped parts, or one part and a nut, an insert
              or the part with the thread.
         The shank may end in a nut, in an insert (a ring seated in a hole of its host body), in a hole drawn at the
         thread's diameter, or in the material of a body that has no hole drawn at all (found with one line cast
         through the body; CAD of printed parts and of servo horns is drawn like that). A screw whose head has a
         drive (a face that is not a surface of revolution: a slot, a hexagon socket, a cross recess) may span a gap
         to a hole at thread diameter; the bodies that sit loose in the gap are reported. A washer is a fastener part
         only next to the head or the nut; a thin ring between two clamped parts is a shim and stays clamped.
         A headless pin is a stud when a nut sits at one of its ends and the same walk, started under the nut,
         passes. Rings are members of the joint they are found on and nothing else: a ring whose outside sits in a
         round seat of another body is a bearing, a bushing or an insert, never a nut.

A bolt whose context passes becomes a group (bolt, washers, nut or insert, clamped bodies, the body with the thread)
with its axis, shank radius, grip length and the two rings (or the hole wall) its load goes through. A screw by its
name or its drive that is seated in ONE body and clamps nothing in the model (its counterpart is not modelled, or the
screw is drawn too short to reach it) becomes a group of its own kind, "seated_screw" with "joint" False: to be left
out of a mesh, never a connection. Groups are pre-selected for the Connections panel; a candidate without a group is
listed with the reason, and nothing is ever idealised here: this module only reports.

Known limit: a shaft with a round shoulder whose spacers and hubs form an unbroken stack up to a hole at shaft
diameter in a second body reads as a screw; the names of such parts are the only evidence against it.

Tolerances are relative to the shank radius r: 0.35 r for "begins under the head" and "without a gap" (models from
printed-part projects leave 0.1 to 0.3 mm of air under an M3 head), half a degree for "coaxial".

Indices: bodies are numbered from 0 in the order they are given; faces are numbered from 1 within their own body, in
shapes.subshapes order (the caller turns both into the tags of its report).
"""
from __future__ import annotations

import math
import re
import time
from typing import Any

import numpy as np

from . import _ocp as K
from . import shapes, signature

# ---- names ---------------------------------------------------------------------------------------------------------
_B, _E = r"(?<![A-Za-z])", r"(?![A-Za-z])"
# first match wins: a "Hexagon Nut DIN 934 - M3 x 0.5" is a nut although it also carries a thread size
NAME_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("washer", re.compile(_B + r"(?:washers?|unterlegscheibe|rondelle)" + _E + r"|" + _B + r"(?:din|iso)[ _-]?(?:125|127|9021|433|6798|7089|7090|7092|7093|7094)" + r"(?!\d)", re.I)),
    ("nut", re.compile(_B + r"(?:lock|hex|hexagon|flange|cap|wing|square|jam|nyloc)?[ _-]?nuts?" + _E + r"|" + _B + r"(?:mutter|ecrou)" + _E + r"|" + _B + r"(?:din|iso)[ _-]?(?:934|985|982|439|555|6923|4032|4033|4035|7040|10511)(?!\d)", re.I)),
    ("insert", re.compile(_B + r"(?:inserts?|helicoil|heat[ _-]?set)" + _E, re.I)),
    ("rivet", re.compile(_B + r"rivets?" + _E, re.I)),
    ("standoff", re.compile(_B + r"(?:stand[ _-]?offs?|hexagonal[ _-]spacer|hex[ _-]spacer)" + _E, re.I)),
    ("pin", re.compile(_B + r"(?:dowel(?:[ _-]?pins?)?|pins?|stift)" + _E + r"|" + _B + r"(?:din|iso)[ _-]?(?:6325|2338|8734|8752|1481)(?!\d)", re.I)),
    ("bolt", re.compile(_B + r"(?:screws?|bolts?|studs?|schraube|vis|shcs|bhcs|fhcs|fhs|shs|bhs|shss)" + _E + r"|" + _B + r"fasteners?" + _E
                        + r"|" + _B + r"(?:din|iso)[ _-]?(?:912|933|931|7991|7984|6912|84|85|963|965|7985|7380|4762|4014|4017|10642|7045|7046|1207|2009|14579|14580|14581|14583)(?!\d)"
                        + r"|" + _B + r"M\d+(?:[.,]\d+)?\s*[ _xX*×-]\s*\d+(?:[.,]\d+)?(?:_\d+)?\s*(?:mm)?" + _E, re.I)),
]
FASTENER_CLASSES = ("bolt", "pin", "nut", "washer", "insert", "rivet", "standoff")
_SUFFIX = re.compile(r"\s*\(\d+\)$")   # " (2)": the import's own suffix for bodies sharing a name


def name_class(name: str | None) -> str | None:
    """The fastener class a product name states ("bolt" for screws, bolts and studs, "nut", "washer", "pin",
    "insert", "rivet", "standoff"), or None."""
    text = _SUFFIX.sub("", (name or "").strip())
    if not text:
        return None
    for cls, pattern in NAME_RULES:
        if pattern.search(text):
            return cls
    return None


# ---- thresholds ----------------------------------------------------------------------------------------------------
AXIS_OFFSET = 2e-3         # centre of mass on the axis: of the body diagonal
AXIS_ISOTROPY = 0.03       # transverse moments of inertia equal within this
FULL_COVER = 0.98          # a round station: its cylinder pieces close around the axis
HEAD_STEP = 1.15           # "wider than the shank": radius over this many shank radii
BOLT_HEAD_MIN, BOLT_HEAD_MAX = 1.25, 3.6   # head radius in shank radii
BOLT_SHANK_SHARE = 0.3     # shank length (tip to under the head) of the whole length, at least
PIN_SLENDER = 1.5          # a pin is at least this many diameters long
WASHER_MAX_HEIGHT = 0.45   # washer: height over bore diameter, at most
NUT_MAX_HEIGHT = 1.6       # nut: height over bore diameter, at most (above: sleeve)
WASHER_MAX_OUTER, NUT_MAX_OUTER, SLEEVE_MAX_OUTER = 4.6, 3.2, 3.6   # outer radius in bore radii
HOLE_MIN, HOLE_MAX = 0.6, 2.0   # a hole belongs to the joint: its radius in shank radii (and under what bears on it)
BEARS = 0.97               # what bears on a hole is wider than the hole: hole radius under this share of its radius
EMBED_MIN = 1.0            # a shank end buried in a body without a hole counts from this many shank radii of length
THREAD_FIT = (0.7, 1.12)   # bore of a nut or an insert in shank radii (drawn at the core or the nominal diameter)
GAP_TOL = 0.35             # "bears" and "without a gap": in shank radii
COAXIAL_COS = math.cos(math.radians(0.5))
HOLE_COVER = 0.45          # a hole wall closes at least this share of the turn around the shank (the end of a slot)
SEAT_FIT = (0.85, 1.25)    # a ring is seated: a hole of another body of this share of its outer radius around it
SEAT_OFFSET = 0.15         # ... and centred on it within this share of that radius
BUDGET_S = 20.0            # the context tests of one import; candidates after that say "not analysed"
EDGE_SAMPLES = 9
RING_SAMPLES = 8           # points on the mid circle of a bearing ring, to find the faces that carry it


def _v(p: Any) -> np.ndarray:
    return np.array([p.X(), p.Y(), p.Z()], dtype=float)


# ---- one shape -----------------------------------------------------------------------------------------------------
def _round_faces(solid: Any) -> list[dict[str, Any]]:
    """Every cylinder and cone face of the body: axis, radii, extent along the axis, turn, whether it looks at its axis."""
    out = []
    for j, f in enumerate(shapes.subshapes(solid, "face"), start=1):
        f = K.as_face(f)
        s = K.BRepAdaptor_Surface(f)
        t = K.enum_name(s.GetType())
        if t not in ("GeomAbs_Cylinder", "GeomAbs_Cone"):
            continue
        u0, u1, v0, v1 = K.BRepTools.UVBounds_s(f)
        if t == "GeomAbs_Cylinder":
            g = s.Cylinder()
            r0 = r1 = float(g.Radius())
            z0, z1 = v0, v1
        else:
            g = s.Cone()
            sa = float(g.SemiAngle())
            r0, r1 = abs(g.RefRadius() + v0 * math.sin(sa)), abs(g.RefRadius() + v1 * math.sin(sa))
            z0, z1 = v0 * math.cos(sa), v1 * math.cos(sa)
        ax = g.Axis()
        p, d = _v(ax.Location()), _v(ax.Direction())
        um, vm = 0.5 * (u0 + u1), 0.5 * (v0 + v1)
        q, du, dv = K.gp_Pnt(), K.gp_Vec(), K.gp_Vec()
        s.D1(um, vm, q, du, dv)
        n = np.cross(_v(du), _v(dv))
        if f.Orientation() == K.TopAbs_REVERSED:
            n = -n
        radial = _v(q) - p
        radial -= float(radial @ d) * d
        if z0 > z1:
            z0, z1, r0, r1 = z1, z0, r1, r0
        out.append({"p": p, "d": d, "r0": r0, "r1": r1, "z0": float(z0), "z1": float(z1), "turn": float(abs(u1 - u0)),
                    "inward": float(n @ radial) < 0.0, "cone": t == "GeomAbs_Cone", "face": j})
    return out


def _lines(faces: list[dict[str, Any]], tol: float) -> list[dict[str, Any]]:
    """The faces grouped by the line they turn about. Each line: {"p", "d", "pieces": the faces with z measured
    along d from p}."""
    lines: list[dict[str, Any]] = []
    buckets: dict[tuple[int, int, int], list[int]] = {}
    for c in faces:
        d = c["d"]
        k = int(np.argmax(np.abs(d)))
        if d[k] < 0:
            d = -d
        key = tuple(int(round(float(x) * 1e5)) for x in d)
        found = None
        for i in buckets.get(key, []):
            ln = lines[i]
            w = c["p"] - ln["p"]
            if float(np.linalg.norm(w - float(w @ ln["d"]) * ln["d"])) <= tol and abs(abs(float(ln["d"] @ c["d"])) - 1.0) < 1e-9:
                found = ln
                break
        if found is None:
            found = {"p": c["p"], "d": d, "pieces": []}
            buckets.setdefault(key, []).append(len(lines))
            lines.append(found)
        sgn = 1.0 if float(found["d"] @ c["d"]) > 0 else -1.0
        off = float((c["p"] - found["p"]) @ found["d"])
        za, zb = off + sgn * c["z0"], off + sgn * c["z1"]
        ra, rb = c["r0"], c["r1"]
        if za > zb:
            za, zb, ra, rb = zb, za, rb, ra
        found["pieces"].append({"r0": ra, "r1": rb, "z0": za, "z1": zb, "turn": c["turn"], "inward": c["inward"],
                                "cone": c["cone"], "face": c["face"]})
    return lines


def _stations(pieces: list[dict[str, Any]], tol: float) -> list[dict[str, Any]]:
    """The pieces of one line merged into stations: stretches of one radius (cylinders) or one cone band, with the
    share of the turn they close ("cover", the least along the stretch) and their faces. A cylinder cut in two halves,
    or imprinted by its neighbours into several rings, is one station again."""
    out: list[dict[str, Any]] = []
    groups: dict[tuple[bool, bool, int, int], list[dict[str, Any]]] = {}
    scale = max((max(p["r0"], p["r1"]) for p in pieces), default=1.0) or 1.0
    q = lambda x: int(round(x / (1e-6 * scale)))  # noqa: E731
    for p in pieces:
        key = (p["inward"], p["cone"], q(min(p["r0"], p["r1"])), q(max(p["r0"], p["r1"])))
        groups.setdefault(key, []).append(p)
    for (inward, cone, _, _), ps in sorted(groups.items(), key=lambda kv: (kv[0][0], kv[0][1], kv[0][2], kv[0][3])):
        cuts = sorted({p["z0"] for p in ps} | {p["z1"] for p in ps})
        merged: list[float] = []
        for z in cuts:
            if not merged or z - merged[-1] > tol:
                merged.append(z)
        spans = []
        for a, b in zip(merged[:-1], merged[1:]):
            mid = 0.5 * (a + b)
            on = [p for p in ps if p["z0"] - tol <= mid <= p["z1"] + tol]
            if on:
                spans.append([a, b, sum(p["turn"] for p in on) / (2.0 * math.pi), {p["face"] for p in on}])
        run: list[Any] | None = None
        for a, b, cover, fs in spans:
            if run is not None and abs(a - run[1]) <= tol and (cover >= FULL_COVER) == (run[2] >= FULL_COVER):
                run[1], run[2] = b, min(run[2], cover)
                run[3] |= fs
            else:
                if run is not None:
                    out.append(run)
                run = [a, b, cover, set(fs)]
        if run is not None:
            out.append(run)
        for k in range(len(out)):
            if isinstance(out[k], list):
                a, b, cover, fs = out[k]
                ra = min(min(p["r0"], p["r1"]) for p in ps)
                rb = max(max(p["r0"], p["r1"]) for p in ps)
                lo = next((p for p in ps if abs(p["z0"] - a) <= tol), ps[0])
                out[k] = {"z0": float(a), "z1": float(b), "rmin": float(ra), "rmax": float(rb), "r_at_z0": float(lo["r0"]) if cone else float(ra),
                          "cover": float(min(cover, 1.0)), "inward": bool(inward), "cone": bool(cone), "faces": sorted(fs)}
    out.sort(key=lambda s: (s["z0"], s["rmin"], s["inward"]))
    return out


def _edge_points(solid: Any) -> np.ndarray:
    """Points on every edge of the body (ends and EDGE_SAMPLES - 2 between): the outline a solid of revolution with
    flats (hexagon heads, slots) is measured from."""
    pts = []
    for e in shapes.subshapes(solid, "edge"):
        e = K.as_edge(e)
        if K.BRep_Tool.Degenerated_s(e):
            continue
        c = K.BRepAdaptor_Curve(e)
        a, b = c.FirstParameter(), c.LastParameter()
        if not (math.isfinite(a) and math.isfinite(b)):
            continue
        for t in np.linspace(a, b, EDGE_SAMPLES):
            pts.append(_v(c.Value(float(t))))
    for v in shapes.subshapes(solid, "vertex"):
        pts.append(_v(K.BRep_Tool.Pnt_s(K.as_vertex(v))))
    return np.array(pts, dtype=float).reshape(-1, 3)


def _axis_of_revolution(lines: list[dict[str, Any]], centroid: np.ndarray, inertia: np.ndarray, diag: float) -> int | None:
    """The line the body is a solid of revolution about, as far as its mass goes; None when there is none."""
    best, best_area = None, 0.0
    top = float(np.max(np.abs(np.linalg.eigvalsh(inertia)))) or 1.0
    for i, ln in enumerate(lines):
        d = ln["d"]
        w = centroid - ln["p"]
        if float(np.linalg.norm(w - float(w @ d) * d)) > AXIS_OFFSET * diag:
            continue
        along = inertia @ d
        if float(np.linalg.norm(along - float(d @ along) * d)) > AXIS_ISOTROPY * top:
            continue
        e1 = np.cross(d, [1.0, 0.0, 0.0] if abs(d[0]) < 0.9 else [0.0, 1.0, 0.0])
        e1 /= np.linalg.norm(e1)
        e2 = np.cross(d, e1)
        m = np.array([[e1 @ inertia @ e1, e1 @ inertia @ e2], [e2 @ inertia @ e1, e2 @ inertia @ e2]])
        lo, hi = np.linalg.eigvalsh(m)
        if hi <= 0 or (hi - lo) > AXIS_ISOTROPY * hi:
            continue
        area = sum((p["z1"] - p["z0"]) * (p["r0"] + p["r1"]) * p["turn"] for p in ln["pieces"])
        if area > best_area:
            best, best_area = i, area
    return best


def _shape_class(stations: list[dict[str, Any]], z: np.ndarray, r: np.ndarray) -> dict[str, Any]:
    """Class of a solid of revolution from its stations on the axis and its outline (z along the axis, r from it).
    Lengths are in the axis's own coordinate. See the module text for the classes."""
    zmin, zmax, rmax = float(z.min()), float(z.max()), float(r.max())
    length = zmax - zmin
    out: dict[str, Any] = {"class": None, "length": length, "outer_radius": rmax, "z": [zmin, zmax]}
    if length <= 0 or rmax <= 0:
        return out
    eps = 1e-6 * max(length, rmax)
    full = [s for s in stations if s["cover"] >= FULL_COVER]
    bore = [s for s in full if s["inward"]]
    solid_out = [s for s in full if not s["inward"] and not s["cone"]]
    walls = [s for s in bore if not s["cone"]]
    if walls:
        rb = min(s["rmin"] for s in walls)
        inner = [s for s in bore if s["rmin"] <= 1.35 * rb]
        covered = _union([(s["z0"], s["z1"]) for s in inner], eps)
        span = sum(b - a for a, b in covered)
        # a ring: the bore runs through, and nothing of the body lies inside it
        if span >= 0.6 * length and not any(s["rmax"] < rb - eps for s in solid_out) and float(r.min()) >= 0.6 * rb:
            ratio, height = rmax / rb, length / (2.0 * rb)
            out.update(bore_radius=rb, bore=[min(a for a, _ in covered), max(b for _, b in covered)],
                       seat_radius=max((s["rmax"] for s in solid_out), default=None))
            if ratio >= 1.15:
                if height <= WASHER_MAX_HEIGHT and ratio <= WASHER_MAX_OUTER:
                    out["class"] = "washer"
                elif WASHER_MAX_HEIGHT < height <= NUT_MAX_HEIGHT and ratio <= NUT_MAX_OUTER:
                    out["class"] = "nut"
                elif height > NUT_MAX_HEIGHT and ratio <= SLEEVE_MAX_OUTER:
                    out["class"] = "sleeve"
            return out
    if not solid_out:
        return out
    # the shank: the longest round stretch among the thinnest ones; stretches of nearly its radius next to it (a
    # thread run-out, an undercut) belong to it
    thin = min(s["rmin"] for s in solid_out)
    cand = [s for s in solid_out if s["rmin"] <= 1.12 * thin]
    main = max(cand, key=lambda s: s["z1"] - s["z0"])
    rs = main["rmin"]
    wide = r > HEAD_STEP * rs
    if not wide.any():
        if (main["z1"] - main["z0"]) >= 0.6 * length and length >= PIN_SLENDER * 2.0 * rs:
            out.update({"class": "pin", "shank_radius": rs, "shank": [zmin, zmax]})
        return out
    zw0, zw1 = float(z[wide].min()), float(z[wide].max())
    mid = 0.5 * (main["z0"] + main["z1"])
    if zw0 < mid < zw1:
        return out        # wider on both sides of the shank: a shaft with two shoulders, a spool
    head_up = zw0 >= mid
    # a countersunk head is a cone that grows out of the shank: the hole it sits in starts where the cone starts
    cones = [s for s in full if s["cone"] and not s["inward"] and s["rmin"] <= 1.12 * rs and s["rmax"] >= BOLT_HEAD_MIN * rs
             and ((s["z0"] >= mid) if head_up else (s["z1"] <= mid))]
    if cones:
        c = cones[0]
        under = c["z0"] if head_up else c["z1"]
        seat = abs(c["z1"] - c["z0"])
    else:
        under = zw0 if head_up else zw1
        seat = 0.0
    tip = zmin if head_up else zmax
    shank_len = abs(under - tip)
    head_len = length - shank_len
    if (shank_len >= BOLT_SHANK_SHARE * length and shank_len >= 1.6 * rs and head_len > eps
            and BOLT_HEAD_MIN * rs <= rmax <= BOLT_HEAD_MAX * rs and (main["z1"] - main["z0"]) >= 0.3 * shank_len):
        out.update({"class": "bolt", "shank_radius": rs, "shank": [under, tip], "head_radius": rmax, "head_height": head_len,
                    "countersunk": bool(cones), "seat_height": seat, "head_up": head_up})
    return out


def _has_drive(solid: Any, p: np.ndarray, d: np.ndarray, under: float, head_up: bool, tol: float) -> bool:
    """Whether the head of a bolt-shaped body has a drive: a face in the head that is not a surface of revolution about
    the axis (the flats of a hexagon, the walls of a socket, a slot or a cross recess). A shaft shoulder has none."""
    for f in shapes.subshapes(solid, "face"):
        f = K.as_face(f)
        sf = K.BRepAdaptor_Surface(f)
        t = K.enum_name(sf.GetType())
        u0, u1, v0, v1 = K.BRepTools.UVBounds_s(f)
        mid = _v(sf.Value(0.5 * (u0 + u1), 0.5 * (v0 + v1)))
        z = float((mid - p) @ d)
        if (z <= under + tol) if head_up else (z >= under - tol):
            continue
        if t == "GeomAbs_Plane":
            if abs(float(_v(sf.Plane().Axis().Direction()) @ d)) < 0.999:
                return True
            continue
        axis = {"GeomAbs_Cylinder": lambda: sf.Cylinder().Axis(), "GeomAbs_Cone": lambda: sf.Cone().Axis(),
                "GeomAbs_Torus": lambda: sf.Torus().Axis()}.get(t)
        if axis is not None:
            ax = axis()
            w = _v(ax.Location()) - p
            if abs(abs(float(_v(ax.Direction()) @ d)) - 1.0) > 1e-6 or float(np.linalg.norm(w - float(w @ d) * d)) > tol:
                return True
        elif t == "GeomAbs_Sphere":
            w = _v(sf.Sphere().Location()) - p
            if float(np.linalg.norm(w - float(w @ d) * d)) > tol:
                return True
        else:
            return True     # a free-form face in the head: a recess as most libraries draw it
    return False


def _union(intervals: list[tuple[float, float]], tol: float) -> list[tuple[float, float]]:
    out: list[list[float]] = []
    for a, b in sorted(intervals):
        if out and a <= out[-1][1] + tol:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


def body_features(solid: Any, mass: dict[str, Any] | None = None) -> dict[str, Any]:
    """What recognition needs of one distinct shape, in the shape's own frame: {"diag", "lines": [{"p", "d",
    "stations": [...]}] (every line a cylinder or cone of the body turns about), "axis": index of the line the body
    is a solid of revolution about (None for most parts), "shape": _shape_class of it ({"class": None} otherwise),
    "planes": [{"face", "n", "c"}] its planar faces (outward normal, a point)}. Plain numbers and numpy arrays."""
    box = shapes.bbox(solid)
    diag = math.dist(box[:3], box[3:]) or 1.0
    lines = _lines(_round_faces(solid), 1e-6 * diag)
    for ln in lines:
        ln["stations"] = _stations(ln["pieces"], 1e-7 * diag)
    mp = mass or shapes.mass_properties(solid, 3)
    centroid = np.array(mp["centroid"], dtype=float)
    inertia = np.array(mp["inertia"], dtype=float).reshape(3, 3)
    inertia = 0.5 * (inertia + inertia.T)
    out: dict[str, Any] = {"diag": diag, "lines": lines, "axis": None, "shape": {"class": None}, "volume": float(mp["mass"])}
    k = _axis_of_revolution(lines, centroid, inertia, diag) if lines else None
    if k is not None:
        ln = lines[k]
        pts = _edge_points(solid)
        if len(pts):
            w = pts - ln["p"]
            z = w @ ln["d"]
            r = np.linalg.norm(w - np.outer(z, ln["d"]), axis=1)
            out["axis"] = k
            out["shape"] = sh = _shape_class(ln["stations"], z, r)
            if sh.get("class") == "bolt":
                sh["drive"] = _has_drive(solid, ln["p"], ln["d"], sh["shank"][0], sh.pop("head_up"), 1e-6 * diag)
    for ln in lines:
        del ln["pieces"]
    return out


def plane_faces(solid: Any) -> list[dict[str, Any]]:
    """The planar faces of a body: {"face": number from 1, "n": outward unit normal, "c": centre, "box": bounding box}."""
    out = []
    for j, f in enumerate(shapes.subshapes(solid, "face"), start=1):
        if signature.surface_type(f) != "Plane":
            continue
        f = K.as_face(f)
        pl = K.BRepAdaptor_Surface(f).Plane()
        n = _v(pl.Axis().Direction()) * (1.0 if pl.Direct() else -1.0)
        if f.Orientation() == K.TopAbs_REVERSED:
            n = -n
        box = K.Bnd_Box()
        K.BRepBndLib.Add_s(f, box, False)
        out.append({"face": j, "n": n, "c": _v(pl.Location()), "box": np.array(K.bbox_corners(box), dtype=float), "shape": f})
    return out


# ---- the assembly --------------------------------------------------------------------------------------------------
def _move(m: list[float] | None, p: np.ndarray, vector: bool = False) -> np.ndarray:
    if m is None:
        return p
    a = np.array(m, dtype=float).reshape(3, 4)
    return a[:, :3] @ p + (0.0 if vector else a[:, 3])


class _Scene:
    """The lines of all bodies in assembly coordinates, for the context tests."""

    def __init__(self, feats: dict[int, dict[str, Any]], proto: list[int], matrix: list[list[float] | None], solids: list[Any] | None = None):
        self.feats, self.proto, self.matrix = feats, proto, matrix
        self.solids = solids or []
        self._box: dict[int, np.ndarray] = {}
        self._boxes: np.ndarray | None = None
        self._classifier: dict[int, Any] = {}
        self._intersector: dict[int, Any] = {}
        body, line, P, D = [], [], [], []
        for i, p in enumerate(proto):
            for k, ln in enumerate(feats[p]["lines"]):
                if not any(s["inward"] for s in ln["stations"]) and feats[p]["axis"] != k:
                    continue
                body.append(i)
                line.append(k)
                P.append(_move(matrix[i], ln["p"]))
                D.append(_move(matrix[i], ln["d"], True))
        self.body = np.array(body, dtype=np.int64)
        self.line = np.array(line, dtype=np.int64)
        self.P = np.array(P, dtype=float).reshape(-1, 3)
        self.D = np.array(D, dtype=float).reshape(-1, 3)

    def box(self, p: int) -> np.ndarray:
        """Bounding box of prototype p in its own frame."""
        if p not in self._box:
            self._box[p] = np.array(shapes.bbox(self.solids[p]), dtype=float)
        return self._box[p]

    def classifier(self, p: int) -> Any:
        """The point-in-solid classifier of prototype p (built once: it indexes the faces of the body)."""
        if p not in self._classifier:
            self._classifier[p] = K.BRepClass3d_SolidClassifier(self.solids[p])
        return self._classifier[p]

    def intersector(self, p: int) -> Any:
        if p not in self._intersector:
            it = K.IntCurvesFace_ShapeIntersector()
            it.Load(self.solids[p], 1e-7)
            self._intersector[p] = it
        return self._intersector[p]

    def to_local(self, b: int, p: np.ndarray, vector: bool = False) -> np.ndarray:
        """A point (or direction) of the assembly in the frame of body b's prototype."""
        m = self.matrix[b]
        if m is None:
            return p
        a = np.array(m, dtype=float).reshape(3, 4)
        return a[:, :3].T @ (p if vector else p - a[:, 3])

    def near(self, lo: np.ndarray, hi: np.ndarray) -> list[int]:
        """Bodies whose box (in the assembly) meets the box lo..hi."""
        if self._boxes is None:
            rows = []
            for i, p in enumerate(self.proto):
                b = self.box(p)
                m = self.matrix[i]
                if m is not None:
                    a = np.array(m, dtype=float).reshape(3, 4)
                    c = np.array([[b[x], b[1 + y], b[2 + z]] for x in (0, 3) for y in (0, 3) for z in (0, 3)]) @ a[:, :3].T + a[:, 3]
                    b = np.concatenate([c.min(axis=0), c.max(axis=0)])
                rows.append(b)
            self._boxes = np.array(rows, dtype=float).reshape(-1, 6)
        hit = np.all(self._boxes[:, :3] <= hi, axis=1) & np.all(self._boxes[:, 3:] >= lo, axis=1)
        return [int(k) for k in np.nonzero(hit)[0]]

    def axis(self, i: int) -> tuple[np.ndarray, np.ndarray] | None:
        f = self.feats[self.proto[i]]
        if f["axis"] is None:
            return None
        ln = f["lines"][f["axis"]]
        return _move(self.matrix[i], ln["p"]), _move(self.matrix[i], ln["d"], True)

    def around(self, a: np.ndarray, u: np.ndarray, reach: float) -> np.ndarray:
        """Indices of the lines parallel to (a, u) and within reach of it."""
        if not len(self.P):
            return np.zeros(0, dtype=np.int64)
        par = np.abs(self.D @ u) >= COAXIAL_COS
        w = self.P - a
        off = np.linalg.norm(w - np.outer(w @ u, u), axis=1)
        return np.nonzero(par & (off <= reach))[0]


def _holes_on(scene: _Scene, i: int, a: np.ndarray, u: np.ndarray, rs: float, lo: float, hi: float) -> list[dict[str, Any]]:
    """The hole walls of the other bodies around the shank of body i: axis point a (under the head), direction u
    (towards the tip), radius rs, looked at for s in [lo, hi] along u. Each: {"body", "s0", "s1", "radius", "cone",
    "faces", "line"}, in walking order."""
    out = []
    for q in scene.around(a, u, (HOLE_MAX - 1.0 + 0.1) * rs):
        b = int(scene.body[q])
        if b == i:
            continue
        ln = scene.feats[scene.proto[b]]["lines"][int(scene.line[q])]
        p, d = scene.P[q], scene.D[q]
        sgn = 1.0 if float(d @ u) > 0 else -1.0
        base = float((p - a) @ u)
        w = p - a
        off = float(np.linalg.norm(w - float(w @ u) * u))
        for st in ln["stations"]:
            if not st["inward"] or st["cover"] < HOLE_COVER:
                continue
            if not (HOLE_MIN * rs <= st["rmin"] <= HOLE_MAX * rs):
                continue
            # the shank fits in the hole where it stands (a clearance hole lets it sit off centre), or the hole is
            # drawn at the core diameter and the two are centred
            if off > max(st["rmin"] - rs, 0.0) + 0.1 * rs:
                continue
            s0, s1 = base + sgn * st["z0"], base + sgn * st["z1"]
            if s0 > s1:
                s0, s1 = s1, s0
            if s1 <= lo or s0 >= hi:
                continue
            out.append({"body": b, "s0": max(s0, lo), "s1": min(s1, hi), "full": [s0, s1], "radius": st["rmin"], "cone": st["cone"],
                        "faces": st["faces"], "line": int(q)})
    out.sort(key=lambda h: (h["s0"], h["s1"], h["body"]))
    return out


def _ring_on(scene: _Scene, b: int, a: np.ndarray, u: np.ndarray, rs: float) -> dict[str, Any] | None:
    """The shape of body b when it is a ring around the axis (a, u): its class entry, or None."""
    f = scene.feats[scene.proto[b]]
    sh = f["shape"]
    if sh.get("class") not in ("washer", "nut", "sleeve"):
        return None
    ax = scene.axis(b)
    if ax is None or abs(float(ax[1] @ u)) < COAXIAL_COS:
        return None
    w = ax[0] - a
    if float(np.linalg.norm(w - float(w @ u) * u)) > max(sh["bore_radius"] - rs, 0.0) + 0.1 * rs:
        return None
    return sh


def _seat_of(scene: _Scene, b: int) -> int | None:
    """Whether ring b sits in a round seat or pocket of another body (a bearing, a bushing, a pressed insert): a hole
    of that body, coaxial, of 0.85 to 1.25 of the ring's outer radius, around at least half of its height. (A nut in
    a counterbore that leaves room for a socket wrench is not seated.) Returns that body, or None."""
    sh = scene.feats[scene.proto[b]]["shape"]
    ro = sh.get("outer_radius")
    ax = scene.axis(b)
    if not ro or ax is None:
        return None
    a, u = ax
    f = scene.feats[scene.proto[b]]
    ln = f["lines"][f["axis"]]
    z0, z1 = sh["z"]
    origin = float((_move(scene.matrix[b], ln["p"]) - a) @ u)
    for q in scene.around(a, u, SEAT_OFFSET * ro + 1e-9):
        o = int(scene.body[q])
        if o == b:
            continue
        other = scene.feats[scene.proto[o]]["lines"][int(scene.line[q])]
        sgn = 1.0 if float(scene.D[q] @ u) > 0 else -1.0
        base = float((scene.P[q] - a) @ u) - origin
        for st in other["stations"]:
            if not st["inward"] or st["cone"] or st["cover"] < FULL_COVER or not (SEAT_FIT[0] * ro <= st["rmin"] <= SEAT_FIT[1] * ro):
                continue
            s0, s1 = sorted((base + sgn * st["z0"], base + sgn * st["z1"]))
            if min(s1, z1) - max(s0, z0) >= 0.5 * (z1 - z0):
                return o
    return None


def _seated(scene: _Scene, b: int) -> bool:
    return _seat_of(scene, b) is not None


def _inside(scene: "_Scene", b: int, point: np.ndarray) -> bool:
    """Whether a point of the assembly lies in the material of body b."""
    point = scene.to_local(b, point)
    box = scene.box(scene.proto[b])
    if np.any(point < box[:3]) or np.any(point > box[3:]):
        return False
    c = scene.classifier(scene.proto[b])
    c.Perform(K.gp_Pnt(float(point[0]), float(point[1]), float(point[2])), 1e-7)
    return c.State() == K.TopAbs_IN


def _material_along(scene: "_Scene", b: int, a: np.ndarray, u: np.ndarray, s0: float, s1: float) -> list[tuple[float, float]]:
    """The stretches of the line a + s u, s in [s0, s1], that lie in the material of body b: one cast of the line
    through the faces of the body, each stretch then confirmed at its middle by the point classifier."""
    p = scene.to_local(b, a)
    d = scene.to_local(b, u, True)
    hit = scene.intersector(scene.proto[b])
    reach = float(np.linalg.norm(scene.box(scene.proto[b])[3:] - scene.box(scene.proto[b])[:3])) + abs(s0) + abs(s1) + 1.0
    hit.Perform(K.gp_Lin(K.gp_Pnt(float(p[0]), float(p[1]), float(p[2])), K.gp_Dir(float(d[0]), float(d[1]), float(d[2]))), s0 - reach, s1 + reach)
    if not hit.IsDone() or hit.NbPnt() == 0:
        return []
    cuts = sorted({round(float(hit.WParameter(k)), 9) for k in range(1, hit.NbPnt() + 1)})
    out = []
    for lo, hi in zip(cuts[:-1], cuts[1:]):
        lo2, hi2 = max(lo, s0), min(hi, s1)
        if hi2 - lo2 <= 1e-9:
            continue
        if _inside(scene, b, a + 0.5 * (lo2 + hi2) * u):
            if out and abs(out[-1][1] - lo2) <= 1e-9:
                out[-1] = (out[-1][0], hi2)
            else:
                out.append((lo2, hi2))
    return out


def _embedded(scene: "_Scene", i: int, a: np.ndarray, u: np.ndarray, rs: float, start: float, reach: float,
              skip: set[int]) -> dict[str, Any] | None:
    """The body the end of a shank is buried in, where the CAD model draws no hole for it (a self-tapping screw in
    plastic, a simplified part, a part turned out of line with its holes): the axis from start on lies in its
    material, for at least EMBED_MIN shank radii and beginning within the gap tolerance of start. None otherwise."""
    if reach - start < EMBED_MIN * rs:
        return None
    ends = np.array([a + start * u, a + reach * u])
    for b in scene.near(ends.min(axis=0), ends.max(axis=0)):
        if b == i or b in skip:
            continue
        for lo, hi in _material_along(scene, b, a, u, start, reach):
            if lo <= start + GAP_TOL * rs and hi - lo >= EMBED_MIN * rs:
                return {"body": b, "role": "threaded", "s0": lo, "s1": hi, "ring": None, "radius": rs, "faces": [], "embedded": True}
    return None


def _walk(scene: _Scene, i: int, a: np.ndarray, u: np.ndarray, rs: float, reach: float, head_room: float,
          taken: set[int], bearing_radius: float, bridge: bool = False) -> dict[str, Any]:
    """Walk along a shank from under its head (s = 0 at a, towards u, to s = reach): the members of the joint, or the
    reason there is none. head_room: how far before s = 0 the seat of a countersunk head may start. bearing_radius:
    the radius of the head (or nut) the walk starts under. bridge (a head with a drive): where the holes stop
    following one another, the walk goes on to the next hole that fits the shank like a thread (a screw that spans a
    gap, or carries loose rollers, into its nut or insert); what it passed on the way is reported as "loose"."""
    tol = GAP_TOL * rs
    holes = _holes_on(scene, i, a, u, rs, -head_room - tol, reach + tol)
    holes = [h for h in holes if h["body"] not in taken]
    chain: list[dict[str, Any]] = []
    front: float | None = None
    gap = None
    loose: list[int] = []
    bridged = 0.0
    for k, h in enumerate(holes):
        if front is None:
            if h["s0"] > tol:
                gap = h["s0"]
                break
        elif h["s0"] > front + tol:
            if not bridge or bridged:
                break
            ahead = next((o for o in holes[k:] if THREAD_FIT[0] * rs <= o["radius"] <= THREAD_FIT[1] * rs and not o["cone"]
                          and min(o["s1"], reach) - o["s0"] >= EMBED_MIN * rs and o["body"] not in {c["body"] for c in chain}
                          and (_ring_on(scene, o["body"], a, u, rs) or {}).get("class") != "washer"
                          and _is_thread_end(scene, o, a, u, rs)), None)
            if ahead is None:
                break
            for o in holes[k:]:
                if o is ahead:
                    break
                if o["body"] not in loose and o["body"] != ahead["body"] and o["body"] not in {c["body"] for c in chain}:
                    loose.append(o["body"])
            bridged = ahead["s0"] - front
            front = ahead["s1"]
            chain.append(ahead)
            # the walk ends in the thread it found
            break
        front = h["s1"] if front is None else max(front, h["s1"])
        chain.append(h)
    order: list[int] = []
    spans: dict[int, list[float]] = {}
    for h in chain:
        if h["body"] not in spans:
            order.append(h["body"])
            spans[h["body"]] = [h["s0"], h["s1"]]
        else:
            spans[h["body"]] = [min(spans[h["body"]][0], h["s0"]), max(spans[h["body"]][1], h["s1"])]
    members = []
    wide = bearing_radius   # what the next solid member has to be narrower than: the head, or the washers under it
    for b in order:
        ring = _ring_on(scene, b, a, u, rs)
        role = "clamped"
        radius = min(h["radius"] for h in chain if h["body"] == b)
        if ring is not None and ring["class"] == "washer" and ring["bore_radius"] >= 0.9 * rs and radius < BEARS * wide:
            role = "washer"
            wide = max(wide, ring["outer_radius"])
        members.append({"body": b, "role": role, "s0": spans[b][0], "s1": spans[b][1], "ring": ring, "radius": radius,
                        "faces": sorted({f for h in chain if h["body"] == b for f in h["faces"]})})
    # a threaded insert pressed into its part is where the screw ends: the hole of that part behind it is not the
    # joint. (A bearing is seated the same way, but the shank goes on from it into a third body.)
    for k, m in enumerate(members):
        r = m["ring"]
        if m["role"] == "washer" or r is None or r["class"] not in ("nut", "sleeve") or not (THREAD_FIT[0] * rs <= r["bore_radius"] <= THREAD_FIT[1] * rs):
            continue
        host = _seat_of(scene, m["body"])
        if host is None or any(o["body"] != host for o in members[k + 1:]):
            continue
        del members[k + 1:]
        front = m["s1"]
        break
    solid = [m for m in members if m["role"] != "washer"]
    if solid and solid[0]["radius"] >= BEARS * wide:
        # the head would pass through the first hole: it bears on nothing
        return {"ok": False, "code": "head_through", "members": []}
    # the end of the shank in a body that has no hole for it
    end = max(front if front is not None else 0.0, 0.0)
    if gap is None or not chain:
        buried = _embedded(scene, i, a, u, rs, end, reach, taken | ({solid[-1]["body"]} if solid else set()))
        if buried is not None and (chain or end <= tol):
            members.append(buried)
            solid.append(buried)
            front = reach
    if not solid:
        if gap is not None:
            return {"ok": False, "code": "head_gap", "gap": gap, "members": []}
        return {"ok": False, "code": "washers_only" if members else "no_hole", "members": members}
    last = solid[-1]
    ring = last["ring"]
    if ring is not None and ring["class"] in ("nut", "sleeve") and THREAD_FIT[0] * rs <= ring["bore_radius"] <= THREAD_FIT[1] * rs:
        if ring["class"] == "nut" and not _seated(scene, last["body"]):
            last["role"] = "nut"
        else:
            last["role"] = "insert"
    else:
        last["role"] = "threaded"
    # washers after the last solid member would hang in the air
    while members and members[-1]["role"] == "washer":
        members.pop()
    # a washer is a fastener part next to the head or next to the nut; between two clamped parts it is a shim, which
    # stays in the stack
    for k, m in enumerate(members):
        if m["role"] != "washer":
            continue
        at_head = all(o["role"] == "washer" for o in members[:k])
        at_nut = last["role"] == "nut" and all(o["role"] == "washer" or o is last for o in members[k + 1:])
        if not (at_head or at_nut):
            m["role"] = "shim"
    for m in members:
        if m["role"] == "shim":
            m["role"] = "clamped"
    solid = [m for m in members if m["role"] != "washer"]
    if len({m["body"] for m in solid}) < 2:
        return {"ok": False, "code": "one_body", "members": members, "end": front}
    return {"ok": True, "members": members, "end": front, "loose": [b for b in loose if b not in {m["body"] for m in members}],
            "bridged": bridged}


def _is_thread_end(scene: _Scene, h: dict[str, Any], a: np.ndarray, u: np.ndarray, rs: float) -> bool:
    """Whether the hole h, met after a gap, can be where a screw ends: a nut, an insert, or a plain part (not a
    loose sleeve or roller on the shank)."""
    ring = _ring_on(scene, h["body"], a, u, rs)
    if ring is None:
        return True
    return ring["class"] == "nut" or _seated(scene, h["body"])


def _find_plane_faces(scene_planes: Any, b: int, centre: np.ndarray, normal: np.ndarray, inner: float, outer: float, tol: float,
                      to_local: Any = None) -> list[int]:
    """Planar faces of body b that lie in the plane (centre, normal), look along normal and carry the ring between
    the radii inner and outer: a face counts when a point of the ring's mid circle lies on it. So a face that an
    import has split along the footprint of the washer gives the footprint alone, and an unsplit face gives itself."""
    rows = [pf for pf in scene_planes(b) if float(pf["n"] @ normal) >= 1.0 - 1e-6 and abs(float((pf["c"] - centre) @ normal)) <= tol]
    if not rows:
        return []
    e1 = np.cross(normal, [1.0, 0.0, 0.0] if abs(normal[0]) < 0.9 else [0.0, 1.0, 0.0])
    e1 /= np.linalg.norm(e1)
    e2 = np.cross(normal, e1)
    mid = 0.5 * (inner + outer)
    ring = [centre + mid * (math.cos(t) * e1 + math.sin(t) * e2) for t in (2.0 * math.pi * (k + 0.37) / RING_SAMPLES for k in range(RING_SAMPLES))]
    out = []
    for pf in rows:
        lo, hi = pf["box"][:3] - tol, pf["box"][3:] + tol
        pts = [q for q in ring if np.all(q >= lo) and np.all(q <= hi)]
        for q in pts:
            ql = q if to_local is None else to_local(b, q)
            cl = K.BRepClass_FaceClassifier(pf["shape"], K.gp_Pnt(*[float(v) for v in ql]), 1e-6)
            if cl.State() in (K.TopAbs_IN, K.TopAbs_ON):
                out.append(pf["face"])
                break
    return out


def analyse(solids: list[Any], names: list[str], proto: list[int] | None = None, matrix: list[list[float]] | None = None,
            budget_s: float = BUDGET_S, mass: dict[int, dict[str, Any]] | None = None) -> dict[str, Any]:
    """Recognise the fasteners of an assembly.

    solids: the bodies, in the caller's order. names: their product names ("" when the file gives none). proto /
    matrix (instanced imports): for every body the index of its prototype body and the 3x4 row-major rigid matrix
    taking the prototype onto it; shapes are then judged once per prototype. Without them every body is its own
    prototype. mass: {prototype index: shapes.mass_properties(solid, 3)} where the caller has them already.

    Returns {"candidates": [...], "groups": [...], "summary": {...}}:
    candidate: {"body", "class": "bolt" | "pin" | "nut" | "washer" | "insert" | "sleeve" | "rivet" | "standoff",
      "name_class", "shape_class", "by_name", "by_shape", "context": "passed" | "member" | "failed" | "not_analysed",
      "reason": code when not passed, "detail": numbers behind the reason, "group": index into groups or None,
      "preselected", "axis": {"point", "direction"} | None, "shank_radius", "length"}.
    group: {"kind": "bolt_nut" | "screw" | "stud_nut" | "seated_screw" (named a screw, seated in one body, clamps
      nothing in this model: "joint" False), "joint", "bolt", "washers", "washers_head" (those under the head; a stud:
      under its nut), "nut", "insert", "clamped", "threaded",
      "bodies": the fastener bodies an idealisation would take out, "axis": {"point": under the head, "direction":
      head to tip}, "shank_radius", "shank_length", "head_radius", "countersunk", "grip_length",
      "bearing": [{"side": "head" | "nut" | "thread", "kind": "ring" | "cone" | "wall" | "embedded" (no hole drawn), "body", "faces", "centre",
      "normal", "inner_radius", "outer_radius", "length"}], "preselected": True}.
    summary: counts, "seconds", "prototypes", "budget_s" when the budget ran out."""
    t0 = time.monotonic()
    n = len(solids)
    proto = list(range(n)) if proto is None else list(proto)
    mats: list[list[float] | None] = [None] * n if matrix is None else [None if i == p else list(matrix[i]) for i, p in enumerate(proto)]
    feats: dict[int, dict[str, Any]] = {}
    errors = 0
    for p in sorted(set(proto)):
        try:
            feats[p] = body_features(solids[p], (mass or {}).get(p))
        except Exception:   # one odd body must not cost the others their verdict
            feats[p] = {"diag": 1.0, "lines": [], "axis": None, "shape": {"class": None}, "volume": 0.0}
            errors += 1
    scene = _Scene(feats, proto, mats, solids)
    planes: dict[int, list[dict[str, Any]]] = {}

    def planes_of(b: int) -> list[dict[str, Any]]:
        if b not in planes:
            rows = plane_faces(solids[proto[b]])
            m = mats[b]
            if m is not None:
                a = np.array(m, dtype=float).reshape(3, 4)
                moved = []
                for pf in rows:
                    box = pf["box"]
                    corners = np.array([[box[x], box[1 + y], box[2 + z]] for x in (0, 3) for y in (0, 3) for z in (0, 3)]) @ a[:, :3].T + a[:, 3]
                    moved.append({"face": pf["face"], "n": a[:, :3] @ pf["n"], "c": a[:, :3] @ pf["c"] + a[:, 3],
                                  "box": np.concatenate([corners.min(axis=0), corners.max(axis=0)]), "shape": pf["shape"]})
                rows = moved
            planes[b] = rows
        return planes[b]

    name_cls = [name_class(nm) for nm in names]
    cands: dict[int, dict[str, Any]] = {}

    def candidate(i: int) -> dict[str, Any]:
        if i not in cands:
            sh = feats[proto[i]]["shape"]
            cands[i] = {"body": i, "class": name_cls[i] or sh.get("class"), "name_class": name_cls[i], "shape_class": sh.get("class"),
                        "by_name": name_cls[i] is not None, "by_shape": sh.get("class") is not None, "context": "failed", "reason": None,
                        "detail": {}, "group": None, "preselected": False, "axis": None, "shank_radius": sh.get("shank_radius"),
                        "length": sh.get("length")}
        return cands[i]

    groups: list[dict[str, Any]] = []
    taken: set[int] = set()       # fastener bodies already in a group
    out_of_time = False

    def frame(i: int) -> tuple[np.ndarray, np.ndarray, dict[str, Any]]:
        f = feats[proto[i]]
        ln, sh = f["lines"][f["axis"]], f["shape"]
        under, tip = sh["shank"]
        d = ln["d"] if tip > under else -ln["d"]
        a = _move(mats[i], ln["p"] + under * ln["d"])
        return a, _move(mats[i], d, True), sh

    def make_group(i: int, a: np.ndarray, u: np.ndarray, sh: dict[str, Any], res: dict[str, Any], kind: str, head: dict[str, Any]) -> None:
        rs = sh["shank_radius"]
        members = res["members"]
        tol = GAP_TOL * rs
        washers = [m["body"] for m in members if m["role"] == "washer"]
        solid = [m for m in members if m["role"] != "washer"]
        last = solid[-1]
        first = solid[0]
        under_head = [m["body"] for m in members if m["role"] == "washer" and m["s1"] <= first["s0"] + tol]
        outer_head = max([head["radius"]] + [m["ring"]["outer_radius"] for m in members if m["role"] == "washer" and m["s1"] <= first["s0"] + tol])
        bearing = []
        c0 = a + max(first["s0"], 0.0) * u
        if head.get("countersunk") and not any(m["role"] == "washer" and m["s1"] <= first["s0"] + tol for m in members):
            bearing.append({"side": head["side"], "kind": "cone", "body": first["body"], "faces": first["faces"], "centre": a.tolist(),
                            "normal": (-u).tolist(), "inner_radius": first["radius"], "outer_radius": head["radius"], "length": head.get("seat", 0.0)})
        else:
            bearing.append({"side": head["side"], "kind": "ring", "body": first["body"],
                            "faces": _find_plane_faces(planes_of, first["body"], c0, -u, first["radius"], outer_head, tol, scene.to_local),
                            "centre": c0.tolist(),
                            "normal": (-u).tolist(), "inner_radius": first["radius"], "outer_radius": outer_head, "length": 0.0})
        if kind == "seated_screw":
            grip = 0.0
        elif last["role"] == "nut":
            prev = solid[-2]
            c1 = a + prev["s1"] * u
            outer = max([last["ring"]["outer_radius"]] + [m["ring"]["outer_radius"] for m in members if m["role"] == "washer" and m["s0"] >= prev["s1"] - tol])
            bearing.append({"side": "nut", "kind": "ring", "body": prev["body"], "faces": _find_plane_faces(planes_of, prev["body"], c1, u, prev["radius"], outer, tol, scene.to_local),
                            "centre": c1.tolist(), "normal": u.tolist(), "inner_radius": prev["radius"], "outer_radius": outer, "length": 0.0})
            grip = prev["s1"] - max(first["s0"], 0.0)
        else:
            s0 = max(last["s0"], 0.0)
            s1 = min(last["s1"], abs(sh["shank"][1] - sh["shank"][0]))
            bearing.append({"side": "thread", "kind": "embedded" if last.get("embedded") else "wall", "body": last["body"], "faces": last["faces"],
                            "centre": (a + s0 * u).tolist(), "normal": u.tolist(), "inner_radius": last["radius"], "outer_radius": last["radius"],
                            "length": max(s1 - s0, 0.0)})
            grip = s0 - max(first["s0"], 0.0)
        joint = kind != "seated_screw"
        nut = last["body"] if joint and last["role"] == "nut" else None
        insert = last["body"] if joint and last["role"] == "insert" else None
        fastener_bodies = [i] + washers + ([nut] if nut is not None else []) + ([head["nut"]] if head.get("nut") is not None else [])
        g = {"kind": kind, "joint": joint, "bolt": i, "washers": washers, "washers_head": under_head,
             "nut": nut if nut is not None else head.get("nut"), "insert": insert,
             "clamped": [m["body"] for m in solid if m["role"] == "clamped"] if joint else [],
             "threaded": last["body"] if not joint or last["role"] in ("threaded", "insert") else None,
             "bodies": fastener_bodies, "axis": {"point": a.tolist(), "direction": u.tolist()}, "shank_radius": rs,
             "shank_length": abs(sh["shank"][1] - sh["shank"][0]), "head_radius": head["radius"], "countersunk": bool(head.get("countersunk")),
             "grip_length": max(grip, 0.0), "bearing": bearing, "preselected": True,
             "loose": list(res.get("loose") or []), "gap": float(res.get("bridged") or 0.0), "drive": bool(sh.get("drive"))}
        gi = len(groups)
        groups.append(g)
        for b in fastener_bodies:
            taken.add(b)
            c = candidate(b)
            c.update(context="passed" if b == i else "member", reason=None, detail={}, group=gi, preselected=True)
            if b != i:
                role = "nut" if b == g["nut"] else "washer"
                c["class"] = c["name_class"] or role
        if insert is not None:
            c = candidate(insert)
            c.update(context="member", reason="stays", group=gi)   # an insert stays in its part: listed, not taken out
            c["class"] = c["name_class"] or "insert"

    # bolts first (in body order), then the headless pins that carry a nut
    for i in range(n):
        sh = feats[proto[i]]["shape"]
        if sh.get("class") != "bolt":
            continue
        c = candidate(i)
        a, u, _ = frame(i)
        c["axis"] = {"point": a.tolist(), "direction": u.tolist()}
        if out_of_time or time.monotonic() - t0 > budget_s:
            out_of_time = True
            c.update(context="not_analysed", reason="budget")
            continue
        rs = sh["shank_radius"]
        res = _walk(scene, i, a, u, rs, abs(sh["shank"][1] - sh["shank"][0]), sh.get("seat_height", 0.0), taken, sh["head_radius"],
                    bridge=bool(sh.get("drive")))
        head = {"side": "head", "radius": sh["head_radius"], "countersunk": sh.get("countersunk"), "seat": sh.get("seat_height", 0.0)}
        if res["ok"]:
            make_group(i, a, u, sh, res, "bolt_nut" if res["members"][-1]["role"] == "nut" else "screw", head)
        elif res["code"] == "one_body" and (name_cls[i] == "bolt" or sh.get("drive")):
            # a screw by its name or its drive, seated in one body, with nothing to clamp in this model: pre-selected
            # to be left out, never a joint
            make_group(i, a, u, sh, res, "seated_screw", head)
        else:
            c.update(context="failed", reason=res["code"], detail=_detail(res, rs))
    for i in range(n):
        sh = feats[proto[i]]["shape"]
        if sh.get("class") != "pin" or i in taken:
            continue
        if out_of_time or time.monotonic() - t0 > budget_s:
            out_of_time = True
            if name_cls[i] is not None:
                candidate(i).update(context="not_analysed", reason="budget")
            continue
        found = _stud(scene, i, feats, proto, mats, taken)
        if found is None:
            if name_cls[i] is not None:
                f = feats[proto[i]]
                ln = f["lines"][f["axis"]]
                candidate(i).update(context="failed", reason="no_nut",
                                    axis={"point": _move(mats[i], ln["p"] + sh["shank"][0] * ln["d"]).tolist(),
                                          "direction": _move(mats[i], ln["d"], True).tolist()})
            continue
        a, u, res, nut_body, nut_ring = found
        candidate(i)["axis"] = {"point": a.tolist(), "direction": u.tolist()}
        make_group(i, a, u, {**sh, "shank": [0.0, res["reach"]]}, res, "stud_nut",
                   {"side": "nut", "radius": nut_ring["outer_radius"], "nut": nut_body})
    # everything the file names as a fastener is listed, also where the shape said nothing; a named washer, spacer or
    # standoff that a joint clamps or ends in is a member of that joint and stays in the model
    part_of: dict[int, int] = {}
    for gi, g in enumerate(groups):
        for b in g["clamped"] + ([g["threaded"]] if g["threaded"] is not None else []):
            part_of.setdefault(b, gi)
    for i in range(n):
        if name_cls[i] is None or (i in cands and cands[i]["context"] != "failed"):
            continue
        c = candidate(i)
        sh = feats[proto[i]]["shape"]
        if i in part_of and not c["preselected"]:
            c.update(context="member", reason="stays", group=part_of[i])
        elif c["reason"] is None and sh.get("class") in ("washer", "nut", "sleeve"):
            c.update(context="failed", reason="no_bolt")
        elif c["reason"] is None and sh.get("class") is None:
            c.update(context="failed", reason="shape")
    rows = [cands[i] for i in sorted(cands)]
    by_class: dict[str, int] = {}
    for c in rows:
        by_class[c["class"] or "unknown"] = by_class.get(c["class"] or "unknown", 0) + 1
    summary: dict[str, Any] = {"bodies": n, "prototypes": len(feats), "candidates": len(rows), "groups": len(groups),
                               "preselected_bodies": len(taken), "named": sum(1 for x in name_cls if x is not None),
                               "by_class": dict(sorted(by_class.items())),
                               "not_preselected": sum(1 for c in rows if not c["preselected"] and c["context"] != "member"),
                               "seconds": round(time.monotonic() - t0, 3)}
    if errors:
        summary["shape_errors"] = errors
    if out_of_time:
        summary["budget_s"] = budget_s
    return {"candidates": rows, "groups": groups, "summary": summary}


def _detail(res: dict[str, Any], rs: float) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if "gap" in res:
        out["gap"] = float(res["gap"])
    bodies = []
    for m in res.get("members", []):
        if m["body"] not in bodies:
            bodies.append(m["body"])
    if bodies:
        out["bodies"] = bodies
    return out


def _stud(scene: _Scene, i: int, feats: dict[int, dict[str, Any]], proto: list[int], mats: list[list[float] | None],
          taken: set[int]) -> tuple[np.ndarray, np.ndarray, dict[str, Any], int, dict[str, Any]] | None:
    """A headless pin with a nut at one end: (point under the nut, direction away from it, walk result, nut body,
    nut shape), or None."""
    f = feats[proto[i]]
    ln, sh = f["lines"][f["axis"]], f["shape"]
    rs = sh["shank_radius"]
    z0, z1 = sh["shank"]
    p0 = _move(mats[i], ln["p"] + z0 * ln["d"])
    d = _move(mats[i], ln["d"], True)
    length = z1 - z0
    tol = GAP_TOL * rs
    holes = [h for h in _holes_on(scene, i, p0, d, rs, -tol, length + tol) if h["body"] not in taken]
    for h in holes:
        ring = _ring_on(scene, h["body"], p0, d, rs)
        if ring is None or ring["class"] != "nut" or not (THREAD_FIT[0] * rs <= ring["bore_radius"] <= THREAD_FIT[1] * rs):
            continue
        ax = scene.axis(h["body"])
        fb = feats[proto[h["body"]]]
        centre = float((_move(mats[h["body"]], fb["lines"][fb["axis"]]["p"]) - p0) @ d)
        sgn = 1.0 if float(ax[1] @ d) > 0 else -1.0
        n0, n1 = sorted((centre + sgn * ring["z"][0], centre + sgn * ring["z"][1]))
        # at an end of the pin: the pin stands out of the nut by no more than two diameters, and nothing else sits there
        for end, inner, outward in ((0.0, n1, -1.0), (length, n0, 1.0)):
            stick = (n0 - end) if outward < 0 else (end - n1)
            if stick < -tol or stick > 4.0 * rs:
                continue
            beyond = [o for o in holes if o["body"] != h["body"] and ((o["s1"] <= n0 + tol) if outward < 0 else (o["s0"] >= n1 - tol))]
            if beyond or _seated(scene, h["body"]):
                continue
            a = p0 + inner * d
            u = d * (-outward)
            reach = (length - inner) if outward < 0 else inner
            res = _walk(scene, i, a, u, rs, reach, 0.0, taken | {h["body"]}, ring["outer_radius"])
            if res["ok"] and any(m["ring"] is None or m["ring"]["class"] != "nut" for m in res["members"] if m["role"] != "washer"):
                res["reach"] = reach
                return a, u, res, h["body"], ring
    return None


REASONS = {
    "no_hole": "no hole of another body sits around its shank",
    "head_gap": "its head does not bear: the first hole around the shank starts away from the head",
    "head_through": "its head does not bear: the hole under it is as wide as the head",
    "one_body": "its shank passes through one body only, with no nut and no second body to clamp",
    "washers_only": "only washers sit on its shank",
    "no_nut": "a headless pin with no nut at either end",
    "no_bolt": "no bolt or stud passes through it",
    "shape": "the name says fastener, the shape was not recognised as one",
    "budget": "the time budget of the fastener analysis ran out before this body",
    "stays": "part of a joint (clamped by it, or the thread it ends in): it stays in the model",
}
