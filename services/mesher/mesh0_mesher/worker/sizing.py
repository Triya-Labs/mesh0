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


CURVATURE_BASE_ANGLE = {1: 18.0, 2: 36.0}  # degrees at the default fineness 0.5: linear elements need finer facets (F-25)
CURVATURE_ANGLE_RANGE = (3.0, 90.0)


def fineness_factor(gs: GlobalMeshSettings) -> float:
    """Scale of the automatic curvature angle and minimum size with fineness (F-32): 2^(1 - 2 fineness), so x2 at
    fineness 0, x1 at the 0.5 default and x0.5 at 1. Manual sizing has no fineness and gets 1."""
    if not gs.curvature_auto or gs.size_mode == "manual" and gs.max_size:
        return 1.0
    f = min(1.0, max(0.0, gs.fineness))
    return 2.0 ** (1.0 - 2.0 * f)


def curvature_angle(gs: GlobalMeshSettings) -> float:
    """Curvature normal angle gmsh meshes with: with curvature_auto, 18 deg (linear) or 36 deg (quadratic) times the
    fineness factor, clamped to 3-90 deg (F-25, F-32); otherwise the user's curvature_normal_angle."""
    if not gs.curvature_auto:
        return float(gs.curvature_normal_angle)
    lo, hi = CURVATURE_ANGLE_RANGE
    return min(hi, max(lo, CURVATURE_BASE_ANGLE[gs.element_order] * fineness_factor(gs)))


def resolve_sizes(gs: GlobalMeshSettings, diag: float) -> tuple[float, float]:
    """Effective (max, min) element size in model units."""
    if gs.size_mode == "manual" and gs.max_size:
        hmax = float(gs.max_size)
        hmin = float(gs.min_size) if gs.min_size else hmax / 10
    else:
        # fineness 0 -> 8% of the diagonal, 1 -> 1.2% (log interpolation feels linear to users)
        f = min(1.0, max(0.0, gs.fineness))
        hmax = diag * math.exp(math.log(0.08) + f * (math.log(0.012) - math.log(0.08)))
        # Ansys: min size factor 0.01 x element size; /20 keeps curvature refinement bounded. With curvature_auto the
        # minimum follows the curvature angle's fineness factor, so fine meshes can resolve tighter radii (F-32).
        hmin = hmax / 20 * fineness_factor(gs)
    hmin = max(min(hmin, hmax), diag * 1e-6)
    return hmax, hmin


def smallest_local_size(settings: MeshSettings) -> float | None:
    sizes = [c.element_size for c in settings.sizing_controls if c.enabled and c.entities and c.element_size > 0]
    sizes += [r.element_size for r in settings.refinement_regions if r.enabled and r.element_size > 0]
    sizes += [i.first_layer_thickness for i in settings.inflation_controls if i.enabled and i.method == "graded_refinement" and i.first_layer_thickness > 0]
    return min(sizes) if sizes else None


def size_floor(gs: GlobalMeshSettings, diag: float, settings: MeshSettings | None) -> float | None:
    """Small-feature size floor: the defeaturing threshold (fraction of the diagonal), or None when off."""
    if settings is None or not gs.size_floor_from_defeature:
        return None
    return settings.healing.small_feature_fraction * diag


def threads_for(gs: GlobalMeshSettings) -> int:
    """Threads gmsh meshes with: one in deterministic mode (gmsh's parallel 1D/2D/HXT meshers are not reproducible, F-37)."""
    return 1 if gs.deterministic else gs.threads


def prism_layers_requested(settings: MeshSettings) -> bool:
    """Whether the job asks for extruded prism layers: a tet volume mesh with an enabled body-scoped prism_layers control.
    Face-scoped prism controls fall back to graded refinement unless they cover a whole body surface; mesh_worker._run
    applies for_prism_layers(force=True) when its inflation plan extrudes such a body."""
    gs = settings.global_settings
    return gs.element_type == "tetrahedral" and any(
        c.enabled and c.method == "prism_layers" and c.scope == "body" and (c.entities or c.named_selection)
        for c in settings.inflation_controls)


