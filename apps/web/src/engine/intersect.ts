/** Find intersecting triangles of the surface mesh after a failed volume mesh (PR-19, F-29, M1-N3): the twin of
 * services/mesher/mesh0_mesher/worker/intersect.py (same algorithm, same order of results, same log line).
 *
 * gmsh's tetgen (Delaunay) stops at "PLC Error: A segment and a facet intersect at point" without naming the facet,
 * so the failing faces are found here from the 2D mesh still in the model. Broad phase: a uniform grid over the
 * triangles' bounding boxes (cell = the median triangle extent). Narrow phase: an edge of one triangle crossing the
 * interior of the other (Moller-Trumbore with strict bounds). Neighbours (a shared node), touching and coplanar pairs
 * are not reported. Runs only in the failure path and stops after MAX_PAIRS pairs. */
import type { Gmsh } from './gmsh.ts'
import { tagsOf } from './gmsh.ts'

export const MAX_PAIRS = 50
const BATCH = 400_000 // grid entries per batch (bounds the memory of the candidate pairs)
const EPS = 1e-9 // relative tolerance on the barycentric / edge parameters

export interface SurfaceTriangles { xyz: Float64Array; face: Int32Array; nodes: Float64Array; n: number }
export interface IntersectionGroup { faces: [number, number]; pairs: number; point: number[] }

/** Every triangle (quads split in two) of the current 2D mesh: corners (n x 9), face tag, node tags (n x 3). */
export function surfaceTriangles(gmsh: Gmsh): SurfaceTriangles {
  const { nodeTags, coord } = gmsh.model.mesh.getNodes(-1, -1, false, false)
  const pos = new Map<number, number>()
  for (let i = 0; i < nodeTags.length; i++) pos.set(Number(nodeTags[i]), i)
  const xyz: number[] = []
  const face: number[] = []
  const nodes: number[] = []
  const push = (f: number, a: number, b: number, c: number) => {
    const ia = pos.get(a), ib = pos.get(b), ic = pos.get(c)
    if (ia === undefined || ib === undefined || ic === undefined) return
    for (const i of [ia, ib, ic]) xyz.push(coord[i * 3], coord[i * 3 + 1], coord[i * 3 + 2])
    face.push(f)
    nodes.push(a, b, c)
  }
  for (const f of tagsOf(gmsh, 2)) {
    const els = gmsh.model.mesh.getElements(2, f)
    els.elementTypes.forEach((et, k) => {
      const p = gmsh.model.mesh.getElementProperties(et)
      const nn = p.numNodes
      const nt = els.nodeTags[k]
      const prim = p.numPrimaryNodes
      // all triangles of the block first, then the second halves of the quads (like the Python twin's concatenate)
      if (prim === 3) for (let e = 0; e + nn <= nt.length; e += nn) push(f, Number(nt[e]), Number(nt[e + 1]), Number(nt[e + 2]))
      else if (prim === 4) {
        for (let e = 0; e + nn <= nt.length; e += nn) push(f, Number(nt[e]), Number(nt[e + 1]), Number(nt[e + 2]))
        for (let e = 0; e + nn <= nt.length; e += nn) push(f, Number(nt[e]), Number(nt[e + 2]), Number(nt[e + 3]))
      }
    })
  }
  return { xyz: Float64Array.from(xyz), face: Int32Array.from(face), nodes: Float64Array.from(nodes), n: face.length }
}

type V = [number, number, number]
const sub = (a: V, b: V): V => [a[0] - b[0], a[1] - b[1], a[2] - b[2]]
const cross = (a: V, b: V): V => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]
const dot = (a: V, b: V) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
const norm = (a: V) => Math.sqrt(dot(a, a))

/** Does segment q0-q1 cross the interior of triangle v0 v1 v2? The crossing point, or null. */
function segmentHit(q0: V, q1: V, v0: V, v1: V, v2: V): V | null {
  const e1 = sub(v1, v0), e2 = sub(v2, v0), d = sub(q1, q0)
  const p = cross(d, e2)
  const det = dot(e1, p)
  const scale = norm(e1) * norm(e2) * norm(d)
  if (!(Math.abs(det) > 1e-12 * Math.max(scale, 1e-300))) return null // parallel or coplanar
  const inv = 1 / det
  const s = sub(q0, v0)
  const u = dot(s, p) * inv
  const q = cross(s, e1)
  const v = dot(d, q) * inv
  const t = dot(e2, q) * inv
  if (u > EPS && v > EPS && u + v < 1 - EPS && t > EPS && t < 1 - EPS) return [q0[0] + t * d[0], q0[1] + t * d[1], q0[2] + t * d[2]]
  return null
}

