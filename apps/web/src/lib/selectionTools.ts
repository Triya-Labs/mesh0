/** Selection tools on the topology report and the display tessellation: expand (tangent chain, same radius, same
 * size), invert within a selection mode, and "select other" through stacked entities under the cursor.
 * Pure functions, no React or store, so they run in Node tests as well. */
import type { Tessellation } from './m0b.ts'
import type { EntityRef, GeometryTopology } from './types.ts'

export type PickMode = 'body' | 'face' | 'edge' | 'vertex'
export const MODE_DIM: Record<PickMode, 0 | 1 | 2 | 3> = { body: 3, face: 2, edge: 1, vertex: 0 }

/** Faces whose normals agree within this angle along their shared edge are tangent. */
export const TANGENT_DEG = 1
/** Relative tolerance on radii estimated from the tessellation (float32 vertices and normals). */
export const RADIUS_REL_TOL = 1e-4
/** Relative tolerance for "same area" (faces) and "same length" (edges). */
export const SIZE_REL_TOL = 0.005
/** Surface types that carry a radius. */
export const RADIUS_TYPES = new Set(['Cylinder', 'Cone', 'Sphere', 'Torus'])

const key = (e: EntityRef) => `${e.dim}:${e.tag}`

// --- per-face tessellation index ----------------------------------------------------------------

interface FaceVerts { idx: number[] }
interface TessIndex {
  verts: Map<number, FaceVerts>
  /** per face, the triangles' vertex indices (flat) */
  tris: Map<number, number[]>
  /** per edge, its polyline points (flat xyz) */
  edgePts: Map<number, number[]>
  tangent: Map<number, boolean>
  radius: Map<number, number[] | null>
}
const cache = new WeakMap<Tessellation, TessIndex>()

function indexOf(tess: Tessellation): TessIndex {
  let ix = cache.get(tess)
  if (ix) return ix
  const b = tess.buffers
  const faceId = b.faceId as Uint32Array
  const verts = new Map<number, FaceVerts>()
  for (let v = 0; v < faceId.length; v++) {
    let f = verts.get(faceId[v])
    if (!f) verts.set(faceId[v], (f = { idx: [] }))
    f.idx.push(v)
  }
  const tris = new Map<number, number[]>()
  const I = b.indices as Uint32Array
  for (let t = 0; t < I.length; t += 3) {
    const f = faceId[I[t]]
    let l = tris.get(f)
    if (!l) tris.set(f, (l = []))
    l.push(I[t], I[t + 1], I[t + 2])
  }
  const edgePts = new Map<number, number[]>()
  const EP = b.edgePositions as Float32Array
  const EI = b.edgeId as Uint32Array
  for (let v = 0; v < EI.length; v++) {
    let l = edgePts.get(EI[v])
    if (!l) edgePts.set(EI[v], (l = []))
    l.push(EP[v * 3], EP[v * 3 + 1], EP[v * 3 + 2])
  }
  ix = { verts, tris, edgePts, tangent: new Map(), radius: new Map() }
  cache.set(tess, ix)
  return ix
}

/** Unit normal of the tessellation vertex of `face` nearest to point p, or null. */
function normalNear(tess: Tessellation, ix: TessIndex, face: number, p: number[]): number[] | null {
  const fv = ix.verts.get(face)
  if (!fv) return null
  const P = tess.buffers.positions as Float32Array
  const N = tess.buffers.normals as Float32Array
  let best = -1, bd = Infinity
  for (const v of fv.idx) {
    const d = (P[v * 3] - p[0]) ** 2 + (P[v * 3 + 1] - p[1]) ** 2 + (P[v * 3 + 2] - p[2]) ** 2
    if (d < bd) { bd = d; best = v }
  }
  if (best < 0) return null
  const n = [N[best * 3], N[best * 3 + 1], N[best * 3 + 2]]
  const l = Math.hypot(n[0], n[1], n[2])
  return l > 0.5 ? [n[0] / l, n[1] / l, n[2] / l] : null
}

/** True when the two faces on either side of `edge` are tangent along it (normals within TANGENT_DEG at sample
 * points along the edge). Face orientation in the tessellation is per face, so the normals' sign is ignored. */
