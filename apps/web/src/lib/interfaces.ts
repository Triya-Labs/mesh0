/** Helpers for the interfaces / gaps of the topology report (components/workspace/Interfaces.tsx, Dock.tsx). */
import { useWorkspace } from '../store/workspace'
import type { EntityRef, Gap, GeometryTopology, Interface } from './types'

/** Topologies stored before interface detection existed have no interfaces / gaps. */
export const interfacesOf = (t: GeometryTopology | null): Interface[] => t?.interfaces ?? []
export const gapsOf = (t: GeometryTopology | null): Gap[] => t?.gaps ?? []

function unionBbox(boxes: (number[] | undefined)[]): number[] | null {
  const bs = boxes.filter((b): b is number[] => !!b)
  if (!bs.length) return null
  return [0, 1, 2, 3, 4, 5].map((k) => (k < 3 ? Math.min(...bs.map((b) => b[k])) : Math.max(...bs.map((b) => b[k]))))
}

export const bodyName = (t: GeometryTopology, tag: number) => t.bodies.find((b) => b.tag === tag)?.name ?? `Body ${tag}`

/** The entities that show an interface: its faces, or both bodies when it has none (touching, not fragmented). */
export function interfaceEntities(i: Interface): EntityRef[] {
  return i.face_tags.length ? i.face_tags.map((tag) => ({ dim: 2, tag })) : [{ dim: 3, tag: i.body_a }, { dim: 3, tag: i.body_b }]
}

/** Select entities and zoom to them. */
export function locate(t: GeometryTopology, ents: EntityRef[]): void {
  const { setSelectionMode, setSelected, focus, inspect } = useWorkspace.getState()
  setSelectionMode(ents[0]?.dim === 3 ? 'body' : 'face')
  setSelected(ents)
  if (ents.length) inspect({ kind: 'entity', ref: ents[ents.length - 1] }) // shows the selection, with Measure for two entities
  const bb = unionBbox(ents.map((e) => (e.dim === 2 ? t.faces.find((f) => f.tag === e.tag)?.bbox : t.bodies.find((b) => b.tag === e.tag)?.bbox)))
  if (bb) focus(bb)
}

export function makeNamedSelection(ents: EntityRef[], name: string): void {
  const { setSelected, addNamedSelection, updateNamedSelection } = useWorkspace.getState()
  setSelected(ents)
  updateNamedSelection(addNamedSelection(), { name })
}

export function interfaceLabel(t: GeometryTopology, i: Interface): string {
  return `${bodyName(t, i.body_a)} ↔ ${bodyName(t, i.body_b)}`
}
