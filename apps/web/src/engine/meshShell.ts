/** Mesh sources (STL, OBJ, OFF, PLY): closure check, our own surface classification and mass properties (PR-06).
 *
 * Twin of services/mesher/mesh0_mesher/worker/mesh_shell.py. Both twins run the same plain arithmetic in the same
 * order, so the topology of an STL no longer depends on the gmsh version (F-17): gmsh only reads the file.
 *
 * - Closure: every edge of a closed shell is used by exactly two triangles, consistently oriented. A shell with free
 *   edges (holes) or non-manifold edges gets no volume and a "not closed" warning (F-16, F-40).
 * - Classification: triangles are grouped into faces across edges whose dihedral angle is below 40 degrees; a face
 *   that is not a topological disc or has a normal more than 60 degrees from its mean normal is split in half (bounding-box
 *   midplane), so gmsh can parametrise every face without its own (version-dependent) splitting.
 * - Curves: chains of feature edges between two faces (or along a free boundary), split at corners. Points: corners.
 * - Mass properties of each closed shell from the triangles (divergence theorem), OCC conventions (F-8). */

export const FEATURE_ANGLE_DEG = 40.0
// cos(40 deg) written out: libm cos may differ in the last bit between Python and JavaScript. A face whose normals
// stray more than 60 deg from their mean is split: a strongly curved discrete face (a hemisphere) is reparametrised
// with a large distortion that gmsh 4.15 and 5.0 mesh up to 10 % differently (F-39).
const COS_FEATURE = 0.766044443118978
const COS_NORMAL_CONE = 0.5
const MAX_SPLIT_DEPTH = 24

type V3 = [number, number, number]
const sub = (a: number[], b: number[]): V3 => [a[0] - b[0], a[1] - b[1], a[2] - b[2]]
const cross = (a: number[], b: number[]): V3 => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]
const dot = (a: number[], b: number[]): number => a[0] * b[0] + a[1] * b[1] + a[2] * b[2]

export interface MassProps { volume: number; area: number; centroid: number[]; inertia: number[] }
export interface ShellStats {
  triangles: number; nodes: number; free_edges: number; nonmanifold_edges: number; degenerate_triangles: number
  duplicate_triangles: number; non_orientable: number; shells: number; closed_shells: number
}
export interface ShellCurve { tag: number; nodes: number[]; faces: number[] }
export interface ShellFace { tag: number; tris: number[]; curves: number[]; area: number; centroid: number[] }
export interface ShellBody extends MassProps { tag: number; faces: number[]; shells: number[][] }
export interface Shell {
  nodes: V3[]; points: number[]; curves: ShellCurve[]; faces: ShellFace[]; bodies: ShellBody[]
  curve_length: Map<number, number>; stats: ShellStats; closed: boolean
}

/** coords: flat xyz of the input nodes; tris: flat 0-based node indices, three per triangle. Faces, curves and points
 * are tagged 1, 2, ...; node indices are 0-based into `nodes`; face triangles are oriented outwards for closed shells. */