export function isTangentEdge(topology: GeometryTopology, tess: Tessellation, edgeTag: number): boolean {
  const ix = indexOf(tess)
  const hit = ix.tangent.get(edgeTag)
  if (hit !== undefined) return hit
  let result = false
  const edge = topology.edges.find((e) => e.tag === edgeTag)
  const faces = [...new Set(edge?.face_tags ?? [])]
  const pts = ix.edgePts.get(edgeTag)
  if (edge && faces.length === 2 && pts && pts.length >= 3) {
    const n = pts.length / 3
    // up to 7 samples spread along the polyline, endpoints included
    const samples = [...new Set(Array.from({ length: Math.min(7, n) }, (_, k) => Math.round((k * (n - 1)) / Math.max(1, Math.min(7, n) - 1))))]
    const cosTol = Math.cos((TANGENT_DEG * Math.PI) / 180)
    let checked = 0
    result = true
    for (const s of samples) {
      const p = [pts[s * 3], pts[s * 3 + 1], pts[s * 3 + 2]]
      const a = normalNear(tess, ix, faces[0], p)
      const b = normalNear(tess, ix, faces[1], p)
      if (!a || !b) continue
      checked++
      if (Math.abs(a[0] * b[0] + a[1] * b[1] + a[2] * b[2]) < cosTol) { result = false; break }
    }
    if (!checked) result = false
  }
  ix.tangent.set(edgeTag, result)
  return result
}

/** Faces reachable from the seeds across tangent edges (the seeds included), restricted to `allowed` when given. */
export function tangentChain(topology: GeometryTopology, tess: Tessellation, seeds: number[], allowed?: Set<number>): number[] {
  const faceById = new Map(topology.faces.map((f) => [f.tag, f]))
  const edgeById = new Map(topology.edges.map((e) => [e.tag, e]))
  const out = new Set<number>(seeds)
  const queue = [...seeds]
  while (queue.length) {
    const f = faceById.get(queue.pop()!)
    if (!f) continue
    for (const et of f.edge_tags) {
      const e = edgeById.get(et)
      if (!e) continue
      for (const g of e.face_tags) {
        if (out.has(g) || (allowed && !allowed.has(g))) continue
        if (!isTangentEdge(topology, tess, et)) continue
        out.add(g)
        queue.push(g)
      }
    }
  }
  return [...out]
}

/** Radius signature of a curved face, estimated from its tessellation: [smallest, largest] radius of curvature.
 * For a cylinder or sphere both are the radius; for a torus both are the tube radius (a fillet radius); for a
 * cone the radii at its two ends. null for other surface types or when the estimate is not possible.
 *
 * Each triangle edge (i, j) gives r = (p_i - p_j)·(n_i - n_j) / |n_i - n_j|², exact on a cylinder or sphere (the
 * axial part of p_i - p_j is orthogonal to n_i - n_j). */
export function faceRadius(topology: GeometryTopology, tess: Tessellation, faceTag: number): number[] | null {
  const ix = indexOf(tess)
  if (ix.radius.has(faceTag)) return ix.radius.get(faceTag)!
  const face = topology.faces.find((f) => f.tag === faceTag)
  let sig: number[] | null = null
  const tri = ix.tris.get(faceTag)
  if (face && RADIUS_TYPES.has(face.type) && tri) {
    const P = tess.buffers.positions as Float32Array
    const N = tess.buffers.normals as Float32Array
    const rs: number[] = []
    for (let t = 0; t < tri.length; t += 3) {
      for (let k = 0; k < 3; k++) {
        const i = tri[t + k], j = tri[t + ((k + 1) % 3)]
        let dn2 = 0, dot = 0
        for (let c = 0; c < 3; c++) {
          const dn = N[i * 3 + c] - N[j * 3 + c]
          dn2 += dn * dn
          dot += (P[i * 3 + c] - P[j * 3 + c]) * dn
        }
        // well-conditioned pairs only: normals at least ~3 degrees apart
        if (dn2 > 2.5e-3) rs.push(Math.abs(dot / dn2))
      }
    }
    if (rs.length >= 3) {
      rs.sort((a, b) => a - b)
      // trim 2% at each end against float32 noise
      const lo = rs[Math.floor(rs.length * 0.02)]
      const hi = rs[Math.ceil(rs.length * 0.98) - 1]
      if (face.type === 'Cylinder' || face.type === 'Sphere') {
        const m = rs[Math.floor(rs.length / 2)]
        sig = [m, m]
      } else if (face.type === 'Torus') {
        const r = torusTube(P, N, tri, face.bbox)
        sig = r ? [r, r] : null
      } else sig = [lo, hi]
    }
  }
  ix.radius.set(faceTag, sig)
  return sig
}