function corner(xyz: Float64Array, i: number, k: number): V {
  const o = i * 9 + k * 3
  return [xyz[o], xyz[o + 1], xyz[o + 2]]
}

/** Triangles i and j cross: some edge of one passes through the interior of the other. The first crossing point. */
export function crossing(xyz: Float64Array, i: number, j: number): V | null {
  for (const [a, b] of [[i, j], [j, i]]) {
    const P = [corner(xyz, a, 0), corner(xyz, a, 1), corner(xyz, a, 2)]
    const Q = [corner(xyz, b, 0), corner(xyz, b, 1), corner(xyz, b, 2)]
    for (const [x, y] of [[0, 1], [1, 2], [2, 0]]) {
      const h = segmentHit(P[x], P[y], Q[0], Q[1], Q[2])
      if (h) return h
    }
  }
  return null
}

function median(a: Float64Array): number {
  const s = Float64Array.from(a).sort()
  const m = s.length >> 1
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2
}

/** Pairs [i, j, point] of crossing triangles, i < j, in ascending (i, j) order within each grid batch; at most maxPairs. */
export function intersectingPairs(xyz: Float64Array, nodes: ArrayLike<number>, n: number, maxPairs = MAX_PAIRS): [number, number, number[]][] {
  if (n < 2) return []
  const lo = new Float64Array(n * 3), hi = new Float64Array(n * 3), ext = new Float64Array(n)
  const gmin = [Infinity, Infinity, Infinity], gmax = [-Infinity, -Infinity, -Infinity]
  for (let i = 0; i < n; i++) {
    let e = 0
    for (let c = 0; c < 3; c++) {
      const a = xyz[i * 9 + c], b = xyz[i * 9 + 3 + c], d = xyz[i * 9 + 6 + c]
      const l = Math.min(a, b, d), h = Math.max(a, b, d)
      lo[i * 3 + c] = l; hi[i * 3 + c] = h
      e = Math.max(e, h - l)
      gmin[c] = Math.min(gmin[c], l); gmax[c] = Math.max(gmax[c], h)
    }
    ext[i] = e
  }
  const span = Math.max(gmax[0] - gmin[0], gmax[1] - gmin[1], gmax[2] - gmin[2])
  const h = Math.max(median(ext), span * 1e-6, 1e-300)
  const c0 = new Float64Array(n * 3), c1 = new Float64Array(n * 3)
  const dims = [0, 0, 0]
  let total = 0
  const count = new Float64Array(n)
  for (let i = 0; i < n; i++) {
    let cnt = 1
    for (let c = 0; c < 3; c++) {
      c0[i * 3 + c] = Math.floor((lo[i * 3 + c] - gmin[c]) / h)
      c1[i * 3 + c] = Math.floor((hi[i * 3 + c] - gmin[c]) / h)
      dims[c] = Math.max(dims[c], c1[i * 3 + c] + 1)
      cnt *= c1[i * 3 + c] - c0[i * 3 + c] + 1
    }
    count[i] = cnt
    total += cnt
  }
  // one grid entry per (triangle, cell it overlaps), sorted by (cell, triangle)
  const keyArr = new Float64Array(total), triArr = new Int32Array(total)
  let w = 0
  for (let i = 0; i < n; i++) {
    const sx = c1[i * 3] - c0[i * 3] + 1, sy = c1[i * 3 + 1] - c0[i * 3 + 1] + 1
    for (let k = 0; k < count[i]; k++) {
      const cx = c0[i * 3] + (k % sx), cy = c0[i * 3 + 1] + (Math.floor(k / sx) % sy), cz = c0[i * 3 + 2] + Math.floor(k / (sx * sy))
      keyArr[w] = (cx * dims[1] + cy) * dims[2] + cz
      triArr[w++] = i
    }
  }
  const order = new Int32Array(total)
  for (let k = 0; k < total; k++) order[k] = k
  order.sort((a, b) => keyArr[a] - keyArr[b] || triArr[a] - triArr[b])
  const key = new Float64Array(total), tri = new Int32Array(total)
  for (let k = 0; k < total; k++) { key[k] = keyArr[order[k]]; tri[k] = triArr[order[k]] }

  const tol = h * 1e-9
  const found: [number, number, number[]][] = []
  const seen = new Set<number>()
  let start = 0
  while (start < total && found.length < maxPairs) {
    let end = Math.min(start + BATCH, total)
    while (end < total && key[end] === key[end - 1]) end++ // a batch ends at a cell boundary
    const len = end - start
    const codes: number[] = []
    let idx: number[] = []
    for (let p = 0; p < len - 1; p++) idx.push(p)
    for (let d = 1; idx.length; d++) {
      idx = idx.filter((p) => p + d < len && key[start + p] === key[start + p + d])
      for (const p of idx) {
        const a = tri[start + p], b = tri[start + p + d]
        codes.push(Math.min(a, b) * n + Math.max(a, b))
      }
    }
    start = end
    if (!codes.length) continue
    codes.sort((x, y) => x - y)
    for (let k = 0; k < codes.length; k++) {
      if (k && codes[k] === codes[k - 1]) continue
      const a = Math.floor(codes[k] / n), b = codes[k] % n
      let ov = true
      for (let c = 0; c < 3 && ov; c++) ov = lo[a * 3 + c] <= hi[b * 3 + c] + tol && lo[b * 3 + c] <= hi[a * 3 + c] + tol
      if (!ov) continue
      let shared = false
      for (let x = 0; x < 3 && !shared; x++) for (let y = 0; y < 3; y++) if (nodes[a * 3 + x] === nodes[b * 3 + y]) { shared = true; break }
      if (shared) continue
      const pt = crossing(xyz, a, b)
      if (!pt || seen.has(codes[k])) continue
      seen.add(codes[k])
      found.push([a, b, pt])
      if (found.length >= maxPairs) return found
    }
  }
  return found
}

