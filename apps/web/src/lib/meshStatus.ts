/** When is a generated mesh out of date, and why. Pure functions, shared by the outline, the inspector and the Generate card. */
import { REPAIR_DEFAULTS } from './repair.ts'
import type { EntityRef, Job, MeshSettings, MeshSummary } from './types.ts'
import { geometryOperations, operationMeshKey } from './virtualTopology.ts'
import { bodyMethods } from './hexMesh.ts'
import { recordedCutsKey } from './sweep.ts'
import { connectionsKey } from './connections.ts'
import { shellBodies } from './shell.ts'

export interface MeshStaleness {
  outOfDate: boolean
  /** plain-language reasons, one per changed area (empty when up to date) */
  reasons: string[]
  geometryChanged: boolean
  settingsChanged: boolean
}

/** JSON with object keys sorted, so two settings saved in a different key order compare equal. */
function stable(v: unknown): string {
  if (Array.isArray(v)) return `[${v.map(stable).join(',')}]`
  if (v && typeof v === 'object') return `{${Object.keys(v).filter((k) => (v as Record<string, unknown>)[k] !== undefined).sort().map((k) => `${JSON.stringify(k)}:${stable((v as Record<string, unknown>)[k])}`).join(',')}}`
  return JSON.stringify(v ?? null)
}

const refs = (l: EntityRef[] | undefined) => (l ?? []).map((e) => `${e.dim}:${e.tag}`).sort()

/**
 * The parts of the settings that change the mesh or its exported files, with display-only fields left out:
 * control ids and names, named-selection colours, outdated / unresolved flags, fingerprints, thread count
 * and disabled controls (they do not take part in meshing).
 * Healing and geometry operations are covered by the geometry hash, so they are compared only when
 * the mesh predates the hash.
 */
function meshingKey(s: MeshSettings, withGeometry: boolean) {
  const g: Record<string, unknown> = { ...s.global_settings }
  delete g.threads
  // settings and meshes saved before the repair stage (or before a contract field existed) mean the defaults
  g.repair = s.global_settings.repair ?? 'auto'
  g.shell_formulation = s.global_settings.shell_formulation ?? 'default'     // settings from before Wave D mean the default
  g.repair_contract = { ...REPAIR_DEFAULTS, ...(s.global_settings.repair_contract ?? {}) }
  const sorted = <T>(l: T[]) => l.map(stable).sort()
  return {
    global: g,
    sizing: sorted(s.sizing_controls.filter((c) => c.enabled).map((c) => [c.kind, refs(c.entities), c.element_size, c.growth_rate, c.influence_distance, c.num_divisions])),
    inflation: sorted(s.inflation_controls.filter((c) => c.enabled).map((c) => [c.scope, refs(c.entities), c.first_layer_thickness, c.growth_rate, c.num_layers, c.method])),
    regions: sorted(s.refinement_regions.filter((c) => c.enabled).map((c) => [c.shape, c.center, c.radius, c.size, c.element_size, c.transition_thickness])),
    // names are written to the .inp as sets, so they count
    selections: sorted(s.named_selections.map((c) => [c.name, refs(c.entities)])),
    virtual: sorted(s.virtual_topology.map((v) => [v.dim, [...v.tags].sort((a, b) => a - b)])),
    bodies: [...s.bodies].sort((a, b) => a - b),
    // settings saved before instanced meshing have no entry: that is the default (shared, nothing made unique)
    instancing: [s.instancing?.mode ?? 'auto', (s.instancing?.unique ?? []).map((e) => e.tag).sort((a, b) => a - b)],
    // settings saved before PR-B5 have no entry: every body follows the element shape
    hex_methods: bodyMethods(s),
    // settings saved before Wave D have no entry: every body is a solid
    shell_bodies: shellBodies(s),
    // settings saved before PR-B4 have no entry: hex jobs search the cuts themselves
    partitions: sorted(recordedCutsKey(s)),
    // settings saved before PR-D6 have no entry: nothing idealised, interfaces as imported
    connections: connectionsKey(s),
    body_names: sorted((s.body_names ?? []).filter((b) => !b.outdated).map((b) => [b.entity.tag, b.name])),
    geometry: withGeometry ? { healing: s.healing, operations: sorted(geometryOperations(s).filter((o) => o.enabled).map(operationMeshKey)) } : null,
  }
}

const AREAS: [keyof ReturnType<typeof meshingKey>, string][] = [
  ['global', 'Global mesh settings changed'],
  ['sizing', 'Sizing controls changed'],
  ['inflation', 'Inflation controls changed'],
  ['regions', 'Regions of influence changed'],
  ['selections', 'Named selections changed'],
  ['virtual', 'Virtual topology changed'],
  ['bodies', 'Meshed bodies changed'],
  ['instancing', 'Instanced meshing changed (bodies made unique, or switched on / off)'],
  ['hex_methods', 'The mesh method of single bodies changed'],
  ['shell_bodies', 'The bodies meshed as shells changed'],
  ['partitions', 'The recorded cuts into blocks changed'],
  ['connections', 'Connections changed (idealised fasteners, preloads or interfaces)'],
  ['body_names', 'Body names changed'],
  ['geometry', 'Healing or geometry operations changed'],
]

/**
 * A mesh is out of date when the project's current geometry hash differs from the one it was made from,
 * or when the settings it was made with differ from the current ones (ignoring display-only fields).
 */
export function meshStaleness(mesh: Pick<MeshSummary, 'settings' | 'geometry_hash'>, currentHash: string | null | undefined, current: MeshSettings): MeshStaleness {
  const reasons: string[] = []
  const geometryChanged = !!mesh.geometry_hash && !!currentHash && mesh.geometry_hash !== currentHash
  if (geometryChanged) reasons.push('Geometry changed (replaced, re-healed or split) since this mesh was made')
  const withGeometry = !mesh.geometry_hash || !currentHash
  const a = meshingKey(mesh.settings, withGeometry)
  const b = meshingKey(current, withGeometry)
  // a global field added after the mesh was made (older snapshot) is not a change
  for (const k of Object.keys(b.global)) if (!(k in a.global)) delete b.global[k]
  for (const k of Object.keys(a.global)) if (!(k in b.global)) delete a.global[k]
  let settingsChanged = false
  for (const [k, label] of AREAS) {
    if (stable(a[k]) !== stable(b[k])) { reasons.push(label); settingsChanged = true }
  }
  return { outOfDate: reasons.length > 0, reasons, geometryChanged, settingsChanged }
}

/** The most recent mesh job, when it failed (it is cleared by the next mesh job, successful or not). */
export function lastFailedMeshJob(jobs: Record<string, Job>): Job | null {
  const mesh = Object.values(jobs).filter((j) => j.kind === 'mesh').sort((x, y) => y.created_at.localeCompare(x.created_at))
  return mesh[0]?.status === 'failed' ? mesh[0] : null
}
