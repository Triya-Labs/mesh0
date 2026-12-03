"""Generate the bundled sample STEP geometries with gmsh's OpenCASCADE kernel.

Run:  python -m samples.make_samples  (from services/mesher)
Each sample is chosen to exercise a different part of the mesher:
  bracket        - plate with bolt holes and a boss (fillets, cylinders, planar faces)
  flange         - thin-wall pipe flange with a bolt circle (curvature capture, proximity)
  housing        - two-body assembly with a shared contact face (conformal multi-body meshing)
  tiny_features  - part with deliberately small edges/faces (small-feature detection, defeaturing)
  interference   - unfused assembly: two overlapping blocks, a block resting on one of them, and a block 0.05 mm
                   away from the other (overlap / contact / gap detection)
  thin_plate     - 2 mm sheet with a hole and a slot (proximity capture through the thickness)
  bracket_moved_hole - the bracket with one bolt hole moved (test-only: replace geometry and re-attach controls)
  self_intersecting  - a block whose top corner is pulled through its bottom face (test-only: the 3D mesher fails,
                       and the failure diagnostics must name the bottom face)
"""
from __future__ import annotations

import math
import os

import gmsh

HERE = os.path.dirname(os.path.abspath(__file__))


def _begin(name: str) -> None:
    gmsh.model.add(name)


def _finish(name: str) -> str:
    gmsh.model.occ.synchronize()
    # Name bodies so the STEP carries labels (shows up in the topology tree)
    for i, (d, t) in enumerate(gmsh.model.getEntities(3)):
        gmsh.model.setEntityName(d, t, f"{name}_body_{i + 1}")
    path = os.path.join(HERE, f"{name}.step")
    gmsh.write(path)
    gmsh.model.remove()
    return path


BRACKET_HOLES = [(15, 15), (105, 15), (15, 55), (105, 55)]


def bracket(name: str = "bracket", holes_xy: list[tuple[float, float]] = BRACKET_HOLES) -> str:
    _begin(name)
    occ = gmsh.model.occ
    plate = occ.addBox(0, 0, 0, 120, 70, 10)
    boss = occ.addCylinder(60, 35, 10, 0, 0, 22, 18)
    bore = occ.addCylinder(60, 35, -1, 0, 0, 40, 9)
    holes = [occ.addCylinder(x, y, -1, 0, 0, 12, 5.5) for x, y in holes_xy]
    out, _ = occ.fuse([(3, plate)], [(3, boss)])
    out, _ = occ.cut(out, [(3, bore)] + [(3, h) for h in holes])
    occ.synchronize()
    # fillet the boss/plate junction edge and chamfer top outer edges where possible
    try:
        edges = gmsh.model.getBoundary(out, combined=False, oriented=False, recursive=False)
        curves = []
        for d, t in gmsh.model.getEntities(1):
            x0, y0, z0, x1, y1, z1 = gmsh.model.getBoundingBox(d, t)
            # the junction circle at z=10 with radius 18
            if abs(z0 - 10) < 1e-6 and abs(z1 - 10) < 1e-6 and abs((x1 - x0) - 36) < 1e-3:
                curves.append(t)
        if curves:
            out = occ.fillet([v[1] for v in out], curves, [3.0], removeVolume=True)
    except Exception:  # fillet failures are not fatal for a sample
        pass
    return _finish(name)


def bracket_moved_hole() -> str:
    """The bracket with one bolt hole moved 10 mm and cut last, so most entity tags shift as well: a design change
    for the Replace geometry tests."""
    return bracket("bracket_moved_hole", BRACKET_HOLES[1:] + [(25, 15)])


def flange() -> str:
    _begin("flange")
    occ = gmsh.model.occ
    ring = occ.addCylinder(0, 0, 0, 0, 0, 12, 60)
    hub = occ.addCylinder(0, 0, 0, 0, 0, 45, 30)
    bore = occ.addCylinder(0, 0, -1, 0, 0, 60, 22)
    out, _ = occ.fuse([(3, ring)], [(3, hub)])
    bolts = []
    for k in range(8):
        a = 2 * math.pi * k / 8
        bolts.append(occ.addCylinder(47 * math.cos(a), 47 * math.sin(a), -1, 0, 0, 20, 4))
    out, _ = occ.cut(out, [(3, bore)] + [(3, b) for b in bolts])
    occ.synchronize()
    try:
        curves = []
        for d, t in gmsh.model.getEntities(1):
            x0, y0, z0, x1, y1, z1 = gmsh.model.getBoundingBox(d, t)
            if abs(z0 - 12) < 1e-6 and abs(z1 - 12) < 1e-6 and abs((x1 - x0) - 60) < 1e-3:
                curves.append(t)
        if curves:
            out = occ.fillet([v[1] for v in out], curves, [4.0], removeVolume=True)
    except Exception:
        pass
    return _finish("flange")