PRISM_DETERMINISTIC_LOG = "prism layers: meshing single-threaded for a reproducible layer stack"
PRISM_CURVATURE_LOG = ("prism layers: automatic curvature angle off, the set angle ({angle:g} deg) and minimum size are used "
                       "(layer stacks fold on finer facets)")


def for_prism_layers(settings: MeshSettings, force: bool = False) -> MeshSettings:
    """Global settings of a job that grows prism layers (the original request; retries and fallbacks keep them):

    * deterministic: one thread, Delaunay (M2-N3). HXT on several threads gave an intermittent negative-Jacobian layer
      stack (A01 prism_body, F-37). threads_used / algorithm_3d_used report it.
    * curvature_auto off: gmsh's extruded stack folds where surface elements are under ~1.4x its height (PR-11 L scope),
      and changing the facet size on fillets and hole rims either way (18 deg linear, or a coarser angle at low fineness)
      turned working stacks (bracket, D01) into PLC failures and layer-free retries. Layered jobs keep the set angle
      (36 deg by default) and the /20 minimum until collision-aware growth lands (Milestone 4)."""
    gs = settings.global_settings
    if not force and not prism_layers_requested(settings):
        return settings
    upd: dict[str, Any] = {}
    if not gs.deterministic:
        upd["deterministic"] = True
    if gs.curvature_auto:
        upd["curvature_auto"] = False
    if not upd:
        return settings
    return settings.model_copy(update={"global_settings": gs.model_copy(update=upd)})


def algorithm_3d_for(gs: GlobalMeshSettings) -> str:
    """3D algorithm gmsh meshes with: hex subdivision always uses Delaunay, and so does deterministic mode (D6)."""
    return "delaunay" if gs.deterministic or gs.element_type == "hexahedral" else gs.algorithm_3d


def runs_deterministic(gs: GlobalMeshSettings) -> bool:
    """Whether the mesh is reproducible run to run: deterministic mode, or one thread without HXT (the PWA always meshes
    this way, see apps/web/src/local/browserMesh.ts). Reported as MeshSummary.deterministic."""
    return gs.deterministic or (threads_for(gs) == 1 and algorithm_3d_for(gs) != "hxt")


