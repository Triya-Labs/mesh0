/** Element quality metrics in the vocabulary engineers expect (twin of worker/quality.py). */
import type { GateRule, MeshGates, QualityMetric, WorstElement } from '../lib/types.ts'
import { HEX_CORNER_STENCIL } from './elements.ts'
import type { Gmsh } from './gmsh.ts'

// metric name -> [label, higher_is_better, histogram range, threshold drawn on the histogram = the gate's WARN level]
export const METRICS: Record<string, [string, boolean, [number, number], number]> = {
  element_quality: ['Element quality (Ansys)', true, [0.0, 1.0], 0.05],
  sicn: ['SICN (gmsh)', true, [0.0, 1.0], 0.1],
  gamma: ['Gamma (radius ratio)', true, [0.0, 1.0], 0.15],
  aspect: ['Edge ratio (max/min edge)', false, [1.0, 30.0], 10.0],
  skewness: ['Skewness', false, [0.0, 1.0], 0.9],
  jacobian: ['Jacobian (min/max det J)', true, [0.0, 1.0], 0.1],
  min_angle: ['Min angle (dihedral / corner)', true, [0.0, 90.0], 10.0],
  max_angle: ['Max angle (dihedral / corner)', false, [60.0, 180.0], 160.0],
  shape_factor: ['Tet shape factor (Abaqus)', true, [0.0, 1.0], 1e-4],
}

// ClearFEA gate table (spec 4.3): FAIL blocks a run, WARN needs acknowledgement. Angle limits follow Abaqus:
// simplices (tet, tri) 5-170 degrees, hexes / wedges / quads 10-160 degrees. Twin of quality.py.
export const JACOBIAN_FAIL = 0.025
export const JACOBIAN_WARN = 0.1
export const ASPECT_WARN = 10
export const ASPECT_HARD = 30
const ANGLE_LIMITS = { simplex: [5, 170], other: [10, 160] }
export const SHAPE_FACTOR_WARN = 1e-4
export const SKEWNESS_WARN = 0.9
/** PR-10 (plan section 5): a near-degenerate element FAILs, not only an inverted one (C-6). */
export const SICN_FAIL = 0.01
/** Wedges come only from inflation layers, which are thin by design (C-7): they warn above this edge ratio, no hard level. */
export const LAYER_ASPECT_WARN = 100
/** The verdict is WARN only when more than this fraction of the elements warns (F-37); FAIL rules stay absolute. */
export const WARN_FRACTION = 0.0005
const NODE_TOL = 1e-9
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
// faces as corner loops (for corner angles) and each tet edge with the two vertices opposite it (dihedrals)
const FACES: Record<string, number[][]> = {
  hex: [[0, 3, 2, 1], [4, 5, 6, 7], [0, 1, 5, 4], [1, 2, 6, 5], [2, 3, 7, 6], [3, 0, 4, 7]],
  wedge: [[0, 2, 1], [3, 4, 5], [0, 1, 4, 3], [1, 2, 5, 4], [2, 0, 3, 5]],
  tri: [[0, 1, 2]],
  quad: [[0, 1, 2, 3]],
}
const TET_DIHEDRAL = [[0, 1, 2, 3], [0, 2, 1, 3], [0, 3, 1, 2], [1, 2, 0, 3], [1, 3, 0, 2], [2, 3, 0, 1]]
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

function angleDeg(ux: number, uy: number, uz: number, vx: number, vy: number, vz: number): number {
  const c = (ux * vx + uy * vy + uz * vz) / (Math.hypot(ux, uy, uz) * Math.hypot(vx, vy, vz))
  if (Number.isNaN(c)) return NaN
  return (Math.acos(Math.min(1, Math.max(-1, c))) * 180) / Math.PI
}

/** (min, max) angle per element in degrees: dihedral angles for tets, face corner angles for every other shape (Abaqus'
 * definition). NaN where not defined (pyramids). */
