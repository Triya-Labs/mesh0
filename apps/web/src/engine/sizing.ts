/** Translate MeshSettings into gmsh options and background size fields (twin of worker/sizing.py). */
import type { GlobalMeshSettings, MeshSettings } from '../lib/types.ts'
import { boundary, uniqueAbsTags, type Gmsh } from './gmsh.ts'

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

export interface Sizes { hmax: number; hmin: number; effective_min: number }

export function applyGlobal(gmsh: Gmsh, gs: GlobalMeshSettings, diag: number, wantVolume: boolean, settings?: MeshSettings): Sizes {
  const [hmax, hmin] = resolveSizes(gs, diag)
  // gmsh clamps every size field value to Mesh.MeshSizeMin, so the global minimum must not hide local controls
  const localMin = settings ? smallestLocalSize(settings) : null
  const effectiveMin = localMin ? Math.min(hmin, Math.max(localMin, diag * 1e-6)) : hmin
  const o = (name: string, v: number) => gmsh.option.setNumber(name, v)
  o('Mesh.MeshSizeMax', hmax)
  o('Mesh.MeshSizeMin', effectiveMin)
  o('Mesh.MeshSizeFactor', 1.0)
  o('Mesh.MeshSizeExtendFromBoundary', gs.extend_size_from_boundary ? 1 : 0)
  o('Mesh.MeshSizeFromPoints', 1)
  if (gs.capture_curvature) {
    const n = Math.max(4, pyRound(360.0 / gs.curvature_normal_angle))
    o('Mesh.MeshSizeFromCurvature', n)
    o('Mesh.MinimumElementsPerTwoPi', n)
  } else {
    o('Mesh.MeshSizeFromCurvature', 0)
  }
  // growth rate: gmsh smooths the size field with this ratio between neighbouring nodes
  o('Mesh.SmoothRatio', Math.max(1.05, gs.growth_rate))
  o('Mesh.Algorithm', ALGO_2D[gs.algorithm_2d])
  o('Mesh.Algorithm3D', ALGO_3D[gs.algorithm_3d])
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
  o('General.NumThreads', gs.threads)
  o('Mesh.MaxNumThreads1D', gs.threads)
  o('Mesh.MaxNumThreads2D', gs.threads)
  o('Mesh.MaxNumThreads3D', gs.threads)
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
  return { hmax, hmin, effective_min: effectiveMin }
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

/** Create Distance/Threshold/Box/Ball/Constant fields for all local controls. Returns notes.
 * volumeMap maps original body tags to the volumes that replaced them (prism layers + core). */
export function buildFields(gmsh: Gmsh, settings: MeshSettings, hmax: number, hmin: number, faceTags: Set<number>, edgeTags: Set<number>,
  volTags: Set<number>, vertexTags: Set<number>, volumeMap: Map<number, number[]> = new Map()): string[] {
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
