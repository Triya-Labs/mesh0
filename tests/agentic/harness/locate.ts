/** TypeScript twin of oracles/locate.py: resolve a locator (README "Locator format") to one entity tag of a
 * GeometryTopology, so ground truth never depends on gmsh tag order.
 *
 * Rule (tol = 1e-3 × topology.diagonal):
 *  - dim 0: the vertex within tol of the point.
 *  - dim 1 / dim 2: the edge / face closest to the point, measured on the geometry's viewport tessellation (edge
 *    polylines, face triangles). With `normal` (faces), faces whose normal at the closest point disagrees
 *    (dot < 0.9) are dropped first; if that leaves none, the sign is ignored (parametric normals of OCC faces are not
 *    always outward). The closest must be within `snap` (default 2 % of the diagonal: covers tessellation chord
 *    error), and every other candidate must be farther by more than tol, else the locator is ambiguous.
 *  - dim 3: the body whose closed tessellated boundary contains the point (ray parity); when none contains it, the
 *    body with the closest centroid, unambiguous by tol.
 *  - Without a tessellation, dims 1/2 fall back to bbox containment (inflated by tol), which must be unique.
 * Zero or several matches throw LocateError; the harness never guesses. */
import type { GeometryTopology } from '../../../apps/web/src/lib/types.ts'
import { parseM0B, type Tessellation } from '../../../apps/web/src/lib/m0b.ts'

export interface Locator { dim: 0 | 1 | 2 | 3; point: number[]; normal?: number[] }
export interface Located { dim: 0 | 1 | 2 | 3; tag: number; distance: number }

export class LocateError extends Error {
  readonly locator: Locator
  readonly candidates: { tag: number; distance: number }[]
  constructor(message: string, locator: Locator, candidates: { tag: number; distance: number }[] = []) {
    super(`${message} (locator ${JSON.stringify(locator)}; candidates ${JSON.stringify(candidates.slice(0, 6))})`)
    this.name = 'LocateError'
    this.locator = locator
    this.candidates = candidates
  }
}

type V3 = [number, number, number]
const sub = (a: ArrayLike<number>, b: ArrayLike<number>): V3 => [a[0] - b[0], a[1] - b[1], a[2] - b[2]]
const dot = (a: ArrayLike<number>, b: ArrayLike<number>) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
const cross = (a: ArrayLike<number>, b: ArrayLike<number>): V3 => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]
const norm = (a: ArrayLike<number>) => Math.hypot(a[0], a[1], a[2])
const unit = (a: ArrayLike<number>): V3 => { const n = norm(a) || 1; return [a[0] / n, a[1] / n, a[2] / n] }

/** Closest point on triangle abc to p (Ericson, Real-Time Collision Detection 5.1.5). */
export function closestOnTriangle(p: V3, a: V3, b: V3, c: V3): V3 {
  const ab = sub(b, a), ac = sub(c, a), ap = sub(p, a)
  const d1 = dot(ab, ap), d2 = dot(ac, ap)
  if (d1 <= 0 && d2 <= 0) return a
  const bp = sub(p, b), d3 = dot(ab, bp), d4 = dot(ac, bp)
  if (d3 >= 0 && d4 <= d3) return b
  const vc = d1 * d4 - d3 * d2
  if (vc <= 0 && d1 >= 0 && d3 <= 0) { const v = d1 / (d1 - d3); return [a[0] + v * ab[0], a[1] + v * ab[1], a[2] + v * ab[2]] }
  const cp = sub(p, c), d5 = dot(ab, cp), d6 = dot(ac, cp)
  if (d6 >= 0 && d5 <= d6) return c
  const vb = d5 * d2 - d1 * d6
  if (vb <= 0 && d2 >= 0 && d6 <= 0) { const w = d2 / (d2 - d6); return [a[0] + w * ac[0], a[1] + w * ac[1], a[2] + w * ac[2]] }
  const va = d3 * d6 - d5 * d4
  if (va <= 0 && d4 - d3 >= 0 && d5 - d6 >= 0) { const w = (d4 - d3) / (d4 - d3 + (d5 - d6)); return [b[0] + w * (c[0] - b[0]), b[1] + w * (c[1] - b[1]), b[2] + w * (c[2] - b[2])] }
  const denom = 1 / (va + vb + vc), v = vb * denom, w = vc * denom
  return [a[0] + ab[0] * v + ac[0] * w, a[1] + ab[1] * v + ac[1] * w, a[2] + ab[2] * v + ac[2] * w]
}

