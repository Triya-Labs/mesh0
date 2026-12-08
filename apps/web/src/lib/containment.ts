/** Crash containment (server, Wave C PR-C7): what the app says when a mesh job needed more than one attempt, or left
 * bodies of a large assembly without a mesh because the meshing engine failed on them. Summaries without
 * `containment` (the first attempt made the whole mesh, older meshes, the in-browser engine) say nothing. */
import type { MeshContainment, MeshGates, MeshSummary } from './types.ts'

const PATH: Record<string, string> = {
  as_asked: 'meshed as asked',
  deterministic: 'meshed on one thread with the Delaunay algorithm',
  isolated: 'every body meshed on its own in a child process',
  other_surface_algorithm: 'meshed with the MeshAdapt surface algorithm',
  no_optimisation: 'meshed without optimisation of the volume mesh',
  without_layers: 'meshed without inflation layers',
  without_local_remesh: 'meshed as asked, repaired without the finer re-mesh',
  straighten: 'curved elements without the optimiser, invalid ones straightened',
  straight: 'straight mid-side nodes',
}

/** The path that produced the mesh, in words. */
export function pathLabel(c: Pick<MeshContainment, 'path'>): string {
  return PATH[c.path] ?? c.path.replaceAll('_', ' ')
}

/** Bodies left without a mesh, counted with the copies of their shape. */
export function unmeshedCount(m: Pick<MeshSummary, 'containment'>): number {
  return m.containment?.unmeshed_bodies ?? 0
}

/** The summary tile: "3rd attempt" / "16 bodies without a mesh" / "1 body meshed again", and under it the path and the bodies by name. */
export function containmentLine(m: Pick<MeshSummary, 'containment'>, fmt: (n: number) => string = String): { value: string; sub: string } | null {
  const c = m.containment
  if (!c) return null
  const n = c.unmeshed_bodies ?? 0
  const ordinal = c.attempts === 2 ? '2nd' : c.attempts === 3 ? '3rd' : `${c.attempts}th`
  const how = c.attempts > 1 ? `${ordinal} attempt: ${pathLabel(c)}` : pathLabel(c)
  const again = c.remeshed ?? []
  const againLine = again.length ? `${again.slice(0, 3).map((r) => r.name).join(', ')}${again.length > 3 ? ` and ${fmt(again.length - 3)} more` : ''} meshed again on ${again.length === 1 ? 'its' : 'their'} own` : ''
  if (!n) {
    if (c.attempts > 1) return { value: `${ordinal} attempt`, sub: againLine ? `${pathLabel(c)} · ${againLine}` : pathLabel(c) }
    return again.length ? { value: `${fmt(again.length)} ${again.length === 1 ? 'body' : 'bodies'} meshed again`, sub: againLine } : null
  }
  const names = c.unmeshed.slice(0, 3).map((u) => (u.bodies.length > 1 ? `${u.name} × ${fmt(u.bodies.length)}` : u.name)).join(', ')
  const more = c.unmeshed.length > 3 ? ` and ${fmt(c.unmeshed.length - 3)} more` : ''
  return { value: `${fmt(n)} ${n === 1 ? 'body' : 'bodies'} without a mesh`, sub: `${names}${more} · ${how}` }
}

/** One line per body meshed again on its own: "block (volume 14) meshed again on its own: its mesh has 1 flat ...". */
export function remeshedLines(m: Pick<MeshSummary, 'containment'>): string[] {
  return (m.containment?.remeshed ?? []).map((r) => `${r.name} (volume ${r.tag}) meshed again on its own: ${r.reason}`)
}

/** One line per body left out: "M5_bolt (volume 2) and the 11 other bodies of its shape: the meshing engine crashed on it (signal 11)". */
export function unmeshedLines(m: Pick<MeshSummary, 'containment'>, fmt: (n: number) => string = String): string[] {
  return (m.containment?.unmeshed ?? []).map((u) => {
    const others = u.bodies.length - 1
    return `${u.name} (volume ${u.tag})${others > 0 ? ` and the ${fmt(others)} other ${others === 1 ? 'body' : 'bodies'} of its shape` : ''}: ${u.reason}`
  })
}

/** The verdict's sentence when bodies were left without a mesh (the gate row "unmeshed_bodies" makes the verdict FAIL
 * whatever the elements say); null when none was. */
export function unmeshedVerdictText(g: MeshGates): string | null {
  const n = g.rules.find((r) => r.id === 'unmeshed_bodies')?.count ?? 0
  if (!n) return null
  const bodies = `${n.toLocaleString()} ${n === 1 ? 'body was' : 'bodies were'} left without a mesh (the meshing engine failed on ${n === 1 ? 'it' : 'them'})`
  return g.failed_elements ? `${bodies} and ${g.failed_elements.toLocaleString()} element${g.failed_elements === 1 ? '' : 's'} fail a gate: fix before solving`
    : `${bodies}: the deck does not hold the whole assembly`
}
