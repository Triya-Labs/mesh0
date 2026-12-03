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

/** Area two faces have in common (a 2D boolean whose inputs are kept and whose result is removed again). */
function commonArea(gmsh: Gmsh, fa: number, fb: number): number {
  const occ = gmsh.model.occ
  let out: DimTag[]
  try {
    out = pairs(occ.intersect([2, fa], [2, fb], -1, false, false).outDimTags)
  } catch {
    return 0
  }
  let area = 0
  for (const [d, t] of out) if (d === 2) area += mass(gmsh, 2, t)
  if (out.length) occ.remove(flatten(out), true)
  return area
}

/** Body pairs of different parts whose faces touch over an area, with a < b, sorted. Faces that only meet along an
 * edge or at a point are not ties. */
export function findTies(gmsh: Gmsh, parts: GroupPart[], touch: number, diag: number): Tie[] {
  const groupOf = new Map<number, string>()
  for (const p of parts) for (const v of p.volumes) groupOf.set(v, p.name)
  const vols = [...groupOf.keys()].sort((a, b) => a - b)
  const boxes = new Map(vols.map((v) => [v, bbox(gmsh, 3, v)]))
  const fboxes = new Map<number, number[]>()
  const faces = new Map<number, number[]>()
  const minArea = 1e-10 * diag * diag
  const ties: Tie[] = []
  vols.forEach((a, i) => {
    for (const b of vols.slice(i + 1)) {
      if (groupOf.get(a) === groupOf.get(b) || bboxGap(boxes.get(a)!, boxes.get(b)!) > touch) continue
      for (const v of [a, b]) {
        if (faces.has(v)) continue
        faces.set(v, facesOf(gmsh, v))
        for (const f of faces.get(v)!) if (!fboxes.has(f)) fboxes.set(f, bbox(gmsh, 2, f))
      }
      const fa = new Set<number>(), fb = new Set<number>()
      let area = 0
      for (const x of faces.get(a)!) {
        for (const y of faces.get(b)!) {
          if (bboxGap(fboxes.get(x)!, fboxes.get(y)!) > touch) continue
          try {
            if (gmsh.model.occ.getDistance(2, x, 2, y).distance > touch) continue
          } catch { continue }
          const common = commonArea(gmsh, x, y)
          if (common > minArea) { fa.add(x); fb.add(y); area += common }
        }
      }
      if (fa.size) {
        ties.push({ a, b, faces_a: [...fa].sort((p, q) => p - q), faces_b: [...fb].sort((p, q) => p - q), area, group_a: groupOf.get(a)!, group_b: groupOf.get(b)! })
      }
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
