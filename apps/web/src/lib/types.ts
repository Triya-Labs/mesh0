/** TypeScript mirror of services/mesher/mesh0_mesher/models.py */

/** What an entity looked like when a control referenced it (see engine/remap.ts). */
export interface Fingerprint { type: string; centroid: number[]; size: number; bbox: number[] }
export interface EntityRef { dim: 0 | 1 | 2 | 3; tag: number; fingerprint?: Fingerprint | null }

/** Bodies that share topology (engine/groups.ts): fragmented together, so touching bodies of one group share faces and
 * mesh conformally. Bodies in different groups keep their own faces (non-conformal) and are joined by *TIE in the deck.
 * Bodies in no group share topology with each other, as when there are no groups. */
export interface BodyGroup {
  id: string
  name: string
  bodies: EntityRef[]
  /** scale_applied of the geometry the references were made on (they follow unit changes) */
  scale?: number
  outdated?: boolean
  unresolved?: EntityRef[]
}

export interface HealingSettings {
  enabled: boolean
  tolerance: number
  fix_degenerated: boolean
  fix_small_edges: boolean
  fix_small_faces: boolean
  sew_faces: boolean
  make_solids: boolean
  remove_duplicates: boolean
  conformal_assembly: boolean
  /** share topology per group; empty = all bodies share (when conformal_assembly is on) */
  body_groups?: BodyGroup[]
  small_feature_fraction: number
  /** how the file's numbers are read; 'auto' = the unit the STEP file declares, else mm */
  source_unit: 'auto' | LengthUnit
  /** unit of the model coordinates and the solver deck */
  target_unit: 'mm' | 'm'
  /** extra uniform scale applied on import */
  scale_factor: number
  /** bodies closer than this (model units, not touching) are reported as gaps */
  gap_tolerance: number
  /** large-assembly mode: 'auto' above 250 bodies or 10,000 faces (light healing, interface budget, no global fragment) */
  large_assembly?: 'auto' | 'on' | 'off'
  /** large-assembly mode: keep the small-feature fixes */
  large_assembly_small_feature_fixes?: boolean
  /** large-assembly mode: still fragment the whole assembly (conformal) */
  large_assembly_conformal?: boolean
  /** large-assembly mode: check every candidate body pair (no time budget) */
  large_assembly_full_interfaces?: boolean
  /** which engine reads the CAD file (server): 'gmsh' importer, 'ocp' geometry kernel (STEP, BREP), 'auto' = gmsh for now */
  kernel?: 'auto' | 'gmsh' | 'ocp'
}

/** Which engine read the file (server). On the 'ocp' path: kernel versions, the verified hand-off to gmsh and the geometry check. */
export interface KernelInfo {
  requested: 'auto' | 'gmsh' | 'ocp'
  path: 'gmsh' | 'ocp'
  api: number
  gmsh: string
  gmsh_occt: string | null
  ocp?: string
  occt?: string
  /** why a requested kernel was not used (a mesh file, an IGES file) */
  reason?: string
  handoff?: {
    counts: { bodies: number; faces: number; edges: number; vertices: number }
    verified: string[]
    max_error: { size: number; centre: number }
    brep_bytes: number
    seconds: Record<string, number>
  }
  check?: {
    valid: boolean
    bodies: number
    checked: number
    invalid: {
      index: number
      brepcheck: boolean
      problems: { counts: Record<string, number>; faces: number[]; shells: string[] }
      self_intersecting: boolean | null
      self_intersecting_faces: number[]
    }[]
    self_intersection_checked: number
    self_intersection_skipped: number
    seconds: number
  }
}

export type LengthUnit = 'mm' | 'cm' | 'm' | 'in' | 'ft'

export interface SmallFeature {
  kind: 'short_edge' | 'small_face' | 'sliver_face' | 'tiny_body'
  dim: number
  tag: number
  value: number
  threshold: number
  hint: string
}

export interface BodyInfo {
  tag: number; name: string; volume: number; area: number; bbox: number[]; centroid: number[]
  /** inertia tensor about the centroid for unit density, row-major 3x3 (model units^5) */
  inertia?: number[]
  face_tags: number[]; edge_tags: number[]
  /** instanced import (server): tag of the body whose shape this body repeats (its own tag for the first of a shape) */
  prototype?: number | null
  /** how the copy was found: first of its shape, placed again by the file, or another solid proven to be the same shape */
  instance?: 'prototype' | 'file' | 'geometric' | null
  /** rigid placement of the prototype, 3x4 row-major (rotation | translation); null = as in the file */
  transform?: number[] | null
  /** colour from the CAD file, sRGB 0..1 */
  color?: number[] | null
  /** sweep class of the body (server, Wave B PR-B1); absent on reports made before it and in the browser engine */
  sweep?: SweepInfo | null
  /** walls of the body (server, Wave D PR-D1); absent on reports made before it and in the browser engine */
  thin_wall?: ThinWallInfo | null
}

/** A reason of the wall report: the code, the sentence to show, and the faces it names (report tags). */
export interface ThinWallReason {
  code: string; text?: string; faces: number[]; count: number; numbers?: Record<string, number>; detail?: string
  /** the reason of the rule for walls at 90 degrees, when the general method was tried after it (PR-D2) */
  first?: string
}

/** What the wall analysis found for one body (server, Wave D PR-D1): 'sheet' = made of walls, 'mixed' = walls and
 * solid parts, 'solid' = no walls. `shell` says whether the body can be meshed as a shell on its mid-surface
 * (`offered`), with the mid-surface the kernel built or the named reason it was refused. */
export interface ThinWallInfo {
  class: 'sheet' | 'mixed' | 'solid'
  /** false when the body was not analysed (a mesh file, no kernel, the time budget); `reason` then says why */
  analysed: boolean
  /** one line for lists: "sheet, wall 1.5", "solid", "not analysed" */
  summary?: string
  /** the wall thickness when the body has one (model units) */
  thickness?: number | null
  walls?: { thickness: number; spread: number; pairs: number; area: number; exact: boolean }[]
  /** pairs of opposite faces (report tags) with the measured distance between them */
  pairs?: { faces: number[]; thickness: number; spread: number; exact: boolean; surface: string; area: number; width: number; radius: number | null
    /** the cylinder pair of a bend between two walls (PR-D2) */
    bend?: boolean }[]
  paired_share?: number | null
  wall_volume_share?: number | null
  wall_over_diagonal?: number | null
  /** faces across the wall thickness (the cut edges of the sheet) */
  edge_faces?: number[]
  /** faces without a partner */
  unpaired_faces?: number[]
  reason?: ThinWallReason | null
  /** false when the faces could not be named in report tags */
  entities_listed?: boolean
  shell?: {
    offered: boolean
    status: 'shell' | 'refused' | 'not_built'
    reason?: ThinWallReason | null
    /** which method built it (PR-D2): 'square' = walls of one thickness at 90 degrees, 'general' = any angle, curved
     * neighbours, bends, several thicknesses, tapers */
    method?: 'square' | 'general' | null
    faces?: {
      index: number; type: string
      /** the wall thickness of the face; on a tapered face its mean */
      thickness: number
      area: number; origin_faces: number[]
      /** a tapered face: thickness = value + gradient . (x - point), and its value at every vertex of the face */
      thickness_field?: { kind: 'linear'; point: number[]; value: number; gradient: number[]; min: number; max: number
        vertices: { point: number[]; thickness: number }[] }
      /** a bend tighter than a fifth of its radius: deflection is a shell result there, stress in the bend is not */
      bend?: { radius: number; thickness_over_radius: number }
    }[]
    face_count?: number
    edges?: number
    free_edges?: number
    junction_edges?: number
    area?: number
    thickness?: number | null
    thickness_table?: { thickness: number; faces: number; area: number; tapered?: boolean }[]
    volume?: number | null
    shell_volume?: number | null
    /** mass of the shell (area x thickness) against the solid, percent */
    mass_delta_percent?: number | null
    digest?: string | null
  } | null
}