/** Crossing triangle pairs of the current 2D mesh grouped by face pair, in the order the face pairs were first found. */
export function findSelfIntersections(gmsh: Gmsh, maxPairs = MAX_PAIRS): IntersectionGroup[] {
  const t = surfaceTriangles(gmsh)
  const out = new Map<string, IntersectionGroup>()
  for (const [i, j, p] of intersectingPairs(t.xyz, t.nodes, t.n, maxPairs)) {
    const fa = Math.min(t.face[i], t.face[j]), fb = Math.max(t.face[i], t.face[j])
    const k = `${fa}:${fb}`
    const g = out.get(k) ?? { faces: [fa, fb] as [number, number], pairs: 0, point: p }
    g.pairs++
    out.set(k, g)
  }
  return [...out.values()]
}

/** Coordinates in the log line, rounded to 6 significant digits (Python prints the same value as `%.6g`). */
export function fmt(x: number): string {
  if (x === 0 || !Number.isFinite(x)) return '0'
  return String(Number(x.toPrecision(6)))
}

/** The stable lines both diagnose() twins read: "Self-intersection: surface A and surface B at (x, y, z)". */
export function logLines(groups: IntersectionGroup[], maxPairs = MAX_PAIRS): string[] {
  if (!groups.length) return ['Self-intersection check: no crossing triangles found in the surface mesh']
  const n = groups.reduce((s, g) => s + g.pairs, 0)
  const lines = groups.map((g) => `Self-intersection: surface ${g.faces[0]} and surface ${g.faces[1]} at (${g.point.map(fmt).join(', ')})`)
  lines.push(`Self-intersection check: ${n} crossing triangle pair${n !== 1 ? 's' : ''} on ${groups.length} face pair${groups.length !== 1 ? 's' : ''}${n >= maxPairs ? ' (stopped at the limit)' : ''}`)
  return lines
}

/** Run the finder on the current model and send its lines to `log`; never throws. */
export function reportIntersections(gmsh: Gmsh, log: (text: string, level?: 'info' | 'warning') => void): IntersectionGroup[] {
  let groups: IntersectionGroup[]
  try {
    groups = findSelfIntersections(gmsh)
  } catch (e) { // the diagnostics must never hide the original failure
    log(`Self-intersection check skipped: ${e instanceof Error ? e.message : String(e)}`, 'info')
    return []
  }
  for (const line of logLines(groups)) log(line, line.startsWith('Self-intersection: ') ? 'warning' : 'info')
  return groups
}
