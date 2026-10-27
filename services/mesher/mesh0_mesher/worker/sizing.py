"""Translate MeshSettings into gmsh options and background size fields."""
from __future__ import annotations

import math
from typing import Any

import gmsh

from ..models import GlobalMeshSettings, MeshSettings

ALGO_2D = {
    "auto": 2, "meshadapt": 1, "delaunay": 5, "frontal_delaunay": 6, "frontal_quads": 8,
    "packing_parallelograms": 9, "quasi_structured_quad": 11,
}
ALGO_3D = {"delaunay": 1, "frontal": 4, "hxt": 10}
HO_OPT = {"none": 0, "optimization": 1, "elastic_optimization": 2, "elastic": 3, "fast_curving": 4}  # gmsh: 2 = elastic+optimization, 3 = elastic


def resolve_sizes(gs: GlobalMeshSettings, diag: float) -> tuple[float, float]:
    """Effective (max, min) element size in model units."""
    if gs.size_mode == "manual" and gs.max_size:
        hmax = float(gs.max_size)
        hmin = float(gs.min_size) if gs.min_size else hmax / 10
    else:
        # fineness 0 -> 8% of the diagonal, 1 -> 1.2% (log interpolation feels linear to users)
        f = min(1.0, max(0.0, gs.fineness))
        hmax = diag * math.exp(math.log(0.08) + f * (math.log(0.012) - math.log(0.08)))
        hmin = hmax / 20  # Ansys: min size factor 0.01 x element size; /20 keeps curvature refinement bounded
    hmin = max(min(hmin, hmax), diag * 1e-6)
    return hmax, hmin


def smallest_local_size(settings: MeshSettings) -> float | None:
    sizes = [c.element_size for c in settings.sizing_controls if c.enabled and c.entities and c.element_size > 0]
    sizes += [r.element_size for r in settings.refinement_regions if r.enabled and r.element_size > 0]
    sizes += [i.first_layer_thickness for i in settings.inflation_controls if i.enabled and i.method == "graded_refinement" and i.first_layer_thickness > 0]
    return min(sizes) if sizes else None


