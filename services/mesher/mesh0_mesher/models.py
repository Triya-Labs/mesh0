"""API data contracts shared by the service, the workers and (mirrored in TypeScript) the web app.

Vocabulary deliberately follows what engineers know from Ansys Meshing / HyperMesh:
body/face/edge/vertex sizing, inflation (boundary layers), named selections, element order,
capture curvature, growth rate, mesh metrics.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, Discriminator, Field, Tag, field_validator, model_validator

from .repair.spec import RepairMode, RepairSpec


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


# --------------------------------------------------------------------------------------
# Geometry
# --------------------------------------------------------------------------------------
class Fingerprint(BaseModel):
    """What an entity looked like when a control referenced it, so the reference can be found again after the
    geometry is re-imported or replaced and gmsh hands out different tags (see remap.py)."""
    type: str
    centroid: list[float]
    size: float  # volume, area, length (0 for vertices)
    bbox: list[float]


class EntityRef(BaseModel):
    dim: int = Field(ge=0, le=3)
    tag: int
    fingerprint: Fingerprint | None = None


class BodyGroup(BaseModel):
    """Bodies that share topology: they are fragmented together, so touching bodies of one group share faces and get a
    conformal mesh. Bodies in different groups keep their own faces and are meshed independently (non-conformal); the
    solver deck ties them with *TIE. Bodies in no group share topology with each other, as when there are no groups."""
    id: str = Field(default_factory=lambda: new_id("grp"))
    name: str = "Group"
    bodies: list[EntityRef] = []
    scale: float = 1.0  # scale_applied of the geometry the references were made on (they follow unit changes)
    outdated: bool = False
    unresolved: list[EntityRef] = []


class HealingSettings(BaseModel):
    """Geometry clean-up performed on import (OpenCASCADE ShapeFix via gmsh)."""
    enabled: bool = True
    tolerance: float = 1e-8          # 0 => OCC default
    fix_degenerated: bool = True
    fix_small_edges: bool = True
    fix_small_faces: bool = True
    sew_faces: bool = True
    make_solids: bool = True
    remove_duplicates: bool = True
    # fragment touching bodies so they share faces (conformal multi-body mesh)
    conformal_assembly: bool = True
    # share topology per group (see BodyGroup); empty = all bodies share (when conformal_assembly is on)
    body_groups: list[BodyGroup] = []
    # Defeaturing threshold as a fraction of the bounding-box diagonal; edges / faces smaller than this
    # are reported as small features and (when fix_small_* is on) passed to OCC's fixers.
    small_feature_fraction: float = 0.004
    # Units. STEP/IGES coordinates are converted to millimetres by OpenCASCADE on import using the unit the
    # file declares; BREP/STL/OBJ carry no unit. source_unit overrides how the file's numbers are read
    # ("auto" = the declared unit, or mm when none), target_unit is the model / solver-deck unit, and
    # scale_factor is an extra uniform scale (escape hatch for files modelled at the wrong scale).
    source_unit: Literal["auto", "mm", "cm", "m", "in", "ft"] = "auto"
    target_unit: Literal["mm", "m"] = "mm"
    scale_factor: float = Field(default=1.0, gt=0)
    # Bodies closer than this (model units, not touching) are reported as gaps in the topology report.
    gap_tolerance: float = 0.1
    # Large-assembly mode (more than 250 bodies or 10,000 faces after import, or "on"): one light healing pass without
    # the small-feature fixes, interface detection under a time budget, and no conformal fragment of the whole model
    # (bodies mesh independently; share-topology groups still fragment). The three switches turn each part back on.
    large_assembly: Literal["auto", "on", "off"] = "auto"
    large_assembly_small_feature_fixes: bool = False
    large_assembly_conformal: bool = False
    large_assembly_full_interfaces: bool = False
    # Geometry kernel that reads the CAD file (Wave A). "gmsh": gmsh's own OpenCASCADE importer, as always. "ocp": the
    # OCP kernel (geometry_kernel/, OpenCASCADE 8) reads the file and hands the shape to gmsh as BREP with a verified
    # tag map; CAD files only. "auto": gmsh for now; later Wave A work routes large assemblies and recipe steps that
    # need the kernel to "ocp". The path taken is in the topology report (GeometryTopology.kernel).
    kernel: Literal["auto", "gmsh", "ocp"] = "auto"


class SmallFeature(BaseModel):
    kind: Literal["short_edge", "small_face", "sliver_face", "tiny_body"]
    dim: int
    tag: int
    value: float
    threshold: float
    hint: str


class BodyInfo(BaseModel):
    tag: int
    name: str
    volume: float
    area: float
    bbox: list[float]
    centroid: list[float]
    # inertia tensor about the centroid for unit density (row-major 3x3, model units^5)
    inertia: list[float] = []
    face_tags: list[int]
    edge_tags: list[int]
    # Instanced import (Wave A PR-A2, large assemblies read by the OCP kernel): the tag of the body whose shape this
    # body repeats (its own tag for a prototype), how the copy was found ("prototype": first of its shape, "file": the
    # STEP file places the same solid again, "geometric": another solid of the file proven to be the same shape), and
    # the rigid transform prototype -> body (3x4, row-major: rotation | translation, model units).
    prototype: int | None = None
    instance: Literal["prototype", "file", "geometric"] | None = None
    transform: list[float] | None = None
    color: list[float] | None = None   # colour the CAD file gives the body (sRGB 0..1), kernel path only
    # Sweep class of the body (Wave B PR-B1, geometry_kernel/sweep.py through worker/sweep_report.py), in the tags of
    # this report: {"class": "one_to_one" | "stacked" | "revolve" | "none", "analysed": bool, "summary": one line
    # ("one-to-one along Z"), "axis" (unit vector), "axis_label" ("X" | "Y" | "Z" | None), "axis_point" (revolve),
    # "length", "angle" (degrees, revolve), "source_faces", "target_faces", "side_faces", "linking_edges",
    # "cap_levels": [{"position", "faces_down", "faces_up"}], "sampled_faces", "max_deviation" (radians),
    # "touches_axis", "also": other ways the body could be swept, "entities_listed": False when the faces could not be
    # matched to this report, "reason": None or {"code", "text", "axis", "face", "faces", "count", "face_type"}}.
    # The analyser's verdict only: a mesh job may still refuse the source face. None: imported before PR-B1.
    sweep: dict[str, Any] | None = None
    # Walls of the body (Wave D PR-D1, geometry_kernel/thinwall.py and midsurface.py through worker/thinwall_report.py),
    # in the tags of this report: {"class": "sheet" | "mixed" | "solid", "analysed": bool, "summary": one line ("sheet,
    # wall 1.5"), "thickness": the one wall thickness or None, "walls": [{"thickness", "spread", "pairs", "area",
    # "exact"}], "pairs": [{"faces": [a, b], "thickness", "spread", "exact", "surface", "area", "width", "radius"}],
    # "paired_share", "wall_volume_share", "wall_over_diagonal", "edge_faces" (rims and hole walls), "unpaired_faces"
    # (every other face without a partner), "reason": None for a sheet or {"code", "text", "faces", "count"},
    # "entities_listed", "shell": {"offered": the mid-surface comes out as one stitched shell, "status": "shell" |
    # "refused" | "not_built", "reason": None or {"code", "text", "faces", "count", "numbers"}, "faces": [{"index",
    # "type", "thickness", "area", "origin_faces": the faces of the body it lies between}], "face_count", "edges",
    # "free_edges", "junction_edges", "area", "thickness", "thickness_table", "shell_volume", "mass_delta_percent"
    # (area x thickness against the solid's volume), "digest": sha256 of the mid-surface as BREP}}.
    # Since PR-D2 (general junctions): shell "method" ("square": one thickness, walls at 90 degrees; "general": any
    # angle, curved neighbours, bends, several thicknesses, tapers), "thickness" None when the body has several or a
    # taper, thickness_table rows with "tapered", a tapered face with "thickness_field" {"kind": "linear", "point",
    # "value", "gradient", "min", "max", "vertices": [{"point", "thickness"}]}, a tight bend with "bend" {"radius",
    # "thickness_over_radius"}, a pair of a bend with "bend": True, a reason with "first" (what the 90 degree rule said).
    # A report only: nothing is meshed as a shell unless the body is set to "shell". None: imported before PR-D1.
    thin_wall: dict[str, Any] | None = None


class FaceInfo(BaseModel):
    tag: int
    type: str
    area: float
    body_tags: list[int]
    edge_tags: list[int]
    bbox: list[float]
    centroid: list[float] = []
    name: str | None = None            # name the CAD file gives the face (kernel path only)
    color: list[float] | None = None   # colour the CAD file gives the face (sRGB 0..1), kernel path only


class EdgeInfo(BaseModel):
    tag: int
    type: str
    length: float
    face_tags: list[int]
    vertex_tags: list[int]
    bbox: list[float] = []
    centroid: list[float] = []


class VertexInfo(BaseModel):
    tag: int
    xyz: list[float]
    edge_tags: list[int]


class Interface(BaseModel):
    """Where two bodies meet. contact: they share faces (after conformal fragmenting) or touch;
    overlap: their volumes interfere (an interference fit or a modelling error)."""
    id: str
    kind: Literal["contact", "overlap"]
    body_a: int
    body_b: int
    face_tags: list[int]
    area: float
    volume: float = 0.0              # overlap volume (0 for contacts)
    overlap_bodies: list[int] = []   # bodies the overlap region became after fragmenting
    # contact between bodies of different share-topology groups: the faces are not shared, the deck ties them (*TIE)
    tied: bool = False
    faces_a: list[int] = []          # faces of body_a in contact (tied interfaces only)
    faces_b: list[int] = []


class Gap(BaseModel):
    """Two bodies that do not touch but are closer than HealingSettings.gap_tolerance."""
    body_a: int
    body_b: int
    distance: float
    point_a: list[float]
    point_b: list[float]


class Measurement(BaseModel):
    """Minimum distance (and angle, where both entities define a direction) between two entities."""
    a: EntityRef
    b: EntityRef
    distance: float
    point_a: list[float]
    point_b: list[float]
    angle_deg: float | None = None


class MeasureRequest(BaseModel):
    a: EntityRef
    b: EntityRef


class CadNamedSelection(BaseModel):
    """A named-selection tag read from the CAD file: the bodies whose STEP product name is NS_<name> (dim 3) or, on the
    kernel path, the faces the file names NS_<name> (dim 2)."""
    name: str
    dim: int = 3
    tags: list[int]


class GeometryTopology(BaseModel):
    source_filename: str
    format: str
    units: str = "mm"                 # unit of the model coordinates (after scaling) = deck unit
    source_units: str | None = None   # unit declared in the file (STEP), None when the format has none
    scale_applied: float = 1.0        # uniform scale applied on import
    bbox: list[float]
    diagonal: float
    bodies: list[BodyInfo]
    faces: list[FaceInfo]
    edges: list[EdgeInfo]
    vertices: list[VertexInfo]
    small_features: list[SmallFeature]
    interfaces: list[Interface] = []
    gaps: list[Gap] = []
    cad_named_selections: list[CadNamedSelection] = []  # NS_ tags in the CAD file (bodies; faces on the kernel path)
    healing_applied: HealingSettings
    stats: dict[str, Any]
    suggested: dict[str, Any]  # suggested default sizing (max/min size) etc.
    warnings: list[str] = []
    operations: list[dict[str, Any]] = []  # status of each replayed geometry operation (splits)
    # what defeaturing did (None when there is no defeature step): {"steps", "features", "totals": volume / area before and
    # after, percent change, centroid shift, "bodies", "engines", "valid", "cached", "seconds"}; the entity history is
    # in defeatured.json next to the topology (geometry_kernel/defeature.py)
    defeature: dict[str, Any] | None = None
    # which engine read the file: {"requested", "path": "gmsh" | "ocp", "api", "gmsh", "gmsh_occt"} and, on the OCP
    # path, {"ocp", "occt", "handoff": counts + verified kinds + largest error, "check": geometry_kernel.check report}
    # also "instanced" (bool), "reason", "prepared", and "labelled" (names and colours matched on the plain kernel path)
    kernel: dict[str, Any] | None = None
    # Instanced import of a large assembly: {"enabled", "reason", "bodies", "prototypes", "repeated_prototypes",
    # "instanced_bodies", "file_instances", "geometric_instances", "candidates_rejected", "max_deviation", "families":
    # [{"prototype": body tag, "name", "count"}]}; None when the import was not instanced.
    instancing: dict[str, Any] | None = None
    # Interface checks of an instanced import run after the geometry is ready: "checking" until they end, then "done",
    # or "failed" (interfaces and gaps are then empty because they were not checked). None: checked during the import.
    interface_status: Literal["checking", "done", "failed"] | None = None
    # virtual topology 2.0: the kernel's report of what the merge_faces / collapse_edges operations collapsed and
    # skipped (worker/virtual_topology.py); None when no such operation ran
    virtual_topology: dict[str, Any] | None = None
    # Sweep analysis of the bodies (Wave B PR-B1): {"status": "done" | "not_analysed", "classes": {"one_to_one",
    # "stacked", "revolve", "none": body counts}, "analysed", "not_analysed", "sweepable", "entities_not_listed",
    # "seconds", "engine", "api", "reason" when nothing was analysed}; the classes are in BodyInfo.sweep.
    sweep: dict[str, Any] | None = None
    # Wall analysis of the bodies (Wave D PR-D1): {"status": "done" | "not_analysed", "classes": {"sheet", "mixed",
    # "solid": body counts}, "analysed", "not_analysed", "shell_offered", "shell_refused", "entities_not_listed",
    # "engine", "api", "budget_s" when the time ran out, "seconds_general" and "general_budget_s" (the general
    # mid-surface method and whether its own allowance ran out, PR-D2), "reason" when nothing was analysed}; the walls
    # are in BodyInfo.thin_wall.
    thin_wall: dict[str, Any] | None = None
    # Fasteners (Wave D PR-D5, geometry_kernel/fasteners.py through worker/fastener_report.py): the bodies that are
    # bolts, screws, studs, nuts, washers or inserts by name or by shape ("candidates", each with its evidence), and the
    # groups the context test pre-selects for the Connections panel ("groups": bolt + washers + nut, the clamped bodies,
    # axis, shank radius, grip length, bearing rings). {"status": "done" | "not_analysed" | "checking", "summary",
    # "groups", "candidates", ...}; None on reports written before this field. Nothing is idealised by the import.
    fasteners: dict[str, Any] | None = None


# --------------------------------------------------------------------------------------
# Mesh settings
# --------------------------------------------------------------------------------------
ElementType = Literal["tetrahedral", "hexahedral", "surface_tri", "surface_quad"]
Algorithm2D = Literal["auto", "meshadapt", "delaunay", "frontal_delaunay", "frontal_quads", "packing_parallelograms", "quasi_structured_quad"]
Algorithm3D = Literal["delaunay", "frontal", "hxt"]
HexFormulation = Literal["default", "reduced", "full", "incompatible"]
# shell elements of a body meshed on its mid-surface (Wave D PR-D3): "default" writes S8R (quadratic) and S4 (linear),
# "reduced" S8R and S4R, "full" S8 and S4; the triangles left are S6 / S3 (worker/shell_mesh.SHELL_TYPES)
ShellFormulation = Literal["default", "reduced", "full"]
# how "hexahedral" is meshed (Wave B PR-B2): "auto" sweeps every body that can be swept and meshes the others with
# tetrahedra, with the reason per body; "subdivision" is the legacy method (every tet cut into 4 hexes)
HexMethod = Literal["auto", "subdivision"]
HighOrderOptimize = Literal["none", "optimization", "elastic", "elastic_optimization", "fast_curving"]


class GlobalMeshSettings(BaseModel):
    element_type: ElementType = "tetrahedral"
    element_order: Literal[1, 2] = 2
    serendipity: bool = True  # 20-node hex / 15-node prism instead of 27 / 18 (SecondOrderIncomplete)
    # hex formulation in the deck: default = C3D20R (quadratic) / C3D8I (linear); see worker/elements.HEX_FORMULATIONS
    hex_formulation: HexFormulation = "default"
    hex_method: HexMethod = "auto"
    shell_formulation: ShellFormulation = "default"
    size_mode: Literal["auto", "manual"] = "auto"
    # auto: 0 = coarse ... 1 = very fine. Maps to max size = diag * lerp(0.08, 0.012) and min = max/10
    fineness: float = Field(default=0.5, ge=0, le=1)
    max_size: float | None = None
    min_size: float | None = None
    growth_rate: float = Field(default=1.5, ge=1.05, le=3.0)
    capture_curvature: bool = True
    curvature_normal_angle: float = Field(default=36.0, ge=3, le=90)  # Ansys "fine" span angle; CFD uses 18  # degrees; elements per 2pi = 360/angle
    # automatic curvature angle (F-25, F-32): 18 deg linear / 36 deg quadratic, scaled by 2^(1 - 2 fineness) together with
    # the automatic minimum size (worker/sizing.curvature_angle). Off: curvature_normal_angle as set. Settings saved
    # before this field existed keep a non-default angle they chose (see _curvature_auto_default)
    curvature_auto: bool = True
    capture_proximity: bool = False  # refine narrow gaps between faces of the same body (wall thickness, slots)
    proximity_cells_across: int = Field(default=3, ge=1, le=10)  # elements across a narrow gap
    algorithm_2d: Algorithm2D = "frontal_delaunay"
    algorithm_3d: Algorithm3D = "hxt"
    optimize: bool = True
    optimize_netgen: bool = False
    optimize_threshold: float = Field(default=0.3, ge=0, le=1)
    # curved-element optimiser run after setOrder(2) (PR-P2, decision D2): "none" = curved mid-side nodes with the invalid
    # elements straightened (fast, deterministic, passes inp_validate / ccx); the gmsh optimisers are bounded (passes,
    # time budget) and are always followed by the same straightening pass
    high_order_optimize: HighOrderOptimize = "none"
    smoothing_steps: int = Field(default=1, ge=0, le=20)
    threads: int = Field(default=4, ge=1, le=64)
    extend_size_from_boundary: bool = True
    # small-feature size floor: min size = max(min size, healing.small_feature_fraction x diagonal) so gmsh does
    # not resolve features below the defeaturing threshold (explicit local controls still go below it)
    size_floor_from_defeature: bool = True
    quad_recombine_surface: bool = False  # recombine surface triangles into quads (for surface meshes / hex)
    # reproducible meshing (parity checks, audits): one thread for 1D/2D/3D and Delaunay for 3D tets, so the same
    # input gives the same mesh on every run. Off by default: HXT on `threads` threads is faster (F-37, D6)
    deterministic: bool = False
    # repair stage (Wave C, decision D1): "auto" = whenever the linear mesh has elements at or below the contract's
    # target the repair loop works on them and reports what it did; "off" = the mesh is delivered as gmsh made it.
    # The loop keeps a step only if it improves the mesh; a mesh without such an element is not touched (PR-C2)
    repair: RepairMode = "auto"
    # the Mesh-to-Spec contract of the loop (repair/spec.py): target minimum SICN (never below the gate's fail line),
    # optional maximum edge ratio, element cap, and how far a boundary node may move off the CAD
    repair_contract: RepairSpec = RepairSpec()
    # watertight wrap (Wave C PR-C4), the fallback for an STL that does not close and for a B-Rep whose volume mesh
    # fails: off unless the user asks ("Wrap and mesh"). On: the mesh is made of a wrap of the source (worker/
    # wrap_stage.py), never of the source itself, and the summary's "wrap" says how far the two are apart
    wrap: bool = False

    @model_validator(mode="before")
    @classmethod
    def _curvature_auto_default(cls, data: Any) -> Any:
        # settings without the field (saved projects, API clients, the frozen PWA): an angle other than the old 36 deg
        # default was chosen on purpose, so it stays in force
        if isinstance(data, dict) and "curvature_auto" not in data and data.get("curvature_normal_angle", 36.0) != 36.0:
            return {**data, "curvature_auto": False}
        return data


class SizingControl(BaseModel):
    """Local element size on bodies, faces, edges or vertices (Ansys: body/face/edge/vertex sizing)."""
    id: str = Field(default_factory=lambda: new_id("siz"))
    name: str = "Sizing"
    enabled: bool = True
    kind: Literal["body", "face", "edge", "vertex"] = "face"
    entities: list[EntityRef] = []
    element_size: float = 1.0
    growth_rate: float = Field(default=1.2, ge=1.05, le=3.0)
    # distance over which the local size blends back to the global size (model units); None = auto
    influence_distance: float | None = None
    # for edges: number of divisions instead of size (optional)
    num_divisions: int | None = None
    # set when a geometry change left references that could not be matched (kept in `unresolved`, see remap.py)
    outdated: bool = False
    unresolved: list[EntityRef] = []
    # id of a named selection whose current entities replace `entities` in every job (resolved by the engines:
    # worker/scoped_controls.py, apps/web/src/engine/scopedControls.ts); a deleted set leaves the last entities
    named_selection: str | None = None


class InflationControl(BaseModel):
    """Boundary / inflation layers (prism layers grown from selected faces or whole bodies)."""
    id: str = Field(default_factory=lambda: new_id("inf"))
    name: str = "Inflation"
    enabled: bool = True
    scope: Literal["faces", "body"] = "faces"
    entities: list[EntityRef] = []
    first_layer_thickness: float = 0.2
    growth_rate: float = Field(default=1.2, ge=1.0, le=3.0)
    num_layers: int = Field(default=5, ge=1, le=40)
    # prism_layers: true extruded prisms (gmsh extrudeBoundaryLayer); graded: Threshold-field refinement fallback
    method: Literal["prism_layers", "graded_refinement"] = "prism_layers"
    outdated: bool = False
    unresolved: list[EntityRef] = []
    # id of a named selection whose current entities replace `entities` in every job (resolved by the engines:
    # worker/scoped_controls.py, apps/web/src/engine/scopedControls.ts); a deleted set leaves the last entities
    named_selection: str | None = None


class RefinementRegion(BaseModel):
    """Sphere / box of influence (Ansys: body of influence / sphere of influence)."""
    id: str = Field(default_factory=lambda: new_id("reg"))
    name: str = "Refinement region"
    enabled: bool = True
    shape: Literal["box", "sphere"] = "sphere"
    center: list[float] = [0, 0, 0]
    radius: float = 10.0
    size: list[float] = [10, 10, 10]  # box extents
    element_size: float = 1.0
    transition_thickness: float | None = None


class NamedSelection(BaseModel):
    """Named sets of faces/edges/bodies, exported as node/element sets and surfaces for the solver."""
    id: str = Field(default_factory=lambda: new_id("sel"))
    name: str = "Selection"
    entities: list[EntityRef] = []
    color: str | None = None
    outdated: bool = False
    unresolved: list[EntityRef] = []


class VirtualTopology(BaseModel):
    """Compound faces/edges: merge small adjacent faces so the mesher ignores their shared edges."""
    id: str = Field(default_factory=lambda: new_id("vt"))
    name: str = "Virtual face"
    dim: Literal[1, 2] = 2
    tags: list[int] = []
    outdated: bool = False
    unresolved: list[int] = []  # tags from the previous geometry that could not be matched


class BodyName(BaseModel):
    """A body renamed by the user (F2 in the outline); follows the body across geometry changes."""
    entity: EntityRef
    name: str
    outdated: bool = False


class SplitOperation(BaseModel):
    """Split a body with a plane (worker/operations.py). Replayed after every import, in list order."""
    id: str = Field(default_factory=lambda: new_id("op"))
    name: str = "Split"
    kind: Literal["split"] = "split"
    enabled: bool = True
    body: EntityRef  # the body as it was when the split was defined (tag + fingerprint)
    point: list[float] = [0.0, 0.0, 0.0]
    normal: list[float] = [0.0, 0.0, 1.0]
    keep: Literal["both", "positive", "negative"] = "both"  # positive = the side the normal points to
    scale: float = 1.0  # scale_applied of the geometry the split was defined on (point and body follow unit changes)
    outdated: bool = False  # the body was not found when the operations were last replayed


class DefeatureFace(BaseModel):
    """A face named by a defeature step: what it looked like when it was picked (see remap.py), the tag it had then
    (a hint only) and, once the kernel has found it, the digest of what it touches (geometry_kernel/signature.py), by
    which it is found again when a revised CAD file moved it."""
    tag: int | None = None
    fingerprint: Fingerprint
    adjacency: str = ""


class DefeatureOperation(BaseModel):
    """Remove small features before meshing (geometry_kernel/defeature.py; the `defeature` step of the Prep Recipe).
    Kept in MeshSettings.defeature_steps and replayed by the OCP kernel in every job that imports the source, before
    healing and before any split.

    feature "holes" / "fillets" / "chamfers" / "text": every recognised feature of that kind up to max_size (diameter,
    radius, strip width, face size); max_size None = automatic (healing.small_feature_fraction x the model diagonal).
    `faces` then lists faces to keep: a feature that contains one of them is left alone.
    feature "faces": exactly the faces listed are removed."""
    id: str = Field(default_factory=lambda: new_id("op"))
    name: str = "Defeature"
    kind: Literal["defeature"] = "defeature"
    enabled: bool = True
    feature: Literal["holes", "fillets", "chamfers", "text", "faces"] = "faces"
    max_size: float | None = Field(default=None, gt=0)  # model units
    faces: list[DefeatureFace] = []
    # "auto": OpenCASCADE 8 (OCP), then gmsh's own occ.defeature for a feature it cannot remove; the report names
    # the engine per feature
    engine: Literal["auto", "ocp", "gmsh"] = "auto"
    # the step stops removing features when its total volume change would pass this (percent of the model volume)
    max_volume_change_percent: float = Field(default=0.5, ge=0)
    scale: float = 1.0  # scale_applied of the geometry max_size and the faces were defined on
    outdated: bool = False  # nothing of the step was found, or nothing could be removed, at the last replay


class DefeaturePreviewRequest(BaseModel):
    """Which features to look for (POST .../geometry/defeature/preview): a size limit per kind in model units, None =
    automatic; kinds left out are not looked for."""
    limits: dict[Literal["holes", "fillets", "chamfers", "text"], float | None] = {"holes": None, "fillets": None, "chamfers": None, "text": None}


class MergeFacesOperation(BaseModel):
    """Virtual topology 2.0 (worker/virtual_topology.py, Prep Recipe step "merge_faces"): after healing, every strip
    face narrower than max_width is taken out of the topology by the OCP kernel; the faces beside it then meet at one
    edge. No surface changes; the mesh leaves the CAD by at most the width, at that edge only."""
    id: str = Field(default_factory=lambda: new_id("op"))
    name: str = "Suppress strip faces"
    kind: Literal["merge_faces"] = "merge_faces"
    enabled: bool = True
    max_width: float = Field(gt=0)  # model units of the geometry the operation was defined on (see scale)
    scale: float = 1.0
    outdated: bool = False


class CollapseEdgesOperation(BaseModel):
    """Virtual topology 2.0 (Prep Recipe step "collapse_edges"): after healing, every edge shorter than max_length
    is taken out of the topology by the OCP kernel; its two end points become one vertex."""
    id: str = Field(default_factory=lambda: new_id("op"))
    name: str = "Suppress short edges"
    kind: Literal["collapse_edges"] = "collapse_edges"
    enabled: bool = True
    max_length: float = Field(gt=0)
    scale: float = 1.0
    outdated: bool = False


def _operation_kind(v: Any) -> str:
    kind = v.get("kind", "split") if isinstance(v, dict) else getattr(v, "kind", "split")
    return kind if kind in ("split", "merge_faces", "collapse_edges") else "split"


# an operation without a kind is a split (every operation stored before Wave A)
GeometryOperation = Annotated[
    Union[Annotated[SplitOperation, Tag("split")], Annotated[MergeFacesOperation, Tag("merge_faces")],
          Annotated[CollapseEdgesOperation, Tag("collapse_edges")]],
    Discriminator(_operation_kind)]


class InstancingSettings(BaseModel):
    """Instanced meshing of an instanced import (Wave A PR-A3; the Prep Recipe step "instancing"): every repeated
    body is meshed once and the mesh is copied onto the other bodies of the same shape (worker/instancing.py).
    A control on any body of a family acts on all of them. `unique` lists the bodies taken out of their family
    ("make unique"): each is meshed on its own, with only the controls set on itself. mode "off" meshes every body
    on its own, as before PR-A3. Not part of the geometry hash: the imported geometry is the same either way."""
    mode: Literal["auto", "off"] = "auto"
    unique: list[EntityRef] = []
    outdated: bool = False
    unresolved: list[EntityRef] = []


class HexMethodChoice(BaseModel):
    """The mesh method of single bodies (Wave B PR-B5; the Prep Recipe step "hex_method"), whatever the element shape
    of the job: "tet" keeps tetrahedra on these bodies in a hex job; "auto" sweeps them in a tet job where a swept
    mesh is found (tetrahedra otherwise, with the reason, as under "Hex"). When two entries name a body, the later one
    counts. On an instanced import a choice on one body acts on every body that shares its mesh; "make unique" takes a
    body out of that. Not part of the geometry hash: the imported geometry is the same either way."""
    id: str = Field(default_factory=lambda: new_id("hxm"))
    name: str = ""
    enabled: bool = True
    method: Literal["auto", "tet"] = "tet"
    bodies: list[EntityRef] = []
    outdated: bool = False
    unresolved: list[EntityRef] = []


class BodyMethodChoice(BaseModel):
    """Whether single bodies are meshed as solids or as shells on their mid-surface (Wave D; the Prep Recipe step
    "midsurface"). Schema only in PR-D1: the import job already says for every body whether a shell can be offered
    (`BodyInfo.thin_wall`), the recipe records the choice with what the kernel built, and a mesh job still meshes
    every body as a solid and says so in a warning. PR-D3 meshes the chosen bodies as shells. When two entries name
    a body, the later one counts. Not part of the geometry hash: the imported geometry is the same either way."""
    id: str = Field(default_factory=lambda: new_id("bdm"))
    name: str = ""
    enabled: bool = True
    method: Literal["solid", "shell"] = "shell"
    bodies: list[EntityRef] = []
    outdated: bool = False
    unresolved: list[EntityRef] = []


class FastenerChoice(BaseModel):
    """Fastener groups the user accepted for idealisation (Wave D PR-D6; the Prep Recipe step "connections"). Each
    entry of `bolts` is the bolt, screw or stud body of one group of the import's fastener report
    (`GeometryTopology.fasteners`): the mesh job leaves the group's bodies (bolt, nut, washers) out of the mesh and
    writes a beam bolt in their place (worker/connections.py). `preload` is the force of each bolt of this choice in
    newtons; None takes the rule of its size (connections.default_preload), and the deck says which one it was. A
    group that holds nothing ("seated screw") is only left out. Nothing is idealised unless it is listed here. Not
    part of the geometry hash: the imported geometry is the same either way."""
    id: str = Field(default_factory=lambda: new_id("fst"))
    name: str = ""
    enabled: bool = True
    bolts: list[EntityRef] = []
    preload: float | None = Field(default=None, ge=0)
    outdated: bool = False
    unresolved: list[EntityRef] = []


class InterfaceChoice(BaseModel):
    """How two touching bodies that keep their own faces are joined in the deck (Wave D PR-D6): "tie" (*TIE, what the
    deck writes today between share-topology groups), "contact" (*CONTACT PAIR with the named *SURFACE INTERACTION)
    or "none" (nothing is written). `friction` is the coefficient of this pair; None takes the one of
    ConnectionSettings. Bodies that share their nodes (a conformal import) have no such choice: the job says so."""
    id: str = Field(default_factory=lambda: new_id("ifc"))
    name: str = ""
    enabled: bool = True
    body_a: EntityRef
    body_b: EntityRef
    kind: Literal["tie", "contact", "none"] = "contact"
    friction: float | None = Field(default=None, ge=0)
    outdated: bool = False
    unresolved: list[EntityRef] = []


class ConnectionSettings(BaseModel):
    """Connections of an assembly (Wave D PR-D6, worker/connections.py): accepted fasteners and the choice per
    interface. `interface_default` acts on every interface without a choice of its own: "as_imported" writes what the
    deck wrote before this setting existed (*TIE between share-topology groups, nothing elsewhere), "tie" and
    "contact" join every pair of touching bodies that keep their own faces. With nothing in here the deck is bit for
    bit the deck without connections."""
    fasteners: list[FastenerChoice] = []
    interfaces: list[InterfaceChoice] = []
    interface_default: Literal["as_imported", "tie", "contact"] = "as_imported"
    friction: float = Field(default=0.0, ge=0)   # coefficient of every contact pair without its own

    def active(self) -> bool:
        return (any(c.enabled and c.bolts for c in self.fasteners) or any(c.enabled for c in self.interfaces)
                or self.interface_default != "as_imported")


class PartitionChoice(BaseModel):
    """One recorded cut of a body into sweepable blocks (Wave B PR-B4; the Prep Recipe step "partition"). A hex job
    finds the cuts of a body with no sweep direction by itself; a recorded cut is applied instead of that search, so
    the blocks stay the ones that were looked at, also on revised geometry: the plane is placed again from the
    concave edges it was found at (`edges`), and from `point` only when no edge is named. The cuts of one body are
    made in list order. The body is not divided in the model: its blocks are meshed as one conformal all-hex mesh on
    the body's own faces. Not part of the geometry hash: the imported geometry is the same either way."""
    id: str = Field(default_factory=lambda: new_id("cut"))
    name: str = ""
    enabled: bool = True
    body: EntityRef
    point: list[float] = [0.0, 0.0, 0.0]
    normal: list[float] = [0.0, 0.0, 1.0]
    edges: list[EntityRef] = []
    outdated: bool = False
    unresolved: list[EntityRef] = []