/** Tube radius of a torus patch: the offset r for which every vertex moved by -r along its normal lands on the
 * spine circle, so each triangle collapses to a line. Minimises the summed squared area of the offset triangles. */
function torusTube(P: Float32Array, N: Float32Array, tri: number[], bbox: number[]): number | null {
  const D = Math.hypot(bbox[3] - bbox[0], bbox[4] - bbox[1], bbox[5] - bbox[2]) || 1
  const f = (r: number) => {
    let s = 0
    for (let t = 0; t < tri.length; t += 3) {
      const i = tri[t] * 3, j = tri[t + 1] * 3, k = tri[t + 2] * 3
      const ax = P[j] - r * N[j] - P[i] + r * N[i], ay = P[j + 1] - r * N[j + 1] - P[i + 1] + r * N[i + 1], az = P[j + 2] - r * N[j + 2] - P[i + 2] + r * N[i + 2]
      const bx = P[k] - r * N[k] - P[i] + r * N[i], by = P[k + 1] - r * N[k + 1] - P[i + 1] + r * N[i + 1], bz = P[k + 2] - r * N[k + 2] - P[i + 2] + r * N[i + 2]
      s += (ay * bz - az * by) ** 2 + (az * bx - ax * bz) ** 2 + (ax * by - ay * bx) ** 2
    }
    return s
  }
  // coarse scan over both normal orientations, then golden-section refinement around the best sample
  const n = 400
  let best = 0, bv = Infinity
  for (let q = 1; q <= n; q++) {
    for (const r of [(q / n) * D, (-q / n) * D]) { const v = f(r); if (v < bv) { bv = v; best = r } }
  }
  let a = best - D / n, b = best + D / n
  const g = (Math.sqrt(5) - 1) / 2
  let c = b - g * (b - a), d = a + g * (b - a), fc = f(c), fd = f(d)
  for (let it = 0; it < 80 && b - a > 1e-12 * D; it++) {
    if (fc < fd) { b = d; d = c; fd = fc; c = b - g * (b - a); fc = f(c) } else { a = c; c = d; fc = fd; d = a + g * (b - a); fd = f(d) }
  }
  const r = Math.abs((a + b) / 2)
  return r > 1e-9 * D ? r : null
}

const close = (a: number, b: number, rel: number) => Math.abs(a - b) <= rel * Math.max(Math.abs(a), Math.abs(b), 1e-12)

/** Faces of the same surface type whose radius matches one of the seeds' within RADIUS_REL_TOL (plus the seeds). */
export function sameRadius(topology: GeometryTopology, tess: Tessellation, seeds: number[], allowed?: Set<number>, rel = RADIUS_REL_TOL): number[] {
  const typeOf = new Map(topology.faces.map((f) => [f.tag, f.type]))
  const refs = seeds.map((s) => ({ type: typeOf.get(s), r: faceRadius(topology, tess, s) })).filter((x) => x.r)
  const out = new Set(seeds)
  for (const f of topology.faces) {
    if (out.has(f.tag) || (allowed && !allowed.has(f.tag)) || !RADIUS_TYPES.has(f.type)) continue
    if (!refs.some((x) => x.type === f.type)) continue
    const r = faceRadius(topology, tess, f.tag)
    if (r && refs.some((x) => x.type === f.type && close(x.r![0], r[0], rel) && close(x.r![1], r[1], rel))) out.add(f.tag)
  }
  return [...out]
}

/** Faces with the same area (dim 2) or edges with the same length (dim 1) as one of the seeds, within SIZE_REL_TOL. */
export function sameSize(topology: GeometryTopology, dim: 1 | 2, seeds: number[], allowed?: Set<number>, rel = SIZE_REL_TOL): number[] {
  const items = dim === 2 ? topology.faces.map((f) => ({ tag: f.tag, v: f.area })) : topology.edges.map((e) => ({ tag: e.tag, v: e.length }))
  const sizeOf = new Map(items.map((x) => [x.tag, x.v]))
  const refs = seeds.map((s) => sizeOf.get(s)).filter((v): v is number => v != null && v > 0)
  const out = new Set(seeds)
  for (const x of items) if (!out.has(x.tag) && (!allowed || allowed.has(x.tag)) && refs.some((r) => close(r, x.v, rel))) out.add(x.tag)
  return [...out]
}

