/** Connection manager (server, Wave D PR-D6): what the Connections panel writes into `settings.connections` and what
 * it says about a mesh made with it (services/mesher worker/connections.py). An accepted fastener is the bolt, screw
 * or stud body of one group of the import's fastener report; the mesh job leaves the group's bodies out and writes a
 * pre-tensioned beam bolt in their place. An interface between two bodies that keep their own faces is written as a
 * tie, as contact or not at all. Nothing is idealised until the user asks: an empty `connections` is the same job as
 * no `connections`. */
import type { ConnectionSettings, EntityRef, FastenerChoice, FastenerGroup, FastenerReport, GeometryTopology, Interface, InterfaceChoice, InterfaceKind, MeshSettings, MeshSummary } from './types.ts'

type WithConnections = Pick<MeshSettings, 'connections'>

export const EMPTY_CONNECTIONS: ConnectionSettings = { fasteners: [], interfaces: [], interface_default: 'as_imported', friction: 0 }

export function connectionsOf(s: WithConnections): ConnectionSettings {
  return { ...EMPTY_CONNECTIONS, ...(s.connections ?? {}) }
}

/** True when the job would do anything with the connections (the server's ConnectionSettings.active). */
export function connectionsActive(s: WithConnections): boolean {
  const c = connectionsOf(s)
  return c.fasteners.some((f) => f.enabled !== false && f.bolts.length > 0) || c.interfaces.some((i) => i.enabled !== false)
    || (c.interface_default ?? 'as_imported') !== 'as_imported'
}

/** The bolt bodies accepted for idealisation, with the choice that holds each. */
export function acceptedBolts(s: WithConnections): Map<number, FastenerChoice> {
  const out = new Map<number, FastenerChoice>()
  for (const f of connectionsOf(s).fasteners) {
    if (f.enabled === false) continue
    for (const b of f.bolts) if (b.dim === 3) out.set(b.tag, f)
  }
  return out
}

// ISO 898-1: nominal stress area of coarse threads (mm² by nominal diameter in mm) and the proof stress of property
// class 8.8. The same numbers as worker/connections.py (STRESS_AREA, PROOF_MPA, PRELOAD_SHARE); a test of the service
// reads this file and compares them.
export const STRESS_AREA: [number, number][] = [[1.6, 1.27], [2, 2.07], [2.5, 3.39], [3, 5.03], [3.5, 6.78], [4, 8.78], [5, 14.2], [6, 20.1], [7, 28.9], [8, 36.6],
  [10, 58], [12, 84.3], [14, 115], [16, 157], [18, 192], [20, 245], [22, 303], [24, 353], [27, 459], [30, 561], [33, 694], [36, 817], [39, 976]]
export const PRELOAD_SHARE = 0.75
export const PRELOAD_RULE = '75 % of the proof load of property class 8.8 at this size (ISO 898-1)'

function stressArea(d: number): number {
  for (const [size, a] of STRESS_AREA) if (Math.abs(size - d) <= 0.03 * size) return a
  const ratio = (k: number) => STRESS_AREA[k][1] / (Math.PI * STRESS_AREA[k][0] ** 2 / 4)
  const n = STRESS_AREA.length
  let r = d <= STRESS_AREA[0][0] ? ratio(0) : ratio(n - 1)
  for (let k = 0; k + 1 < n; k++) {
    const [a, b] = [STRESS_AREA[k][0], STRESS_AREA[k + 1][0]]
    if (d >= a && d <= b) { r = ratio(k) + (ratio(k + 1) - ratio(k)) * (d - a) / (b - a); break }
  }
  return r * Math.PI * d * d / 4
}

/** The preload of a bolt of this shank diameter when the user gives none, in newtons, to three figures. */
export function defaultPreload(diameter: number, units: string): number {
  const d = diameter * (units === 'm' ? 1000 : 1)
  const f = PRELOAD_SHARE * (d <= 16 ? 580 : 600) * stressArea(d)
  return Number(f.toPrecision(3))
}

/** "M10" for a shank diameter of 10 mm; sizes that are no table size keep one decimal ("M4.2"). */
export function sizeClass(g: Pick<FastenerGroup, 'shank_radius'>, units: string): string {
  const d = 2 * g.shank_radius * (units === 'm' ? 1000 : 1)
  const near = STRESS_AREA.find(([size]) => Math.abs(size - d) <= 0.03 * size)
  return `M${near ? near[0] : Number(d.toFixed(1))}`
}