def apply_global(gs: GlobalMeshSettings, diag: float, want_volume: bool, settings: MeshSettings | None = None,
                 compounds: int = 0, mesh_source: bool = False, recombination_fallback: bool = False) -> dict[str, Any]:
    """mesh_source: the geometry is a triangle mesh (STL, ...). Curvature sizing is off there: every facet crease of a
    discrete face reads as curvature and drives the size to the floor (F-38).
    recombination_fallback: the job manager relaunched this job after the worker crashed in Blossom quad recombination
    (M3-N1); recombine with the simple algorithm instead. The result's "recombination" says which algorithm runs
    ("blossom", "simple" or None when nothing is recombined)."""
    hmax, hmin = resolve_sizes(gs, diag)
    hmin_free = hmin  # before the floor: proximity sizes for gaps at least as wide as the floor go down to it (D1)
    floor = size_floor(gs, diag, settings)
    if floor is not None:
        hmin = max(hmin, min(floor, hmax))
    # gmsh clamps every size field value to Mesh.MeshSizeMin, so the global minimum must not hide local controls
    local_min = smallest_local_size(settings) if settings else None
    effective_min = min(hmin, max(local_min, diag * 1e-6)) if local_min else hmin
    o = gmsh.option.setNumber
    o("Mesh.MeshSizeMax", hmax)
    o("Mesh.MeshSizeMin", effective_min)
    o("Mesh.MeshSizeFactor", 1.0)
    o("Mesh.MeshSizeExtendFromBoundary", 1 if gs.extend_size_from_boundary else 0)
    o("Mesh.MeshSizeFromPoints", 1)
    angle = curvature_angle(gs)
    if gs.capture_curvature and not mesh_source:
        o("Mesh.MeshSizeFromCurvature", max(4, int(round(360.0 / angle))))
        o("Mesh.MinimumElementsPerTwoPi", max(4, int(round(360.0 / angle))))
    else:
        o("Mesh.MeshSizeFromCurvature", 0)
    # growth rate: gmsh smooths the size field with this ratio between neighbouring nodes
    o("Mesh.SmoothRatio", max(1.05, gs.growth_rate))
    o("Mesh.Algorithm", ALGO_2D[gs.algorithm_2d])
    o("Mesh.Algorithm3D", ALGO_3D[algorithm_3d_for(gs)])
    o("Mesh.Optimize", 1 if gs.optimize else 0)
    o("Mesh.OptimizeNetgen", 1 if gs.optimize_netgen else 0)
    o("Mesh.OptimizeThreshold", gs.optimize_threshold)
    o("Mesh.Smoothing", gs.smoothing_steps)
    o("Mesh.ElementOrder", gs.element_order)
    o("Mesh.SecondOrderIncomplete", 1 if gs.serendipity else 0)
    o("Mesh.SecondOrderLinear", 0)
    # PR-P2: gmsh never runs its high-order optimiser inside generate(): the worker makes quadratic elements in explicit
    # steps (worker/high_order.make_quadratic: setOrder(2), the optimiser only when chosen and bounded, then the invalid
    # elements straightened). The optimiser aborted the process (signal 6) or ran for minutes on thin curved parts.
    o("Mesh.HighOrderOptimize", 0)
    o("Mesh.HighOrderThresholdMin", 0.1)
    o("Mesh.HighOrderThresholdMax", 2.0)
    o("Mesh.HighOrderPassMax", 5)
    threads = threads_for(gs)
    o("General.NumThreads", threads)
    o("Mesh.MaxNumThreads1D", threads)
    # the multithreaded 2D mesher races on compounds (F-18, worker segfault on B05): one 2D thread while any exist
    o("Mesh.MaxNumThreads2D", 1 if compounds else threads)
    o("Mesh.MaxNumThreads3D", threads)
    # gmsh classifies a compound's mesh back onto the original faces (CompoundClassify=1); curved mid-side nodes are
    # then placed on the original faces, which inverts the elements that straddle a dissolved edge (B05 tangent pair:
    # 394 of 11 690 quadratic tets) and sends the high-order optimiser into a stall or an abort (F-19, F-42). While
    # compounds exist, quadratic elements get straight mid-side nodes and no curved-element optimisation.
    o("Mesh.CompoundClassify", 1)
    # Mesh sources (STL): the surface is facets, so curving mid-side nodes onto the reparametrised discrete faces adds no
    # accuracy, and the high-order optimiser aborts on them ("Failed to reach critical value", D05 sphere): straight too.
    if (compounds or mesh_source) and gs.element_order == 2:
        o("Mesh.SecondOrderLinear", 1)
    o("Mesh.RecombineAll", 0)
    o("Mesh.Recombine3DAll", 0)
    o("Mesh.SubdivisionAlgorithm", 0)
    o("Mesh.AngleToleranceFacetOverlap", 0.1)
    recombination = None
    if gs.element_type == "hexahedral":
        # all-hex through tet/tri subdivision (robust on arbitrary CAD); Delaunay 3D is required here
        o("Mesh.SubdivisionAlgorithm", 2)
        o("Mesh.Algorithm3D", 1)
        o("Mesh.Algorithm", 6)
        # high-order optimisation of subdivided hexes is prohibitively slow and brings little: straight mid-side nodes
        o("Mesh.SecondOrderLinear", 1)
    elif gs.element_type == "surface_quad" or (gs.quad_recombine_surface and not want_volume):
        o("Mesh.RecombineAll", 1)
        # Blossom gives the best quads but segfaults inside gmsh on some faces (M3-N1: bracket face 14, surface_quad
        # linear at fineness 0.5 with a fixed curvature angle); the retry after such a crash uses the simple algorithm
        recombination = "simple" if recombination_fallback else "blossom"
        o("Mesh.RecombinationAlgorithm", 0 if recombination_fallback else 1)
        if gs.algorithm_2d in ("auto", "frontal_delaunay", "delaunay", "meshadapt"):
            o("Mesh.Algorithm", 8)
    # NOTE: quad_recombine_surface is ignored for volume meshes: quads on the boundary force Delaunay to
    # insert pyramids, which CalculiX cannot read (the worker reports this in its warnings).
    straight = gs.element_order == 2 and gmsh.option.getNumber("Mesh.SecondOrderLinear") == 1
    high_order = None
    if gs.element_order == 2:
        high_order = {"straight": straight, "optimiser": "none" if straight else gs.high_order_optimize}
    return {"hmax": hmax, "hmin": hmin, "effective_min": effective_min, "floor": floor, "hmin_free": hmin_free,
            "curvature_angle": angle if gs.capture_curvature and not mesh_source else None, "recombination": recombination,
            "high_order": high_order}


