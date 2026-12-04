/** Plain-language diagnostics for a failed meshing job, read from gmsh's log: the twin of
 * services/mesher/mesh0_mesher/worker/diagnostics.py (a parity test keeps the two identical). */
import type { JobDiagnostics, JobLogLine } from '../lib/types.ts'

const DIMS: Record<string, 0 | 1 | 2 | 3> = { point: 0, curve: 1, surface: 2, volume: 3 }
const ENTITY = /\b(point|curve|surface|volume)s?\s+(\d+)\b/gi
const FACET = /^\s*Facet:\s*\[[^\]]*\]\s*#(\d+)/
const POINT = /intersects? at point\s*\(\s*([-+0-9.eE]+)\s*,\s*([-+0-9.eE]+)\s*,\s*([-+0-9.eE]+)\s*\)/
const SELF = /^Self-intersection: surface (\d+) and surface (\d+) at \(\s*([-+0-9.eE]+),\s*([-+0-9.eE]+),\s*([-+0-9.eE]+)\s*\)/
const MESHING = /Meshing (curve|surface|volume) (\d+)\b/
const PHASE = /^(Done meshing|Meshing) ([123])D\b/
const FAILURE = /invalid boundary mesh|unable to recover|could not recover|no elements in|PLC Error|intersect|overlapping|self-intersect|degenerate|mesh failed|meshing failed|impossible to mesh|failed to mesh/i
const MAX_ENTITIES = 20

export type DiagnosticCategory = 'intersection' | 'boundary_recovery' | 'empty_volume' | 'slivers' | 'surface' | 'curve' | 'volume' | 'other'

const MESSAGES: Record<DiagnosticCategory, string> = {
  intersection: 'The surface mesh intersects itself, so the volume between the faces cannot be filled.',
  boundary_recovery: 'The volume mesher could not recover part of the surface mesh.',
  empty_volume: 'A volume got no elements: its boundary is probably not closed (gaps or missing faces).',
  slivers: 'The volume mesh kept near-degenerate elements that could not be removed.',
  surface: 'Meshing stopped on a surface.',
  curve: 'Meshing stopped on a curve.',
  volume: 'The 3D mesher could not fill the volume.',
  other: 'Meshing failed.',
}
const HINTS: Record<DiagnosticCategory, string> = {
  intersection: 'Usually a thin region or a near-overlapping face is meshed too coarsely, or the face itself is '
    + 'self-intersecting. Try another 3D algorithm, a local size on the faces, a higher defeature threshold, or healing.',
  boundary_recovery: 'Try the Delaunay or Frontal 3D algorithm, or a local size on the faces so neighbouring '
    + 'triangles have similar sizes.',
  empty_volume: 'Retry with geometry healing (sew faces, make solids) or raise the gap tolerance.',
  slivers: 'Try the Delaunay or Frontal 3D algorithm, or turn on mesh optimisation.',
  surface: 'Try another 2D algorithm, a local size on the surface, or a higher defeature threshold to remove '
    + 'small features.',
  curve: 'Very short or degenerate curves often cause this: raise the defeature threshold or retry with healing.',
  volume: 'Try another 3D algorithm, or retry with geometry healing.',
  other: 'Open the log for details, or retry with another 3D algorithm or with geometry healing.',
}

function category(text: string, phase: number): DiagnosticCategory {
  const t = text.toLowerCase()
  if (t.includes('no elements in') || t.includes('is not closed')) return 'empty_volume'
  if (t.includes('unable to recover') || t.includes('could not recover') || t.includes('boundary recovery')) return 'boundary_recovery'
  if (t.includes('plc error') || t.includes('intersect') || t.includes('invalid boundary mesh') || t.includes('overlapping')) return 'intersection'
  if (t.includes('degenerate')) return 'slivers'
  if (phase === 1) return 'curve'
  if (phase === 2) return 'surface'
  if (phase === 3 || t.includes('3d') || t.includes('volume')) return 'volume'
  return 'other'
}

/** `log` is the job's log, gmsh's "Info :" prefixes already removed. */
export function diagnose(error: string | null, log: Pick<JobLogLine, 'level' | 'text'>[]): JobDiagnostics {
  const entities: { dim: 0 | 1 | 2 | 3; tag: number }[] = []
  const seen = new Set<string>()
  let point: number[] | null = null
  const failures: string[] = []
  let phase = 0 // the gmsh meshing phase in progress (0 = none)
  let current: [0 | 1 | 2 | 3, number] | null = null // the curve / surface being meshed
  const add = (dim: 0 | 1 | 2 | 3, tag: number) => {
    const k = `${dim}:${tag}`
    if (tag > 0 && !seen.has(k) && entities.length < MAX_ENTITIES) { seen.add(k); entities.push({ dim, tag }) }
  }
  const addAll = (text: string) => { for (const m of text.matchAll(ENTITY)) add(DIMS[m[1].toLowerCase()], Number(m[2])) }

  for (const { level, text } of log) {
    let m = PHASE.exec(text)
    if (m) { phase = m[1] === 'Done meshing' ? 0 : Number(m[2]); current = null; continue }
    m = MESHING.exec(text)
    if (m && (level === 'info' || level === 'debug')) { current = [DIMS[m[1].toLowerCase()], Number(m[2])]; continue }
    m = FACET.exec(text)
    if (m) { add(2, Number(m[1])); continue }
    m = SELF.exec(text)
    if (m) {
      // the faces of crossing triangles found by engine/intersect.ts after a failed volume mesh
      add(2, Number(m[1]))
      add(2, Number(m[2]))
      if (point === null) point = [Number(m[3]), Number(m[4]), Number(m[5])]
      failures.push(text)
      continue
    }
    m = POINT.exec(text)
    if (m && point === null) point = [Number(m[1]), Number(m[2]), Number(m[3])]
    if ((level === 'error' || level === 'warning' || text.startsWith('PLC Error')) && FAILURE.test(text)) {
      failures.push(text)
      addAll(text)
    }
  }
  if (error) { failures.push(error); addAll(error) }
  if (!entities.length && current !== null && (phase === 1 || phase === 2)) add(current[0], current[1])

  let cat: DiagnosticCategory = 'other'
  for (const text of failures) {
    const c = category(text, phase)
    if (c !== 'other') {
      cat = c
      if (c !== 'volume' && c !== 'curve' && c !== 'surface') break
    }
  }
  if (cat === 'other' && phase) cat = (['curve', 'surface', 'volume'] as const)[phase - 1]
  const names = ['point', 'curve', 'surface', 'volume']
  const where = entities.slice(0, 6).map((e) => `${names[e.dim]} ${e.tag}`).join(', ') + (entities.length > 6 ? ' …' : '')
  const message = MESSAGES[cat] + (entities.length ? ` Failing entities: ${where}.` : '')
  return { message, category: cat, entities, point, hint: HINTS[cat] }
}