def apply_global(gs: GlobalMeshSettings, diag: float, want_volume: bool, settings: MeshSettings | None = None) -> dict[str, Any]:
    hmax, hmin = resolve_sizes(gs, diag)
    # gmsh clamps every size field value to Mesh.MeshSizeMin, so the global minimum must not hide local controls
    local_min = smallest_local_size(settings) if settings else None
    effective_min = min(hmin, max(local_min, diag * 1e-6)) if local_min else hmin
    o = gmsh.option.setNumber
    o("Mesh.MeshSizeMax", hmax)
    o("Mesh.MeshSizeMin", effective_min)
    o("Mesh.MeshSizeFactor", 1.0)
    o("Mesh.MeshSizeExtendFromBoundary", 1 if gs.extend_size_from_boundary else 0)
    o("Mesh.MeshSizeFromPoints", 1)
    if gs.capture_curvature:
        o("Mesh.MeshSizeFromCurvature", max(4, int(round(360.0 / gs.curvature_normal_angle))))
        o("Mesh.MinimumElementsPerTwoPi", max(4, int(round(360.0 / gs.curvature_normal_angle))))
    else:
        o("Mesh.MeshSizeFromCurvature", 0)
    # growth rate: gmsh smooths the size field with this ratio between neighbouring nodes
    o("Mesh.SmoothRatio", max(1.05, gs.growth_rate))
    o("Mesh.Algorithm", ALGO_2D[gs.algorithm_2d])
    o("Mesh.Algorithm3D", ALGO_3D[gs.algorithm_3d])
    o("Mesh.Optimize", 1 if gs.optimize else 0)
    o("Mesh.OptimizeNetgen", 1 if gs.optimize_netgen else 0)
    o("Mesh.OptimizeThreshold", gs.optimize_threshold)
    o("Mesh.Smoothing", gs.smoothing_steps)
    o("Mesh.ElementOrder", gs.element_order)
    o("Mesh.SecondOrderIncomplete", 1 if gs.serendipity else 0)
    o("Mesh.SecondOrderLinear", 0)
    o("Mesh.HighOrderOptimize", HO_OPT[gs.high_order_optimize] if gs.element_order == 2 else 0)
    o("Mesh.HighOrderThresholdMin", 0.1)
    o("Mesh.HighOrderThresholdMax", 2.0)
    o("General.NumThreads", gs.threads)
    o("Mesh.MaxNumThreads1D", gs.threads)
    o("Mesh.MaxNumThreads2D", gs.threads)
    o("Mesh.MaxNumThreads3D", gs.threads)
    o("Mesh.RecombineAll", 0)
    o("Mesh.Recombine3DAll", 0)
    o("Mesh.SubdivisionAlgorithm", 0)
    o("Mesh.AngleToleranceFacetOverlap", 0.1)
    if gs.element_type == "hexahedral":
        # all-hex through tet/tri subdivision (robust on arbitrary CAD); Delaunay 3D is required here
        o("Mesh.SubdivisionAlgorithm", 2)
        o("Mesh.Algorithm3D", 1)
        o("Mesh.Algorithm", 6)
        # high-order optimisation of subdivided hexes is prohibitively slow and brings little: straight mid-side nodes
        o("Mesh.HighOrderOptimize", 0)
        o("Mesh.SecondOrderLinear", 1)
    elif gs.element_type == "surface_quad" or (gs.quad_recombine_surface and not want_volume):
        o("Mesh.RecombineAll", 1)
        o("Mesh.RecombinationAlgorithm", 1)  # Blossom
        if gs.algorithm_2d in ("auto", "frontal_delaunay", "delaunay", "meshadapt"):
            o("Mesh.Algorithm", 8)
    # NOTE: quad_recombine_surface is ignored for volume meshes: quads on the boundary force Delaunay to
    # insert pyramids, which CalculiX cannot read (the worker reports this in its warnings).
    return {"hmax": hmax, "hmin": hmin, "effective_min": effective_min}


def _blend_distance(h_local: float, h_far: float, growth: float, explicit: float | None) -> float:
    if explicit and explicit > 0:
        return float(explicit)
    g = max(1.05, growth)
    return max(h_local, (max(h_far, h_local) - h_local) / (g - 1.0))