class MeshSettings(BaseModel):
    global_settings: GlobalMeshSettings = GlobalMeshSettings()
    healing: HealingSettings = HealingSettings()
    sizing_controls: list[SizingControl] = []
    inflation_controls: list[InflationControl] = []
    refinement_regions: list[RefinementRegion] = []
    named_selections: list[NamedSelection] = []
    virtual_topology: list[VirtualTopology] = []
    # subset of body tags to mesh (empty = all)
    bodies: list[int] = []
    body_names: list[BodyName] = []
    # geometry operations, replayed after every import: split by plane in list order; the virtual-topology kinds
    # (merge_faces, collapse_edges) run once, right after healing and before any split
    operations: list[GeometryOperation] = []
    # defeature steps, replayed by the OCP kernel in every import before healing and before the operations above
    # (server). Together the two lists are the project's Prep Recipe.
    defeature_steps: list[DefeatureOperation] = []
    # instanced meshing of repeated bodies (instanced imports only; see InstancingSettings)
    instancing: InstancingSettings = InstancingSettings()
    # the mesh method of single bodies: tetrahedra in a hex job, swept hexahedra in a tet job (see HexMethodChoice)
    hex_methods: list[HexMethodChoice] = []
    # recorded cuts of bodies into sweepable blocks, applied by hex jobs instead of the cut search (see PartitionChoice)
    partitions: list[PartitionChoice] = []
    # solid or shell per body (see BodyMethodChoice); empty: every body is a solid, as before Wave D
    body_methods: list[BodyMethodChoice] = []
    # accepted fasteners and interface choices (see ConnectionSettings); empty: the deck is the deck without them
    connections: ConnectionSettings = ConnectionSettings()

    def shell_bodies(self) -> list[int]:
        """The tags of the bodies set to "shell" (the later entry counts when two name a body), sorted."""
        chosen: dict[int, str] = {}
        for c in self.body_methods:
            if c.enabled:
                for e in c.bodies:
                    if e.dim == 3:
                        chosen[int(e.tag)] = c.method
        return sorted(t for t, m in chosen.items() if m == "shell")

    def recorded_cuts(self) -> dict[int, list[dict[str, Any]]]:
        """{body tag: its recorded cuts [{"point", "normal", "edges": edge tags}]}, in list order (worker/hex_sweep.analyse)."""
        out: dict[int, list[dict[str, Any]]] = {}
        for c in self.partitions:
            if c.enabled and not c.outdated and c.body.dim == 3:
                out.setdefault(int(c.body.tag), []).append({"point": list(c.point), "normal": list(c.normal),
                                                             "edges": [int(e.tag) for e in c.edges if e.dim == 1]})
        return out

    def recipe_operations(self) -> list[dict[str, Any]]:
        """Every geometry operation as the workers take them (load_geometry): defeature steps, then the others."""
        return [o.model_dump() for o in self.defeature_steps] + [o.model_dump() for o in self.operations]


