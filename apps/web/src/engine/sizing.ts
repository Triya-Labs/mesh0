/** Translate MeshSettings into gmsh options and background size fields (twin of worker/sizing.py). */
import type { GlobalMeshSettings, MeshSettings } from '../lib/types.ts'
import { bbox, boundary, entities, uniqueAbsTags, type Gmsh } from './gmsh.ts'

export const ALGO_2D: Record<GlobalMeshSettings['algorithm_2d'], number> = {
  auto: 2, meshadapt: 1, delaunay: 5, frontal_delaunay: 6, frontal_quads: 8, packing_parallelograms: 9, quasi_structured_quad: 11,
}
export const ALGO_3D: Record<GlobalMeshSettings['algorithm_3d'], number> = { delaunay: 1, frontal: 4, hxt: 10 }
// gmsh: 2 = elastic+optimization, 3 = elastic
const HO_OPT: Record<GlobalMeshSettings['high_order_optimize'], number> = { none: 0, optimization: 1, elastic_optimization: 2, elastic: 3, fast_curving: 4 }

/** Effective [max, min] element size in model units. */
export function resolveSizes(gs: GlobalMeshSettings, diag: number): [number, number] {
  let hmax: number
  let hmin: number
  if (gs.size_mode === 'manual' && gs.max_size) {
    hmax = Number(gs.max_size)
    hmin = gs.min_size ? Number(gs.min_size) : hmax / 10
  } else {
    // fineness 0 -> 8% of the diagonal, 1 -> 1.2% (log interpolation feels linear to users)
    const f = Math.min(1, Math.max(0, gs.fineness))
    hmax = diag * Math.exp(Math.log(0.08) + f * (Math.log(0.012) - Math.log(0.08)))
    hmin = hmax / 20 // Ansys: min size factor 0.01 x element size; /20 keeps curvature refinement bounded
  }
  hmin = Math.max(Math.min(hmin, hmax), diag * 1e-6)
  return [hmax, hmin]
}

export function smallestLocalSize(settings: MeshSettings): number | null {
  const sizes = [
    ...settings.sizing_controls.filter((c) => c.enabled && c.entities.length && c.element_size > 0).map((c) => c.element_size),
    ...settings.refinement_regions.filter((r) => r.enabled && r.element_size > 0).map((r) => r.element_size),
    ...settings.inflation_controls.filter((i) => i.enabled && i.method === 'graded_refinement' && i.first_layer_thickness > 0).map((i) => i.first_layer_thickness),
  ]
  return sizes.length ? Math.min(...sizes) : null
}

export interface Sizes { hmax: number; hmin: number; effective_min: number; floor: number | null; hmin_free: number }

/** Small-feature size floor: the defeaturing threshold (fraction of the diagonal), or null when off. */
export function sizeFloor(gs: GlobalMeshSettings, diag: number, settings?: MeshSettings): number | null {
  if (!settings || gs.size_floor_from_defeature === false) return null
  return (settings.healing.small_feature_fraction ?? 0.004) * diag
}

/** meshSource: the geometry is a triangle mesh (STL, ...). Curvature sizing is off there: every facet crease of a
 * discrete face reads as curvature and drives the size to the floor (F-38). Twin of sizing.apply_global. */
/** Threads gmsh meshes with: one in deterministic mode (gmsh's parallel 1D/2D/HXT meshers are not reproducible, F-37). */
export function threadsFor(gs: GlobalMeshSettings): number {
  return gs.deterministic ? 1 : gs.threads
}

/** 3D algorithm gmsh meshes with: hex subdivision always uses Delaunay, and so does deterministic mode (D6). */
export function algorithm3dFor(gs: GlobalMeshSettings): GlobalMeshSettings['algorithm_3d'] {
  return gs.deterministic || gs.element_type === 'hexahedral' ? 'delaunay' : gs.algorithm_3d
}

/** Whether the mesh is reproducible run to run: deterministic mode, or one thread without HXT (the PWA always meshes this
 * way, see local/browserMesh.ts). Reported as MeshResultSummary.deterministic (twin of sizing.runs_deterministic). */
export function runsDeterministic(gs: GlobalMeshSettings): boolean {
  return !!gs.deterministic || (threadsFor(gs) === 1 && algorithm3dFor(gs) !== 'hxt')
}