export function elementAngles(gmshType: number, corners: Int32Array, nc: number, coords: Float64Array): [Float64Array, Float64Array] {
  const fam = FAMILY_Q[gmshType]
  const E = nc ? corners.length / nc : 0
  const amin = new Float64Array(E).fill(NaN)
  const amax = new Float64Array(E).fill(NaN)
  if (!fam || fam === 'pyr') return [amin, amax]
  const P = (e: number, k: number) => corners[e * nc + k] * 3
  for (let e = 0; e < E; e++) {
    let lo = Infinity, hi = -Infinity
    const take = (a: number) => { if (!Number.isNaN(a)) { if (a < lo) lo = a; if (a > hi) hi = a } }
    if (fam === 'tet') {
      for (const [i, j, k, l] of TET_DIHEDRAL) {
        const pi = P(e, i), pj = P(e, j), pk = P(e, k), pl = P(e, l)
        const ex = coords[pj] - coords[pi], ey = coords[pj + 1] - coords[pi + 1], ez = coords[pj + 2] - coords[pi + 2]
        const ax = coords[pk] - coords[pi], ay = coords[pk + 1] - coords[pi + 1], az = coords[pk + 2] - coords[pi + 2]
        const bx = coords[pl] - coords[pi], by = coords[pl + 1] - coords[pi + 1], bz = coords[pl + 2] - coords[pi + 2]
        take(angleDeg(ey * az - ez * ay, ez * ax - ex * az, ex * ay - ey * ax, ey * bz - ez * by, ez * bx - ex * bz, ex * by - ey * bx))
      }
    } else {
      for (const face of FACES[fam]) {
        const m = face.length
        for (let a = 0; a < m; a++) {
          const p = P(e, face[a]), q = P(e, face[(a - 1 + m) % m]), r = P(e, face[(a + 1) % m])
          take(angleDeg(coords[q] - coords[p], coords[q + 1] - coords[p + 1], coords[q + 2] - coords[p + 2],
            coords[r] - coords[p], coords[r + 1] - coords[p + 1], coords[r + 2] - coords[p + 2]))
        }
      }
    }
    if (lo !== Infinity) { amin[e] = lo; amax[e] = hi }
  }
  return [amin, amax]
}

/** Min over the 8 corners of the scaled Jacobian: the triple product of the three edges leaving each corner divided by
 * their lengths (1 = right angles, <= 0 = folded or inverted). Row-major (E, nc) 0-based gmsh-ordered corners; 0 for an
 * element with a zero-length edge. gmsh's minSJ is a constant 0.2327 on subdivision hexes (C-1). Twin of quality.py. */
export function hexCornerScaledJacobian(corners: Int32Array, nc: number, coords: Float64Array): Float64Array {
  const E = nc ? corners.length / nc : 0
  const out = new Float64Array(E)
  for (let e = 0; e < E; e++) {
    let lo = Infinity
    for (const [c, a, b, d] of HEX_CORNER_STENCIL) {
      const p = corners[e * nc + c] * 3, pa = corners[e * nc + a] * 3, pb = corners[e * nc + b] * 3, pd = corners[e * nc + d] * 3
      const ux = coords[pa] - coords[p], uy = coords[pa + 1] - coords[p + 1], uz = coords[pa + 2] - coords[p + 2]
      const vx = coords[pb] - coords[p], vy = coords[pb + 1] - coords[p + 1], vz = coords[pb + 2] - coords[p + 2]
      const wx = coords[pd] - coords[p], wy = coords[pd + 1] - coords[p + 1], wz = coords[pd + 2] - coords[p + 2]
      const det = (uy * vz - uz * vy) * wx + (uz * vx - ux * vz) * wy + (ux * vy - uy * vx) * wz
      const scale = Math.hypot(ux, uy, uz) * Math.hypot(vx, vy, vz) * Math.hypot(wx, wy, wz)
      const sj = scale > 0 ? det / scale : 0
      if (sj < lo) lo = sj
    }
    out[e] = lo
  }
  return out
}

// gmsh corner order (0-3 bottom, 4-7 top, counter-clockwise) -> the binary labels of Grandy's closed form (label
// i + 2j + 4k is the corner at parametric (i, j, k))
const HEX_BINARY = [0, 1, 3, 2, 4, 5, 7, 6] as const

