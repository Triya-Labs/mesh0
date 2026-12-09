/** Fasteners found in an assembly (server, Wave D PR-D5): what the read-only Connections panel shows of the topology
 * report's `fasteners` entry (services/mesher worker/fastener_report.py). The entry lists candidates with three kinds
 * of evidence (name, shape, context) and the groups that are pre-selected: a bolt or screw with its washers, its nut
 * or insert and the bodies it clamps. Nothing is idealised here; the panel only shows what was found and why.
 * Reports from before PR-D5 and from the in-browser engine have no entry: nothing is shown for them. */
import type { EntityRef, FastenerCandidate, FastenerGroup, FastenerGroupKind, FastenerReport, GeometryTopology } from './types.ts'

export const KIND_LABEL: Record<FastenerGroupKind, string> = {
  bolt_nut: 'Bolt + nut', screw: 'Screw', stud_nut: 'Stud + nut', seated_screw: 'Holds nothing',
}
export const KIND_TITLE: Record<FastenerGroupKind, string> = {
  bolt_nut: 'A bolt through two or more bodies with a nut at its end',
  screw: 'A screw that clamps one or more bodies and ends in a threaded hole, an insert or the material of the last body',
  stud_nut: 'A headless stud screwed into one body, with a nut clamping the others',
  seated_screw: 'A screw seated in one body that clamps nothing in this model: pre-selected to be left out, never a connection',
}

/** The report of a topology, or null when there is none to show (no entry, or a single body). */
export function fastenersOf(t: GeometryTopology | null): FastenerReport | null {
  const f = t?.fasteners ?? null
  if (!f || f.code === 'single_body') return null
  return f
}

/** A body name without the import's " (n)" suffix for bodies that share a name. */
export const baseName = (name: string): string => name.replace(/\s*\(\d+\)$/, '')

const plural = (n: number, one: string, many = `${one}s`) => `${n.toLocaleString('en-US')} ${n === 1 ? one : many}`

/** The heading of the section: "9 bolted joints", "91 bolted joints · 52 screws that hold nothing", "No fasteners found". */
export function fastenerHeadline(f: FastenerReport): string {
  if (f.status === 'checking') return 'Looking for fasteners…'
  if (f.status !== 'done' || !f.summary) return 'Fasteners not analysed'
  const { joints, seated, candidates } = f.summary
  if (!candidates) return 'No fasteners found'
  const parts = []
  if (joints) parts.push(plural(joints, 'bolted joint'))
  if (seated) parts.push(`${plural(seated, 'screw')} that hold${seated === 1 ? 's' : ''} nothing`)
  if (!parts.length) parts.push('No bolted joint found')
  return parts.join(' · ')
}

/** One line under the heading: how many bodies the pre-selection covers, and how many candidates are only listed. */
export function fastenerSummaryLine(f: FastenerReport): string {
  const s = f.summary
  if (f.status !== 'done' || !s || !s.candidates) return ''
  const listed = s.not_preselected
  return `${plural(s.preselected_bodies, 'fastener body', 'fastener bodies')} in ${plural(s.groups, 'pre-selected group')}`
    + (listed ? `; ${plural(listed, 'candidate')} listed without a group` : '')
    + (s.budget_s != null ? '; the time budget ran out before every candidate was tested' : '')
}

export interface FastenerFamily {
  key: string
  kind: FastenerGroupKind
  /** the bolt's name without the import's suffix */
  name: string
  groups: FastenerGroup[]
}

/** Groups of the same kind whose bolts share a name, in the order of their first group: 145 screws of a robot are 15
 * rows, not 145. */
export function fastenerFamilies(t: GeometryTopology, f: FastenerReport): FastenerFamily[] {
  const names = new Map(t.bodies.map((b) => [b.tag, b.name]))
  const out = new Map<string, FastenerFamily>()
  for (const g of f.groups) {
    const name = baseName(names.get(g.bolt) ?? `Body ${g.bolt}`)
    const key = `${g.kind}|${name}`
    const fam = out.get(key) ?? { key, kind: g.kind, name, groups: [] }
    fam.groups.push(g)
    out.set(key, fam)
  }
  return [...out.values()]
}

export interface CandidateRow {
  key: string
  name: string
  cls: string
  /** "by name", "by shape", "by name and shape" */
  evidence: string
  reason: string
  bodies: number[]
}

/** Candidates that are in no group, gathered by name and reason: each row says what the body looks like, what says
 * so, and why it was not pre-selected. Members of a group that stay in the model (a clamped washer, an insert) are
 * not listed here: they are parts of their group. */
export function otherCandidates(f: FastenerReport): CandidateRow[] {
  const out = new Map<string, CandidateRow>()
  for (const c of f.candidates) {
    if (c.preselected || c.context === 'member') continue
    const name = baseName(c.name)
    const key = `${name}|${c.class}|${c.reason?.code ?? ''}`
    const row = out.get(key) ?? { key, name, cls: c.class ?? 'fastener', evidence: candidateEvidence(c), reason: c.reason?.text ?? 'Not tested.', bodies: [] }
    row.bodies.push(c.body)
    out.set(key, row)
  }
  return [...out.values()]
}

export function candidateEvidence(c: FastenerCandidate): string {
  if (c.by_name && c.by_shape) return 'by name and shape'
  return c.by_name ? 'by name' : 'by shape'
}

/** The fastener bodies of groups, as a selection. */
export function groupEntities(groups: FastenerGroup[]): EntityRef[] {
  return [...new Set(groups.flatMap((g) => g.bodies))].map((tag) => ({ dim: 3, tag }))
}

/** The parts of one group in words: "2 washers, nut Hex_nut_M10; clamps Flange_A, Flange_B". */
export function groupParts(t: GeometryTopology, g: FastenerGroup): string {
  const name = (tag: number) => t.bodies.find((b) => b.tag === tag)?.name ?? `Body ${tag}`
  const parts: string[] = []
  if (g.washers.length) parts.push(plural(g.washers.length, 'washer'))
  if (g.nut != null) parts.push(`nut ${name(g.nut)}`)
  if (g.insert != null) parts.push(`insert ${name(g.insert)}`)
  const held = g.clamped.map(name)
  const tail = !g.joint ? `seated in ${g.threaded != null ? name(g.threaded) : 'one body'}`
    : `clamps ${held.length ? held.join(', ') : 'nothing'}${g.threaded != null && g.insert == null ? `; thread in ${name(g.threaded)}` : ''}`
  return [parts.join(', '), tail].filter(Boolean).join('; ')
}

/** The faces a group bears on (the rings under head and nut, the wall of the threaded hole), as a selection. */
export function bearingEntities(g: FastenerGroup): EntityRef[] {
  return [...new Set(g.bearing.flatMap((b) => b.faces))].map((tag) => ({ dim: 2, tag }))
}
