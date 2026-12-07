/** Sweep classes of the bodies (server, Wave B PR-B1): what the outline tag and the inspector say about a body's
 * `sweep` entry. The entry is the geometric verdict of the sweep analyser (services/mesher geometry_kernel/sweep.py):
 * a body is a prism (one-to-one), a stack of prisms (stacked), a solid of revolution (revolve) or none of these, with
 * the reason. Reports from before PR-B1 and from the in-browser engine have no entry: nothing is shown for them. */
import type { BodyInfo, GeometryTopology, SweepInfo } from './types.ts'

export type SweepTone = 'ok' | 'none' | 'unknown'

/** The sweep entry of a body, or null when the report has none. */
export function sweepOf(body: BodyInfo | undefined | null): SweepInfo | null {
  return body?.sweep ?? null
}

export function sweepTone(s: SweepInfo): SweepTone {
  if (!s.analysed) return 'unknown'
  return s.class === 'none' ? 'none' : 'ok'
}

/** The line of the inspector: "Sweepable: one-to-one along Z", "Not sweepable", "Not analysed". */
export function sweepLine(s: SweepInfo): string {
  if (!s.analysed) return 'Not analysed'
  if (s.class === 'none') return 'Not sweepable'
  return `Sweepable: ${s.summary}`
}

/** What explains the line: the reason a body is not sweepable or was not analysed; for a sweepable body what the
 * verdict means. */
export function sweepWhy(s: SweepInfo): string {
  if (s.reason?.text) return s.reason.text
  if (s.class === 'one_to_one') return 'A prism: one end can be meshed with quadrilaterals and swept to the other.'
  if (s.class === 'stacked') return 'A stack of prisms along one direction: a many-to-one sweep.'
  if (s.class === 'revolve') return 'A solid of revolution whose section does not touch the axis.'
  return ''
}

/** The short tag of the outline row: "1:1 Z", "stack Z", "rev Z", "no sweep"; null when there is nothing to say
 * (not analysed, or a direction that is not a coordinate axis gets the tag without it). */
export function sweepTag(s: SweepInfo): string | null {
  if (!s.analysed) return null
  const along = s.axis_label ? ` ${s.axis_label}` : ''
  if (s.class === 'one_to_one') return `1:1${along}`
  if (s.class === 'stacked') return `stack${along}`
  if (s.class === 'revolve') return `rev${along}`
  return 'no sweep'
}

/** Tooltip of the outline tag: the inspector's line and, for a body that is not sweepable, the reason. */
export function sweepTitle(s: SweepInfo): string {
  const why = s.class === 'none' || !s.analysed ? s.reason?.text : null
  return why ? `${sweepLine(s)}. ${why}` : sweepLine(s)
}

/** "12 of 15 bodies sweepable (9 one-to-one, 2 stacked, 1 revolve)" for the geometry panel; null without a summary. */
export function sweepSummaryLine(topology: Pick<GeometryTopology, 'sweep'>): string | null {
  const s = topology.sweep
  if (!s) return null
  if (!s.analysed) return 'not analysed'
  const c = s.classes
  const parts = [c.one_to_one ? `${c.one_to_one} one-to-one` : '', c.stacked ? `${c.stacked} stacked` : '', c.revolve ? `${c.revolve} revolve` : ''].filter(Boolean)
  const total = s.analysed + s.not_analysed
  return `${s.sweepable} of ${total} ${total === 1 ? 'body' : 'bodies'} sweepable` + (parts.length ? ` (${parts.join(', ')})` : '')
}