def _blend_distance(h_local: float, h_far: float, growth: float, explicit: float | None) -> float:
    if explicit and explicit > 0:
        return float(explicit)
    g = max(1.05, growth)
    return max(h_local, (max(h_far, h_local) - h_local) / (g - 1.0))


PROXIMITY_MAX_PAIRS = 2000
PROXIMITY_PARALLEL = 0.7  # |cos| between the two face normals and the gap direction at the closest points


def _bbox_gap(a: list[float], b: list[float]) -> float:
    s = 0.0
    for k in range(3):
        d = max(0.0, b[k] - a[k + 3], a[k] - b[k + 3])
        s += d * d
    return math.sqrt(s)


def _face_normal(tag: int, xyz: list[float]) -> list[float] | None:
    try:
        uv = gmsh.model.getParametrization(2, tag, xyz)
        n = list(gmsh.model.getNormal(tag, uv))[:3]
    except Exception:
        return None
    ln = math.sqrt(sum(v * v for v in n))
    return [v / ln for v in n] if ln > 0 else None


def find_proximity(limit: float, diag: float, max_pairs: int = PROXIMITY_MAX_PAIRS,
                   skip_bodies: set[int] | None = None) -> list[tuple[int, int, float]]:
    """Face pairs of the same body that face each other across a gap (wall thickness or slot) narrower than limit.

    Candidates: faces sharing a volume, no shared curve, bounding boxes closer than limit; the closest candidates
    (at most max_pairs) are measured with occ.getDistance and kept when both normals and the gap direction are
    parallel at the closest points. Returns (face_a, face_b, gap) sorted by face tags.
    skip_bodies: bodies that are not meshed in this run (the copies of instanced meshing, worker/instancing.py);
    faces that bound only such bodies are left out."""
    faces = sorted(t for _, t in gmsh.model.getEntities(2))
    bodies: dict[int, set[int]] = {}
    curves: dict[int, set[int]] = {}
    boxes: dict[int, list[float]] = {}
    for f in list(faces) if skip_bodies else ():
        if {int(v) for v in gmsh.model.getAdjacencies(2, f)[0]} <= skip_bodies:
            faces.remove(f)
    for f in faces:
        up, down = gmsh.model.getAdjacencies(2, f)
        bodies[f] = {int(v) for v in up}
        curves[f] = {abs(int(c)) for c in down}
        boxes[f] = list(gmsh.model.getBoundingBox(2, f))
    cands: list[tuple[float, int, int]] = []
    for i, a in enumerate(faces):
        for b in faces[i + 1:]:
            if not (bodies[a] & bodies[b]) or (curves[a] & curves[b]):
                continue
            g = _bbox_gap(boxes[a], boxes[b])
            if g < limit:
                cands.append((g, a, b))
    cands.sort()
    eps = diag * 1e-6
    out: list[tuple[int, int, float]] = []
    for _, a, b in cands[:max_pairs]:
        try:
            d, x1, y1, z1, x2, y2, z2 = gmsh.model.occ.getDistance(2, a, 2, b)
        except Exception:
            continue
        if not (eps < d < limit):
            continue
        na, nb = _face_normal(a, [x1, y1, z1]), _face_normal(b, [x2, y2, z2])
        if na is None or nb is None:
            continue
        u = [(x2 - x1) / d, (y2 - y1) / d, (z2 - z1) / d]
        dot = lambda p, q: abs(p[0] * q[0] + p[1] * q[1] + p[2] * q[2])  # noqa: E731
        if dot(na, nb) > PROXIMITY_PARALLEL and dot(na, u) > PROXIMITY_PARALLEL and dot(nb, u) > PROXIMITY_PARALLEL:
            out.append((a, b, float(d)))
    out.sort()
    return out