/** Exact volume of trilinear hexes from their 8 corners (M1-N4): the closed form of the integral of det J that Grandy
 * 1997 ("Efficient computation of volume of hexahedral cells") gives after Davies & Salmond 1985. Exact for linear hexes
 * and for quadratic hexes with straight mid-side nodes (all of mesh0's), so it replaces gmsh's "volume", which integrates
 * the hex20/hex27 Jacobian numerically and dominates quality time on hex2 meshes. Row-major (E, nc >= 8) 0-based
 * gmsh-ordered corners; signed (negative for an inverted element). Twin of quality.py hex_volume. */
export function hexVolume(corners: Int32Array, nc: number, coords: Float64Array): Float64Array {
  const E = nc ? corners.length / nc : 0
  const out = new Float64Array(E)
  const x = new Float64Array(24)
  const d = (a: number, b: number, k: number) => x[a * 3 + k] - x[b * 3 + k]
  // a . (b x c)
  const triple = (ax: number, ay: number, az: number, bx: number, by: number, bz: number, cx: number, cy: number, cz: number) =>
    ax * (by * cz - bz * cy) + ay * (bz * cx - bx * cz) + az * (bx * cy - by * cx)
  for (let e = 0; e < E; e++) {
    for (let i = 0; i < 8; i++) {
      const p = corners[e * nc + HEX_BINARY[i]] * 3
      x[i * 3] = coords[p]; x[i * 3 + 1] = coords[p + 1]; x[i * 3 + 2] = coords[p + 2]
    }
    out[e] = (triple(d(7, 1, 0) + d(6, 0, 0), d(7, 1, 1) + d(6, 0, 1), d(7, 1, 2) + d(6, 0, 2), d(7, 2, 0), d(7, 2, 1), d(7, 2, 2), d(3, 0, 0), d(3, 0, 1), d(3, 0, 2))
      + triple(d(6, 0, 0), d(6, 0, 1), d(6, 0, 2), d(7, 2, 0) + d(5, 0, 0), d(7, 2, 1) + d(5, 0, 1), d(7, 2, 2) + d(5, 0, 2), d(7, 4, 0), d(7, 4, 1), d(7, 4, 2))
      + triple(d(7, 1, 0), d(7, 1, 1), d(7, 1, 2), d(5, 0, 0), d(5, 0, 1), d(5, 0, 2), d(7, 4, 0) + d(3, 0, 0), d(7, 4, 1) + d(3, 0, 1), d(7, 4, 2) + d(3, 0, 2))) / 12
  }
  return out
}