export function applyGlobal(gmsh: Gmsh, gs: GlobalMeshSettings, diag: number, wantVolume: boolean, settings?: MeshSettings, compounds = 0, meshSource = false): Sizes {
  const [hmax, hmin0] = resolveSizes(gs, diag)
  const floor = sizeFloor(gs, diag, settings)
  const hmin = floor !== null ? Math.max(hmin0, Math.min(floor, hmax)) : hmin0
  // gmsh clamps every size field value to Mesh.MeshSizeMin, so the global minimum must not hide local controls
  const localMin = settings ? smallestLocalSize(settings) : null
  const effectiveMin = localMin ? Math.min(hmin, Math.max(localMin, diag * 1e-6)) : hmin
  const o = (name: string, v: number) => gmsh.option.setNumber(name, v)
  o('Mesh.MeshSizeMax', hmax)
  o('Mesh.MeshSizeMin', effectiveMin)
  o('Mesh.MeshSizeFactor', 1.0)
  o('Mesh.MeshSizeExtendFromBoundary', gs.extend_size_from_boundary ? 1 : 0)
  o('Mesh.MeshSizeFromPoints', 1)
  if (gs.capture_curvature && !meshSource) {
    const n = Math.max(4, pyRound(360.0 / gs.curvature_normal_angle))
    o('Mesh.MeshSizeFromCurvature', n)
    o('Mesh.MinimumElementsPerTwoPi', n)
  } else {
    o('Mesh.MeshSizeFromCurvature', 0)
  }
  // growth rate: gmsh smooths the size field with this ratio between neighbouring nodes
  o('Mesh.SmoothRatio', Math.max(1.05, gs.growth_rate))
  o('Mesh.Algorithm', ALGO_2D[gs.algorithm_2d])
  o('Mesh.Algorithm3D', ALGO_3D[algorithm3dFor(gs)])
  o('Mesh.Optimize', gs.optimize ? 1 : 0)
  o('Mesh.OptimizeNetgen', gs.optimize_netgen ? 1 : 0)
  o('Mesh.OptimizeThreshold', gs.optimize_threshold)
  o('Mesh.Smoothing', gs.smoothing_steps)
  o('Mesh.ElementOrder', gs.element_order)
  o('Mesh.SecondOrderIncomplete', gs.serendipity ? 1 : 0)
  o('Mesh.SecondOrderLinear', 0)
  o('Mesh.HighOrderOptimize', gs.element_order === 2 ? HO_OPT[gs.high_order_optimize] : 0)
  o('Mesh.HighOrderThresholdMin', 0.1)
  o('Mesh.HighOrderThresholdMax', 2.0)
  const threads = threadsFor(gs)
  o('General.NumThreads', threads)
  o('Mesh.MaxNumThreads1D', threads)
  // the multithreaded 2D mesher races on compounds (F-18, worker segfault on B05): one 2D thread while any exist
  o('Mesh.MaxNumThreads2D', compounds ? 1 : threads)
  o('Mesh.MaxNumThreads3D', threads)
  // gmsh classifies a compound's mesh back onto the original faces (CompoundClassify=1); curved mid-side nodes are
  // then placed on the original faces, which inverts the elements that straddle a dissolved edge (B05 tangent pair:
  // 394 of 11 690 quadratic tets) and sends the high-order optimiser into a stall or an abort (F-19, F-42). While
  // compounds exist, quadratic elements get straight mid-side nodes and no curved-element optimisation.
  o('Mesh.CompoundClassify', 1)
  // Mesh sources (STL): the surface is facets, so curving mid-side nodes onto the reparametrised discrete faces adds no
  // accuracy, and the high-order optimiser aborts on them ("Failed to reach critical value", D05 sphere): straight too.
  if ((compounds || meshSource) && gs.element_order === 2) {
    o('Mesh.SecondOrderLinear', 1)
    o('Mesh.HighOrderOptimize', 0)
  }
  o('Mesh.RecombineAll', 0)
  o('Mesh.Recombine3DAll', 0)
  o('Mesh.SubdivisionAlgorithm', 0)
  o('Mesh.AngleToleranceFacetOverlap', 0.1)
  if (gs.element_type === 'hexahedral') {
    // all-hex through tet/tri subdivision (robust on arbitrary CAD); Delaunay 3D is required here
    o('Mesh.SubdivisionAlgorithm', 2)
    o('Mesh.Algorithm3D', 1)
    o('Mesh.Algorithm', 6)
    // high-order optimisation of subdivided hexes is prohibitively slow and brings little: straight mid-side nodes
    o('Mesh.HighOrderOptimize', 0)
    o('Mesh.SecondOrderLinear', 1)
  } else if (gs.element_type === 'surface_quad' || (gs.quad_recombine_surface && !wantVolume)) {
    o('Mesh.RecombineAll', 1)
    o('Mesh.RecombinationAlgorithm', 1) // Blossom
    if (['auto', 'frontal_delaunay', 'delaunay', 'meshadapt'].includes(gs.algorithm_2d)) o('Mesh.Algorithm', 8)
  }
  // NOTE: quad_recombine_surface is ignored for volume meshes: quads on the boundary force Delaunay to insert
  // pyramids, which CalculiX cannot read (the worker reports this in its warnings).
  return { hmax, hmin, effective_min: effectiveMin, floor, hmin_free: hmin0 }
}

