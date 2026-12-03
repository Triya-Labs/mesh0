/** Saved selections as scopes, totals per set, and the bodies behind a selection (pure, runs in Node tests). */
import type { EntityRef, GeometryTopology, MeshSettings } from './types.ts'

/** Dimension a control accepts: sizing by its kind, inflation faces (or bodies for a body-scoped control). */
const SIZING_DIM = { body: 3, face: 2, edge: 1, vertex: 0 } as const

/** The settings a job is sent with: every sizing or inflation control scoped by a named selection gets that set's
 * current entities of the dimension it accepts. A control whose set was deleted keeps its last entities and goes
 * back to picked entities. */
export function resolveScopedControls(s: MeshSettings): MeshSettings {
  const sets = new Map(s.named_selections.map((n) => [n.id, n]))
  const pick = (id: string | null | undefined, dim: number, fallback: EntityRef[]) => {
    const n = id ? sets.get(id) : undefined
    return n ? n.entities.filter((e) => e.dim === dim) : fallback
  }
  if (!s.sizing_controls.some((c) => c.named_selection) && !s.inflation_controls.some((c) => c.named_selection)) return s
  return {
    ...s,
    sizing_controls: s.sizing_controls.map((c) => (c.named_selection ? { ...c, entities: pick(c.named_selection, SIZING_DIM[c.kind], c.entities), named_selection: sets.has(c.named_selection) ? c.named_selection : null } : c)),
    inflation_controls: s.inflation_controls.map((c) => (c.named_selection ? { ...c, entities: pick(c.named_selection, c.scope === 'body' ? 3 : 2, c.entities), named_selection: sets.has(c.named_selection) ? c.named_selection : null } : c)),
  }
}

export interface SelectionTotals { area: number; length: number; volume: number; faces: number; edges: number; vertices: number; bodies: number }

/** Total face area, edge length and body volume of a set of entities (entities missing from the topology count 0). */
export function selectionTotals(topology: GeometryTopology, entities: EntityRef[]): SelectionTotals {
  const face = new Map(topology.faces.map((f) => [f.tag, f.area]))
  const edge = new Map(topology.edges.map((e) => [e.tag, e.length]))
  const body = new Map(topology.bodies.map((b) => [b.tag, b.volume]))
  const t: SelectionTotals = { area: 0, length: 0, volume: 0, faces: 0, edges: 0, vertices: 0, bodies: 0 }
  for (const e of entities) {
    if (e.dim === 2) { t.faces++; t.area += face.get(e.tag) ?? 0 }
    else if (e.dim === 1) { t.edges++; t.length += edge.get(e.tag) ?? 0 }
    else if (e.dim === 3) { t.bodies++; t.volume += body.get(e.tag) ?? 0 }
    else t.vertices++
  }
  return t
}

/** Bodies that own the given entities (bodies themselves, faces' bodies, and the bodies of edges' and vertices' faces). */
export function bodiesOf(topology: GeometryTopology, entities: EntityRef[]): number[] {
  const faceBodies = new Map(topology.faces.map((f) => [f.tag, f.body_tags]))
  const edgeFaces = new Map(topology.edges.map((e) => [e.tag, e.face_tags]))
  const vertEdges = new Map(topology.vertices.map((v) => [v.tag, v.edge_tags]))
  const out = new Set<number>()
  const ofFaces = (fs: number[]) => fs.forEach((f) => (faceBodies.get(f) ?? []).forEach((b) => out.add(b)))
  const ofEdges = (es: number[]) => es.forEach((e) => ofFaces(edgeFaces.get(e) ?? []))
  for (const e of entities) {
    if (e.dim === 3) out.add(e.tag)
    else if (e.dim === 2) ofFaces([e.tag])
    else if (e.dim === 1) ofEdges([e.tag])
    else ofEdges(vertEdges.get(e.tag) ?? [])
  }
  return [...out].sort((a, b) => a - b)
}