/** Wall classes of an import (server, Wave D PR-D1): body counts; the walls of a body are in BodyInfo.thin_wall. */
export interface ThinWallSummary {
  status: 'done' | 'not_analysed'
  classes: { sheet: number; mixed: number; solid: number }
  analysed: number
  not_analysed: number
  shell_offered: number
  shell_refused: number
  entities_not_listed?: number
  api?: number
  engine?: string
  prototypes?: number
  budget_s?: number
  /** the general mid-surface method ran out of its own allowance (PR-D2); seconds_general is what it took */
  general_budget_s?: number
  seconds_general?: number
  reason?: string
}

/** What the sweep analyser found for one body (server): whether it can be meshed with swept hexahedra and how. A
 * geometric verdict only: a mesh job may still refuse the source face. Faces and edges are tags of the report. */
export interface SweepInfo {
  /** 'blocks' (PR-B4): no single sweep, but the cut search found plane cuts that divide the body into blocks that
   * each have one (see `partition`) */
  class: 'one_to_one' | 'stacked' | 'revolve' | 'blocks' | 'none'
  /** false: the body was not analysed (a mesh file, no kernel on the server, ...); `reason.text` says why */
  analysed: boolean
  /** "one-to-one along Z", "stacked along X, 4 cap levels", "revolve about Z", "not sweepable", "not analysed" */
  summary: string
  axis?: number[] | null
  axis_label?: 'X' | 'Y' | 'Z' | null
  /** a point of the revolve axis */
  axis_point?: number[] | null
  /** sweep length (model units); null for a revolve */
  length?: number | null
  /** turn of a revolve in degrees (360 = full) */
  angle?: number | null
  source_faces: number[]
  target_faces: number[]
  /** the walls of a sweep; every turned face of a revolve */
  side_faces: number[]
  linking_edges: number[]
  cap_levels: { position: number; faces_down: number[]; faces_up: number[] }[]
  /** faces judged from sampled normals (free-form surfaces) */
  sampled_faces?: number[]
  /** largest angle (radians) by which an accepted face misses its exact role */
  max_deviation?: number
  touches_axis?: boolean | null
  /** other ways the body could be swept (a cylinder is a prism and a solid of revolution) */
  also?: { class: string; axis: number[] | null; axis_point?: number[] | null; cap_levels?: number; length?: number | null; angle?: number | null; touches_axis?: boolean | null }[]
  /** false: the class holds but the faces could not be matched to the report, so none are listed */
  entities_listed?: boolean
  reason?: { code: string; text: string; axis?: number[] | null; face?: number | null; faces: number[]; count: number; face_type?: string | null } | null
  /** class 'blocks' (PR-B4): the cuts, the blocks and the cut faces between them */
  partition?: SweepPartition | null
  /** class 'blocks': why the body is not one sweep (the reason it would have as class 'none') */
  single_sweep?: SweepInfo['reason']
  /** class 'none': why the cut search found no blocks */
  no_partition?: { code: string; text: string } | null
}

/** How a body without a sweep direction is divided into sweepable blocks (server, PR-B4). The body is not cut in the
 * model: a hex job meshes the blocks as one conformal mesh on the body's own faces. */
export interface SweepPartition {
  /** the cut planes; `edges`: the concave edges of the body a cut starts from (report tags) */
  cuts: { point: number[]; normal: number[]; edges: number[]; area?: number }[]
  blocks: { class: 'one_to_one' | 'stacked'; axis: number[]; axis_label?: 'X' | 'Y' | 'Z' | null; length: number; volume: number; centroid: number[]; bbox: number[] }[]
  /** the cut faces: which two blocks meet there (0-based) and the outline of the face */
  interfaces: { blocks: number[]; area: number; centroid: number[]; loop: number[][] }[]
  volume_before: number
  volume_after: number
  /** the cuts were recorded in the settings (MeshSettings.partitions), not searched */
  recorded?: boolean
}

/** Sweep analysis of a geometry (server): how many bodies fall in each class. */
export interface SweepSummary {
  status: 'done' | 'not_analysed'
  classes: { one_to_one: number; stacked: number; revolve: number; blocks?: number; none: number }
  analysed: number
  not_analysed: number
  sweepable: number
  entities_not_listed?: number
  engine?: string
  api?: number
  reason?: string
}
export interface FaceInfo {
  tag: number; type: string; area: number; body_tags: number[]; edge_tags: number[]; bbox: number[]; centroid?: number[]
  /** face name from the CAD file (server, kernel import) */
  name?: string | null
  /** face colour from the CAD file, sRGB 0..1 */
  color?: number[] | null
}

/** Repeated parts found on import (server, large-assembly mode): each family is one shape placed several times
 * (prototype = tag of its first body). */
export interface InstanceFamily { prototype: number; name: string; count: number }
export interface InstancingSummary {
  enabled: boolean
  reason?: string
  bodies: number
  prototypes: number
  repeated_prototypes: number
  instanced_bodies: number
  file_instances?: number
  geometric_instances?: number
  candidates_rejected?: number
  max_deviation?: number
  families?: InstanceFamily[]
}
export interface EdgeInfo { tag: number; type: string; length: number; face_tags: number[]; vertex_tags: number[]; bbox?: number[]; centroid?: number[] }
export interface VertexInfo { tag: number; xyz: number[]; edge_tags: number[] }

/** Where two bodies meet. contact: shared faces (after conformal fragmenting) or touching; overlap: interfering volumes. */
export interface Interface {
  id: string
  kind: 'contact' | 'overlap'
  body_a: number
  body_b: number
  face_tags: number[]
  area: number
  /** overlap volume (0 for contacts) */
  volume: number
  /** bodies the overlap region became after fragmenting */
  overlap_bodies: number[]
  /** contact between bodies of different share-topology groups: faces not shared, tied in the deck (*TIE) */
  tied?: boolean
  /** faces of body_a / body_b in contact (tied interfaces only) */
  faces_a?: number[]
  faces_b?: number[]
}

/** Two bodies that do not touch but are closer than HealingSettings.gap_tolerance. */
export interface Gap { body_a: number; body_b: number; distance: number; point_a: number[]; point_b: number[] }

/** Minimum distance (and angle, where both entities define a direction) between two entities. */
export interface Measurement { a: EntityRef; b: EntityRef; distance: number; point_a: number[]; point_b: number[]; angle_deg: number | null }

export interface GeometryTopology {
  source_filename: string
  format: string
  /** unit of the model coordinates (after scaling) = deck unit */
  units: string
  /** unit declared in the file (STEP); null when the format has none */
  source_units?: string | null
  /** uniform scale applied on import */
  scale_applied?: number
  bbox: number[]
  diagonal: number
  bodies: BodyInfo[]
  faces: FaceInfo[]
  edges: EdgeInfo[]
  vertices: VertexInfo[]
  small_features: SmallFeature[]
  interfaces: Interface[]
  gaps: Gap[]
  /** NS_ tags read from the CAD file (server): body named NS_<name> -> selection <name>. */
  cad_named_selections?: { name: string; dim: number; tags: number[] }[]
  healing_applied: HealingSettings
  stats: Record<string, number | string | boolean>
  suggested: {
    max_size: number; min_size: number; curvature_normal_angle: number; growth_rate: number; estimated_elements_default: number
    /** strip faces and short edges under the automatic limit (server, CAD files); absent when there are none */
    virtual_topology?: VirtualTopologySuggestion | null
  }
  warnings: string[]
  /** status of each replayed geometry operation */
  operations?: OperationStatus[]
  /** what the "suppress strip faces / short edges" operations did on this import (server); null when none ran */
  virtual_topology?: VirtualTopologyReport | null
  /** which engine read the file, and its versions (server) */
  kernel?: KernelInfo | null
  /** what the defeature steps did in this import (server); null / absent when there are none */
  defeature?: DefeatureReport | null
  /** repeated parts found by the instanced import (server); absent on the plain import path */
  instancing?: InstancingSummary | null
  /** interface checks run after the geometry is ready on the instanced path: 'checking' until they finish */
  interface_status?: 'checking' | 'done' | 'failed' | null
  /** sweep classes of the bodies (server, Wave B PR-B1): the counts; the class of a body is in BodyInfo.sweep */
  sweep?: SweepSummary | null
  /** wall classes of the bodies (server, Wave D PR-D1): the counts; the walls of a body are in BodyInfo.thin_wall */
  thin_wall?: ThinWallSummary | null
  /** fasteners found in the assembly (server, Wave D PR-D5): candidates with their evidence and the groups that are
   * pre-selected for the Connections panel. A report only: nothing is idealised. Absent on reports made before it and
   * in the browser engine. */
  fasteners?: FastenerReport | null
}