/** Python's round(): half to even, so option values match the service exactly. */
export function pyRound(x: number): number {
  const r = Math.round(x)
  return Math.abs(x % 1) === 0.5 && r % 2 !== 0 ? r - 1 : r
}

function blendDistance(hLocal: number, hFar: number, growth: number, explicit: number | null | undefined): number {
  if (explicit && explicit > 0) return Number(explicit)
  const g = Math.max(1.05, growth)
  return Math.max(hLocal, (Math.max(hFar, hLocal) - hLocal) / (g - 1.0))
}

export const PROXIMITY_MAX_PAIRS = 2000
const PROXIMITY_PARALLEL = 0.7 // |cos| between the two face normals and the gap direction at the closest points
const PROXIMITY_BUCKET = 1.25 // faces whose target sizes differ by less than this ratio share one size field

/** A narrow gap between two faces of the same body: [faceA, faceB, gap]. */
export type ProximityPair = [number, number, number]

function bboxGap(a: number[], b: number[]): number {
  let s = 0
  for (let k = 0; k < 3; k++) {
    const d = Math.max(0, b[k] - a[k + 3], a[k] - b[k + 3])
    s += d * d
  }
  return Math.sqrt(s)
}

function faceNormal(gmsh: Gmsh, tag: number, xyz: number[]): number[] | null {
  let n: number[]
  try {
    const uv = gmsh.model.getParametrization(2, tag, xyz).parametricCoord
    n = Array.from(gmsh.model.getNormal(tag, Array.from(uv)).normals).slice(0, 3)
  } catch {
    return null
  }
  const ln = Math.hypot(n[0], n[1], n[2])
  return ln > 0 ? n.map((v) => v / ln) : null
}

/** Face pairs of the same body that face each other across a gap (wall thickness or slot) narrower than limit
 * (twin of sizing.find_proximity). Candidates: faces sharing a volume, no shared curve, bounding boxes closer than
 * limit; the closest candidates (at most maxPairs) are measured with occ.getDistance and kept when both normals and
 * the gap direction are parallel at the closest points. Sorted by face tags. */
export function findProximity(gmsh: Gmsh, limit: number, diag: number, maxPairs = PROXIMITY_MAX_PAIRS): ProximityPair[] {
  const faces = entities(gmsh, 2).map(([, t]) => t).sort((a, b) => a - b)
  const bodies = new Map<number, Set<number>>()
  const curves = new Map<number, Set<number>>()
  const boxes = new Map<number, number[]>()
  for (const f of faces) {
    const adj = gmsh.model.getAdjacencies(2, f)
    bodies.set(f, new Set(Array.from(adj.upward, Number)))
    curves.set(f, new Set(Array.from(adj.downward, (c) => Math.abs(Number(c)))))
    boxes.set(f, bbox(gmsh, 2, f))
  }
  const shares = (x: Set<number>, y: Set<number>) => [...x].some((v) => y.has(v))
  const cands: [number, number, number][] = []
  for (let i = 0; i < faces.length; i++) {
    const a = faces[i]
    for (let j = i + 1; j < faces.length; j++) {
      const b = faces[j]
      if (!shares(bodies.get(a)!, bodies.get(b)!) || shares(curves.get(a)!, curves.get(b)!)) continue
      const g = bboxGap(boxes.get(a)!, boxes.get(b)!)
      if (g < limit) cands.push([g, a, b])
    }
  }
  cands.sort((p, q) => p[0] - q[0] || p[1] - q[1] || p[2] - q[2])
  const eps = diag * 1e-6
  const out: ProximityPair[] = []
  const dot = (p: number[], q: number[]) => Math.abs(p[0] * q[0] + p[1] * q[1] + p[2] * q[2])
  for (const [, a, b] of cands.slice(0, maxPairs)) {
    let r: ReturnType<Gmsh['model']['occ']['getDistance']>
    try {
      r = gmsh.model.occ.getDistance(2, a, 2, b)
    } catch {
      continue
    }
    const d = r.distance
    if (!(eps < d && d < limit)) continue
    const na = faceNormal(gmsh, a, [r.x1, r.y1, r.z1])
    const nb = faceNormal(gmsh, b, [r.x2, r.y2, r.z2])
    if (!na || !nb) continue
    const u = [(r.x2 - r.x1) / d, (r.y2 - r.y1) / d, (r.z2 - r.z1) / d]
    if (dot(na, nb) > PROXIMITY_PARALLEL && dot(na, u) > PROXIMITY_PARALLEL && dot(nb, u) > PROXIMITY_PARALLEL) out.push([a, b, d])
  }
  return out.sort((p, q) => p[0] - q[0] || p[1] - q[1])
}

