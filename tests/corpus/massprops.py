"""Closed-form mass properties for the synthetic corpus (independent of gmsh / OpenCASCADE).

Every solid of the corpus is built from primitives whose mass properties are known exactly: axis-aligned prisms of a
planar section (rectangles, discs, quarter discs, right triangles), spheres, tori and flat-faced polyhedra, combined by adding and subtracting
(CSG on disjoint or nested pieces) and moved by rigid transforms. Each primitive carries, for unit density,

    m = volume,  q = first moment  (integral of x dV),  S = second moment  (integral of x x^T dV), all about the origin,

which add and subtract exactly. The inertia tensor about the centroid c is  I = tr(Sc) Id - Sc  with  Sc = S - m c c^T,
the same convention as OpenCASCADE's GProp (diagonal = moments of inertia, off-diagonal = minus the products).
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

AXES = {"x": 0, "y": 1, "z": 2}


@dataclass
class MP:
    m: float
    q: np.ndarray
    S: np.ndarray

    def __add__(self, o: "MP") -> "MP":
        return MP(self.m + o.m, self.q + o.q, self.S + o.S)

    def __sub__(self, o: "MP") -> "MP":
        return MP(self.m - o.m, self.q - o.q, self.S - o.S)

    @property
    def volume(self) -> float:
        return float(self.m)

    @property
    def centroid(self) -> list[float]:
        return [float(v) for v in self.q / self.m]

    @property
    def inertia(self) -> list[list[float]]:
        c = self.q / self.m
        Sc = self.S - self.m * np.outer(c, c)
        I = np.trace(Sc) * np.eye(3) - Sc
        return [[float(v) for v in row] for row in I]

    def transformed(self, R: np.ndarray, t) -> "MP":
        """Rigid motion x -> R x + t."""
        t = np.asarray(t, dtype=float)
        Rq = R @ self.q
        S = R @ self.S @ R.T + np.outer(Rq, t) + np.outer(t, Rq) + self.m * np.outer(t, t)
        return MP(self.m, Rq + self.m * t, S)


def zero() -> MP:
    return MP(0.0, np.zeros(3), np.zeros((3, 3)))


def total(parts: list[MP]) -> MP:
    out = zero()
    for p in parts:
        out = out + p
    return out


def rot_z(deg: float) -> np.ndarray:
    a = math.radians(deg)
    return np.array([[math.cos(a), -math.sin(a), 0.0], [math.sin(a), math.cos(a), 0.0], [0.0, 0.0, 1.0]])


# ---- planar sections (u, v) -------------------------------------------------------------------
@dataclass
class Section:
    """Area moments of a planar region in its (u, v) coordinates: A, integral u, v, u^2, v^2, u v."""
    A: float
    Qu: float
    Qv: float
    Iuu: float
    Ivv: float
    Iuv: float

    def __add__(self, o: "Section") -> "Section":
        return Section(*(a + b for a, b in zip(self.astuple(), o.astuple())))

    def __sub__(self, o: "Section") -> "Section":
        return Section(*(a - b for a, b in zip(self.astuple(), o.astuple())))

    def astuple(self):
        return (self.A, self.Qu, self.Qv, self.Iuu, self.Ivv, self.Iuv)


def _corner(cu: float, cv: float, su: int, sv: int, A: float, x1: float, y1: float, x2: float, y2: float, xy: float) -> Section:
    """A region given in a local corner frame (x along su * u, y along sv * v from the corner (cu, cv)), with local
    moments A, integral x, y, x^2, y^2, x y; shifted into (u, v)."""
    return Section(
        A,
        A * cu + su * x1,
        A * cv + sv * y1,
        A * cu * cu + 2 * cu * su * x1 + x2,
        A * cv * cv + 2 * cv * sv * y1 + y2,
        A * cu * cv + cu * sv * y1 + cv * su * x1 + su * sv * xy,
    )


def rect(u0: float, v0: float, du: float, dv: float) -> Section:
    return _corner(u0, v0, 1, 1, du * dv, du * du * dv / 2, du * dv * dv / 2, du ** 3 * dv / 3, du * dv ** 3 / 3, du * du * dv * dv / 4)


def disc(cu: float, cv: float, r: float) -> Section:
    A = math.pi * r * r
    return Section(A, A * cu, A * cv, A * (cu * cu + r * r / 4), A * (cv * cv + r * r / 4), A * cu * cv)


def quarter_disc(cu: float, cv: float, r: float, su: int, sv: int) -> Section:
    """Quarter disc centred at (cu, cv) covering the quadrant (su, sv)."""
    return _corner(cu, cv, su, sv, math.pi * r * r / 4, r ** 3 / 3, r ** 3 / 3, math.pi * r ** 4 / 16, math.pi * r ** 4 / 16, r ** 4 / 8)


def right_triangle(cu: float, cv: float, a: float, b: float, su: int, sv: int) -> Section:
    """Right triangle with the right angle at (cu, cv), legs a along su*u and b along sv*v."""
    return _corner(cu, cv, su, sv, a * b / 2, a * a * b / 6, a * b * b / 6, a ** 3 * b / 12, a * b ** 3 / 12, a * a * b * b / 24)


def spandrel(cu: float, cv: float, r: float, su: int, sv: int) -> Section:
    """What a fillet of radius r removes from a convex 90 degree corner at (cu, cv): the r x r square toward
    (su, sv) minus the quarter disc centred at the far corner of that square."""
    sq = _corner(cu, cv, su, sv, r * r, r ** 3 / 2, r ** 3 / 2, r ** 4 / 3, r ** 4 / 3, r ** 4 / 4)
    return sq - quarter_disc(cu + su * r, cv + sv * r, r, -su, -sv)


def polygon(points: list[tuple[float, float]]) -> Section:
    """A simple polygon given by its corners in counter-clockwise order (Green's theorem, exact)."""
    A = Qu = Qv = Iuu = Ivv = Iuv = 0.0
    for (x0, y0), (x1, y1) in zip(points, points[1:] + points[:1]):
        c = x0 * y1 - x1 * y0
        A += c / 2
        Qu += (x0 + x1) * c / 6
        Qv += (y0 + y1) * c / 6
        Iuu += (x0 * x0 + x0 * x1 + x1 * x1) * c / 12
        Ivv += (y0 * y0 + y0 * y1 + y1 * y1) * c / 12
        Iuv += (x0 * y1 + 2 * x0 * y0 + 2 * x1 * y1 + x1 * y0) * c / 24
    return Section(A, Qu, Qv, Iuu, Ivv, Iuv)


def sector(cu: float, cv: float, r: float, t0: float, t1: float) -> Section:
    """Circular sector centred at (cu, cv) between the angles t0 < t1 (radians from the u axis)."""
    d, s2 = t1 - t0, (math.sin(2 * t1) - math.sin(2 * t0)) / 4
    return _corner(cu, cv, 1, 1, r * r * d / 2, r ** 3 / 3 * (math.sin(t1) - math.sin(t0)), r ** 3 / 3 * (math.cos(t0) - math.cos(t1)),
                   r ** 4 / 4 * (d / 2 + s2), r ** 4 / 4 * (d / 2 - s2), r ** 4 / 8 * (math.sin(t1) ** 2 - math.sin(t0) ** 2))


def prism(sec: Section, axis: str, s0: float, s1: float) -> MP:
    """A section extruded along `axis` from s0 to s1. The section's (u, v) are the other two axes in x, y, z order."""
    a = AXES[axis]
    u, v = [i for i in range(3) if i != a]
    h = s1 - s0
    Ms1 = (s1 * s1 - s0 * s0) / 2
    Ms2 = (s1 ** 3 - s0 ** 3) / 3
    q = np.zeros(3)
    S = np.zeros((3, 3))
    q[a] = sec.A * Ms1
    q[u] = sec.Qu * h
    q[v] = sec.Qv * h
    S[a, a] = sec.A * Ms2
    S[u, u] = sec.Iuu * h
    S[v, v] = sec.Ivv * h
    S[u, v] = S[v, u] = sec.Iuv * h
    S[a, u] = S[u, a] = sec.Qu * Ms1
    S[a, v] = S[v, a] = sec.Qv * Ms1
    return MP(sec.A * h, q, S)


def box(x0: float, y0: float, z0: float, dx: float, dy: float, dz: float) -> MP:
    return prism(rect(x0, y0, dx, dy), "z", z0, z0 + dz)


def cylinder(axis: str, cu: float, cv: float, r: float, s0: float, s1: float) -> MP:
    return prism(disc(cu, cv, r), axis, s0, s1)


def sphere(c, r: float) -> MP:
    m = 4.0 / 3.0 * math.pi * r ** 3
    c = np.asarray(c, dtype=float)
    return MP(m, m * c, m * (np.outer(c, c) + r * r / 5 * np.eye(3)))


def torus_z(c, R: float, r: float) -> MP:
    """Torus about the z axis through c: major radius R, minor radius r."""
    m = 2 * math.pi ** 2 * R * r * r
    c = np.asarray(c, dtype=float)
    local = np.diag([m * (R * R / 2 + 3 * r * r / 8), m * (R * R / 2 + 3 * r * r / 8), m * r * r / 4])
    return MP(m, m * c, local + m * np.outer(c, c))


def frustum_z(cx: float, cy: float, r0: float, r1: float, z0: float, z1: float) -> MP:
    """Solid cone frustum about the axis through (cx, cy) parallel to z: radius r0 at z0, r1 at z1 (r0 == r1 is a
    cylinder). The integrals of r(z)^2 and r(z)^4 are polynomials in z, integrated exactly."""
    h = z1 - z0
    P = np.polynomial.Polynomial
    r = P([r0, (r1 - r0) / h])              # radius over t = z - z0
    t = P([0.0, 1.0])

    def integral(poly) -> float:
        anti = poly.integ()
        return float(anti(h) - anti(0.0))

    a0, a1, a2, b = integral(r * r), integral(t * r * r), integral(t * t * r * r), integral(r ** 4)
    m = math.pi * a0
    qz = math.pi * (z0 * a0 + a1)
    szz = math.pi * (z0 * z0 * a0 + 2 * z0 * a1 + a2)
    sxx = math.pi / 4 * b                   # second moment of each disc about a diameter, summed along the axis
    q = np.array([m * cx, m * cy, qz])
    S = np.array([[sxx + m * cx * cx, m * cx * cy, cx * qz],
                  [m * cx * cy, sxx + m * cy * cy, cy * qz],
                  [cx * qz, cy * qz, szz]])
    return MP(m, q, S)


def polyhedron(vertices: list[tuple[float, float, float]], faces: list[list[int]]) -> MP:
    """A closed polyhedron with flat faces: `faces` lists the vertex numbers of each face counter-clockwise seen from
    outside. Every face is fanned into triangles, and each triangle (a, b, c) spans a tetrahedron with the origin whose
    volume V = a . (b x c) / 6 is signed; its first moment is V (a + b + c) / 4 and its second moment
    V / 20 (a a^T + b b^T + c c^T + s s^T) with s = a + b + c. Exact for any origin."""
    v = np.array(vertices, dtype=float)
    out = zero()
    for f in faces:
        for i in range(1, len(f) - 1):
            a, b, c = v[f[0]], v[f[i]], v[f[i + 1]]
            vol = float(a @ np.cross(b, c)) / 6.0
            s = a + b + c
            out = out + MP(vol, vol * s / 4.0, vol / 20.0 * (np.outer(a, a) + np.outer(b, b) + np.outer(c, c) + np.outer(s, s)))
    return out