export type FastenerClass = 'bolt' | 'pin' | 'nut' | 'washer' | 'insert' | 'sleeve' | 'rivet' | 'standoff'
/** bolt_nut, screw (ends in a threaded hole, an insert or the material), stud_nut: joints. seated_screw: a screw that
 * sits in one body and clamps nothing in this model (pre-selected to be left out, never a connection). */
export type FastenerGroupKind = 'bolt_nut' | 'screw' | 'stud_nut' | 'seated_screw'

/** Where the load of a joint enters a body: a ring under the head or the nut, the cone of a countersunk head, the wall
 * of the threaded hole, or the material around a shank end that has no hole drawn. */
export interface FastenerBearing {
  side: 'head' | 'nut' | 'thread'
  kind: 'ring' | 'cone' | 'wall' | 'embedded'
  body: number
  faces: number[]
  centre: number[]
  normal: number[]
  inner_radius: number
  outer_radius: number
  length: number
}

export interface FastenerGroup {
  id: number
  kind: FastenerGroupKind
  /** false: the screw holds nothing in this model */
  joint: boolean
  label: string
  bolt: number
  washers: number[]
  /** the washers under the head (a stud: under its nut) */
  washers_head?: number[]
  nut: number | null
  insert: number | null
  clamped: number[]
  threaded: number | null
  /** bodies that sit loose on the shank in a gap the screw spans */
  loose: number[]
  /** the fastener bodies an idealisation would take out */
  bodies: number[]
  axis: { point: number[]; direction: number[] }
  shank_radius: number
  shank_length: number
  head_radius: number
  grip_length: number
  gap: number
  countersunk: boolean
  drive: boolean
  bearing: FastenerBearing[]
  preselected: boolean
  /** one sentence per kind of evidence */
  evidence: { name: string; shape: string; context: string }
}

export interface FastenerCandidate {
  body: number
  name: string
  class: FastenerClass | null
  name_class: FastenerClass | null
  shape_class: FastenerClass | null
  by_name: boolean
  by_shape: boolean
  /** passed: the bolt of a group; member: a part of a group; failed: listed with the reason */
  context: 'passed' | 'member' | 'failed' | 'not_analysed'
  reason: { code: string; text: string } | null
  group: number | null
  preselected: boolean
  axis: { point: number[]; direction: number[] } | null
  shank_radius: number | null
  length: number | null
}

export interface FastenerReport {
  status: 'done' | 'not_analysed' | 'checking'
  /** why not, when not analysed */
  reason?: string
  code?: string
  summary: {
    bodies: number; prototypes: number; candidates: number; groups: number; joints: number; seated: number
    preselected_bodies: number; named: number; not_preselected: number
    by_class: Record<string, number>; by_kind: Record<string, number>; budget_s?: number
  } | null
  groups: FastenerGroup[]
  candidates: FastenerCandidate[]
  engine?: string
  api?: number
}

export type DefeatureKind = 'holes' | 'fillets' | 'chamfers' | 'text'

/** A face named by a defeature step: what it looked like when picked, and what it touches (filled in by the kernel). */
export interface DefeatureFace { tag?: number | null; fingerprint: Fingerprint; adjacency?: string }

/** Remove small features before meshing (server, OCP kernel). feature 'holes' | 'fillets' | 'chamfers' | 'text': every
 * recognised feature of that kind up to max_size (null = automatic), `faces` lists faces to keep; 'faces': exactly the
 * listed faces are removed. Replayed in every import before healing and before the split operations. */
export interface DefeatureOperation {
  id: string
  name: string
  kind: 'defeature'
  enabled: boolean
  feature: DefeatureKind | 'faces'
  max_size?: number | null
  faces: DefeatureFace[]
  engine?: 'auto' | 'ocp' | 'gmsh'
  max_volume_change_percent?: number
  scale?: number
  outdated?: boolean
}

export interface DefeatureFeatureResult {
  id: string; step: string; kind: DefeatureKind | 'faces'; size: number; size_label: string; body: number; faces: number
  bbox: number[]; centroid: number[]; area: number; volume_estimate: number | null
  status: 'removed' | 'failed' | 'skipped' | 'excluded'; engine: string; reason: string; volume_delta: number; seconds: number
}
export interface DefeatureStepResult {
  id: string; name: string; feature: DefeatureKind | 'faces'; status: 'applied' | 'partly_applied' | 'not_found' | 'failed' | 'skipped' | 'unsupported'
  message: string; engine: string; limit?: number | null; automatic?: boolean; numbers: Record<string, number>
}
export interface DefeatureTotals {
  volume_before: number; volume_after: number; volume_delta: number; volume_delta_percent: number; mass_delta_percent: number
  area_before: number; area_after: number; area_delta: number; area_delta_percent: number
  centroid_before: number[]; centroid_after: number[]; centroid_shift: number
  faces_before: number; faces_after: number
  features_found: number; features_removed: number; features_failed: number; features_skipped: number; features_excluded: number
}
/** The delta report of the defeature steps (geometry_kernel/defeature.py). totals is null when the steps could not run. */
export interface DefeatureReport {
  steps: DefeatureStepResult[]
  features: DefeatureFeatureResult[]
  totals: DefeatureTotals | null
  engines: string[]
  valid: boolean
  changed: boolean
  cached?: boolean
  budget_exhausted?: boolean
  seconds?: number
  auto_size?: number | null
  versions?: { ocp?: string; occt?: string }
}

export interface DefeatureCandidate {
  id: string; kind: DefeatureKind; size: number; size_label: string; body: number; bbox: number[]; centroid: number[]; area: number
  volume_estimate: number; faces: DefeatureFace[]
  /** every face of the feature exists in the geometry on screen (false once a defeature step removed it) */
  in_geometry: boolean
}
/** What the given limits would remove (POST .../geometry/defeature/preview); nothing is changed. */
export interface DefeaturePreview {
  features: DefeatureCandidate[]
  counts: Partial<Record<DefeatureKind, number>>
  limits: Partial<Record<DefeatureKind, number>>
  automatic: DefeatureKind[]
  auto_size: number
  diagonal: number
  volume: number
  faces: number
  seconds: number
}

export interface OperationStatus {
  id: string; status: string; body_tag: number | null; candidates: number[]; pieces: number[]; message: string
  /** virtual-topology operations (server): the kind, the engine that ran it and its numbers (collapsed, skipped, limit, max_deviation, volume_delta_percent) */
  kind?: string
  engine?: string
  numbers?: Record<string, number>
}

/** Candidates the topology report lists for the two virtual-topology operations (worker/virtual_topology.py suggest). */
export interface VirtualTopologySuggestion {
  /** the automatic limit: 1e-4 of the bounding-box diagonal, in model units */
  limit: number
  strip_faces: { tag: number; width: number; length: number; into: number[] }[]
  short_edges: { tag: number; length: number }[]
}

