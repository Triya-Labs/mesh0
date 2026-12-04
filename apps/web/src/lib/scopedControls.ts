/** Saved selections as scopes, totals per set, and the bodies behind a selection (pure, runs in Node tests). */
import type { EntityRef, GeometryTopology } from './types.ts'

/** Resolution now lives in the engines (engine/scopedControls.ts); the store still uses it to show a scoped control's
 * current entities. */
export { resolveScopedControls } from '../engine/scopedControls.ts'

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