# --------------------------------------------------------------------------------------
# Jobs
# --------------------------------------------------------------------------------------
JobStatus = Literal["queued", "running", "succeeded", "failed", "cancelled"]


class JobLogLine(BaseModel):
    t: float
    level: Literal["info", "warning", "error", "debug"] = "info"
    text: str


class Job(BaseModel):
    id: str = Field(default_factory=lambda: new_id("job"))
    project_id: str
    kind: Literal["geometry", "mesh", "estimate"]
    status: JobStatus = "queued"
    progress: float = 0.0
    phase: str = "queued"
    message: str = ""
    created_at: str = Field(default_factory=utcnow)
    started_at: str | None = None
    finished_at: str | None = None
    wall_seconds: float = 0.0
    cpu_cores: int = 1
    estimate_credits: float | None = None
    cost_credits: float | None = None
    result: dict[str, Any] | None = None
    error: str | None = None
    log: list[JobLogLine] = []


# --------------------------------------------------------------------------------------
# Mesh results
# --------------------------------------------------------------------------------------
class QualityMetric(BaseModel):
    name: str
    label: str
    min: float
    max: float
    mean: float
    # histogram over [range_min, range_max] in `bins` buckets
    range_min: float
    range_max: float
    counts: list[int]
    # fraction of elements worse than the acceptance threshold and the threshold used
    threshold: float
    below_threshold: int
    higher_is_better: bool
    std: float = 0.0
    tail: float | None = None  # 99.9th percentile (0.1st when higher is better)