/** The kernel's report of a strip-face / short-edge suppression (geometry_kernel/virtual_topology.py collapse). */
export interface VirtualTopologyReport {
  engine: string
  applied: boolean
  strip_faces: number
  short_edges: number
  max_width: number
  max_length: number
  /** largest distance between a removed edge and the edge that replaced it (model units) */
  max_deviation: number
  counts_before: Record<string, number>
  counts_after: Record<string, number>
  volume_before: number
  volume_after: number
  volume_delta_percent: number
  collapsed: { kind: string; shape?: string; width?: number; length?: number; centroid: number[] }[]
  skipped: { kind: string; width?: number; length?: number; centroid: number[]; reason: string }[]
  seconds?: number
  error?: string
}

/** Suppress every strip face narrower than max_width (server, OCP kernel). The faces beside it then meet at one edge. */
export interface MergeFacesOperation {
  id: string
  name: string
  kind: 'merge_faces'
  enabled: boolean
  /** model units of the geometry the operation was defined on (see scale) */
  max_width: number
  scale?: number
  outdated?: boolean
}

/** Suppress every edge shorter than max_length (server, OCP kernel). Its end points become one vertex. */
export interface CollapseEdgesOperation {
  id: string
  name: string
  kind: 'collapse_edges'
  enabled: boolean
  max_length: number
  scale?: number
  outdated?: boolean
}

export type VirtualTopologyOperation = MergeFacesOperation | CollapseEdgesOperation
/** Everything a server project's operations list can hold (lib/virtualTopology.ts geometryOperations). */
export type GeometryOperation = SplitOperation | VirtualTopologyOperation

/** Split a body with a plane (engine/operations.ts). Replayed after every import, in list order. */
export interface SplitOperation {
  id: string
  name: string
  kind: 'split'
  enabled: boolean
  /** the body as it was when the split was defined (tag + fingerprint) */
  body: EntityRef
  point: number[]
  normal: number[]
  /** positive = the side the normal points to */
  keep: 'both' | 'positive' | 'negative'
  /** scale_applied of the geometry the split was defined on (point and body follow unit changes) */
  scale?: number
  outdated?: boolean
}

export type ElementType = 'tetrahedral' | 'hexahedral' | 'surface_tri' | 'surface_quad'
export type Algorithm2D = 'auto' | 'meshadapt' | 'delaunay' | 'frontal_delaunay' | 'frontal_quads' | 'packing_parallelograms' | 'quasi_structured_quad'
export type Algorithm3D = 'delaunay' | 'frontal' | 'hxt'
export type HexFormulation = 'default' | 'reduced' | 'full' | 'incompatible'
/** how a hex job makes its hexahedra (server, PR-B2): auto = swept where a body can be swept, tetrahedra elsewhere;
 * subdivision = the legacy mesher (every tetrahedron cut into four hexahedra) */
export type HexMethod = 'auto' | 'subdivision'
export type HighOrderOptimize = 'none' | 'optimization' | 'elastic' | 'elastic_optimization' | 'fast_curving'

/** Shell element formulation (server, PR-D3): 'default' S8R / S4, 'reduced' S8R / S4R, 'full' S8 / S4. Triangles left
 * by the quad mesher are S6 / S3 in all three. */
export type ShellFormulation = 'default' | 'reduced' | 'full'

export interface GlobalMeshSettings {
  element_type: ElementType
  element_order: 1 | 2
  serendipity: boolean
  /** hex formulation in the deck: default = C3D20R (quadratic) / C3D8 (linear) */
  hex_formulation?: HexFormulation
  /** server only (PR-B2); absent = auto */
  hex_method?: HexMethod
  /** shell elements in the deck (server, Wave D PR-D3): default = S8R (quadratic) / S4 (linear); absent = default */
  shell_formulation?: ShellFormulation
  size_mode: 'auto' | 'manual'
  fineness: number
  max_size: number | null
  min_size: number | null
  growth_rate: number
  capture_curvature: boolean
  curvature_normal_angle: number
  /** automatic curvature angle: 18° linear / 36° quadratic scaled by 2^(1 − 2·fineness), with the automatic minimum size (server only, PR-20) */
  curvature_auto?: boolean
  capture_proximity: boolean
  proximity_cells_across: number
  algorithm_2d: Algorithm2D
  algorithm_3d: Algorithm3D
  optimize: boolean
  optimize_netgen: boolean
  optimize_threshold: number
  high_order_optimize: HighOrderOptimize
  smoothing_steps: number
  threads: number
  extend_size_from_boundary: boolean
  /** min size = max(min size, defeaturing threshold); local controls may still go below it */
  size_floor_from_defeature?: boolean
  quad_recombine_surface: boolean
  /** reproducible meshing (parity, audits): one thread for 1D/2D/3D and Delaunay for 3D tets (F-37, D6) */
  deterministic?: boolean
  /** repair stage (server, Wave C): auto = work on failing elements and report it; off = the mesh as gmsh made it. Absent = auto */
  repair?: RepairMode
  /** the Mesh-to-Spec contract of the repair stage (server, Wave C); absent = the gate's own limits */
  repair_contract?: RepairContract
  /** Wrap and mesh (server, Wave C PR-C4): mesh a watertight wrap of the geometry instead of the geometry. Only ever
   * set by the user (the failure card's button, or this switch); absent = false */
  wrap?: boolean
}

export type RepairMode = 'auto' | 'off'

/** Mesh-to-Spec contract (server, services/mesher/mesh0_mesher/repair/spec.py). The server refuses a target below
 * the quality gate's fail line: a contract can be stricter than the gate, never looser. */
export interface RepairContract {
  /** an element at or below this SICN is a target of the repair loop (default: the gate's fail line, 0.01) */
  min_sicn?: number
  /** an element above this edge ratio is a target too (null: the edge ratio is not a target) */
  max_edge_ratio?: number | null
  /** the mesh may not grow beyond this many elements (null: the job's part cap) */
  max_elements?: number | null
  /** a boundary node moves at most this fraction of the local element size ... */
  max_move_size_fraction?: number
  /** ... and this fraction of the body's diagonal; 0 in either keeps the surface where it is */
  max_move_diagonal_fraction?: number
  max_volume_change_percent?: number
  /** the last operator: one new mesh of the job with a finer size around what is left (default true) */
  local_remesh?: boolean
}

export type RepairCause = 'short_boundary_edge' | 'short_boundary_edge_apex_inside' | 'overlapping_boundary_edges' | 'boundary_feature' | 'interior' | 'other'

/** Tetrahedra at or below the contract's target, straight-sided, with the reason each one fails. */
export interface RepairCounts {
  tetrahedra: number
  failing: number
  min_sicn: number | null
  by_cause: Record<RepairCause, number>
}

/** The curve guard of the quadratic step (server, worker/high_order.py curve_guard). `straightened` is complete;
 * `elements` lists the worst 100 at most. Its operator row in the repair report has the name "curve_guard". */
export interface CurveGuardReport {
  line: number
  checked: number
  curved: number
  curved_only: number
  straightened: number
  /** with the copies of instanced bodies (set when something was straightened or left) */
  straightened_with_copies?: number
  rounds: number
  nodes_moved: number
  largest_move: number
  largest_boundary_move: number
  /** kept curved: straightening would move a boundary node farther than the repair contract allows */
  over_allowed_move: number
  /** still failing only when curved after the guard */
  left: number
  /** fail with straight sides too: left to the verdict */
  straight_failing: number
  jacobian_after: number
  volume_before: number | null
  volume_after: number | null
  by_body: Record<string, number>
  elements: { body: number; centroid: [number, number, number]; curved_sicn: number; straight_sicn: number; largest_move: number }[]
  truncated: boolean
  seconds: number
}

export interface RepairOperatorRow {
  name: string
  cause: string
  elements_touched: number
  failing_before: number
  failing_after: number
  largest_node_move: number
  volume_before: number
  volume_after: number
  kept: boolean
  seconds: number
  note: string
  /** single steps of the operator that were kept (PR-C2; absent on the curve guard's row) */
  steps?: number
}

