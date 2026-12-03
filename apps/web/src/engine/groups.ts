/** Share topology per body group (twin of services/mesher/mesh0_mesher/worker/groups.py).
 *
 * By default every body is fragmented against every other one, so touching bodies share faces and the mesh is conformal
 * across them. With body groups (HealingSettings.body_groups) only the bodies of one group are fragmented together;
 * bodies in no group form one more group. Touching bodies of different groups keep their own coincident faces, are
 * meshed independently (non-conformal), and are found again here as tie pairs: the mesh job writes a *SURFACE for each
 * side and a *TIE per pair in the CalculiX deck.
 *
 * A group names its bodies by tag and fingerprint, made on the topology report of the previous import. They are looked
 * up again with the matcher of remap.ts before fragmenting, which does not change the volume or centre of touching
 * bodies. */
import type { BodyGroup, HealingSettings } from '../lib/types.ts'
import { bbox, boundary, entities, flatten, mass, pairs, type DimTag, type Gmsh } from './gmsh.ts'
import { resolveBody } from './operations.ts'

export const UNGROUPED = 'Ungrouped'

export interface GroupPart { name: string; volumes: number[] }
export interface Tie { a: number; b: number; faces_a: number[]; faces_b: number[]; area: number; group_a: string; group_b: string }

/** The groups that take effect: conformal assembly on and at least one group with a body. */
export function activeGroups(healing: HealingSettings): BodyGroup[] {
  if (healing.conformal_assembly === false) return []
  return (healing.body_groups ?? []).filter((g) => g.bodies?.length)
}

/** One part per group with a body found in the current (not yet fragmented) model, then the bodies in no group. A body
 * claimed by two groups stays in the first. */
export function partition(gmsh: Gmsh, groups: BodyGroup[], scale: number, warnings: string[]): GroupPart[] {
  const vols = entities(gmsh, 3).map(([, t]) => t).sort((a, b) => a - b)
  const owner = new Map<number, number>()
  const parts: GroupPart[] = []
  for (const g of groups) {
    const ratio = scale / (g.scale || 1.0)
    const found: number[] = []
    let missing = 0
    for (const ref of g.bodies ?? []) {
      const [, tag] = resolveBody(gmsh, ref, ratio)
      if (tag === null) { missing++; continue }
      if (owner.has(tag)) {
        if (owner.get(tag) !== parts.length) warnings.push(`Body group '${g.name ?? 'Group'}': body ${tag} is already in group '${parts[owner.get(tag)!].name}'.`)
        continue
      }
      owner.set(tag, parts.length)
      found.push(tag)
    }
    if (missing) warnings.push(`Body group '${g.name ?? 'Group'}': ${missing} bod${missing === 1 ? 'y' : 'ies'} not found in this geometry.`)
    if (found.length) parts.push({ name: g.name ?? 'Group', volumes: found.sort((a, b) => a - b) })
  }
  const rest = vols.filter((t) => !owner.has(t))
  if (rest.length) parts.push({ name: UNGROUPED, volumes: rest })
  return parts
}

/** Fragment the bodies of each part together; part.volumes becomes the bodies they turned into. */
export function fragmentParts(gmsh: Gmsh, parts: GroupPart[], warnings: string[]): void {
  const occ = gmsh.model.occ
  for (const p of parts) {
    if (p.volumes.length < 2) continue
    try {
      const { outDimTagsMap } = occ.fragment([3, p.volumes[0]], flatten(p.volumes.slice(1).map((t): DimTag => [3, t])))
      occ.synchronize()
      const out = new Set<number>()
      for (const m of outDimTagsMap) for (const [d, t] of pairs(m)) if (d === 3) out.add(t)
      p.volumes = [...out].sort((a, b) => a - b)
    } catch (e) {
      warnings.push(`Could not share topology in group '${p.name}': ${e instanceof Error ? e.message : String(e)}`)
    }
  }
}

function bboxGap(a: number[], b: number[]): number {
  return Math.max(...[0, 1, 2].map((k) => Math.max(a[k] - b[k + 3], b[k] - a[k + 3])))
}

