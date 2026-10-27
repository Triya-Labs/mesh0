/** Element quality metrics in the vocabulary engineers expect (twin of worker/quality.py). */
import type { QualityMetric, WorstElement } from '../lib/types.ts'
import type { Gmsh } from './gmsh.ts'

// metric name -> [label, higher_is_better, range, acceptance threshold]
export const METRICS: Record<string, [string, boolean, [number, number], number]> = {
  element_quality: ['Element quality (Ansys)', true, [0.0, 1.0], 0.05],
  sicn: ['SICN (gmsh)', true, [0.0, 1.0], 0.1],
  gamma: ['Gamma (radius ratio)', true, [0.0, 1.0], 0.15],
  aspect: ['Edge ratio (max/min edge)', false, [1.0, 10.0], 8.0],
  skewness: ['Skewness', false, [0.0, 1.0], 0.95],
  jacobian: ['Jacobian (min/max det J)', true, [0.0, 1.0], 0.2],
}
const BINS = 20

export interface TypeBlock { gmshType: number; tags: number[]; corners: Int32Array; nc: number }
export type MetricArrays = Record<string, Float64Array>

function safe(gmsh: Gmsh, tags: number[], name: string): Float64Array {
  if (!tags.length) return new Float64Array(0)
  try {
    return Float64Array.from(gmsh.model.mesh.getElementQualities(tags, name).elementsQuality)
  } catch {
    return new Float64Array(tags.length).fill(NaN)
  }
}

// Ansys Element Quality: 2D  C * area / sum(L^2);  3D  C * volume / sqrt(sum(L^2))^3
const EQ_CONST: Record<number, number> = { 2: 6.92820323, 3: 4.0, 9: 6.92820323, 16: 4.0, 10: 4.0, 4: 124.70765802, 11: 124.70765802, 5: 41.56921938, 17: 41.56921938,
  12: 41.56921938, 6: 62.35382905, 18: 62.35382905, 13: 62.35382905, 7: 96.0, 19: 96.0, 14: 96.0 }
const EDGES: Record<string, [number, number][]> = {
  tet: [[0, 1], [1, 2], [2, 0], [0, 3], [1, 3], [2, 3]],
  hex: [[0, 1], [1, 2], [2, 3], [3, 0], [4, 5], [5, 6], [6, 7], [7, 4], [0, 4], [1, 5], [2, 6], [3, 7]],
  wedge: [[0, 1], [1, 2], [2, 0], [3, 4], [4, 5], [5, 3], [0, 3], [1, 4], [2, 5]],
  pyr: [[0, 1], [1, 2], [2, 3], [3, 0], [0, 4], [1, 4], [2, 4], [3, 4]],
  tri: [[0, 1], [1, 2], [2, 0]],
  quad: [[0, 1], [1, 2], [2, 3], [3, 0]],
}
const FAMILY_Q: Record<number, string> = { 4: 'tet', 11: 'tet', 5: 'hex', 17: 'hex', 12: 'hex', 6: 'wedge', 18: 'wedge', 13: 'wedge', 7: 'pyr', 19: 'pyr', 14: 'pyr',
  2: 'tri', 9: 'tri', 3: 'quad', 16: 'quad', 10: 'quad' }

/** corners: (E, nc) 0-based node indices; measure: element area (2D) or volume (3D) from gmsh. */
export function ansysElementQuality(gmshType: number, corners: Int32Array, nc: number, coords: Float64Array, measure: Float64Array): Float64Array {
  const fam = FAMILY_Q[gmshType]
  const E = nc ? corners.length / nc : 0
  const q = new Float64Array(E)
  if (!fam || E === 0) return q.fill(NaN)
  const c = EQ_CONST[gmshType]
  const planar = fam === 'tri' || fam === 'quad'
  for (let e = 0; e < E; e++) {
    let sumL2 = 0
    for (const [a, b] of EDGES[fam]) {
      const i = corners[e * nc + a] * 3
      const j = corners[e * nc + b] * 3
      const dx = coords[i] - coords[j], dy = coords[i + 1] - coords[j + 1], dz = coords[i + 2] - coords[j + 2]
      sumL2 += dx * dx + dy * dy + dz * dz
    }
    let v = planar ? (c * Math.abs(measure[e])) / sumL2 : (c * Math.abs(measure[e])) / Math.sqrt(sumL2) ** 3
    if (Number.isNaN(v)) v = 0
    q[e] = Math.min(1, Math.max(0, v))
  }
  return q
}