/** What the repair stage of a mesh job measured and did (server, repair/report.py). status: "clean" nothing at or
 * below the target; "repaired" none left; "improved" fewer left; "unchanged" no step was kept; "measured" counted
 * only (a mesh with inflation layers). The loop keeps a step only if it improves the mesh. PR-C3: the curve guard of
 * the quadratic step adds its operator row (name "curve_guard", cause "curved_only"). */
export interface RepairReport {
  api: number
  mode: RepairMode
  status: 'off' | 'no_tetrahedra' | 'clean' | 'measured' | 'repaired' | 'improved' | 'unchanged' | (string & {})
  contract: RepairContract
  changed: boolean
  before: RepairCounts | null
  after: RepairCounts | null
  operators: RepairOperatorRow[]
  largest_node_move: number
  volume_before: number | null
  volume_after: number | null
  /** elements of the finished mesh that fail only once their edges are curved (null for a linear mesh) */
  curved_only: number | null
  patches: { count: number; rings: number; tetrahedra: number; interface_triangles: number; cad_triangles: number; locked_triangles: number } | null
  bodies: { body: number; failing: number; min_sicn?: number; failing_before?: number; by_cause?: Record<RepairCause, number> }[]
  /** CAD faces and edges that lost every element to the repair, and the named selections that pointed at them (PR-C2) */
  absorbed?: { faces: number[]; curves: number[]; selections: { name: string; dim: number; tags: number[]; all: boolean }[] }
  /** where elements were rewritten: one box per patch (PR-C2), for the viewer */
  regions?: { body: number; center: [number, number, number]; radius: number; bbox?: [number, number, number, number, number, number] }[]
  /** why the surface steps on the elements left were refused: reason -> count (PR-C2) */
  left?: Record<string, number>
  /** what the stage wrote into the mesh (PR-C2) */
  written?: Record<string, number>
  seconds: number
  message: string
}

export interface SizingControl {
  id: string
  name: string
  enabled: boolean
  kind: 'body' | 'face' | 'edge' | 'vertex'
  entities: EntityRef[]
  element_size: number
  growth_rate: number
  influence_distance: number | null
  num_divisions: number | null
  /** set when a geometry change left references that could not be matched; they are kept in `unresolved` */
  outdated?: boolean
  unresolved?: EntityRef[]
  /** scoped by a named selection (its id): its entities are used when a job is sent, so later edits to the set apply */
  named_selection?: string | null
}

export interface InflationControl {
  id: string
  name: string
  enabled: boolean
  scope: 'faces' | 'body'
  entities: EntityRef[]
  first_layer_thickness: number
  growth_rate: number
  num_layers: number
  method: 'prism_layers' | 'graded_refinement'
  outdated?: boolean
  unresolved?: EntityRef[]
  /** scoped by a named selection (its id): its entities are used when a job is sent, so later edits to the set apply */
  named_selection?: string | null
}

export interface RefinementRegion {
  id: string
  name: string
  enabled: boolean
  shape: 'box' | 'sphere'
  center: number[]
  radius: number
  size: number[]
  element_size: number
  transition_thickness: number | null
}

export interface NamedSelection { id: string; name: string; entities: EntityRef[]; color: string | null; outdated?: boolean; unresolved?: EntityRef[] }
export interface VirtualTopology { id: string; name: string; dim: 1 | 2; tags: number[]; outdated?: boolean; unresolved?: number[] }
/** A body renamed by the user (F2 in the outline); follows the body across geometry changes. */
export interface BodyName { entity: EntityRef; name: string; outdated?: boolean }

/** Instanced meshing (server, instanced imports): bodies with one shape are meshed once and the mesh is copied onto
 * the others. `unique` lists bodies taken out of the sharing, each meshed on its own with its own controls. */
export interface InstancingSettings { mode: 'auto' | 'off'; unique: EntityRef[]; outdated?: boolean; unresolved?: number[] }

/** What a mesh job reports about instanced meshing (worker/instancing.py Plan.summary); `enabled: false` with the
 * reason when the import was instanced but nothing was copied. Absent on every other mesh. */
export interface MeshInstancing {
  enabled: boolean
  reason?: string
  bodies?: number
  meshed_bodies?: number
  copied_bodies?: number
  families?: number
  largest_family?: number
  detached?: { body: number; reason: string }[]
  copied_nodes?: number
  copied_elements?: number
  seconds?: Record<string, number>
}

/** The mesh method chosen for single bodies (server, Wave B PR-B5), whatever the element shape of the job: 'tet' keeps
 * tetrahedra on these bodies in a hex job, 'auto' sweeps them in a tet job where a swept mesh is found. When two
 * entries name a body, the later one counts. */
export interface HexMethodChoice { id: string; name?: string; enabled?: boolean; method: 'auto' | 'tet'; bodies: EntityRef[]; outdated?: boolean; unresolved?: EntityRef[] }

/** One recorded cut of a body into sweepable blocks (server, Wave B PR-B4; the Prep Recipe step "partition"). A hex
 * job applies the recorded cuts of a body instead of searching for cuts; `edges` are the concave edges the plane is
 * placed from again on changed geometry. */
export interface PartitionChoice { id: string; name?: string; enabled?: boolean; body: EntityRef; point: number[]; normal: number[]; edges: EntityRef[]; outdated?: boolean; unresolved?: EntityRef[] }

/** Solid or shell per body (server, Wave D; the Prep Recipe step "midsurface"). Recorded from PR-D1 on; a mesh job
 * meshes a body set to 'shell' as a shell from PR-D3 on and says so in a warning until then. When two entries name a
 * body, the later one counts. */
export interface BodyMethodChoice { id?: string; name?: string; enabled?: boolean; method: 'solid' | 'shell'; bodies: EntityRef[]; outdated?: boolean; unresolved?: EntityRef[] }

/** Fasteners accepted for idealisation (server, Wave D PR-D6; the Prep Recipe step "connections"): each entry of
 * `bolts` is the bolt, screw or stud body of one group of the import's fastener report. The mesh job leaves the
 * group's bodies out and writes a pre-tensioned beam bolt in their place. preload in newtons; null = the rule of the
 * bolt's size. */
export interface FastenerChoice { id: string; name?: string; enabled?: boolean; bolts: EntityRef[]; preload?: number | null; outdated?: boolean; unresolved?: EntityRef[] }
export type InterfaceKind = 'tie' | 'contact' | 'none'
/** How two touching bodies that keep their own faces are joined in the deck (server, PR-D6). */
export interface InterfaceChoice { id: string; name?: string; enabled?: boolean; body_a: EntityRef; body_b: EntityRef; kind: InterfaceKind; friction?: number | null; outdated?: boolean; unresolved?: EntityRef[] }
export interface ConnectionSettings {
  fasteners: FastenerChoice[]
  interfaces: InterfaceChoice[]
  /** for interfaces without a choice of their own; 'as_imported' = ties between share-topology groups, as before */
  interface_default?: 'as_imported' | 'tie' | 'contact'
  /** friction coefficient of contact pairs without their own */
  friction?: number
}

/** What a mesh job made of the connection choices (server, PR-D6): `MeshSummary.connections`. */
export interface ConnectionReportBolt {
  id: number; group: number; label: string; kind: FastenerGroupKind; body: number; name: string
  diameter: number; length: number; preload: number; preload_source: 'user' | 'rule'
  removed: { tag: number; name: string; group: number; volume: number | null }[]
}
export interface ConnectionReport {
  summary: { bolts: number; couplings: number; pretension_nodes: number; bodies_left_out: number; left_out_only: number; contact_pairs: number; ties: number; preload_total: number; removed_volume: number; not_idealised: number }
  bolts: ConnectionReportBolt[]
  left_out: { tag: number; name: string; group: number; volume: number | null }[]
  not_idealised: { body: number; name: string; code: string; reason: string }[]
  interfaces: { a: number; b: number; kind: InterfaceKind; was: InterfaceKind; friction: number | null; chosen: boolean; written?: boolean; names: string[] }[]
  not_applied: string[]
  units: string
}

