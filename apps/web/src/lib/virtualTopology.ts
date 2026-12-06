/** Virtual topology 2.0 (server only): the "suppress strip faces" and "suppress short edges" geometry operations.
 *
 * They live in the same ordered list as the splits (MeshSettings.operations) and are replayed by every job that
 * imports the geometry (services/mesher/mesh0_mesher/worker/virtual_topology.py). The list is typed as splits for
 * the browser engine, which does not have these kinds; this module is the typed view for the server workspace. */
import type { CollapseEdgesOperation, GeometryOperation, MergeFacesOperation, MeshSettings, SplitOperation, VirtualTopologyOperation, VirtualTopologySuggestion } from './types.ts'

export const geometryOperations = (s: Pick<MeshSettings, 'operations'>): GeometryOperation[] => (s.operations ?? []) as GeometryOperation[]

export const isVirtualTopologyOp = (o: GeometryOperation): o is VirtualTopologyOperation => o.kind === 'merge_faces' || o.kind === 'collapse_edges'

export const isSplitOp = (o: GeometryOperation): o is SplitOperation => !isVirtualTopologyOp(o)

/** The limit of a virtual-topology operation, in the units it was defined in. */
export const limitOf = (o: VirtualTopologyOperation): number => (o.kind === 'merge_faces' ? o.max_width : o.max_length)

/** The limit in the current model units (the operation stores the scale it was defined at, like a split's point). */
export const limitNow = (o: VirtualTopologyOperation, scaleApplied: number | undefined): number => limitOf(o) * ((scaleApplied ?? 1) / (o.scale || 1))

/** The part of an operation that changes the geometry (not its name, the outdated flag or the resolved tag). */
export function operationKey(o: GeometryOperation): unknown[] {
  if (isVirtualTopologyOp(o)) return [o.id, o.enabled, o.kind, limitOf(o), o.scale ?? 1]
  return [o.id, o.enabled, o.keep, o.point, o.normal, o.body.fingerprint ?? o.body.tag]
}

/** What an enabled operation contributes to "has the geometry changed since this mesh" (lib/meshStatus.ts). */
export function operationMeshKey(o: GeometryOperation): unknown[] {
  if (isVirtualTopologyOp(o)) return [o.kind, limitOf(o), o.scale ?? 1]
  return [o.body.tag, o.point, o.normal, o.keep]
}

/** Three significant digits, rounded up, so the stored limit still covers every feature the suggestion listed. */
export function roundLimitUp(v: number): number {
  if (!(v > 0) || !Number.isFinite(v)) return v
  const p = 10 ** (Math.floor(Math.log10(v)) - 2)
  return Number((Math.ceil(v / p - 1e-9) * p).toPrecision(3))
}

/** The two operations for a suggestion, at its limit. `id` makes the ids (the store's uid). */
export function operationsFor(sug: VirtualTopologySuggestion, scaleApplied: number | undefined, id: (prefix: string) => string): [MergeFacesOperation, CollapseEdgesOperation] {
  const limit = roundLimitUp(sug.limit)
  const scale = scaleApplied ?? 1
  return [
    { id: id('op'), name: 'Suppress strip faces', kind: 'merge_faces', enabled: true, max_width: limit, scale, outdated: false },
    { id: id('op'), name: 'Suppress short edges', kind: 'collapse_edges', enabled: true, max_length: limit, scale, outdated: false },
  ]
}

/** "3 strip faces (narrowest 0.002 mm)", "2 short edges", or both joined; '' when the suggestion is empty. */
export function describeSuggestion(sug: VirtualTopologySuggestion, units: string, fmt: (v: number) => string): string {
  const parts: string[] = []
  const n = sug.strip_faces.length
  if (n) parts.push(`${n} strip face${n > 1 ? 's' : ''} (narrowest ${fmt(Math.min(...sug.strip_faces.map((f) => f.width)))} ${units})`)
  const m = sug.short_edges.length
  if (m) parts.push(`${m} short edge${m > 1 ? 's' : ''} (shortest ${fmt(Math.min(...sug.short_edges.map((e) => e.length)))} ${units})`)
  return parts.join(' and ')
}