export function buildShell(coords: ArrayLike<number>, tris: ArrayLike<number>): Shell {
  // ---- merge coincident nodes (exact coordinates), numbered in order of first use by the triangles (independent of
  // the reader's node order), and drop degenerate and duplicate triangles ----
  const nodes: V3[] = []
  const index = new Map<string, number>()
  const node = (i: number): number => {
    const x = coords[3 * i], y = coords[3 * i + 1], z = coords[3 * i + 2]
    const key = `${x},${y},${z}`
    let j = index.get(key)
    if (j === undefined) {
      j = nodes.length
      index.set(key, j)
      nodes.push([x, y, z])
    }
    return j
  }
  const tri: number[][] = []
  const seen = new Set<string>()
  let degenerate = 0
  let duplicate = 0
  for (let t = 0; t < Math.floor(tris.length / 3); t++) {
    const a = node(tris[3 * t]), b = node(tris[3 * t + 1]), c = node(tris[3 * t + 2])
    if (a === b || b === c || a === c) { degenerate++; continue }
    const n = cross(sub(nodes[b], nodes[a]), sub(nodes[c], nodes[a]))
    if (n[0] === 0 && n[1] === 0 && n[2] === 0) { degenerate++; continue }
    const k = [a, b, c].sort((p, q) => p - q).join(',')
    if (seen.has(k)) { duplicate++; continue }
    seen.add(k)
    tri.push([a, b, c])
  }
  const nt = tri.length
  const NN = nodes.length
  const ekey = (a: number, b: number): number => (a < b ? a * NN + b : b * NN + a)
  const elo = (e: number): number => Math.floor(e / NN)
  const ehi = (e: number): number => e % NN

  // ---- edge use ----
  const edgeTris = new Map<number, number[]>()
  for (let t = 0; t < nt; t++) {
    const [a, b, c] = tri[t]
    for (const [u, v] of [[a, b], [b, c], [c, a]]) {
      const e = ekey(u, v)
      const l = edgeTris.get(e)
      if (l) l.push(t)
      else edgeTris.set(e, [t])
    }
  }
  let free = 0
  let nonmanifold = 0
  for (const ts of edgeTris.values()) {
    if (ts.length === 1) free++
    else if (ts.length > 2) nonmanifold++
  }
  const direction = (t: number, e: number): number => {
    const [a, b, c] = tri[t]
    const lo = elo(e), hi = ehi(e)
    for (const [u, v] of [[a, b], [b, c], [c, a]]) {
      if (u === lo && v === hi) return 1
      if (u === hi && v === lo) return -1
    }
    return 0
  }
  const triEdges = (t: number): number[] => {
    const [a, b, c] = tri[t]
    return [ekey(a, b), ekey(b, c), ekey(c, a)]
  }

  // ---- connected components (across any shared edge) and consistent orientation (across manifold edges) ----
  const comp = new Int32Array(nt).fill(-1)
  const flip = new Uint8Array(nt)
  const components: number[][] = []
  const compOrientable: boolean[] = []
  for (let s = 0; s < nt; s++) {
    if (comp[s] >= 0) continue
    const cid = components.length
    comp[s] = cid
    const members = [s]
    let orientable = true
    const stack = [s]
    while (stack.length) {
      const t = stack.pop()!
      for (const e of triEdges(t)) {
        const ts = edgeTris.get(e)!
        for (const u of ts) {
          if (u === t) continue
          if (ts.length === 2) {
            const want = (flip[t] === 1) !== (direction(t, e) === direction(u, e))
            if (comp[u] >= 0) {
              if ((flip[u] === 1) !== want) orientable = false
              continue
            }
            flip[u] = want ? 1 : 0
          } else if (comp[u] >= 0) continue
          comp[u] = cid
          members.push(u)
          stack.push(u)
        }
      }
    }
    members.sort((p, q) => p - q)
    components.push(members)
    compOrientable.push(orientable)
  }
  for (let t = 0; t < nt; t++) if (flip[t]) { const [a, b, c] = tri[t]; tri[t] = [a, c, b] }

  const compClosed: boolean[] = []
  const compVolume: number[] = []
  components.forEach((members, cid) => {
    const closed = compOrientable[cid] && members.every((t) => triEdges(t).every((e) => edgeTris.get(e)!.length === 2))
    let vol = 0.0
    if (closed) {
      for (const t of members) {
        const p0 = nodes[tri[t][0]], p1 = nodes[tri[t][1]], p2 = nodes[tri[t][2]]
        vol += dot(p0, cross(p1, p2)) / 6.0
      }
      if (vol < 0) {
        vol = -vol
        for (const t of members) { const [a, b, c] = tri[t]; tri[t] = [a, c, b] }
      }
    }
    compClosed.push(closed)
    compVolume.push(vol)
  })

  // ---- unit normals ----
  const normal: V3[] = []
  for (let t = 0; t < nt; t++) {
    const p0 = nodes[tri[t][0]], p1 = nodes[tri[t][1]], p2 = nodes[tri[t][2]]
    const n = cross(sub(p1, p0), sub(p2, p0))
    const ln = Math.sqrt(dot(n, n))
    normal.push([n[0] / ln, n[1] / ln, n[2] / ln])
  }
  const feature = (e: number): boolean => {
    const ts = edgeTris.get(e)!
    if (ts.length !== 2) return true
    return dot(normal[ts[0]], normal[ts[1]]) < COS_FEATURE
  }

  // ---- faces: flood fill across smooth edges, then split until every face is a disc with a bounded normal cone ----
  const flood = (members: number[], blocked: (e: number) => boolean): number[][] => {
    const inside = new Set(members)
    const done = new Set<number>()
    const out: number[][] = []
    for (const s of members) {
      if (done.has(s)) continue
      done.add(s)
      const region = [s]
      const stack = [s]
      while (stack.length) {
        const t = stack.pop()!
        for (const e of triEdges(t)) {
          if (blocked(e)) continue
          for (const u of edgeTris.get(e)!) {
            if (inside.has(u) && !done.has(u)) {
              done.add(u)
              region.push(u)
              stack.push(u)
            }
          }
        }
      }
      region.sort((p, q) => p - q)
      out.push(region)
    }
    return out
  }
  const isPatch = (region: number[]): boolean => {
    const vs = new Set<number>()
    const es = new Set<number>()
    let mean: V3 = [0, 0, 0]
    for (const t of region) {
      for (const v of tri[t]) vs.add(v)
      for (const e of triEdges(t)) es.add(e)
      const n = normal[t]
      mean = [mean[0] + n[0], mean[1] + n[1], mean[2] + n[2]]
    }
    if (vs.size - es.size + region.length !== 1) return false
    const lm = Math.sqrt(dot(mean, mean))
    if (lm === 0) return false
    mean = [mean[0] / lm, mean[1] / lm, mean[2] / lm]
    return region.every((t) => dot(normal[t], mean) >= COS_NORMAL_CONE)
  }
  const split = (region: number[], depth: number): number[][] => {
    if (depth >= MAX_SPLIT_DEPTH || region.length < 2 || isPatch(region)) return [region]
    const lo = [Infinity, Infinity, Infinity]
    const hi = [-Infinity, -Infinity, -Infinity]
    for (const t of region) {
      for (const v of tri[t]) {
        const p = nodes[v]
        for (let k = 0; k < 3; k++) {
          if (p[k] < lo[k]) lo[k] = p[k]
          if (p[k] > hi[k]) hi[k] = p[k]
        }
      }
    }
    let axis = 0
    for (const k of [1, 2]) if (hi[k] - lo[k] > hi[axis] - lo[axis]) axis = k
    const mid = (lo[axis] + hi[axis]) / 2.0
    const side = new Map<number, boolean>()
    let any = false
    let all = true
    for (const t of region) {
      const [a, b, c] = tri[t]
      const s = (nodes[a][axis] + nodes[b][axis] + nodes[c][axis]) / 3.0 < mid
      side.set(t, s)
      any = any || s
      all = all && s
    }
    if (all || !any) return [region]
    const blocked = (e: number): boolean => {
      if (feature(e)) return true
      const ts = edgeTris.get(e)!
      return side.get(ts[0]) !== side.get(ts[1])
    }
    const out: number[][] = []
    for (const part of flood(region, blocked)) out.push(...split(part, depth + 1))
    return out
  }
  const regions: number[][] = []
  for (const members of components) for (const r of flood(members, feature)) regions.push(...split(r, 0))
  regions.sort((p, q) => p[0] - q[0])
  const faceOf = new Int32Array(nt)
  regions.forEach((r, i) => { for (const t of r) faceOf[t] = i + 1 })

  // ---- curves and points ----
  const fedges: number[] = []
  const ekeyFaces = new Map<number, number[]>()
  for (const e of [...edgeTris.keys()].sort((p, q) => p - q)) {
    const ts = edgeTris.get(e)!
    const fs = [...new Set(ts.map((t) => faceOf[t]))].sort((p, q) => p - q)
    if (ts.length !== 2 || fs.length > 1) {
      fedges.push(e)
      ekeyFaces.set(e, fs)
    }
  }
  const incident = new Map<number, number[]>()
  for (const e of fedges) {
    for (const v of [elo(e), ehi(e)]) {
      const l = incident.get(v)
      if (l) l.push(e)
      else incident.set(v, [e])
    }
  }
  const corner = new Set<number>()
  for (const [v, es] of incident) {
    if (es.length !== 2 || ekeyFaces.get(es[0])!.join(',') !== ekeyFaces.get(es[1])!.join(',')) corner.add(v)
  }
  const other = (e: number, v: number): number => (elo(e) === v ? ehi(e) : elo(e))
  const ordered = (v: number): number[] => [...incident.get(v)!].sort((p, q) => other(p, v) - other(q, v))
  const visited = new Set<number>()
  const chains: number[][] = []
  const walk = (start: number, e0: number): void => {
    const chain = [start]
    let cur = start
    let e = e0
    for (;;) {
      visited.add(e)
      const nxt = other(e, cur)
      chain.push(nxt)
      if (corner.has(nxt)) break
      const nexts = ordered(nxt).filter((f) => !visited.has(f))
      if (!nexts.length) break
      e = nexts[0]
      cur = nxt
    }
    chains.push(chain)
  }
  for (const v of [...corner].sort((p, q) => p - q)) for (const e of ordered(v)) if (!visited.has(e)) walk(v, e)
  for (const e of fedges) {
    if (!visited.has(e)) { // a closed loop without corners: its smaller node becomes one
      corner.add(elo(e))
      walk(elo(e), e)
    }
  }
  const points = [...corner].sort((p, q) => p - q)
  const curves: ShellCurve[] = []
  const curveLength = new Map<number, number>()
  chains.forEach((ch, i) => {
    let length = 0.0
    for (let k = 0; k < ch.length - 1; k++) {
      const d = sub(nodes[ch[k + 1]], nodes[ch[k]])
      length += Math.sqrt(dot(d, d))
    }
    curves.push({ tag: i + 1, nodes: ch, faces: [...ekeyFaces.get(ekey(ch[0], ch[1]))!] })
    curveLength.set(i + 1, length)
  })

  const faces: ShellFace[] = regions.map((r, i) => {
    const tag = i + 1
    let area = 0.0
    const cs = [0.0, 0.0, 0.0]
    for (const t of r) {
      const p0 = nodes[tri[t][0]], p1 = nodes[tri[t][1]], p2 = nodes[tri[t][2]]
      const n = cross(sub(p1, p0), sub(p2, p0))
      const a = Math.sqrt(dot(n, n)) / 2.0
      area += a
      for (let k = 0; k < 3; k++) cs[k] += (a * (p0[k] + p1[k] + p2[k])) / 3.0
    }
    return { tag, tris: [], curves: curves.filter((c) => c.faces.includes(tag)).map((c) => c.tag), area,
      centroid: cs.map((v) => (area > 0 ? v / area : 0.0)) }
  })

  // ---- bodies: closed components; one inside another's bounding box is a cavity of it ----
  const bboxOf = (members: number[]): number[] => {
    const b = [Infinity, Infinity, Infinity, -Infinity, -Infinity, -Infinity]
    for (const t of members) {
      for (const v of tri[t]) {
        const p = nodes[v]
        for (let k = 0; k < 3; k++) {
          b[k] = Math.min(b[k], p[k])
          b[k + 3] = Math.max(b[k + 3], p[k])
        }
      }
    }
    return b
  }
  const closedIds = components.map((_, c) => c).filter((c) => compClosed[c])
    .sort((p, q) => (compVolume[q] - compVolume[p]) || (components[p][0] - components[q][0]))
  const boxes = new Map(closedIds.map((c) => [c, bboxOf(components[c])]))
  const outers: number[] = []
  const holes = new Map<number, number[]>()
  for (const c of closedIds) {
    let host: number | null = null
    for (let i = outers.length - 1; i >= 0; i--) { // smallest containing outer shell first
      const o = outers[i]
      const bo = boxes.get(o)!, bc = boxes.get(c)!
      if ([0, 1, 2].every((k) => bo[k] < bc[k] && bc[k + 3] < bo[k + 3])) { host = o; break }
    }
    if (host === null) {
      outers.push(c)
      holes.set(c, [])
    } else {
      holes.get(host)!.push(c)
      for (const t of components[c]) { const [a, b, cc] = tri[t]; tri[t] = [a, cc, b] } // cavity triangles point out of the solid
    }
  }
  for (const f of faces) f.tris = regions[f.tag - 1].flatMap((t) => tri[t])

  const bodies: ShellBody[] = []
  for (const o of [...outers].sort((p, q) => components[p][0] - components[q][0])) {
    const shells = [o, ...holes.get(o)!]
    const members = shells.flatMap((c) => components[c])
    const props = massProperties(members.flatMap((t) => tri[t].map((v) => nodes[v])))
    const fs = [...new Set(members.map((t) => faceOf[t]))].sort((p, q) => p - q)
    bodies.push({ tag: bodies.length + 1, faces: fs,
      shells: shells.map((c) => [...new Set(components[c].map((t) => faceOf[t]))].sort((p, q) => p - q)), ...props })
  }

  const closed = nt > 0 && free === 0 && nonmanifold === 0 && compOrientable.every((o) => o)
  const stats: ShellStats = { triangles: nt, nodes: nodes.length, free_edges: free, nonmanifold_edges: nonmanifold,
    degenerate_triangles: degenerate, duplicate_triangles: duplicate, non_orientable: compOrientable.filter((o) => !o).length,
    shells: components.length, closed_shells: compClosed.filter((c) => c).length }
  return { nodes, points, curves, faces, bodies, curve_length: curveLength, stats, closed }
}