const KIND_WORD: Record<FastenerGroup['kind'], string> = { bolt_nut: 'bolts', screw: 'screws', stud_nut: 'studs', seated_screw: 'screws that hold nothing' }

/** The id of the choice a group goes into: one per size class and kind, so that a preload is set once per size. */
export function choiceKey(g: FastenerGroup, units: string): string {
  return `fst_${sizeClass(g, units)}_${g.kind}`.replace(/[^A-Za-z0-9_]/g, '_')
}

/** The settings with these groups accepted: each bolt goes into the choice of its size class (made when missing,
 * named "M10 bolts"). A bolt that is already accepted stays where it is. ref(tag) builds the body reference. */
export function withIdealised(s: WithConnections, groups: FastenerGroup[], units: string, ref: (tag: number) => EntityRef): ConnectionSettings {
  const c = connectionsOf(s)
  const taken = acceptedBolts(s)
  const fasteners = c.fasteners.map((f) => ({ ...f, bolts: [...f.bolts] }))
  for (const g of groups) {
    if (taken.has(g.bolt)) continue
    const id = choiceKey(g, units)
    let choice = fasteners.find((f) => f.id === id)
    if (!choice) {
      choice = { id, name: `${sizeClass(g, units)} ${KIND_WORD[g.kind]}`, enabled: true, bolts: [], preload: null }
      fasteners.push(choice)
    }
    choice.enabled = true
    choice.bolts.push(ref(g.bolt))
    taken.set(g.bolt, choice)
  }
  return { ...c, fasteners }
}

/** The settings without these bolts (all bolts of a choice: the choice goes too). */
export function withoutIdealised(s: WithConnections, bolts: number[]): ConnectionSettings {
  const gone = new Set(bolts)
  const c = connectionsOf(s)
  return { ...c, fasteners: c.fasteners.map((f) => ({ ...f, bolts: f.bolts.filter((b) => !gone.has(b.tag)) })).filter((f) => f.bolts.length > 0 || (f.unresolved ?? []).length > 0) }
}

export function withPreload(s: WithConnections, id: string, preload: number | null): ConnectionSettings {
  const c = connectionsOf(s)
  return { ...c, fasteners: c.fasteners.map((f) => (f.id === id ? { ...f, preload } : f)) }
}

/** The bodies an accepted fastener takes out of the mesh (bolts, nuts, washers of the accepted groups). */
export function bodiesLeftOut(s: WithConnections, report: FastenerReport | null): Set<number> {
  const taken = acceptedBolts(s)
  const out = new Set<number>()
  for (const g of report?.groups ?? []) if (taken.has(g.bolt)) for (const b of g.bodies) out.add(b)
  return out
}

export interface InterfaceRow {
  id: string
  a: number
  b: number
  area: number
  /** the two bodies keep their own faces here: the deck can tie them, put them in contact or leave them */
  separate: boolean
  /** what the deck writes with no choice: a tie between share-topology groups, nothing elsewhere */
  imported: InterfaceKind
  /** what the deck writes now */
  kind: InterfaceKind
  chosen: boolean
  friction: number | null
}

const pairKey = (a: number, b: number) => (a < b ? `${a}-${b}` : `${b}-${a}`)

/** The touching pairs of bodies the interface table lists: contacts of the topology report whose bodies both stay in
 * the mesh, each with what the deck writes for it. Bodies that share their nodes (a conformal import) are one mesh:
 * listed as such, with no choice. */