def housing() -> str:
    _begin("housing")
    occ = gmsh.model.occ
    base = occ.addBox(0, 0, 0, 80, 50, 12)
    lid = occ.addBox(0, 0, 12, 80, 50, 8)
    pocket = occ.addBox(10, 10, 4, 60, 30, 20)
    pin = occ.addCylinder(40, 25, 0, 0, 0, 20, 4)
    lid_out, _ = occ.cut([(3, lid)], [(3, pocket)], removeTool=False)
    base_out, _ = occ.cut([(3, base)], [(3, pocket)])
    occ.synchronize()
    # fragment so the shared contact face is conformal
    occ.fragment(base_out + lid_out, [(3, pin)])
    return _finish("housing")


def tiny_features() -> str:
    _begin("tiny_features")
    occ = gmsh.model.occ
    block = occ.addBox(0, 0, 0, 60, 40, 15)
    # a tiny step (0.15 mm) creates a sliver face and short edges
    sliver = occ.addBox(20, -0.15, 0, 20, 0.15, 15)
    # a very small hole
    pin = occ.addCylinder(50, 32, -1, 0, 0, 20, 0.4)
    # a shallow slot
    slot = occ.addBox(5, 18, 14.7, 30, 4, 1)
    out, _ = occ.fuse([(3, block)], [(3, sliver)])
    out, _ = occ.cut(out, [(3, pin), (3, slot)])
    return _finish("tiny_features")


def interference() -> str:
    _begin("interference")
    occ = gmsh.model.occ
    occ.addBox(0, 0, 0, 40, 30, 20)        # A
    occ.addBox(30, 0, 0, 40, 30, 20)       # B: overlaps A by 10 x 30 x 20 = 6000 mm^3
    occ.addBox(70.05, 0, 0, 20, 30, 20)    # C: 0.05 mm gap to B
    occ.addBox(0, 0, 20, 25, 30, 10)       # D: rests on A (contact)
    return _finish("interference")


def thin_plate() -> str:
    _begin("thin_plate")
    occ = gmsh.model.occ
    plate = occ.addBox(0, 0, 0, 60, 40, 2)
    hole = occ.addCylinder(20, 20, -1, 0, 0, 4, 8)
    slot = occ.addBox(40, 10, -1, 3, 20, 4)  # 3 mm slot: proximity across air as well
    occ.cut([(3, plate)], [(3, hole), (3, slot)])
    return _finish("thin_plate")


def self_intersecting() -> str:
    _begin("self_intersecting")
    occ = gmsh.model.occ
    corners = [(0, 0, 0), (10, 0, 0), (10, 10, 0), (0, 10, 0), (0, 0, 5), (10, 0, 5), (10, 10, -3), (0, 10, 5)]
    p = [occ.addPoint(*c) for c in corners]

    def face(idx: list[int]) -> int:
        loop = occ.addCurveLoop([occ.addLine(p[idx[i]], p[idx[(i + 1) % len(idx)]]) for i in range(len(idx))])
        return occ.addSurfaceFilling(loop) if len(idx) > 3 else occ.addPlaneSurface([loop])

    # the bottom face first (surface 1); corner 6 sits 3 mm below it, so the side faces pierce it
    faces = [face(f) for f in ([0, 1, 2, 3], [0, 1, 5, 4], [1, 2, 6, 5], [2, 3, 7, 6], [3, 0, 4, 7], [4, 5, 6], [4, 6, 7])]
    occ.addVolume([occ.addSurfaceLoop(faces, sewing=True)])
    return _finish("self_intersecting")


SAMPLES = {
    "bracket": bracket,
    "flange": flange,
    "housing": housing,
    "tiny_features": tiny_features,
    "interference": interference,
    "thin_plate": thin_plate,
    "bracket_moved_hole": bracket_moved_hole,
    "self_intersecting": self_intersecting,
}


def main() -> None:
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    for name, fn in SAMPLES.items():
        print("wrote", fn())
    gmsh.finalize()


if __name__ == "__main__":
    main()