/** Per-element arrays in global (block) order. */
export function computeMetrics(gmsh: Gmsh, blocks: TypeBlock[], order: number, coords: Float64Array): { arrays: MetricArrays; warnings: string[] } {
  const warnings: string[] = []
  const parts: Record<string, Float64Array[]> = Object.fromEntries(Object.keys(METRICS).map((k) => [k, []]))
  for (const blk of blocks) {
    const tags = blk.tags
    const n = tags.length
    const nanArr = () => new Float64Array(n).fill(NaN)
    const measure = safe(gmsh, tags, 'volume')
    const eq = ansysElementQuality(blk.gmshType, blk.corners, blk.nc, coords, measure)
    const sicn = safe(gmsh, tags, 'minSICN')
    let gamma = safe(gmsh, tags, 'gamma')
    const emin = safe(gmsh, tags, 'minEdge')
    const emax = safe(gmsh, tags, 'maxEdge')
    const sj = safe(gmsh, tags, 'minSJ')
    const aspect = new Float64Array(n)
    for (let i = 0; i < n; i++) aspect[i] = emin[i] > 0 ? emax[i] / emin[i] : Infinity
    const isTet = blk.gmshType === 4 || blk.gmshType === 11
    const isTri = blk.gmshType === 2 || blk.gmshType === 9
    let skew: Float64Array
    if (isTet || isTri) {
      // tets: equivolume skewness (Ansys/Fluent definition); triangles: equiarea skewness
      const rout = safe(gmsh, tags, 'outerRadius')
      skew = new Float64Array(n)
      for (let i = 0; i < n; i++) {
        const ideal = isTet ? ((8.0 * Math.sqrt(3.0)) / 27.0) * rout[i] ** 3 : ((3.0 * Math.sqrt(3.0)) / 4.0) * rout[i] ** 2
        skew[i] = clip01(1.0 - Math.abs(measure[i]) / ideal)
      }
    } else {
      skew = nanArr() // no equivolume definition for hex/prism/quad: not reported
    }
    if (!(isTet || isTri)) gamma = nanArr() // gmsh's gamma is only meaningful for simplices
    let jac: Float64Array
    if (order === 2 && (isTet || isTri)) {
      // Jacobian ratio of the curved element (1 = straight-sided ideal; inverse of Ansys' >=1 ratio)
      const dmin = safe(gmsh, tags, 'minDetJac')
      const dmax = safe(gmsh, tags, 'maxDetJac')
      jac = new Float64Array(n)
      for (let i = 0; i < n; i++) jac[i] = dmax[i] > 0 ? dmin[i] / dmax[i] : 0.0
    } else if (isTet || isTri) {
      jac = nanArr() // identically 1 for straight-sided simplices: not informative
    } else {
      jac = sj // scaled Jacobian of hexes / prisms / quads
    }
    parts.element_quality.push(eq)
    parts.sicn.push(sicn)
    parts.gamma.push(gamma)
    parts.aspect.push(aspect)
    parts.skewness.push(skew)
    parts.jacobian.push(jac)
  }
  const arrays: MetricArrays = Object.fromEntries(Object.entries(parts).map(([k, v]) => [k, concat(v)]))
  let nInv = 0
  for (const v of arrays.sicn) if (v < 0) nInv++
  if (nInv) warnings.push(`${nInv} inverted element(s) (negative SICN). Re-mesh with a smaller size or enable Netgen optimisation.`)
  return { arrays, warnings }
}

function clip01(v: number): number {
  // np.clip keeps NaN; NaN skewness (zero outer radius) is excluded by the finite filter later
  return v < 0 ? 0 : v > 1 ? 1 : v
}

export function concat(parts: Float64Array[]): Float64Array {
  const out = new Float64Array(parts.reduce((a, p) => a + p.length, 0))
  let o = 0
  for (const p of parts) { out.set(p, o); o += p.length }
  return out
}

export function summarize(arrays: MetricArrays): QualityMetric[] {
  const result: QualityMetric[] = []
  for (const [key, [label, hib, [lo, hi], thr]] of Object.entries(METRICS)) {
    const a = arrays[key]
    if (!a || a.length === 0) continue
    const finite = a.filter(Number.isFinite)
    if (finite.length === 0) continue
    const counts = new Array<number>(BINS).fill(0)
    const w = (hi - lo) / BINS
    let min = Infinity, max = -Infinity, sum = 0, below = 0
    for (const v of finite) {
      if (v < min) min = v
      if (v > max) max = v
      sum += v
      if (hib ? v < thr : v > thr) below++
      const c = Math.min(hi, Math.max(lo, v))
      counts[Math.min(BINS - 1, Math.floor((c - lo) / w))]++
    }
    const entry: QualityMetric = {
      name: key, label, min, max, mean: sum / finite.length, range_min: lo, range_max: hi, counts, threshold: thr,
      below_threshold: below, higher_is_better: hib,
    }
    if (key === 'skewness') {
      // official Ansys/Fluent bands
      const edges = [0, 0.25, 0.5, 0.75, 0.9, 1.0001]
      const names = ['excellent', 'good', 'fair', 'poor', 'bad']
      entry.bands = names.map((n, i) => ({ label: n, lo: edges[i], hi: edges[i + 1], count: finite.filter((v) => v >= edges[i] && v < edges[i + 1]).length }))
    }
    result.push(entry)
  }
  return result
}

export function worstElements(arrays: MetricArrays, centroids: Float64Array, typeNames: string[], k = 25): WorstElement[] {
  const s = arrays.sicn
  if (!s || s.length === 0) return []
  const key = (i: number) => (Number.isNaN(s[i]) ? 1.0 : s[i])
  // partial selection of the k smallest, then a stable sort of those (numpy argsort order up to ties)
  const idx: number[] = []
  for (let i = 0; i < s.length; i++) {
    if (idx.length < k) { idx.push(i); if (idx.length === k) idx.sort((a, b) => key(a) - key(b) || a - b); continue }
    if (key(i) < key(idx[k - 1])) {
      idx[k - 1] = i
      for (let j = k - 1; j > 0 && (key(idx[j]) < key(idx[j - 1])); j--) [idx[j], idx[j - 1]] = [idx[j - 1], idx[j]]
    }
  }
  if (idx.length < k) idx.sort((a, b) => key(a) - key(b) || a - b)
  const asp = arrays.aspect
  return idx.map((i) => ({
    index: i, id: i + 1, type: typeNames[i], sicn: s[i], aspect: Number.isFinite(asp[i]) ? asp[i] : null,
    skewness: arrays.skewness[i], centroid: [centroids[i * 3], centroids[i * 3 + 1], centroids[i * 3 + 2]],
  }))
}