/** Gaps narrower than this need refinement to get proximity_cells_across elements across them. */
export function proximityLimit(gs: GlobalMeshSettings, hmax: number): number {
  return hmax * gs.proximity_cells_across
}

/** Target size of each proximity face, [size, gap, limited] for its narrowest pair (twin of sizing.proximity_sizes).
 * A gap at least as wide as the size floor is a real wall or slot, not a small feature: its size is gap / cellsAcross
 * down to the unfloored minimum hminFree (D1, F-22), and buildFields lowers Mesh.MeshSizeMin to it like an explicit
 * control. A gap narrower than the floor stays floored at hmin; limited marks the faces that get fewer than cellsAcross
 * elements across because of that. Faces whose size reaches hmax need no field. */
export function proximitySizes(proximity: ProximityPair[], faceTags: Set<number>, hmax: number, hmin: number, cellsAcross: number,
  floor: number | null = null, hminFree: number | null = null): Map<number, [number, number, boolean]> {
  const best = new Map<number, [number, number, boolean]>()
  for (const [a, b, gap] of proximity) {
    if (!faceTags.has(a) || !faceTags.has(b)) continue
    const want = gap / cellsAcross
    const free = hminFree !== null && (floor === null || gap >= floor)
    const lo = free && hminFree !== null ? hminFree : hmin
    const size = Math.max(want, lo)
    if (size >= hmax) continue
    const limited = want < lo * (1 - 1e-9)
    for (const f of [a, b]) {
      const cur = best.get(f)
      if (!cur || size < cur[0]) best.set(f, [size, gap, limited])
    }
  }
  return best
}

/** Log lines for the size floor's effect on proximity: faces it limits, and the lowered minimum size (twin of
 * sizing.proximity_floor_notes). */
export function proximityFloorNotes(proximity: ProximityPair[], faceTags: Set<number>, sizes: Sizes, cellsAcross: number): string[] {
  const best = proximitySizes(proximity, faceTags, sizes.hmax, sizes.hmin, cellsAcross, sizes.floor, sizes.hmin_free)
  const out: string[] = []
  const limited = [...best.values()].filter((v) => v[2]).map(([size, gap]) => gap / size)
  if (limited.length) out.push(`Proximity limited by the size floor to ${pyG2(Math.min(...limited))} cells across on ${limited.length} face(s)`)
  const smallest = best.size ? Math.min(...[...best.values()].map((v) => v[0])) : null
  if (smallest !== null && smallest < sizes.effective_min * (1 - 1e-9)) out.push(`Minimum size lowered to ${String(Number(smallest.toPrecision(4)))} so that proximity refinement is honoured`)
  return out
}

/** Python's "{:.2g}" for the numbers this module logs (no exponent below 1e-4). */
function pyG2(x: number): string {
  return String(Number(x.toPrecision(2)))
}

/** Group proximity faces into [faces, size, gap] for one Distance + Threshold field each (twin of
 * sizing.proximity_groups). Each face takes its proximitySizes target; faces whose sizes fall in the same
 * PROXIMITY_BUCKET band share a field with the band's smallest size and widest gap. */
