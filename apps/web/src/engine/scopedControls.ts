/** Controls scoped by a named selection (twin of services/mesher/mesh0_mesher/worker/scoped_controls.py). Every job
 * resolves them here, so any API client gets the same result as the web UI. Pure, runs in Node tests. */
import type { EntityRef, MeshSettings } from '../lib/types.ts'

/** Dimension a control accepts: sizing by its kind, inflation faces (or bodies for a body-scoped control). */
const SIZING_DIM = { body: 3, face: 2, edge: 1, vertex: 0 } as const

/** Every sizing or inflation control scoped by a named selection gets that set's current entities of the dimension
 * it accepts. A control whose set was deleted keeps its last entities and is unlinked. Nothing scoped: the same
 * object comes back. */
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