function facesOf(gmsh: Gmsh, v: number): number[] {
  return [...new Set(boundary(gmsh, [[3, v]], false, false, false).map(([, t]) => Math.abs(t)))].sort((a, b) => a - b)
}

/** Unit normal of a planar face (its natural orientation), or null for any other surface type. */
function planeNormal(gmsh: Gmsh, f: number): number[] | null {
  let n: number[]
  try {
    if (gmsh.model.getType(2, f).entityType !== 'Plane') return null
    const c = gmsh.model.occ.getCenterOfMass(2, f)
    const uv = [...gmsh.model.getParametrization(2, f, [c.x, c.y, c.z]).parametricCoord]
    n = [...gmsh.model.getNormal(f, uv).normals].slice(0, 3)
  } catch {
    return null
  }
  const norm = Math.hypot(n[0], n[1], n[2])
  return norm > 1e-300 ? n.map((v) => v / norm) : null
}

/** Two faces can touch over an area only where they are tangent: two planes must be parallel (their outward normals
 * antiparallel; the natural orientation is not the outward one, so the sign is not checked). Curved faces are always
 * tested. */
function canShareArea(na: number[] | null, nb: number[] | null): boolean {
  if (!na || !nb) return true
  return Math.abs(na[0] * nb[0] + na[1] * nb[1] + na[2] * nb[2]) >= 1 - 1e-6
}

/** Length (dim 1) or area (dim 2) two entities have in common. occ.intersect returns nothing for coplanar faces (gmsh
 * 4.15), so this fragments the pair with its inputs kept: the pieces listed under both inputs in the output map are the
 * common region. The fragment results are removed again, so the model and its tags do not change. */
function commonMeasure(gmsh: Gmsh, dim: number, a: number, b: number): number {
  if (a === b) return mass(gmsh, dim, a)
  const occ = gmsh.model.occ
  let out: DimTag[]
  let map: DimTag[][]
  try {
    const r = occ.fragment([dim, a], [dim, b], -1, false, false)
    out = pairs(r.outDimTags)
    map = [...r.outDimTagsMap].map((m) => pairs(m))
  } catch {
    return 0
  }
  const inA = new Set((map[0] ?? []).filter(([d]) => d === dim).map(([, t]) => t))
  const inB = new Set((map[1] ?? []).filter(([d]) => d === dim).map(([, t]) => t))
  let total = 0
  for (const t of inA) if (inB.has(t)) total += mass(gmsh, dim, t)
  const made = out.filter(([d, t]) => !(d === dim && (t === a || t === b)))
  if (made.length) {
    try { occ.remove(flatten(made), true) } catch { /* the model is synchronized again by the caller */ }
  }
  return total
}

/** Faces, face boxes and plane normals of the bodies looked at (the model does not change while they are used). */
class FaceCache {
  faces = new Map<number, number[]>()
  boxes = new Map<number, number[]>()
  normals = new Map<number, number[] | null>()
  gmsh: Gmsh
  constructor(gmsh: Gmsh) { this.gmsh = gmsh }
  facesOf(v: number): number[] {
    let fs = this.faces.get(v)
    if (!fs) {
      fs = facesOf(this.gmsh, v)
      this.faces.set(v, fs)
      for (const f of fs) {
        if (this.boxes.has(f)) continue
        this.boxes.set(f, bbox(this.gmsh, 2, f))
        this.normals.set(f, planeNormal(this.gmsh, f))
      }
    }
    return fs
  }
}

/** Faces of body a and of body b that touch over an area, and the common area. Shared faces (same tag) count once with
 * their full area; coincident but separate faces count their common region. */
export function contactFaces(gmsh: Gmsh, a: number, b: number, touch: number, minArea: number, cache = new FaceCache(gmsh)): { faces_a: number[]; faces_b: number[]; area: number } {
  const fa = new Set<number>(), fb = new Set<number>()
  let area = 0
  for (const x of cache.facesOf(a)) {
    for (const y of cache.facesOf(b)) {
      if (bboxGap(cache.boxes.get(x)!, cache.boxes.get(y)!) > touch || !canShareArea(cache.normals.get(x)!, cache.normals.get(y)!)) continue
      if (x !== y) {
        try {
          if (gmsh.model.occ.getDistance(2, x, 2, y).distance > touch) continue
        } catch { continue }
      }
      const common = commonMeasure(gmsh, 2, x, y)
      if (common > minArea) { fa.add(x); fb.add(y); area += common }
    }
  }
  return { faces_a: [...fa].sort((p, q) => p - q), faces_b: [...fb].sort((p, q) => p - q), area }
}