export interface MeshSettings {
  global_settings: GlobalMeshSettings
  healing: HealingSettings
  sizing_controls: SizingControl[]
  inflation_controls: InflationControl[]
  refinement_regions: RefinementRegion[]
  named_selections: NamedSelection[]
  virtual_topology: VirtualTopology[]
  bodies: number[]
  body_names?: BodyName[]
  /** geometry operations (split by plane), replayed after every import. On the server the list can also hold the
   * two virtual-topology kinds: read it through geometryOperations (lib/virtualTopology.ts). */
  operations?: SplitOperation[]
  /** defeature steps (server): replayed by the OCP kernel before healing and before the operations above */
  defeature_steps?: DefeatureOperation[]
  /** server only; absent in settings saved before instanced meshing and in the in-browser engine */
  instancing?: InstancingSettings
  /** server only (PR-B5); absent = every body follows the element shape of the job */
  hex_methods?: HexMethodChoice[]
  /** server only (PR-B4); absent = hex jobs search the cuts of every body that needs them */
  partitions?: PartitionChoice[]
  /** server only (Wave D PR-D1); absent = every body is meshed as a solid */
  body_methods?: BodyMethodChoice[]
  /** server only (Wave D PR-D6); absent = no fastener is idealised and the interfaces are written as imported */
  connections?: ConnectionSettings
}

export type JobStatus = 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled'
export interface JobLogLine { t: number; level: 'info' | 'warning' | 'error' | 'debug'; text: string }

export interface Job {
  id: string
  project_id: string
  kind: 'geometry' | 'mesh' | 'estimate'
  status: JobStatus
  progress: number
  phase: string
  message: string
  created_at: string
  started_at: string | null
  finished_at: string | null
  wall_seconds: number
  cpu_cores: number
  estimate_credits: number | null
  cost_credits: number | null
  result: Record<string, unknown> | null
  error: string | null
  log: JobLogLine[]
  version?: number
}

/** Why a mesh job failed, read from gmsh's log (engine/diagnostics.ts, worker/diagnostics.py); on `job.result.diagnostics`. */
export interface JobDiagnostics {
  message: string
  /** part_cap: a part would pass the per-part element cap (server worker/part_cap.py) */
  category: 'intersection' | 'boundary_recovery' | 'empty_volume' | 'slivers' | 'surface' | 'curve' | 'volume' | 'other' | 'part_cap'
  /** part_cap: global sizes that would bring the part under the cap */
  /** extend_size_from_boundary false: the part fits with 'Extend sizes from boundary' off (many small edges) */
  fit_sizes?: { max_size: number; min_size: number; extend_size_from_boundary?: boolean }
  entities: { dim: 0 | 1 | 2 | 3; tag: number }[]
  /** where gmsh found the intersection, when it says */
  point: number[] | null
  hint: string
  /** the server offers "Wrap and mesh" for this failure (jobs.wrap_offer, PR-C4); absent = not offered */
  wrap?: WrapOffer
  /** the server offers shells for the thin bodies of this failure instead of the wrap (jobs.shell_offer, PR-D4); absent = not offered */
  shell?: ShellOffer
  /** the bodies of the file overlap and came in unmerged (PR-D7): the hint says so; absent = not the case */
  overlapping_bodies?: boolean
}

export interface ShellOffer {
  offered: boolean
  reason: 'open_surface' | 'volume_mesh_failed'
  /** the bodies to set to "Shell": thin bodies the import offers a mid-surface for, meshed as solids by the failed job */
  bodies: number[]
  text: string
}

export interface WrapOffer {
  offered: boolean
  /** open_surface: a mesh file whose surface does not close; volume_mesh_failed: the volume mesher failed on the bodies */
  reason: 'open_surface' | 'volume_mesh_failed'
  text: string
}

/** A finer element size proposed for a wrap whose volume is outside 1 % of its source (server, worker/wrap_stage.py
 * propose_size). because: from the volume delta, or two elements across the thinnest wall. */
export interface WrapProposal {
  element_size: number
  now: number
  because: 'volume' | 'thin_walls' | (string & {})
  estimated_elements: number
  over_cap: boolean
}

/** What a wrapped mesh is, against its source (server, worker/wrap_stage.py, PR-C4); on `MeshSummary.wrap`. */
export interface WrapReport {
  /** the sentence the mesh carries everywhere: first warning, job log, deck header */
  banner: string
  /** element size of the wrap, in model units */
  size: number
  units: string
  volume: number
  reference_volume: number
  /** what the reference volume is ("volume of the CAD bodies", "volume enclosed by the source triangles") */
  reference: string
  /** false: the source does not close, or its bodies overlap or its faces cross, so its volume is approximate */
  reference_exact: boolean
  /** why the reference is approximate, when it is not that the source does not close (PR-D7) */
  reference_note?: string | null
  /** (volume - reference_volume) / reference_volume in percent; null when the source encloses no volume */
  volume_delta_percent: number | null
  /** distance of the wrap's surface from the source triangles; max_in_element_sizes: the largest distance over the
   * wrap's element size (Wave D PR-D7) */
  distance: { max: number; mean: number; max_over_diagonal?: number; max_in_element_sizes?: number }
  /** element size the wrap ran with, and the share of the source's volume the wrap has (Wave D PR-D7) */
  element_size?: number
  kept_volume?: number | null
  /** the finer element size to wrap with next, when the volume delta is outside 1 % (Wave D PR-D7); null inside it */
  proposal?: WrapProposal | null
  tetrahedra: number
  bodies?: number
  /** source faces thinner than two elements, named before the wrap ran */
  thin_walls?: { label: number; thickness: number; share: number }[]
  thin_limit?: number
  faces?: { source: number; on_wrap: number; not_on_wrap: number[]; missing_from_source?: number[] }
  /** settings the wrap could not honour (local sizes, inflation, hex methods ...) */
  not_applied?: string[]
  source_kind?: 'cad' | 'mesh'
  seconds_stage?: number
}

export interface QualityMetric {
  name: string
  label: string
  min: number
  max: number
  mean: number
  range_min: number
  range_max: number
  counts: number[]
  threshold: number
  below_threshold: number
  higher_is_better: boolean
  std?: number
  /** 99.9th percentile (0.1st when higher is better) */
  tail?: number | null
  bands?: { label: string; lo: number; hi: number; count: number }[]
}

/** level info: reported, never changes the verdict (tie_nodes). */
export interface GateRule { id: string; label: string; level: 'fail' | 'warn' | 'info'; count: number; unit: 'elements' | 'nodes' | 'bodies' }
/** Quality gates (spec 4.3): FAIL blocks a run, WARN needs acknowledgement. */
/** warn_fraction: the verdict WARNs only above this fraction of warned elements; warnings_below_threshold: some elements
 * warn but too few to change the verdict (both absent on meshes from before PR-10). */
export interface MeshGates { verdict: 'pass' | 'warn' | 'fail'; failed_elements: number; warned_elements: number; rules: GateRule[]; warn_fraction?: number; warnings_below_threshold?: boolean }

export interface WorstElement { index: number; id?: number; type: string; sicn: number; aspect: number | null; skewness: number; centroid: number[] }