// --- visibility and inversion -------------------------------------------------------------------

/** Tags per dimension that belong to at least one visible body. */
export function visibleEntities(topology: GeometryTopology, hiddenBodies: number[]): { bodies: Set<number>; faces: Set<number>; edges: Set<number>; vertices: Set<number> } {
  const hidden = new Set(hiddenBodies)
  const bodies = new Set(topology.bodies.filter((b) => !hidden.has(b.tag)).map((b) => b.tag))
  const faces = new Set<number>()
  for (const f of topology.faces) if (!f.body_tags.length || f.body_tags.some((b) => bodies.has(b))) faces.add(f.tag)
  const edges = new Set<number>()
  for (const e of topology.edges) if (!e.face_tags.length || e.face_tags.some((f) => faces.has(f))) edges.add(e.tag)
  const vertices = new Set<number>()
  for (const v of topology.vertices) if (!v.edge_tags.length || v.edge_tags.some((e) => edges.has(e))) vertices.add(v.tag)
  return { bodies, faces, edges, vertices }
}

/** Every visible entity of the mode's dimension that is not selected. Selected entities of other dimensions are dropped. */
export function invertSelection(topology: GeometryTopology, mode: PickMode, selected: EntityRef[], hiddenBodies: number[] = []): EntityRef[] {
  const dim = MODE_DIM[mode]
  const vis = visibleEntities(topology, hiddenBodies)
  const pool = [vis.vertices, vis.edges, vis.faces, vis.bodies][dim]
  const cur = new Set(selected.filter((e) => e.dim === dim).map((e) => e.tag))
  return [...pool].filter((t) => !cur.has(t)).sort((a, b) => a - b).map((tag) => ({ dim, tag }))
}

// --- expand ---------------------------------------------------------------------------------------

export type ExpandKind = 'tangent' | 'radius' | 'size'

/** The selection grown by `kind`: faces for tangent/radius, faces or edges for size. Other entities are kept. */
export function expandSelection(topology: GeometryTopology, tess: Tessellation, selected: EntityRef[], kind: ExpandKind, hiddenBodies: number[] = []): EntityRef[] {
  const vis = visibleEntities(topology, hiddenBodies)
  const faces = selected.filter((e) => e.dim === 2).map((e) => e.tag)
  const edges = selected.filter((e) => e.dim === 1).map((e) => e.tag)
  let addFaces: number[] = []
  let addEdges: number[] = []
  if (kind === 'tangent') addFaces = tangentChain(topology, tess, faces, vis.faces)
  else if (kind === 'radius') addFaces = sameRadius(topology, tess, faces, vis.faces)
  else {
    addFaces = sameSize(topology, 2, faces, vis.faces)
    addEdges = sameSize(topology, 1, edges, vis.edges)
  }
  const out = [...selected]
  const have = new Set(selected.map(key))
  for (const tag of addFaces.sort((a, b) => a - b)) if (!have.has(`2:${tag}`)) out.push({ dim: 2, tag })
  for (const tag of addEdges.sort((a, b) => a - b)) if (!have.has(`1:${tag}`)) out.push({ dim: 1, tag })
  return out
}

// --- select other ---------------------------------------------------------------------------------

/** Cycle through the entities stacked under the cursor (front to back). The stack member that is selected is
 * replaced by the next one behind it (wrapping round); when none is selected the one behind the front is added.
 * Returns the new selection and the entity now picked, or null when there is nothing behind. */
export function selectOther(stack: EntityRef[], selected: EntityRef[]): { selected: EntityRef[]; picked: EntityRef } | null {
  if (stack.length < 2) return null
  const keys = stack.map(key)
  let at = -1
  for (let i = selected.length - 1; i >= 0 && at < 0; i--) at = keys.indexOf(key(selected[i]))
  const next = stack[at < 0 ? 1 : (at + 1) % stack.length]
  const drop = at < 0 ? null : keys[at]
  const out = selected.filter((e) => key(e) !== drop && key(e) !== key(next))
  out.push({ dim: next.dim, tag: next.tag })
  return { selected: out, picked: next }
}
