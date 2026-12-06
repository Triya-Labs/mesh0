/** Repeated parts of an instanced import (server, large-assembly mode): how the outline groups the copies of one
 * shape and what the inspector says about a body. Topology reports without `instancing` (the plain import path and the
 * in-browser engine) give no groups, so every body shows as before. */
import type { BodyInfo, EntityRef, GeometryTopology, InstancingSettings, MeshSettings, MeshSummary } from './types.ts'

export interface InstanceGroup {
  /** tag of the body whose shape the others repeat */
  prototype: number
  /** name of the part as the CAD file gives it */
  name: string
  /** the bodies with this shape, in file order (the prototype first) */
  bodies: BodyInfo[]
}

export type OutlineItem = { kind: 'body'; body: BodyInfo } | { kind: 'group'; group: InstanceGroup }

/** The shape families of the report that have two or more bodies in it, by prototype tag. */
export function instanceGroups(topology: Pick<GeometryTopology, 'bodies' | 'instancing'>): Map<number, InstanceGroup> {
  const groups = new Map<number, InstanceGroup>()
  const inst = topology.instancing
  if (!inst?.enabled || !inst.families?.length) return groups
  const names = new Map(inst.families.map((f) => [f.prototype, f.name]))
  for (const b of topology.bodies) {
    if (b.prototype == null || !names.has(b.prototype)) continue
    let g = groups.get(b.prototype)
    if (!g) groups.set(b.prototype, (g = { prototype: b.prototype, name: names.get(b.prototype)!, bodies: [] }))
    g.bodies.push(b)
  }
  // a family the report lists but whose copies are not all there (bodies split or removed later) still groups what is left
  for (const [p, g] of groups) if (g.bodies.length < 2) groups.delete(p)
  return groups
}

/** The outline rows of the bodies: in file order, with the copies of one shape gathered under a group row that stands
 * where the first of them stood. */
export function outlineItems(topology: Pick<GeometryTopology, 'bodies' | 'instancing'>): OutlineItem[] {
  const groups = instanceGroups(topology)
  if (!groups.size) return topology.bodies.map((body) => ({ kind: 'body', body }))
  const items: OutlineItem[] = []
  const placed = new Set<number>()
  for (const body of topology.bodies) {
    const g = body.prototype != null ? groups.get(body.prototype) : undefined
    if (!g) items.push({ kind: 'body', body })
    else if (!placed.has(g.prototype)) { placed.add(g.prototype); items.push({ kind: 'group', group: g }) }
  }
  return items
}

/** "M3_8mm × 24" */
export function groupLabel(g: InstanceGroup): string {
  return `${g.name} × ${g.bodies.length}`
}

const FOUND: Record<string, string> = {
  prototype: 'first body with this shape',
  file: 'the file places the same part again',
  geometric: 'separate solid in the file, proven to be the same shape',
}

/** What the inspector shows for a body of an instanced import; null for a body that is the only one of its shape
 * (or when the import was not instanced). */
export function instanceOf(topology: Pick<GeometryTopology, 'bodies' | 'instancing'>, tag: number): { group: InstanceGroup; index: number; prototypeName: string; found: string } | null {
  const b = topology.bodies.find((x) => x.tag === tag)
  if (!b || b.prototype == null) return null
  const group = instanceGroups(topology).get(b.prototype)
  if (!group) return null
  const proto = group.bodies.find((x) => x.tag === group.prototype)
  return { group, index: group.bodies.indexOf(b), prototypeName: proto?.name ?? group.name, found: FOUND[b.instance ?? ''] ?? '' }
}

/* ---- instanced meshing (server): the bodies of one shape share a mesh ---- */

export const DEFAULT_INSTANCING: InstancingSettings = { mode: 'auto', unique: [] }

export const instancingOf = (settings: Pick<MeshSettings, 'instancing'>): InstancingSettings => settings.instancing ?? DEFAULT_INSTANCING

/** Is this body taken out of the sharing ("made unique")? */
export function isUnique(settings: Pick<MeshSettings, 'instancing'>, tag: number): boolean {
  return instancingOf(settings).unique.some((e) => e.dim === 3 && e.tag === tag)
}

/** The instancing settings with the body made unique (ref given) or put back with the others (ref null). */
export function withUnique(settings: Pick<MeshSettings, 'instancing'>, tag: number, ref: EntityRef | null): InstancingSettings {
  const cur = instancingOf(settings)
  const rest = cur.unique.filter((e) => !(e.dim === 3 && e.tag === tag))
  return { ...cur, unique: ref ? [...rest, ref].sort((a, b) => a.tag - b.tag) : rest }
}

/** How the mesher will treat a body of a repeated part, in the inspector's words. */
export function meshSharing(settings: Pick<MeshSettings, 'instancing'>, group: InstanceGroup, tag: number): { shared: boolean; text: string; hint: string } {
  const inst = instancingOf(settings)
  if (inst.mode === 'off') return { shared: false, text: 'own mesh (instanced meshing is off)', hint: 'Every body is meshed on its own. Switch instanced meshing on in the global mesh settings to mesh each repeated part once.' }
  if (isUnique(settings, tag)) return { shared: false, text: 'own mesh (made unique)', hint: 'This body is meshed on its own and only controls set on it apply to it.' }
  const sharing = group.bodies.filter((b) => !isUnique(settings, b.tag)).length
  if (sharing < 2) return { shared: false, text: 'own mesh (the others are unique)', hint: 'Every other body of this shape was made unique.' }
  return {
    shared: true,
    text: `shared by ${sharing} bodies`,
    hint: 'The part is meshed once and the mesh is copied onto every body of this shape (moved, not re-meshed). A size or inflation control set on one of them applies to all. Bodies inside a region of influence, or with prism layers, are still meshed one by one.',
  }
}

/** "313 of 1,607 bodies meshed, 1,294 carry a copy" for a mesh made with instancing; null otherwise. */
export function meshInstancingLine(m: Pick<MeshSummary, 'instancing'>, fmt: (n: number) => string = String): { value: string; sub: string } | null {
  const i = m.instancing
  if (!i?.enabled || !i.copied_bodies) return null
  const own = i.detached?.length ?? 0
  return {
    value: `${fmt(i.meshed_bodies ?? 0)} of ${fmt(i.bodies ?? 0)} bodies meshed`,
    sub: `${fmt(i.copied_bodies)} carry a copy${own ? ` · ${fmt(own)} on their own` : ''}`,
  }
}