export interface MeshSummary {
  id: string
  project_id: string
  name: string
  created_at: string
  settings: MeshSettings
  num_nodes: number
  num_elements: number
  element_counts: Record<string, number>
  per_body: MeshBodyRow[]
  quality: QualityMetric[]
  gates?: MeshGates | null
  /** structural degrees of freedom, 3 per node */
  dof?: number
  worst_elements: WorstElement[]
  wall_seconds: number
  cpu_cores: number
  cost_credits: number
  exports: string[]
  warnings: string[]
  bbox: number[]
  skin_triangles?: number
  mesh_seconds?: number
  metered_credits?: number
  /** sha256 of the source file + healing settings the mesh was made from */
  geometry_hash?: string | null
  /** what the mesher actually ran with (parity metadata, F-37 / D6); absent on older meshes */
  deterministic?: boolean | null
  threads_used?: number | null
  /** gmsh 3D algorithm of the attempt that succeeded (null for surface meshes) */
  algorithm_3d_used?: string | null
  gmsh_version?: string | null
  /** reason of the (at most one) automatic retry */
  retries?: string[]
  /** how quadratic elements were made (server, PR-P2): curved mid-side nodes, the invalid elements straightened */
  high_order?: {
    mode: 'curved' | 'curved_straightened' | 'optimized' | 'optimized_straightened' | 'straight'; straightened: number; optimiser: string | null
    /** only with repair "auto" on a volume mesh (PR-C3): the tetrahedra that would fall to or below the contract's SICN target only with curved edges */
    curve_guard?: CurveGuardReport | null
    /** only when a repair operator wrote elements (PR-C3): their boundary mid-side nodes checked against the CAD */
    repaired_edges?: { nodes: number; edges: number; on_cad: number; projected: number; kept: number; largest_distance: number; seconds: number } | null
  } | null
  /** strip faces / short edges suppressed in the geometry this mesh was made from (server); absent when no such operation ran */
  virtual_topology?: VirtualTopologyReport | null
  /** instanced meshing: how many bodies were meshed and how many carry a copy (server, instanced imports) */
  instancing?: MeshInstancing | null
  /** hexahedral jobs (server, PR-B2): what was swept; absent on other meshes and on older summaries */
  hex?: MeshHex | null
  /** repair stage (server, Wave C): failing elements by cause, and what was done about them; absent on surface meshes and older summaries */
  repair?: RepairReport | null
  /** crash containment (server, Wave C PR-C7): which attempt produced this mesh and which bodies it left out; absent when the first attempt made the whole mesh */
  containment?: MeshContainment | null
  /** the mesh is of a watertight wrap of the geometry (server, PR-C4): volume delta and distance from the source; absent on every other mesh */
  wrap?: WrapReport | null
  /** beam bolts, bodies left out and interfaces written by the connection manager (server, PR-D6); absent when nothing was chosen */
  connections?: ConnectionReport | null
  /** the mesh is a shell mesh on mid-surfaces (server, Wave D PR-D3): walls, mass delta, quad share; absent on every other mesh */
  shell?: MeshShell | null
}

/** One section of a shell body: the elements of one wall thickness (or of one tapered face, `nodal`). */
export interface MeshShellSection { elset: string; thickness: number; thickness_min?: number; thickness_max?: number; faces: number; elements: number; area: number; nodal: boolean }

/** A body meshed as a shell on its mid-surface (server, PR-D3). */
export interface MeshShellBody {
  tag: number
  name: string
  elements: number
  quads: number
  quad_fraction: number
  thickness?: number | null
  sections: MeshShellSection[]
  faces: number
  area: number
  /** volume of the solid, and area x thickness of the shell that stands for it */
  volume: number
  shell_volume: number
  /** mass of the shell against the solid, percent */
  mass_delta_percent: number | null
  free_edges: number
  junction_edges: number
}

/** What a shell job did (server, Wave D PR-D3; services/mesher worker/shell_mesh.py). */
export interface MeshShell {
  bodies: MeshShellBody[]
  elements: number
  quads: number
  triangles: number
  quad_fraction: number
  rules: { requested: string; method: 'mapped_then_frontal_quads' | 'quasi_structured' | (string & {}); mapped_faces: number; curved_faces: number; recombination: string; quasi_structured?: { used: boolean; reason?: string; seconds?: number } }
  normals: { patches: number; faces_reversed: number; conflicts: number; rule: string }
  face_rules?: Record<string, number>
  /** the material name the *SHELL SECTION cards refer to: the solver setup defines it */
  material: string
  formulation: ShellFormulation
  selections: { name: string; nodes: number; elements: number; surface: string[]; unresolved: number }[]
  nodal_thickness_nodes: number
  seconds?: Record<string, number>
  /** PR-D4: shells beside solids (or shells of an instanced import) in one deck */
  mixed?: boolean
  solid_bodies?: number
  /** every place a shell body touched another body, tied or not (with the reason) */
  interfaces?: ShellInterface[]
  ties?: number
  /** shell bodies that carry the mesh of an identical body, copied after meshing */
  copied?: { bodies: number; nodes: number; elements: number }
}

export interface ShellInterface {
  shell: number
  shell_name: string
  other: number
  other_name: string
  kind: 'edge_to_solid' | 'face_to_solid' | 'edge_to_face' | 'face_to_face' | 'edge_to_edge' | (string & {})
  faces: number[]
  tied: boolean
  tie: string | null
  reason: string | null
  slave_faces?: number
  master_faces?: number
  gap?: number
}

/** A body the meshing engine failed on (server, large assemblies): left out of the mesh with the bodies that would have
 * carried its mesh, and named with the reason. */
export interface UnmeshedBody {
  tag: number
  name: string
  reason: string
  /** every body that got no mesh for it: the body itself and the copies of its shape */
  bodies: number[]
}

/** How a mesh job got its mesh after the meshing engine crashed (server, worker/crash_guard.py). path: the fallback of
 * the attempt that produced the mesh ("isolated": every body of a large assembly meshed in a child process). */
export interface MeshContainment {
  attempts: number
  fallbacks: { stage: string; fallback: string; reason: string }[]
  path: 'as_asked' | 'deterministic' | 'isolated' | 'other_surface_algorithm' | 'no_optimisation' | 'without_layers' | 'without_local_remesh' | (string & {})
  isolated?: { forks: number; crashes: number; seconds: number; bodies: number } | null
  /** bodies whose first mesh had flat tetrahedra the repair pass could not remove, meshed again on their own in a child process */
  remeshed?: { tag: number; name: string; reason: string }[]
  unmeshed: UnmeshedBody[]
  unmeshed_bodies: number
}

/** One body of a mesh summary. mesh_of: the body whose mesh this body carries a copy of (instanced meshing). The
 * other optional fields are those of a hex job that sweeps (server, PR-B2): method, and for a swept body its source
 * method, layers and scaled Jacobian, for the others the reason they got tetrahedra. */
export interface MeshBodyRow {
  tag: number
  name: string
  elements: number
  mesh_of?: number
  /** 'shell' (PR-D3): meshed on its mid-surface; `thickness`, `mass_delta_percent` and `quad_fraction` are then set */
  method?: 'sweep' | 'tet' | 'shell'
  thickness?: number | null
  mass_delta_percent?: number | null
  quad_fraction?: number
  /** the sweep class the body was meshed as (PR-B3: stacked and revolve are swept too) */
  class?: 'one_to_one' | 'stacked' | 'revolve' | 'blocks' | 'none'
  hex_fraction?: number
  source_rung?: string
  source_quads?: number
  layers?: number
  /** stacked: layers between each pair of cap levels; revolve: layers of each part of the turn */
  layers_per_interval?: number[]
  scaled_jacobian?: { min: number; median: number }
  source_scaled_jacobian?: { min: number; median: number }
  straightened?: number
  size_limits?: string[]
  controls_not_applied?: string[]
  /** how far the swept boundary nodes are from the CAD entities they lie on, and what was allowed (Wave C PR-C6) */
  cad_deviation?: number
  cad_tolerance?: number
  /** the deviation a virtual-topology recipe step measured on this body: the sweep was matched and checked within it */
  recipe_deviation?: number
  /** about the tetrahedra this body has at the job's size, and the swept hexahedra over that count */
  tet_estimate?: { elements: number; size: number; times: number }
  /** stacked / revolve, when `tet_estimate.times` is many: the thin levels that hold the source size down */
  thin_levels?: { interval: number; of: number; thickness: number; layers: number; from?: number; to?: number }[]
  reason?: { code: string; text: string }
  /** the method was chosen for this body (settings.hex_methods), PR-B5 */
  method_chosen?: 'auto' | 'tet'
  /** the body whose contact divides a face of this one, when that is why it was not swept */
  divided_by?: number
  /** class 'blocks' (PR-B4): the swept blocks the body was meshed in, one conformal mesh */
  blocks?: { block: number; class: string; axis: number[]; length: number; source_rule: string; source_quads: number; layers: number; elements: number }[]
  /** class 'blocks': what the partition did (the volume before and after: no partition is silent about it) */
  partition?: { cuts: { point: number[]; normal: number[]; edges: number[] }[]; blocks: number; interfaces: number; recorded?: boolean; volume_before: number; volume_after: number; volume_change: number }
  /** blocks of one conformal mesh (a partitioned body, or touching bodies meshed together): how they are joined */
  conformal?: { interior_faces: number; faces_between_blocks: number; free_faces_inside: number; joined_nodes: number; lattice_rounds?: number }
  /** the bodies this one shares nodes with on their common faces (touching sweepable bodies, PR-B4) */
  conformal_with?: number[]
}