class MeshSummary(BaseModel):
    id: str
    project_id: str
    name: str
    created_at: str
    settings: MeshSettings
    num_nodes: int
    num_elements: int
    element_counts: dict[str, int]  # e.g. {"C3D10": 12000, "C3D15": 300}
    per_body: list[dict[str, Any]]
    quality: list[QualityMetric]
    # quality gates (spec 4.3): {"verdict": pass|warn|fail, "failed_elements", "warned_elements", "rules": [...]}
    gates: dict[str, Any] | None = None
    dof: int = 0  # structural degrees of freedom, 3 per node
    worst_elements: list[dict[str, Any]]
    wall_seconds: float
    cpu_cores: int
    cost_credits: float
    exports: list[str]
    warnings: list[str] = []
    bbox: list[float] = []
    skin_triangles: int = 0
    mesh_seconds: float = 0.0
    metered_credits: float = 0.0  # before the per-job minimum
    # sha256 of the source file + healing settings the mesh was made from (see remap.geometry_hash)
    geometry_hash: str | None = None
    # what the mesher actually ran with (optional, so older summaries still load): parity metadata (F-37, D6)
    deterministic: bool | None = None
    threads_used: int | None = None
    algorithm_3d_used: str | None = None  # gmsh 3D algorithm of the attempt that succeeded (None for surface meshes)
    gmsh_version: str | None = None
    retries: list[str] = []  # reason of the (at most one) automatic retry
    # how quadratic elements were made (PR-P2): {"mode": "curved" | "curved_straightened" | "optimized" |
    # "optimized_straightened" | "straight", "straightened": n, "optimiser": name | None, ...}; None for linear meshes
    high_order: dict[str, Any] | None = None
    # what the merge_faces / collapse_edges operations did to the geometry this mesh was made from (PR-A5): the kernel
    # report with engine, counts, largest deviation and volume before / after; None when no such operation ran
    virtual_topology: dict[str, Any] | None = None
    # instanced meshing (PR-A3): {"enabled", "bodies", "meshed_bodies", "copied_bodies", "families", "largest_family",
    # "detached": [{"body", "reason"}], "copied_nodes", "copied_elements", "seconds"}, or {"enabled": False, "reason"}
    # on an instanced import that was meshed body by body; None when the import was not instanced
    instancing: dict[str, Any] | None = None
    # hexahedral jobs (Wave B PR-B2): {"method": "auto", "bodies", "swept_bodies", "tet_bodies", "swept_elements",
    # "swept_nodes", "seconds"} or {"method": "subdivision"}; the rows of per_body then carry "method" ("sweep" | "tet"),
    # "hex_fraction", and for a swept body "source_rung", "layers", "scaled_jacobian" {"min", "median"}, "rungs",
    # "controls_not_applied", for the others "reason" {"code", "text"}. None for jobs that did not ask for hexahedra
    hex: dict[str, Any] | None = None
    # repair stage (Wave C, repair/report.py): {"api", "mode", "status": "off" | "no_tetrahedra" | "clean" | "measured"
    # | "repaired" | "improved" | "unchanged", "contract", "changed", "before" / "after": {"tetrahedra", "failing",
    # "min_sicn", "by_cause"}, "operators", "largest_node_move", "volume_before", "volume_after", "curved_only",
    # "patches", "bodies", "absorbed": {"faces", "curves", "selections"}, "regions": [{"body", "center", "radius",
    # "bbox"}], "left", "seconds", "message"};
    # None for surface meshes and for summaries written before Wave C
    repair: dict[str, Any] | None = None
    # crash containment (Wave C PR-C7, worker/crash_guard.py): which path produced this mesh and what it left out:
    # {"attempts", "fallbacks": [{"stage", "fallback", "reason"}], "path": "as_asked" | "deterministic" | "isolated" |
    # "other_surface_algorithm" | "no_optimisation" | "without_layers" | ..., "isolated": {"forks", "crashes", "seconds",
    # "bodies"} | None, "unmeshed": [{"tag", "name", "reason", "bodies"}], "unmeshed_bodies"}. None when the first
    # launch produced the whole mesh
    containment: dict[str, Any] | None = None
    # watertight wrap (Wave C PR-C4, worker/wrap_stage.py), only for a mesh the user asked to wrap: {"asked", "banner",
    # "volume", "reference_volume", "reference", "reference_exact", "volume_delta_percent", "distance": {"max",
    # "mean", "max_over_diagonal"}, "size", "background_cell", "tetrahedra", "bodies", "closed", "min_sicn",
    # "thin_walls": [{"label", "thickness", "share"}], "faces": {"source", "on_wrap", "not_on_wrap",
    # "missing_from_source"}, "source": {...}, "not_applied", "seconds"}. None for every other mesh
    wrap: dict[str, Any] | None = None
    # connections (Wave D PR-D6, worker/connections.py), only for a mesh whose settings chose any: {"summary":
    # {"bolts", "couplings", "pretension_nodes", "bodies_left_out", "left_out_only", "contact_pairs", "ties",
    # "preload_total", "removed_volume"}, "bolts": [{"id", "group", "label", "kind", "body", "name", "diameter",
    # "length", "preload", "preload_source", "stiffness", "nodes", "element", "ends": [{"side", "kind", "body",
    # "surface", "faces", "area", "exact_area", "area_delta_percent", "method"}], "removed"}], "left_out": [{"tag",
    # "name", "group", "volume"}], "not_idealised": [{"body", "name", "reason"}], "interfaces": [{"a", "b", "kind",
    # "slave", "master", "friction", "was"}], "not_applied", "material", "interaction", "formula"}. None otherwise
    connections: dict[str, Any] | None = None
    # shell jobs (Wave D PR-D3, worker/shell_mesh.py), a job whose bodies are all set to "Shell" and all have a
    # mid-surface: {"bodies": [{"tag", "name", "elements", "quads", "quad_fraction", "thickness", "sections": [{"elset",
    # "thickness", "faces", "elements", "area", "nodal"}], "faces", "area", "volume", "shell_volume",
    # "mass_delta_percent", "free_edges", "junction_edges", "thickness_table", "edge_faces", "unpaired_faces"}],
    # "elements", "quads", "triangles", "quad_fraction", "rules": {"requested", "method", "mapped_faces",
    # "curved_faces", "recombination", "quasi_structured"?: {"used", "reason" | "seconds"}}, "normals": {"patches",
    # "faces_reversed", "conflicts", "rule"}, "face_rules", "material", "formulation", "selections": [{"name", "nodes",
    # "elements", "surface", "unresolved"}], "nodal_thickness_nodes", "seconds"}. None for every other mesh
    shell: dict[str, Any] | None = None