function closestOnSegment(p: V3, a: V3, b: V3): V3 {
  const ab = sub(b, a)
  const l2 = dot(ab, ab)
  const t = l2 > 0 ? Math.max(0, Math.min(1, dot(sub(p, a), ab) / l2)) : 0
  return [a[0] + t * ab[0], a[1] + t * ab[1], a[2] + t * ab[2]]
}

export function asTessellation(t: ArrayBuffer | Tessellation | null | undefined): Tessellation | null {
  if (!t) return null
  return t instanceof ArrayBuffer ? (parseM0B(t) as Tessellation) : t
}

const pt = (buf: ArrayLike<number>, i: number): V3 => [buf[3 * i], buf[3 * i + 1], buf[3 * i + 2]]

interface FaceHit { tag: number; distance: number; normal: V3 }

function faceDistances(tess: Tessellation, p: V3): FaceHit[] {
  const P = tess.buffers.positions, N = tess.buffers.normals, I = tess.buffers.indices
  return tess.meta.faces.map((f) => {
    let best = Infinity
    let bestN: V3 = [0, 0, 0]
    for (let k = f.start; k < f.start + f.count; k += 3) {
      const ia = I[k], ib = I[k + 1], ic = I[k + 2]
      const a = pt(P, ia), b = pt(P, ib), c = pt(P, ic)
      const q = closestOnTriangle(p, a, b, c)
      const d = norm(sub(p, q))
      if (d < best) {
        best = d
        const na = pt(N, ia), nb = pt(N, ib), nc = pt(N, ic)
        const avg: V3 = [na[0] + nb[0] + nc[0], na[1] + nb[1] + nc[1], na[2] + nb[2] + nc[2]]
        bestN = norm(avg) > 1e-12 ? unit(avg) : unit(cross(sub(b, a), sub(c, a)))
      }
    }
    return { tag: f.tag, distance: best, normal: bestN }
  })
}

function edgeDistances(tess: Tessellation, p: V3): { tag: number; distance: number }[] {
  const E = tess.buffers.edgePositions
  return tess.meta.edges.map((e) => {
    let best = Infinity
    for (let k = e.start; k + 1 < e.start + e.count; k += 2) best = Math.min(best, norm(sub(p, closestOnSegment(p, pt(E, k), pt(E, k + 1)))))
    return { tag: e.tag, distance: best }
  })
}

/** Ray parity: does the closed triangle set of the body's faces contain p? (ray along a skewed direction) */
function bodyContains(tess: Tessellation, faceTags: Set<number>, p: V3): boolean {
  const P = tess.buffers.positions, I = tess.buffers.indices
  const dir = unit([0.5773, 0.5774, 0.5775].map((x, i) => x + i * 1e-3) as V3)
  let hits = 0
  for (const f of tess.meta.faces) {
    if (!faceTags.has(f.tag)) continue
    for (let k = f.start; k < f.start + f.count; k += 3) {
      // Möller–Trumbore
      const a = pt(P, I[k]), b = pt(P, I[k + 1]), c = pt(P, I[k + 2])
      const e1 = sub(b, a), e2 = sub(c, a)
      const h = cross(dir, e2)
      const det = dot(e1, h)
      if (Math.abs(det) < 1e-14) continue
      const s = sub(p, a)
      const u = dot(s, h) / det
      if (u < 0 || u > 1) continue
      const q = cross(s, e1)
      const v = dot(dir, q) / det
      if (v < 0 || u + v > 1) continue
      if (dot(e2, q) / det > 0) hits++
    }
  }
  return hits % 2 === 1
}

function inBox(b: number[] | undefined, p: V3, tol: number): boolean {
  return !!b && b.length >= 6 && p[0] >= b[0] - tol && p[1] >= b[1] - tol && p[2] >= b[2] - tol && p[0] <= b[3] + tol && p[1] <= b[4] + tol && p[2] <= b[5] + tol
}