/** Per-element arrays in global (block) order. */
export function computeMetrics(gmsh: Gmsh, blocks: TypeBlock[], order: number, coords: Float64Array): { arrays: MetricArrays; warnings: string[] } {
  const warnings: string[] = []
  const parts: Record<string, Float64Array[]> = Object.fromEntries(Object.keys(METRICS).map((k) => [k, []]))
  for (const blk of blocks) {
    const tags = blk.tags
    const n = tags.length
    const nanArr = () => new Float64Array(n).fill(NaN)
    // hexes: exact corner formula (M1-N4, D8); every other type keeps gmsh's measure
    const measure = FAMILY_Q[blk.gmshType] === 'hex' ? hexVolume(blk.corners, blk.nc, coords) : safe(gmsh, tags, 'volume')
    const eq = ansysElementQuality(blk.gmshType, blk.corners, blk.nc, coords, measure)
    const sicn = safe(gmsh, tags, 'minSICN')
    const emin = safe(gmsh, tags, 'minEdge')
    const emax = safe(gmsh, tags, 'maxEdge')
    const aspect = new Float64Array(n)
    for (let i = 0; i < n; i++) aspect[i] = emin[i] > 0 ? emax[i] / emin[i] : Infinity
    const isTet = blk.gmshType === 4 || blk.gmshType === 11
    const isTri = blk.gmshType === 2 || blk.gmshType === 9
    // gamma only means something for simplices; skip the gmsh call otherwise (it is costly on hex20)
    const gamma = isTet || isTri ? safe(gmsh, tags, 'gamma') : nanArr()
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
    let jac: Float64Array
    if (order === 2 && (isTet || isTri)) {
      // Jacobian ratio of the curved element (1 = straight-sided ideal; inverse of Ansys' >=1 ratio)
      const dmin = safe(gmsh, tags, 'minDetJac')
      const dmax = safe(gmsh, tags, 'maxDetJac')
      jac = new Float64Array(n)
      for (let i = 0; i < n; i++) jac[i] = dmax[i] > 0 ? dmin[i] / dmax[i] : 0.0
    } else if (isTet || isTri) {
      jac = nanArr() // identically 1 for straight-sided simplices: not informative
    } else if (FAMILY_Q[blk.gmshType] === 'hex') {
      jac = hexCornerScaledJacobian(blk.corners, blk.nc, coords) // min corner scaled Jacobian (C-1)
    } else {
      jac = safe(gmsh, tags, 'minSJ') // scaled Jacobian of prisms / quads (only fetched when used)
    }
    parts.element_quality.push(eq)
    parts.sicn.push(sicn)
    parts.gamma.push(gamma)
    parts.aspect.push(aspect)
    parts.skewness.push(skew)
    parts.jacobian.push(jac)
    const [amin, amax] = elementAngles(blk.gmshType, blk.corners, blk.nc, coords)
    parts.min_angle.push(amin)
    parts.max_angle.push(amax)
    // Abaqus tet shape factor = volume / volume of the equilateral tet with the same circumradius = 1 - skewness
    parts.shape_factor.push(isTet ? skew.map((v) => 1 - v) : nanArr())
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
    const mean = sum / finite.length
    let ss = 0
    for (const v of finite) ss += (v - mean) * (v - mean)
    const entry: QualityMetric = {
      name: key, label, min, max, mean, std: Math.sqrt(ss / finite.length), tail: percentile(finite, hib ? 0.1 : 99.9),
      range_min: lo, range_max: hi, counts, threshold: thr, below_threshold: below, higher_is_better: hib,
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

/** numpy.percentile with linear interpolation. */
export function percentile(values: Float64Array, q: number): number {
  const a = Float64Array.from(values).sort()
  if (!a.length) return NaN
  const pos = (q / 100) * (a.length - 1)
  const i = Math.floor(pos)
  const f = pos - i
  return i + 1 < a.length ? a[i] + (a[i + 1] - a[i]) * f : a[i]
}

/** Per element (global order): true for tets / triangles, which use the simplex angle limits. */
export function simplexMask(blocks: { gmshType: number; tags: ArrayLike<number> }[]): Uint8Array {
  return blockMask(blocks, (t) => [4, 11, 2, 9].includes(t))
}

function blockMask(blocks: { gmshType: number; tags: ArrayLike<number> }[], pred: (gmshType: number) => boolean): Uint8Array {
  const out = new Uint8Array(blocks.reduce((a, b) => a + b.tags.length, 0))
  let o = 0
  for (const b of blocks) {
    if (pred(b.gmshType)) out.fill(1, o, o + b.tags.length)
    o += b.tags.length
  }
  return out
}

export interface GateMasks { simplex: Uint8Array; layer?: Uint8Array; volume?: Uint8Array; jacobian?: Uint8Array }

/** Element classes the gate rules need, per element in global order: simplex (angle limits), layer (inflation-layer
 * wedges: the only wedges mesh0 writes), volume (3D elements) and jacobian (elements whose Jacobian metric is defined:
 * everything but straight-sided simplices). */
export function gateMasks(blocks: { gmshType: number; tags: ArrayLike<number> }[], order: number): Required<GateMasks> {
  const simplex = simplexMask(blocks)
  return {
    simplex,
    layer: blockMask(blocks, (t) => FAMILY_Q[t] === 'wedge'),
    volume: blockMask(blocks, (t) => ['tet', 'hex', 'wedge', 'pyr'].includes(FAMILY_Q[t])),
    jacobian: Uint8Array.from(simplex, (v) => (!v || order === 2 ? 1 : 0)),
  }
}

/** Per-element gate status (0 pass, 1 warn, 2 fail) and one row per rule with its element count (spec 4.3). Takes the
 * simplex mask alone (no layer elements, no non-finite check) or the masks of gateMasks. */
export function evaluateGates(arrays: MetricArrays, masks: Uint8Array | GateMasks): { status: Uint8Array; rules: GateRule[] } {
  const m: GateMasks = masks instanceof Uint8Array ? { simplex: masks } : masks
  const simplex = m.simplex
  const n = simplex.length
  const none = new Uint8Array(n)
  const layer = m.layer ?? none, volume = m.volume ?? none, jacDefined = m.jacobian ?? none
  const arr = (k: string) => (arrays[k] && arrays[k].length === n ? arrays[k] : new Float64Array(n).fill(NaN))
  const sicn = arr('sicn'), jac = arr('jacobian'), aspect = arr('aspect'), skew = arr('skewness')
  const amin = arr('min_angle'), amax = arr('max_angle'), shape = arr('shape_factor')
  const lo = (i: number) => (simplex[i] ? ANGLE_LIMITS.simplex[0] : ANGLE_LIMITS.other[0])
  const hi = (i: number) => (simplex[i] ? ANGLE_LIMITS.simplex[1] : ANGLE_LIMITS.other[1])
  const rules: [string, string, 'fail' | 'warn', (i: number) => boolean][] = [
    ['inverted', 'Inverted or degenerate (SICN <= 0)', 'fail', (i) => sicn[i] <= 0],
    ['sicn_fail', `Near-degenerate (0 < SICN <= ${SICN_FAIL})`, 'fail', (i) => sicn[i] > 0 && sicn[i] <= SICN_FAIL],
    ['non_finite', 'Volume element with undefined SICN or Jacobian (NaN)', 'fail', (i) => !!volume[i] && (!Number.isFinite(sicn[i]) || (!!jacDefined[i] && !Number.isFinite(jac[i])))],
    ['jacobian_fail', `Jacobian < ${JACOBIAN_FAIL}`, 'fail', (i) => jac[i] < JACOBIAN_FAIL],
    ['jacobian_warn', `Jacobian < ${JACOBIAN_WARN}`, 'warn', (i) => jac[i] >= JACOBIAN_FAIL && jac[i] < JACOBIAN_WARN],
    ['aspect_warn', `Edge ratio > ${ASPECT_WARN} (> ${LAYER_ASPECT_WARN} for inflation-layer wedges)`, 'warn', (i) => aspect[i] > (layer[i] ? LAYER_ASPECT_WARN : ASPECT_WARN)],
    ['aspect_hard', `Edge ratio > ${ASPECT_HARD} (hard warning; not for inflation-layer wedges)`, 'warn', (i) => !layer[i] && aspect[i] > ASPECT_HARD],
    ['min_angle_warn', 'Min angle < 5 deg (tet, tri) / 10 deg (hex, wedge, quad)', 'warn', (i) => amin[i] < lo(i)],
    ['max_angle_warn', 'Max angle > 170 deg (tet, tri) / 160 deg (hex, wedge, quad)', 'warn', (i) => amax[i] > hi(i)],
    ['shape_factor_warn', `Tet shape factor < ${SHAPE_FACTOR_WARN}`, 'warn', (i) => shape[i] < SHAPE_FACTOR_WARN],
    ['skewness_warn', `Skewness > ${SKEWNESS_WARN}`, 'warn', (i) => skew[i] > SKEWNESS_WARN],
  ]
  const status = new Uint8Array(n)
  const rows: GateRule[] = []
  for (const [id, label, level, test] of rules) {
    const lv = level === 'fail' ? 2 : 1
    let count = 0
    for (let i = 0; i < n; i++) if (test(i)) { count++; if (status[i] < lv) status[i] = lv }
    rows.push({ id, label, level, count, unit: 'elements' })
  }
  return { status, rules: rows }
}

/** Group id per node: nodes closer than tol (max-norm, chained) share a group, the smallest node index of the group.
 * A spatial hash with cell size tol, so nodes on either side of a cell boundary are still found. */
export function coincidentGroups(coords: Float64Array, tol: number): Int32Array {
  const n = coords.length / 3
  const parent = Int32Array.from({ length: n }, (_, i) => i)
  if (n < 2) return parent
  const min = [Infinity, Infinity, Infinity]
  for (let i = 0; i < n; i++) for (let k = 0; k < 3; k++) if (coords[i * 3 + k] < min[k]) min[k] = coords[i * 3 + k]
  const cell = (i: number, k: number) => Math.floor((coords[i * 3 + k] - min[k]) / tol)
  const cells = new Map<string, number[]>()
  for (let i = 0; i < n; i++) {
    const key = `${cell(i, 0)},${cell(i, 1)},${cell(i, 2)}`
    const l = cells.get(key)
    if (l) l.push(i)
    else cells.set(key, [i])
  }
  const find = (i: number): number => {
    while (parent[i] !== i) { parent[i] = parent[parent[i]]; i = parent[i] }
    return i
  }
  for (let i = 0; i < n; i++) {
    const cx = cell(i, 0), cy = cell(i, 1), cz = cell(i, 2)
    for (let dx = -1; dx <= 1; dx++) for (let dy = -1; dy <= 1; dy++) for (let dz = -1; dz <= 1; dz++) {
      const l = cells.get(`${cx + dx},${cy + dy},${cz + dz}`)
      if (!l) continue
      for (const j of l) {
        if (j <= i) continue
        if (Math.abs(coords[i * 3] - coords[j * 3]) <= tol && Math.abs(coords[i * 3 + 1] - coords[j * 3 + 1]) <= tol && Math.abs(coords[i * 3 + 2] - coords[j * 3 + 2]) <= tol) {
          const a = find(i), b = find(j)
          if (a !== b) { if (a < b) parent[b] = a; else parent[a] = b }
        }
      }
    }
  }
  for (let i = 0; i < n; i++) parent[i] = find(i)
  return parent
}

/** Mesh-level gate rows: nodes no element uses, coincident nodes that were not merged, and (info) the coincident nodes
 * of tied interfaces, which are separate on purpose (*TIE joins them). A coincident group counts as tie nodes when every
 * node in it lies on a tie surface. tieNodes: 0-based node indices on tie surfaces. */
export function nodeChecks(coords: Float64Array, conns: Int32Array[], diag: number, tieNodes?: ArrayLike<number>): GateRule[] {
  const nNodes = coords.length / 3
  const used = new Uint8Array(nNodes)
  for (const c of conns) for (const v of c) used[v] = 1
  let free = 0
  for (const u of used) if (!u) free++
  let dup = 0, tie = 0
  if (nNodes) {
    const group = coincidentGroups(coords, Math.max(diag, 1e-300) * NODE_TOL)
    const size = new Int32Array(nNodes)
    for (const g of group) size[g]++
    const onTie = new Uint8Array(nNodes)
    if (tieNodes) for (let k = 0; k < tieNodes.length; k++) onTie[tieNodes[k]] = 1
    const allTie = new Uint8Array(nNodes).fill(1)
    for (let i = 0; i < nNodes; i++) if (!onTie[i]) allTie[group[i]] = 0
    for (let r = 0; r < nNodes; r++) {
      if (size[r] < 2) continue
      if (allTie[r]) tie += size[r] - 1
      else dup += size[r] - 1
    }
  }
  return [
    { id: 'free_nodes', label: 'Free nodes (not used by any element)', level: 'fail', count: free, unit: 'nodes' },
    { id: 'duplicate_nodes', label: 'Coincident unmerged nodes', level: 'fail', count: dup, unit: 'nodes' },
    { id: 'tie_nodes', label: 'Coincident nodes on tied surfaces (joined by *TIE)', level: 'info', count: tie, unit: 'nodes' },
  ]
}

/** Verdict: FAIL on any failing element or fail-level row; WARN when more than WARN_FRACTION of the elements warn;
 * otherwise PASS (warnings below the threshold are still counted and reported). */
export function gateSummary(status: Uint8Array, rules: GateRule[]): MeshGates {
  let failed = 0, warned = 0
  for (const s of status) { if (s === 2) failed++; else if (s === 1) warned++ }
  const anyFail = failed > 0 || rules.some((r) => r.level === 'fail' && r.count > 0)
  const over = warned > WARN_FRACTION * status.length
  return {
    verdict: anyFail ? 'fail' : over ? 'warn' : 'pass', failed_elements: failed, warned_elements: warned, rules,
    warn_fraction: WARN_FRACTION, warnings_below_threshold: warned > 0 && !over,
  }
}