/** Volume, area, centroid and inertia (about the centroid, unit density, OCC sign convention: off-diagonal terms are
 * -integral(x y)) of a closed, outward-oriented triangle shell given as consecutive vertex triples. */
export function massProperties(pts: number[][]): MassProps {
  if (!pts.length) return { volume: 0, area: 0, centroid: [0, 0, 0], inertia: [] }
  const lo = [Infinity, Infinity, Infinity]
  const hi = [-Infinity, -Infinity, -Infinity]
  for (const p of pts) {
    for (let k = 0; k < 3; k++) {
      if (p[k] < lo[k]) lo[k] = p[k]
      if (p[k] > hi[k]) hi[k] = p[k]
    }
  }
  const r0 = [0, 1, 2].map((k) => (lo[k] + hi[k]) / 2.0) // reference point near the shell, for round-off
  let vol = 0.0
  let area = 0.0
  const m1 = [0.0, 0.0, 0.0]
  const cov = new Array<number>(9).fill(0.0)
  for (let i = 0; i + 2 < pts.length; i += 3) {
    const a = sub(pts[i], r0), b = sub(pts[i + 1], r0), c = sub(pts[i + 2], r0)
    const n = cross(sub(b, a), sub(c, a))
    area += Math.sqrt(dot(n, n)) / 2.0
    const v = dot(a, cross(b, c)) / 6.0
    vol += v
    const s = [a[0] + b[0] + c[0], a[1] + b[1] + c[1], a[2] + b[2] + c[2]]
    for (let k = 0; k < 3; k++) m1[k] += (v * s[k]) / 4.0
    for (let r = 0; r < 3; r++) {
      for (let q = 0; q < 3; q++) cov[3 * r + q] += (v / 20.0) * (a[r] * a[q] + b[r] * b[q] + c[r] * c[q] + s[r] * s[q])
    }
  }
  if (vol === 0) return { volume: 0, area, centroid: r0, inertia: [] }
  const g = m1.map((x) => x / vol)
  const cc: number[] = []
  for (let r = 0; r < 3; r++) for (let q = 0; q < 3; q++) cc.push(cov[3 * r + q] - vol * g[r] * g[q])
  const tr = cc[0] + cc[4] + cc[8]
  const inertia: number[] = []
  for (let r = 0; r < 3; r++) for (let q = 0; q < 3; q++) inertia.push((r === q ? tr : 0.0) - cc[3 * r + q])
  return { volume: vol, area, centroid: g.map((x, k) => x + r0[k]), inertia }
}

/** The "not closed" warning for a shell that cannot bound a volume, or null when it is closed. */
export function closureWarning(stats: ShellStats): string | null {
  const parts: string[] = []
  if (stats.free_edges) parts.push(`${stats.free_edges} free edge${stats.free_edges !== 1 ? 's' : ''} (holes)`)
  if (stats.nonmanifold_edges) parts.push(`${stats.nonmanifold_edges} non-manifold edge${stats.nonmanifold_edges !== 1 ? 's' : ''}`)
  if (stats.non_orientable) parts.push('inconsistently oriented triangles')
  if (stats.triangles === 0) parts.push('no valid triangles')
  if (!parts.length) return null
  return `Surface mesh is not closed (${parts.join(', ')}): no volume was created, so the part has no volume, `
    + 'mass or solid mesh. The surface can still be displayed and surface-meshed; close the holes in the source to '
    + 'get a solid.'
}