function unique(cands: { tag: number; distance: number }[], loc: Locator, tol: number, snap: number): { tag: number; distance: number } {
  const sorted = [...cands].filter((c) => Number.isFinite(c.distance)).sort((a, b) => a.distance - b.distance)
  if (!sorted.length || sorted[0].distance > snap) throw new LocateError(`no entity of dim ${loc.dim} within ${snap.toPrecision(3)}`, loc, sorted)
  if (sorted.length > 1 && sorted[1].distance - sorted[0].distance <= tol) throw new LocateError(`ambiguous: ${sorted.filter((c) => c.distance - sorted[0].distance <= tol).length} entities of dim ${loc.dim} within tol ${tol.toPrecision(3)}`, loc, sorted)
  return sorted[0]
}

export interface LocateOptions {
  /** relative tolerance on the diagonal (default 1e-3) */
  tolRel?: number
  /** max distance (relative to the diagonal) from the point to the closest entity for dims 1 and 2 (default 0.02) */
  snapRel?: number
}

export function locate(topo: GeometryTopology, loc: Locator, tessellation?: ArrayBuffer | Tessellation | null, opts: LocateOptions = {}): Located {
  if (!loc || ![0, 1, 2, 3].includes(loc.dim) || !Array.isArray(loc.point) || loc.point.length !== 3) throw new LocateError('malformed locator', loc)
  const tol = (opts.tolRel ?? 1e-3) * topo.diagonal
  const snap = Math.max(tol, (opts.snapRel ?? 0.02) * topo.diagonal)
  const p = loc.point as V3
  const tess = asTessellation(tessellation)

  if (loc.dim === 0) {
    const c = topo.vertices.map((v) => ({ tag: v.tag, distance: norm(sub(p, v.xyz)) })).filter((c) => c.distance <= tol)
    if (c.length !== 1) throw new LocateError(c.length ? 'ambiguous vertex' : 'no vertex within tol', loc, c)
    return { dim: 0, ...c[0] }
  }

  if (loc.dim === 3) {
    const bodies = topo.bodies
    if (tess) {
      const inside = bodies.filter((b) => inBox(b.bbox, p, tol) && bodyContains(tess, new Set(b.face_tags), p))
      if (inside.length === 1) return { dim: 3, tag: inside[0].tag, distance: 0 }
      if (inside.length > 1) throw new LocateError('point lies inside several bodies (overlap)', loc, inside.map((b) => ({ tag: b.tag, distance: 0 })))
    } else {
      const boxed = bodies.filter((b) => inBox(b.bbox, p, 0))
      if (boxed.length === 1) return { dim: 3, tag: boxed[0].tag, distance: 0 }
    }
    const c = unique(bodies.map((b) => ({ tag: b.tag, distance: norm(sub(p, b.centroid)) })), loc, tol, Infinity)
    return { dim: 3, ...c }
  }

  if (!tess) {
    const list = loc.dim === 2 ? topo.faces : topo.edges
    const c = list.filter((e) => inBox(e.bbox, p, tol)).map((e) => ({ tag: e.tag, distance: e.centroid ? norm(sub(p, e.centroid)) : NaN }))
    if (c.length !== 1) throw new LocateError(c.length ? `ambiguous by bbox (${c.length} candidates; pass a tessellation)` : 'no entity bbox contains the point', loc, c)
    return { dim: loc.dim, ...c[0] }
  }

  if (loc.dim === 1) return { dim: 1, ...unique(edgeDistances(tess, p), loc, tol, snap) }

  let faces = faceDistances(tess, p)
  if (loc.normal) {
    const n = unit(loc.normal)
    const near = faces.filter((f) => f.distance <= snap)
    const signed = near.filter((f) => dot(f.normal, n) >= 0.9)
    faces = signed.length ? signed : near.filter((f) => Math.abs(dot(f.normal, n)) >= 0.9)
  }
  return { dim: 2, ...unique(faces, loc, tol, snap) }
}

/** Resolve every named locator of a manifest entry; errors are collected per name instead of thrown. */
export function locateAll(topo: GeometryTopology, locators: Record<string, Locator>, tessellation?: ArrayBuffer | Tessellation | null, opts?: LocateOptions): { tags: Record<string, Located>; errors: Record<string, string> } {
  const tess = asTessellation(tessellation)
  const tags: Record<string, Located> = {}
  const errors: Record<string, string> = {}
  for (const [name, loc] of Object.entries(locators)) {
    try { tags[name] = locate(topo, loc, tess, opts) } catch (e) { errors[name] = (e as Error).message }
  }
  return { tags, errors }
}