def region_boxes(settings: MeshSettings, hmax: float, hmin: float) -> list[dict[str, Any]]:
    """The box each enabled refinement region reaches, transition included ([{"name", "box": [xmin, ymin, zmin, xmax,
    ymax, zmax]}], as build_fields makes the fields): what instanced meshing needs to know which bodies a region can
    refine."""
    out: list[dict[str, Any]] = []
    for r in settings.refinement_regions:
        if not r.enabled:
            continue
        size = max(float(r.element_size), hmin * 0.1)
        trans = float(r.transition_thickness) if r.transition_thickness else _blend_distance(size, hmax, 1.2, None)
        half = [float(r.radius)] * 3 if r.shape == "sphere" else [float(v) / 2 for v in r.size]
        c = [float(v) for v in r.center]
        out.append({"name": r.name, "box": [c[k] - half[k] - trans for k in range(3)] + [c[k] + half[k] + trans for k in range(3)]})
    return out


def proximity_limit(gs: GlobalMeshSettings, hmax: float) -> float:
    """Gaps narrower than this need refinement to get proximity_cells_across elements across them."""
    return hmax * gs.proximity_cells_across


PROXIMITY_BUCKET = 1.25  # faces whose target sizes differ by less than this ratio share one size field


def proximity_sizes(proximity: list[tuple[int, int, float]], face_tags: set[int], hmax: float, hmin: float,
                    cells_across: int, floor: float | None = None,
                    hmin_free: float | None = None) -> dict[int, tuple[float, float, bool]]:
    """Target size of each proximity face: {face: (size, gap, limited)} for its narrowest pair.

    A gap at least as wide as the size floor is a real wall or slot, not a small feature: its size is
    gap / cells_across down to the unfloored minimum hmin_free (D1, F-22), and build_fields lowers Mesh.MeshSizeMin to
    it like an explicit control. A gap narrower than the floor stays floored at hmin; limited marks the faces that get
    fewer than cells_across elements across because of that. Faces whose size reaches hmax need no field."""
    best: dict[int, tuple[float, float, bool]] = {}
    for a, b, gap in proximity:
        if a not in face_tags or b not in face_tags:
            continue
        want = gap / cells_across
        free = hmin_free is not None and (floor is None or gap >= floor)
        lo = hmin_free if free and hmin_free is not None else hmin
        size = max(want, lo)
        if size >= hmax:
            continue
        limited = want < lo * (1 - 1e-9)
        for f in (a, b):
            if f not in best or size < best[f][0]:
                best[f] = (size, gap, limited)
    return best