def build_fields(settings: MeshSettings, hmax: float, hmin: float, face_tags: set[int], edge_tags: set[int],
                 vol_tags: set[int], vertex_tags: set[int], log=print, volume_map: dict[int, list[int]] | None = None) -> list[str]:
    """Create Distance/Threshold/Box/Ball/Constant fields for all local controls. Returns notes.

    volume_map maps original body tags to the volumes that replaced them (prism layers + core)."""
    notes: list[str] = []
    volume_map = volume_map or {}
    field = gmsh.model.mesh.field
    ids: list[int] = []

    def distance_threshold(entities: dict[str, list[int]], size: float, growth: float, dist: float | None) -> int:
        d = field.add("Distance")
        for key, tags in entities.items():
            if tags:
                field.setNumbers(d, key, tags)
        field.setNumber(d, "Sampling", 100)
        t = field.add("Threshold")
        field.setNumber(t, "InField", d)
        field.setNumber(t, "SizeMin", size)
        field.setNumber(t, "SizeMax", hmax)
        field.setNumber(t, "DistMin", 0.0)
        field.setNumber(t, "DistMax", _blend_distance(size, hmax, growth, dist))
        field.setNumber(t, "StopAtDistMax", 1)
        return t

    for c in settings.sizing_controls:
        if not c.enabled or not c.entities:
            continue
        size = max(float(c.element_size), hmin * 0.1)
        tags = [e.tag for e in c.entities]
        if c.kind == "body":
            vtags = [v for t in tags for v in volume_map.get(t, [t]) if v in vol_tags]
            if not vtags:
                notes.append(f"Sizing '{c.name}': no valid bodies")
                continue
            cst = field.add("Constant")
            field.setNumbers(cst, "VolumesList", vtags)
            field.setNumber(cst, "VIn", size)
            field.setNumber(cst, "VOut", 1e22)
            field.setNumber(cst, "IncludeBoundary", 1)
            ids.append(cst)
            # blend outward from the body's faces
            faces = sorted({abs(f[1]) for f in gmsh.model.getBoundary([(3, v) for v in vtags], combined=False, oriented=False)})
            ids.append(distance_threshold({"SurfacesList": faces}, size, c.growth_rate, c.influence_distance))
        elif c.kind == "face":
            ftags = [t for t in tags if t in face_tags]
            if not ftags:
                notes.append(f"Sizing '{c.name}': no valid faces")
                continue
            ids.append(distance_threshold({"SurfacesList": ftags}, size, c.growth_rate, c.influence_distance))
        elif c.kind == "edge":
            etags = [t for t in tags if t in edge_tags]
            if not etags:
                notes.append(f"Sizing '{c.name}': no valid edges")
                continue
            if c.num_divisions and c.num_divisions > 0:
                for t in etags:
                    gmsh.model.mesh.setTransfiniteCurve(t, int(c.num_divisions) + 1)
            ids.append(distance_threshold({"CurvesList": etags}, size, c.growth_rate, c.influence_distance))
        elif c.kind == "vertex":
            ptags = [t for t in tags if t in vertex_tags]
            if not ptags:
                notes.append(f"Sizing '{c.name}': no valid vertices")
                continue
            gmsh.model.mesh.setSize([(0, t) for t in ptags], size)
            ids.append(distance_threshold({"PointsList": ptags}, size, c.growth_rate, c.influence_distance))

    for r in settings.refinement_regions:
        if not r.enabled:
            continue
        size = max(float(r.element_size), hmin * 0.1)
        trans = r.transition_thickness if r.transition_thickness else _blend_distance(size, hmax, 1.2, None)
        if r.shape == "sphere":
            b = field.add("Ball")
            field.setNumber(b, "Radius", float(r.radius))
            field.setNumber(b, "XCenter", float(r.center[0]))
            field.setNumber(b, "YCenter", float(r.center[1]))
            field.setNumber(b, "ZCenter", float(r.center[2]))
        else:
            b = field.add("Box")
            cx, cy, cz = (float(v) for v in r.center)
            sx, sy, sz = (float(v) / 2 for v in r.size)
            field.setNumber(b, "XMin", cx - sx)
            field.setNumber(b, "XMax", cx + sx)
            field.setNumber(b, "YMin", cy - sy)
            field.setNumber(b, "YMax", cy + sy)
            field.setNumber(b, "ZMin", cz - sz)
            field.setNumber(b, "ZMax", cz + sz)
        field.setNumber(b, "VIn", size)
        field.setNumber(b, "VOut", hmax)
        field.setNumber(b, "Thickness", float(trans))
        ids.append(b)

    for inf in settings.inflation_controls:
        if not inf.enabled or inf.method != "graded_refinement":
            continue
        total = inf.first_layer_thickness * sum(inf.growth_rate ** i for i in range(inf.num_layers))
        if inf.scope == "body":
            vtags = [v for e in inf.entities for v in volume_map.get(e.tag, [e.tag]) if v in vol_tags]
            faces = sorted({abs(f[1]) for f in gmsh.model.getBoundary([(3, v) for v in vtags], combined=False, oriented=False)}) if vtags else []
        else:
            faces = [e.tag for e in inf.entities if e.tag in face_tags]
        if not faces:
            notes.append(f"Inflation '{inf.name}': no valid faces")
            continue
        ids.append(distance_threshold({"SurfacesList": faces}, max(inf.first_layer_thickness, hmin * 0.1), inf.growth_rate, total * 1.5))

    if ids:
        m = field.add("Min")
        field.setNumbers(m, "FieldsList", ids)
        field.setAsBackgroundMesh(m)
    return notes


def layer_heights(first: float, growth: float, n: int) -> list[float]:
    h, acc, out = first, 0.0, []
    for _ in range(n):
        acc += h
        out.append(acc)
        h *= growth
    return out