/** contactFaces for two bodies of the current (synchronized) model; the model is synchronized again afterwards. */
export function bodyContactArea(gmsh: Gmsh, a: number, b: number, touch: number, diag: number): { faces_a: number[]; faces_b: number[]; area: number } {
  const res = contactFaces(gmsh, a, b, touch, 1e-10 * diag * diag)
  gmsh.model.occ.synchronize()
  return res
}

function edgesOf(gmsh: Gmsh, v: number): number[] {
  const faces = facesOf(gmsh, v).map((f): DimTag => [2, f])
  return faces.length ? [...new Set(boundary(gmsh, faces, false, false, false).map(([, t]) => Math.abs(t)))].sort((x, y) => x - y) : []
}

/** Length along which bodies a and b touch at edges (an edge-only, non-manifold contact): the edges they share, or
 * coincident edges of both. Returns the length and the edge tags of body a. */
export function commonEdgeLength(gmsh: Gmsh, a: number, b: number, touch: number, minLength: number): { length: number; edges: number[] } {
  const ea = edgesOf(gmsh, a), eb = edgesOf(gmsh, b)
  const boxes = new Map([...new Set([...ea, ...eb])].map((e) => [e, bbox(gmsh, 1, e)]))
  let length = 0
  const tags = new Set<number>()
  for (const x of ea) {
    for (const y of eb) {
      if (bboxGap(boxes.get(x)!, boxes.get(y)!) > touch) continue
      if (x !== y) {
        try {
          if (gmsh.model.occ.getDistance(1, x, 1, y).distance > touch) continue
        } catch { continue }
      }
      const common = commonMeasure(gmsh, 1, x, y)
      if (common > minLength) { length += common; tags.add(x) }
    }
  }
  gmsh.model.occ.synchronize()
  return { length, edges: [...tags].sort((p, q) => p - q) }
}

/** Body pairs of different parts whose faces touch over an area, with a < b, sorted. Faces that only meet along an
 * edge or at a point are not ties. */
export function findTies(gmsh: Gmsh, parts: GroupPart[], touch: number, diag: number): Tie[] {
  const groupOf = new Map<number, string>()
  for (const p of parts) for (const v of p.volumes) groupOf.set(v, p.name)
  const vols = [...groupOf.keys()].sort((a, b) => a - b)
  const boxes = new Map(vols.map((v) => [v, bbox(gmsh, 3, v)]))
  const cache = new FaceCache(gmsh)
  const minArea = 1e-10 * diag * diag
  const ties: Tie[] = []
  vols.forEach((a, i) => {
    for (const b of vols.slice(i + 1)) {
      if (groupOf.get(a) === groupOf.get(b) || bboxGap(boxes.get(a)!, boxes.get(b)!) > touch) continue
      const c = contactFaces(gmsh, a, b, touch, minArea, cache)
      if (c.faces_a.length) ties.push({ a, b, faces_a: c.faces_a, faces_b: c.faces_b, area: c.area, group_a: groupOf.get(a)!, group_b: groupOf.get(b)! })
    }
  })
  gmsh.model.occ.synchronize()
  return ties
}

/** Fragment per group and find the tie pairs between groups. */
export function applyGroups(gmsh: Gmsh, groups: BodyGroup[], scale: number, touch: number, diag: number, warnings: string[], log: (t: string) => void): { groups: GroupPart[]; ties: Tie[] } {
  const parts = partition(gmsh, groups, scale, warnings)
  fragmentParts(gmsh, parts, warnings)
  const ties = findTies(gmsh, parts, touch, diag)
  log(`Shared topology in ${parts.length} group(s); ${ties.length} tied interface(s) between groups`)
  return { groups: parts, ties }
}