/** The `hex` block of a mesh summary or an estimate (worker/hex_sweep.py Plan.summary). */
export interface MeshHex {
  method: 'auto' | 'subdivision'
  bodies?: number
  swept_bodies?: number
  tet_bodies?: number
  swept_elements?: number
  swept_nodes?: number
  hex_fraction?: number
  source_rungs?: string[]
  per_body?: Partial<MeshBodyRow>[]
  /** PR-B5: bodies with tetrahedra by choice (not a fallback); swept bodies that were built (the rest are copies of
   * them); contacts of swept bodies joined by *TIE; a tet job in which single bodies were chosen to be swept */
  chosen_tet_bodies?: number
  meshed_swept_bodies?: number
  ties?: number
  by_choice?: boolean
}

export interface GeometryState {
  filename: string
  format: string
  size_bytes: number
  uploaded_at: string
  status: 'processing' | 'ready' | 'failed'
  job_id: string | null
  error: string | null
  stats: Record<string, number | string | boolean>
  hash?: string | null
  /** how the controls were re-attached after the last Replace / re-heal */
  mapping?: MappingReport | null
}

export type MappingStatus = 'kept' | 'remapped' | 'unmatched' | 'ambiguous'
export interface MappingItem {
  owner_kind: 'sizing' | 'inflation' | 'selection' | 'virtual' | 'bodies' | 'body_name' | 'operation' | 'body_group' | 'defeature' | 'instancing' | 'hex_method' | 'partition' | 'body_method' | 'fastener' | 'interface'
  owner_id: string
  owner_name: string
  dim: number
  old_tag: number
  new_tag: number | null
  /** removed (server): the entity was removed by a defeature step; the control keeps it as unresolved */
  status: MappingStatus | 'removed'
  candidates: number[]
}
export interface MappingReport {
  job_id: string | null
  reason: 'replace' | 'reheal'
  previous_filename: string
  filename: string
  created_at: string
  counts: Record<MappingStatus, number> & { removed?: number }
  items: MappingItem[]
}

export interface Project {
  id: string
  name: string
  description: string
  created_at: string
  updated_at: string
  geometry: GeometryState | null
  mesh_settings: MeshSettings
  mesh_ids: string[]
  credits_spent: number
  tags: string[]
  /** display state saved with the project (absent on projects made before it existed) */
  display?: ProjectDisplay
}

/** Colour and opacity of one body, saved with the project. Never part of MeshSettings, so a colour change never marks a
 * mesh out of date. The body is found again by its fingerprint after a re-heal or a replace (lib/bodyStyles.ts). */
export interface SavedBodyStyle {
  entity: EntityRef
  color: string | null
  opacity: number
  /** scale_applied of the geometry the fingerprint was taken on (it follows unit changes) */
  scale?: number | null
}

/** Per-project display state that persists across reloads. Hidden bodies stay session-only on purpose. */
export interface ProjectDisplay { body_styles: SavedBodyStyle[] }

export interface LedgerEntry {
  id: string
  at: string
  project_id: string | null
  job_id: string | null
  kind: 'mesh' | 'grant' | 'storage' | 'refund'
  description: string
  credits: number
  detail: Record<string, unknown>
}

export interface PricingRates {
  credit_usd: number
  mesh_credits_per_core_second: number
  mesh_usd_per_core_hour: number
  mesh_min_credits: number
  storage_credits_per_gb_month: number
  free_credits_per_month: number
  formula: string
  mesh_credits_per_core_hour?: number
  billing_charter?: string[]
  implemented?: Record<string, boolean>
  examples?: { label: string; seconds: number; credits: number; usd: number }[]
}

export interface Account {
  name: string
  plan: string
  balance_credits: number
  ledger: LedgerEntry[]
  storage_bytes: number
  projects: number
  pricing: PricingRates
}

export interface Estimate {
  elements: number
  nodes: number
  surface_elements: number
  seconds: number
  cores: number
  credits: number
  usd: number
  breakdown: Record<string, number>
  warnings: string[]
  too_large: boolean
  hmax?: number
  hmin?: number
  /** hex jobs that sweep (server, PR-B2): the counts of the swept bodies are exact */
  hex?: MeshHex | null
  /** the estimate is of a wrapped mesh (server, PR-C4): a rough count */
  wrap?: boolean
  /** the estimate is of a shell mesh on mid-surfaces (server, PR-D3): the quad mesh was made, the counts are exact */
  shell?: { bodies: number; faces: number; mixed?: boolean } | null
}

export interface Sample { id: string; name: string; file: string; description: string; difficulty: string; size_bytes: number }

export const DEFAULT_GLOBAL: GlobalMeshSettings = {
  element_type: 'tetrahedral',
  element_order: 2,
  serendipity: true,
  hex_formulation: 'default',
  size_mode: 'auto',
  fineness: 0.5,
  max_size: null,
  min_size: null,
  growth_rate: 1.5,
  capture_curvature: true,
  curvature_normal_angle: 36,
  curvature_auto: true,
  capture_proximity: false,
  proximity_cells_across: 3,
  algorithm_2d: 'frontal_delaunay',
  algorithm_3d: 'hxt',
  optimize: true,
  optimize_netgen: false,
  optimize_threshold: 0.3,
  high_order_optimize: 'none',
  smoothing_steps: 1,
  threads: 4,
  extend_size_from_boundary: true,
  size_floor_from_defeature: true,
  deterministic: false,
  quad_recombine_surface: false,
}

export const DEFAULT_HEALING: HealingSettings = {
  enabled: true,
  tolerance: 1e-8,
  fix_degenerated: true,
  fix_small_edges: true,
  fix_small_faces: true,
  sew_faces: true,
  make_solids: true,
  remove_duplicates: true,
  conformal_assembly: true,
  body_groups: [],
  small_feature_fraction: 0.004,
  source_unit: 'auto',
  target_unit: 'mm',
  scale_factor: 1,
  gap_tolerance: 0.1,
  large_assembly: 'auto',
  large_assembly_small_feature_fixes: false,
  large_assembly_conformal: false,
  large_assembly_full_interfaces: false,
}

export const DEFAULT_SETTINGS: MeshSettings = {
  global_settings: DEFAULT_GLOBAL,
  healing: DEFAULT_HEALING,
  sizing_controls: [],
  inflation_controls: [],
  refinement_regions: [],
  named_selections: [],
  virtual_topology: [],
  bodies: [],
  body_names: [],
  operations: [],
}

export function uid(prefix: string): string {
  return `${prefix}_${Math.random().toString(36).slice(2, 10)}`
}