def proximity_floor_notes(proximity: list[tuple[int, int, float]], face_tags: set[int], sizes: dict[str, Any],
                          cells_across: int) -> list[str]:
    """Log lines for the size floor's effect on proximity: faces it limits, and the lowered minimum size."""
    best = proximity_sizes(proximity, face_tags, sizes["hmax"], sizes["hmin"], cells_across, sizes.get("floor"),
                           sizes.get("hmin_free"))
    out: list[str] = []
    limited = [(gap / size) for size, gap, lim in best.values() if lim]
    if limited:
        out.append(f"Proximity limited by the size floor to {min(limited):.2g} cells across on {len(limited)} face(s)")
    smallest = min((v[0] for v in best.values()), default=None)
    if smallest is not None and smallest < sizes["effective_min"] * (1 - 1e-9):
        out.append(f"Minimum size lowered to {smallest:.4g} so that proximity refinement is honoured")
    return out


def proximity_groups(proximity: list[tuple[int, int, float]], face_tags: set[int], hmax: float, hmin: float,
                     cells_across: int, floor: float | None = None,
                     hmin_free: float | None = None) -> list[tuple[list[int], float, float]]:
    """Group proximity faces into (faces, size, gap) for one Distance + Threshold field each.

    Each face takes its proximity_sizes target; faces whose sizes fall in the same PROXIMITY_BUCKET band share a field
    with the band's smallest size and widest gap, which keeps the field count small for parts with hundreds of pairs."""
    best = proximity_sizes(proximity, face_tags, hmax, hmin, cells_across, floor, hmin_free)
    if not best:
        return []
    base = min(hmin, min(v[0] for v in best.values()))  # bands as before when no size goes below hmin
    bands: dict[int, list[int]] = {}
    for f, (size, _, _) in best.items():
        bands.setdefault(math.floor(math.log(size / base) / math.log(PROXIMITY_BUCKET) + 1e-9), []).append(f)
    out = []
    for k in sorted(bands):
        faces = sorted(bands[k])
        out.append((faces, min(best[f][0] for f in faces), max(best[f][1] for f in faces)))
    return out