export function interfaceRows(t: Pick<GeometryTopology, 'interfaces' | 'fasteners'>, s: WithConnections): InterfaceRow[] {
  const c = connectionsOf(s)
  const out = bodiesLeftOut(s, t.fasteners ?? null)
  const chosen = new Map<string, InterfaceChoice>()
  for (const i of c.interfaces) if (i.enabled !== false && !i.outdated) chosen.set(pairKey(i.body_a.tag, i.body_b.tag), i)
  const rows: InterfaceRow[] = []
  for (const i of (t.interfaces ?? []) as Interface[]) {
    if (i.kind !== 'contact' || out.has(i.body_a) || out.has(i.body_b)) continue
    const fa = i.faces_a ?? [], fb = i.faces_b ?? []
    const separate = fa.length > 0 && fb.length > 0 && !fa.some((f) => fb.includes(f))
    const imported: InterfaceKind = i.tied ? 'tie' : 'none'
    const mine = separate ? chosen.get(pairKey(i.body_a, i.body_b)) : undefined
    const byDefault = (c.interface_default ?? 'as_imported') === 'as_imported' ? imported : (c.interface_default as InterfaceKind)
    const kind = mine ? mine.kind : separate ? byDefault : 'none'
    rows.push({ id: i.id, a: i.body_a, b: i.body_b, area: i.area, separate, imported, kind, chosen: !!mine,
      friction: kind === 'contact' ? (mine?.friction ?? c.friction ?? 0) : null })
  }
  return rows
}

/** The settings with this pair written as `kind`. Choosing what the deck writes anyway removes the choice. */
export function withInterface(s: WithConnections, row: Pick<InterfaceRow, 'a' | 'b' | 'imported'>, kind: InterfaceKind, ref: (tag: number) => EntityRef, name = ''): ConnectionSettings {
  const c = connectionsOf(s)
  const key = pairKey(row.a, row.b)
  const rest = c.interfaces.filter((i) => pairKey(i.body_a.tag, i.body_b.tag) !== key)
  const byDefault = (c.interface_default ?? 'as_imported') === 'as_imported' ? row.imported : c.interface_default
  if (kind === byDefault) return { ...c, interfaces: rest }
  const old = c.interfaces.find((i) => pairKey(i.body_a.tag, i.body_b.tag) === key)
  return { ...c, interfaces: [...rest, { id: old?.id ?? `ifc_${key.replace('-', '_')}`, name: old?.name ?? name, enabled: true, body_a: ref(row.a), body_b: ref(row.b), kind, friction: old?.friction ?? null }] }
}

export function withFriction(s: WithConnections, friction: number): ConnectionSettings {
  return { ...connectionsOf(s), friction: Math.max(0, friction) }
}

/** What counts for "the mesh is out of date": the accepted bolts with their preload, and the interface choices. */
export function connectionsKey(s: WithConnections): unknown {
  const c = connectionsOf(s)
  const contact = c.interfaces.some((i) => i.enabled !== false && i.kind === 'contact') || c.interface_default === 'contact'
  return [
    c.fasteners.filter((f) => f.enabled !== false && f.bolts.length).map((f) => [f.bolts.map((b) => b.tag).sort((a, b) => a - b), f.preload ?? null])
      .sort((a, b) => JSON.stringify(a).localeCompare(JSON.stringify(b))),
    c.interfaces.filter((i) => i.enabled !== false).map((i) => [pairKey(i.body_a.tag, i.body_b.tag), i.kind, i.kind === 'contact' ? i.friction ?? null : null]).sort(),
    c.interface_default ?? 'as_imported', contact ? c.friction ?? 0 : 0,
  ]
}

/** One line of a mesh made with connections: "9 beam bolts (226,800 N preload in total) · 34 fastener bodies left out
 * (55,817 mm³) · 1 contact pair". null when the mesh was made without. */
export function meshConnectionsLine(m: Pick<MeshSummary, 'connections'> | null | undefined, fmtInt: (n: number) => string): string | null {
  const r = m?.connections
  if (!r) return null
  const s = r.summary
  const parts: string[] = []
  if (s.bolts) parts.push(`${fmtInt(s.bolts)} beam ${s.bolts === 1 ? 'bolt' : 'bolts'} (${fmtInt(Math.round(s.preload_total))} N preload in total)`)
  if (s.bodies_left_out) parts.push(`${fmtInt(s.bodies_left_out)} fastener ${s.bodies_left_out === 1 ? 'body' : 'bodies'} left out (${fmtInt(Math.round(s.removed_volume))} ${r.units}³)`)
  if (s.contact_pairs) parts.push(`${fmtInt(s.contact_pairs)} contact ${s.contact_pairs === 1 ? 'pair' : 'pairs'}`)
  if (s.ties) parts.push(`${fmtInt(s.ties)} ${s.ties === 1 ? 'tie' : 'ties'}`)
  if (s.not_idealised) parts.push(`${fmtInt(s.not_idealised)} not idealised`)
  return parts.length ? parts.join(' · ') : 'nothing written'
}