# --------------------------------------------------------------------------------------
# Projects / account
# --------------------------------------------------------------------------------------
class GeometryState(BaseModel):
    filename: str
    format: str
    size_bytes: int
    uploaded_at: str
    status: Literal["processing", "ready", "failed"] = "processing"
    job_id: str | None = None
    error: str | None = None
    stats: dict[str, Any] = {}
    hash: str | None = None  # sha256 of source + healing settings
    mapping: MappingReport | None = None  # how controls were re-attached after the last Replace / re-heal


class MappingItem(BaseModel):
    owner_kind: Literal["sizing", "inflation", "selection", "virtual", "bodies", "body_name", "operation", "body_group", "defeature", "instancing", "hex_method", "partition", "body_method", "fastener", "interface"]
    owner_id: str
    owner_name: str
    dim: int
    old_tag: int
    new_tag: int | None = None
    # removed: the entity was removed by a defeature step (it is kept in the control's `unresolved` list)
    status: Literal["kept", "remapped", "unmatched", "ambiguous", "removed"]
    candidates: list[int] = []


class MappingReport(BaseModel):
    job_id: str | None = None
    reason: Literal["replace", "reheal"] = "replace"
    previous_filename: str = ""
    filename: str = ""
    created_at: str = Field(default_factory=utcnow)
    counts: dict[str, int] = {}
    items: list[MappingItem] = []