def build_fields(settings: MeshSettings, hmax: float, hmin: float, face_tags: set[int], edge_tags: set[int],
                 vol_tags: set[int], vertex_tags: set[int], log=print, volume_map: dict[int, list[int]] | None = None,
                 proximity: list[tuple[int, int, float]] | None = None, floor: float | None = None,
                 hmin_free: float | None = None, own_bodies_only: bool = False) -> list[str]:
    """Create Distance/Threshold/Box/Ball/Constant fields for all local controls. Returns notes.

    volume_map maps original body tags to the volumes that replaced them (prism layers + core).
    proximity holds the face pairs of find_proximity (used when capture_proximity is on); floor and hmin_free (from
    apply_global) let proximity sizes of gaps at least as wide as the size floor go below it (proximity_sizes).
    own_bodies_only (instanced meshing, worker/instancing.py): the size of a control on a body, face, edge or vertex,
    and of a proximity pair, acts on the bodies those entities belong to and nowhere else. Without it a local size
    also grades into whatever stands next to it; a mesh that is copied onto other placements of its body must not
    depend on the neighbours of the one placement that is meshed."""
    notes: list[str] = []
    volume_map = volume_map or {}
    field = gmsh.model.mesh.field
    ids: list[int] = []
    layers_of = {int(v): [int(x) for x in vols] for vols in volume_map.values() for v in vols}

    def own(dim: int, tags: list[int], inner: int) -> int:
        """inner, or with own_bodies_only inner restricted to the bodies (with their boundaries) of these entities."""
        if not own_bodies_only:
            return inner
        level = {int(t) for t in tags}
        for d in range(dim, 3):
            level = {int(u) for t in level for u in gmsh.model.getAdjacencies(d, t)[0]}
        vols = sorted({x for v in level for x in layers_of.get(v, [v])})
        if not vols:
            return inner
        r = field.add("Restrict")
        field.setNumber(r, "InField", inner)
        field.setNumbers(r, "VolumesList", vols)
        field.setNumber(r, "IncludeBoundary", 1)
        return r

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

    def restricted_to_volumes(inner: int, vtags: list[int]) -> int:
        r = field.add("Restrict")
        field.setNumber(r, "InField", inner)
        field.setNumbers(r, "VolumesList", vtags)
        field.setNumber(r, "IncludeBoundary", 0)
        return r

    def constant_on_faces(faces: list[int], size: float) -> int:
        cst = field.add("Constant")
        field.setNumbers(cst, "SurfacesList", faces)
        field.setNumber(cst, "VIn", size)
        field.setNumber(cst, "VOut", 1e22)
        field.setNumber(cst, "IncludeBoundary", 1)
        return cst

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
            ids.append(own(3, vtags, distance_threshold({"SurfacesList": faces}, size, c.growth_rate, c.influence_distance)))
        elif c.kind == "face":
            ftags = [t for t in tags if t in face_tags]
            if not ftags:
                notes.append(f"Sizing '{c.name}': no valid faces")
                continue
            ids.append(own(2, ftags, distance_threshold({"SurfacesList": ftags}, size, c.growth_rate, c.influence_distance)))
        elif c.kind == "edge":
            etags = [t for t in tags if t in edge_tags]
            if not etags:
                notes.append(f"Sizing '{c.name}': no valid edges")
                continue
            if c.num_divisions and c.num_divisions > 0:
                for t in etags:
                    gmsh.model.mesh.setTransfiniteCurve(t, int(c.num_divisions) + 1)
            ids.append(own(1, etags, distance_threshold({"CurvesList": etags}, size, c.growth_rate, c.influence_distance)))
        elif c.kind == "vertex":
            ptags = [t for t in tags if t in vertex_tags]
            if not ptags:
                notes.append(f"Sizing '{c.name}': no valid vertices")
                continue
            gmsh.model.mesh.setSize([(0, t) for t in ptags], size)
            ids.append(own(0, ptags, distance_threshold({"PointsList": ptags}, size, c.growth_rate, c.influence_distance)))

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
        wall = max(inf.first_layer_thickness, hmin * 0.1)
        grade = distance_threshold({"SurfacesList": faces}, wall, inf.growth_rate, total * 1.5)
        if inf.scope == "body":
            # the whole body surface is at the wall size: curves and faces take it from a Constant field, and the
            # Distance grading is evaluated only while the volume is meshed. Evaluating it for every 1D/2D size query
            # took 13-81 s of 1D meshing on the pilot models (PR-P3); in the volume it is unchanged.
            ids.append(restricted_to_volumes(grade, vtags))
            ids.append(constant_on_faces(faces, wall))
        else:
            ids.append(own(2, faces, grade))

    gs = settings.global_settings
    if gs.capture_proximity and proximity:
        groups = proximity_groups(proximity, face_tags, hmax, hmin, gs.proximity_cells_across, floor, hmin_free)
        if groups:
            # gmsh clamps every size field value to Mesh.MeshSizeMin: lower it like apply_global does for explicit controls
            smallest = min(g[1] for g in groups)
            if smallest < gmsh.option.getNumber("Mesh.MeshSizeMin"):
                gmsh.option.setNumber("Mesh.MeshSizeMin", smallest)
        for faces, size, gap in groups:
            d = field.add("Distance")
            field.setNumbers(d, "SurfacesList", faces)
            field.setNumber(d, "Sampling", 100)
            t = field.add("Threshold")
            field.setNumber(t, "InField", d)
            field.setNumber(t, "SizeMin", size)
            field.setNumber(t, "SizeMax", hmax)
            field.setNumber(t, "DistMin", gap)
            field.setNumber(t, "DistMax", gap + _blend_distance(size, hmax, gs.growth_rate, None))
            field.setNumber(t, "StopAtDistMax", 1)
            ids.append(own(2, list(faces), t))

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