export function proximityGroups(proximity: ProximityPair[], faceTags: Set<number>, hmax: number, hmin: number, cellsAcross: number,
  floor: number | null = null, hminFree: number | null = null): [number[], number, number][] {
  const best = proximitySizes(proximity, faceTags, hmax, hmin, cellsAcross, floor, hminFree)
  if (!best.size) return []
  const base = Math.min(hmin, ...[...best.values()].map((v) => v[0])) // bands as before when no size goes below hmin
  const bands = new Map<number, number[]>()
  for (const [f, [size]] of best) {
    const k = Math.floor(Math.log(size / base) / Math.log(PROXIMITY_BUCKET) + 1e-9)
    bands.set(k, [...(bands.get(k) ?? []), f])
  }
  return [...bands.keys()].sort((x, y) => x - y).map((k) => {
    const faces = bands.get(k)!.sort((x, y) => x - y)
    return [faces, Math.min(...faces.map((f) => best.get(f)![0])), Math.max(...faces.map((f) => best.get(f)![1]))]
  })
}

/** Create Distance/Threshold/Box/Ball/Constant fields for all local controls. Returns notes.
 * volumeMap maps original body tags to the volumes that replaced them (prism layers + core).
 * proximity holds the face pairs of findProximity (used when capture_proximity is on); floor and hminFree (from
 * applyGlobal) let proximity sizes of gaps at least as wide as the size floor go below it (proximitySizes). */
