// The repair stage of a server mesh job (Wave C): labels and numbers for the "Mesh to spec" contract and the repair
// report. Pure functions; the components that draw them are hidden when the backend is local.
import type { GlobalMeshSettings, MeshSummary, RepairContract, RepairOperatorRow, RepairReport } from './types.ts'

/** The server's defaults (services/mesher/mesh0_mesher/repair/spec.py): the gate's own fail line, no other target. */
export const REPAIR_DEFAULTS: Required<RepairContract> = {
  min_sicn: 0.01, max_edge_ratio: null, max_elements: null, max_move_size_fraction: 0.2, max_move_diagonal_fraction: 0.005,
  max_volume_change_percent: 0.5, local_remesh: true,
}
/** the quality gate's limits: a contract can be stricter, never looser (the server refuses it) */
export const GATE_MIN_SICN = 0.01
export const GATE_MAX_EDGE_RATIO = 30

export const OPERATOR_LABELS: Record<string, string> = {
  collapse: 'Collapse of short boundary edges',
  snap: 'Snap of nodes onto the opposite edge',
  peel: 'Removal of flat elements on a face',
  mmg: 'MMG inside the body',
  local_size: 'New mesh with a finer local size',
  curve_guard: 'Curve guard (straight edges)',
}

export const CAUSE_LABELS: Record<string, string> = {
  short_boundary_edge: 'short boundary edge',
  short_boundary_edge_apex_inside: 'short boundary edge, one node inside',
  overlapping_boundary_edges: 'boundary edges on top of each other',
  boundary_feature: 'features under the element size',
  interior: 'inside the body',
  other: 'other',
  curved_only: 'only when curved',
}

export function contractOf(gs: Pick<GlobalMeshSettings, 'repair_contract'>): Required<RepairContract> {
  return { ...REPAIR_DEFAULTS, ...(gs.repair_contract ?? {}) }
}

/** True when the contract is the default one (nothing to send, nothing to show as a chip). */
export function isDefaultContract(c: RepairContract | undefined): boolean {
  const full = { ...REPAIR_DEFAULTS, ...(c ?? {}) }
  return (Object.keys(REPAIR_DEFAULTS) as (keyof RepairContract)[]).every((k) => full[k] === REPAIR_DEFAULTS[k])
}

/** A contract with one field changed, clamped to what the server accepts. */
export function withContract(c: RepairContract | undefined, patch: RepairContract): RepairContract {
  const next = { ...REPAIR_DEFAULTS, ...(c ?? {}), ...patch }
  next.min_sicn = Math.min(0.9, Math.max(GATE_MIN_SICN, next.min_sicn))
  if (next.max_edge_ratio != null) next.max_edge_ratio = Math.min(GATE_MAX_EDGE_RATIO, Math.max(1.5, next.max_edge_ratio))
  if (next.max_elements != null) next.max_elements = Math.max(1, Math.round(next.max_elements))
  next.max_move_size_fraction = Math.min(1, Math.max(0, next.max_move_size_fraction))
  return next
}

export type RepairTone = 'success' | 'warning' | 'danger' | 'neutral'

/** The report's status as a badge. */
export function repairStatus(r: RepairReport): { label: string; tone: RepairTone } {
  switch (r.status) {
    case 'repaired': return { label: 'Repaired', tone: 'success' }
    case 'improved': return { label: 'Partly repaired', tone: 'warning' }
    case 'unchanged': return { label: 'Not repaired', tone: 'danger' }
    case 'measured': return { label: 'Measured only', tone: 'warning' }
    case 'clean': return { label: r.changed ? 'Curve guard' : 'Nothing to repair', tone: r.changed ? 'success' : 'neutral' }
    case 'off': return { label: 'Off', tone: 'neutral' }
    default: return { label: 'No tetrahedra', tone: 'neutral' }
  }
}

/** Volume change of the repair in percent of the volume before (null when not measured). */
export function volumeChangePercent(r: RepairReport): number | null {
  if (r.volume_before == null || r.volume_after == null || !r.volume_before) return null
  return (100 * (r.volume_after - r.volume_before)) / r.volume_before
}

/** The causes of the elements at or below the target, most frequent first: [label, count]. */
export function causeRows(counts: RepairReport['before']): [string, number][] {
  return Object.entries(counts?.by_cause ?? {}).filter(([, n]) => n > 0).sort((a, b) => b[1] - a[1]).map(([k, n]) => [CAUSE_LABELS[k] ?? k, n])
}

export interface OperatorLine { key: string; label: string; kept: boolean; steps: number | null; before: number; after: number; move: number; note: string }

/** One line per operator the loop tried, in order. */
export function operatorLines(r: RepairReport): OperatorLine[] {
  return r.operators.map((o: RepairOperatorRow, i) => ({
    key: `${o.name}-${i}`, label: OPERATOR_LABELS[o.name] ?? o.name, kept: o.kept, steps: o.steps ?? null,
    before: o.failing_before, after: o.failing_after, move: o.largest_node_move, note: o.note,
  }))
}

/** Boxes of the repaired patches for the viewer: [x0, y0, z0, x1, y1, z1], never thinner than `pad` in any direction. */
export function repairBoxes(r: RepairReport | null | undefined, pad: number): [number, number, number, number, number, number][] {
  return (r?.regions ?? []).map((g) => {
    const b = g.bbox ?? [g.center[0] - g.radius, g.center[1] - g.radius, g.center[2] - g.radius, g.center[0] + g.radius, g.center[1] + g.radius, g.center[2] + g.radius]
    return [b[0] - pad, b[1] - pad, b[2] - pad, b[3] + pad, b[4] + pad, b[5] + pad]
  })
}

/** The line of the mesh panel: what the repair did, in a few words (null when there is nothing to say). */
export function meshRepairLine(m: Pick<MeshSummary, 'repair'>, fmtInt: (n: number) => string): { value: string; sub: string } | null {
  const r = m.repair
  if (!r || !r.before || r.status === 'off' || r.status === 'no_tetrahedra') return null
  if (r.status === 'clean' && !r.changed) return null
  const kept = r.operators.filter((o) => o.kept).length
  const after = r.after?.failing ?? r.before.failing
  if (r.status === 'clean') return { value: 'Curve guard', sub: 'elements kept straight' }
  return { value: `${fmtInt(r.before.failing)} → ${fmtInt(after)}`, sub: kept ? `failing elements · ${kept} operator${kept > 1 ? 's' : ''}` : 'failing elements · nothing kept' }
}

/** "3 faces (4, 7, 9)" for the absorbed CAD faces, or null. */
export function absorbedLine(r: RepairReport): string | null {
  const faces = r.absorbed?.faces ?? []
  if (!faces.length) return null
  const shown = faces.slice(0, 8).join(', ') + (faces.length > 8 ? ', …' : '')
  return `${faces.length} CAD face${faces.length > 1 ? 's' : ''} (${shown})`
}