class BodyStyle(BaseModel):
    """Display colour and opacity of one body, saved with the project (never part of MeshSettings, so a colour change
    never marks a mesh out of date). The body is found again by its fingerprint after a re-heal or replace."""
    entity: EntityRef
    color: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")
    opacity: float = Field(default=1.0, ge=0.0, le=1.0)
    # scale_applied of the geometry the fingerprint was taken on (it follows unit changes)
    scale: float | None = None

    @field_validator("entity")
    @classmethod
    def _body(cls, v: EntityRef) -> EntityRef:
        if v.dim != 3:
            raise ValueError("body_styles: entity must be a body reference")
        return v


class ProjectDisplay(BaseModel):
    """Per-project display state that persists across reloads. Hidden bodies stay session-only on purpose."""
    body_styles: list[BodyStyle] = []


class Project(BaseModel):
    id: str = Field(default_factory=lambda: new_id("prj"))
    name: str
    description: str = ""
    created_at: str = Field(default_factory=utcnow)
    updated_at: str = Field(default_factory=utcnow)
    geometry: GeometryState | None = None
    mesh_settings: MeshSettings = MeshSettings()
    mesh_ids: list[str] = []
    credits_spent: float = 0.0
    tags: list[str] = []
    display: ProjectDisplay = ProjectDisplay()


class ProjectUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    tags: list[str] | None = None
    display: ProjectDisplay | None = None


class ProjectCreate(BaseModel):
    name: str
    description: str = ""
    sample: str | None = None  # load a bundled sample geometry


class LedgerEntry(BaseModel):
    id: str = Field(default_factory=lambda: new_id("txn"))
    at: str = Field(default_factory=utcnow)
    project_id: str | None
    job_id: str | None
    kind: Literal["mesh", "grant", "storage", "refund"]
    description: str
    credits: float  # negative = spent
    detail: dict[str, Any] = {}


class Account(BaseModel):
    name: str = "Demo workspace"
    plan: str = "Pay as you go"
    balance_credits: float
    ledger: list[LedgerEntry] = []


class Estimate(BaseModel):
    elements: int
    nodes: int
    surface_elements: int
    seconds: float
    cores: int
    credits: float
    usd: float
    breakdown: dict[str, Any]
    warnings: list[str] = []
    too_large: bool = False


GeometryState.model_rebuild()
Project.model_rebuild()