export function buildFields(gmsh: Gmsh, settings: MeshSettings, hmax: number, hmin: number, faceTags: Set<number>, edgeTags: Set<number>,
  volTags: Set<number>, vertexTags: Set<number>, volumeMap: Map<number, number[]> = new Map(), proximity: ProximityPair[] = [],
  floor: number | null = null, hminFree: number | null = null): string[] {
  const notes: string[] = []
  const field = gmsh.model.mesh.field
  const ids: number[] = []

  const distanceThreshold = (ents: Record<string, number[]>, size: number, growth: number, dist: number | null | undefined): number => {
    const d = field.add('Distance')
    for (const [key, tags] of Object.entries(ents)) if (tags.length) field.setNumbers(d, key, tags)
    field.setNumber(d, 'Sampling', 100)
    const t = field.add('Threshold')
    field.setNumber(t, 'InField', d)
    field.setNumber(t, 'SizeMin', size)
    field.setNumber(t, 'SizeMax', hmax)
    field.setNumber(t, 'DistMin', 0.0)
    field.setNumber(t, 'DistMax', blendDistance(size, hmax, growth, dist))
    field.setNumber(t, 'StopAtDistMax', 1)
    return t
  }
  const bodyFaces = (vtags: number[]) => uniqueAbsTags(boundary(gmsh, vtags.map((v) => [3, v]), false, false))

  for (const c of settings.sizing_controls) {
    if (!c.enabled || !c.entities.length) continue
    const size = Math.max(Number(c.element_size), hmin * 0.1)
    const tags = c.entities.map((e) => e.tag)
    if (c.kind === 'body') {
      const vtags = tags.flatMap((t) => volumeMap.get(t) ?? [t]).filter((v) => volTags.has(v))
      if (!vtags.length) { notes.push(`Sizing '${c.name}': no valid bodies`); continue }
      const cst = field.add('Constant')
      field.setNumbers(cst, 'VolumesList', vtags)
      field.setNumber(cst, 'VIn', size)
      field.setNumber(cst, 'VOut', 1e22)
      field.setNumber(cst, 'IncludeBoundary', 1)
      ids.push(cst)
      // blend outward from the body's faces
      ids.push(distanceThreshold({ SurfacesList: bodyFaces(vtags) }, size, c.growth_rate, c.influence_distance))
    } else if (c.kind === 'face') {
      const ftags = tags.filter((t) => faceTags.has(t))
      if (!ftags.length) { notes.push(`Sizing '${c.name}': no valid faces`); continue }
      ids.push(distanceThreshold({ SurfacesList: ftags }, size, c.growth_rate, c.influence_distance))
    } else if (c.kind === 'edge') {
      const etags = tags.filter((t) => edgeTags.has(t))
      if (!etags.length) { notes.push(`Sizing '${c.name}': no valid edges`); continue }
      if (c.num_divisions && c.num_divisions > 0) for (const t of etags) gmsh.model.mesh.setTransfiniteCurve(t, Math.trunc(c.num_divisions) + 1)
      ids.push(distanceThreshold({ CurvesList: etags }, size, c.growth_rate, c.influence_distance))
    } else if (c.kind === 'vertex') {
      const ptags = tags.filter((t) => vertexTags.has(t))
      if (!ptags.length) { notes.push(`Sizing '${c.name}': no valid vertices`); continue }
      gmsh.model.mesh.setSize(ptags.flatMap((t) => [0, t]), size)
      ids.push(distanceThreshold({ PointsList: ptags }, size, c.growth_rate, c.influence_distance))
    }
  }

  for (const r of settings.refinement_regions) {
    if (!r.enabled) continue
    const size = Math.max(Number(r.element_size), hmin * 0.1)
    const trans = r.transition_thickness ? r.transition_thickness : blendDistance(size, hmax, 1.2, null)
    let b: number
    if (r.shape === 'sphere') {
      b = field.add('Ball')
      field.setNumber(b, 'Radius', Number(r.radius))
      field.setNumber(b, 'XCenter', Number(r.center[0]))
      field.setNumber(b, 'YCenter', Number(r.center[1]))
      field.setNumber(b, 'ZCenter', Number(r.center[2]))
    } else {
      b = field.add('Box')
      const [cx, cy, cz] = r.center.map(Number)
      const [sx, sy, sz] = r.size.map((v) => Number(v) / 2)
      field.setNumber(b, 'XMin', cx - sx)
      field.setNumber(b, 'XMax', cx + sx)
      field.setNumber(b, 'YMin', cy - sy)
      field.setNumber(b, 'YMax', cy + sy)
      field.setNumber(b, 'ZMin', cz - sz)
      field.setNumber(b, 'ZMax', cz + sz)
    }
    field.setNumber(b, 'VIn', size)
    field.setNumber(b, 'VOut', hmax)
    field.setNumber(b, 'Thickness', Number(trans))
    ids.push(b)
  }

  for (const inf of settings.inflation_controls) {
    if (!inf.enabled || inf.method !== 'graded_refinement') continue
    let total = 0
    for (let i = 0; i < inf.num_layers; i++) total += inf.first_layer_thickness * inf.growth_rate ** i
    let faces: number[]
    if (inf.scope === 'body') {
      const vtags = inf.entities.flatMap((e) => volumeMap.get(e.tag) ?? [e.tag]).filter((v) => volTags.has(v))
      faces = vtags.length ? bodyFaces(vtags) : []
    } else {
      faces = inf.entities.map((e) => e.tag).filter((t) => faceTags.has(t))
    }
    if (!faces.length) { notes.push(`Inflation '${inf.name}': no valid faces`); continue }
    ids.push(distanceThreshold({ SurfacesList: faces }, Math.max(inf.first_layer_thickness, hmin * 0.1), inf.growth_rate, total * 1.5))
  }

  const gs = settings.global_settings
  if (gs.capture_proximity && proximity.length) {
    const groups = proximityGroups(proximity, faceTags, hmax, hmin, gs.proximity_cells_across, floor, hminFree)
    if (groups.length) {
      // gmsh clamps every size field value to Mesh.MeshSizeMin: lower it like applyGlobal does for explicit controls
      const smallest = Math.min(...groups.map((g) => g[1]))
      if (smallest < gmsh.option.getNumber('Mesh.MeshSizeMin').value) gmsh.option.setNumber('Mesh.MeshSizeMin', smallest)
    }
    for (const [faces, size, gap] of groups) {
      const d = field.add('Distance')
      field.setNumbers(d, 'SurfacesList', faces)
      field.setNumber(d, 'Sampling', 100)
      const t = field.add('Threshold')
      field.setNumber(t, 'InField', d)
      field.setNumber(t, 'SizeMin', size)
      field.setNumber(t, 'SizeMax', hmax)
      field.setNumber(t, 'DistMin', gap)
      field.setNumber(t, 'DistMax', gap + blendDistance(size, hmax, gs.growth_rate, null))
      field.setNumber(t, 'StopAtDistMax', 1)
      ids.push(t)
    }
  }

  if (ids.length) {
    const m = field.add('Min')
    field.setNumbers(m, 'FieldsList', ids)
    field.setAsBackgroundMesh(m)
  }
  return notes
}

export function layerHeights(first: number, growth: number, n: number): number[] {
  let h = first
  let acc = 0
  const out: number[] = []
  for (let i = 0; i < n; i++) {
    acc += h
    out.push(acc)
    h *= growth
  }
  return out
}
