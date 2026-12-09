/** Wave D PR-D5, UI lane (always the FastAPI backend): the read-only Connections panel of the geometry inspector.
 *
 * Oracle: the manifest.
 *   J07 bolted flange pair  `truth.fasteners`: 9 joints (8 bolt + nut, 1 stud + nut), 34 fastener bodies. The panel
 *                           shows two rows (the eight bolts share a name), each opens to the evidence (name, shape,
 *                           context) and its groups; "select the fastener bodies" of a row selects exactly the bolts,
 *                           washers and nuts the manifest lists for those joints.
 *   G01 instanced assembly  the 12 bolts (`truth.instancing.families`) stand 1 mm above the plate: listed as
 *                           candidates with the reason, none pre-selected, no joint claimed.
 * The page is read through its test ids; the buttons are checked by what they select. Nothing in the panel changes
 * the model: the saved settings are the same before and after. */
import { after, test } from 'node:test'
import { entry, withBrowserLock } from '../../harness/index.ts'
import { ImportFailed, blockedRows, clearSelection, loadCorpus, openUi, row, selected, shot, sorted, store, tid, uiResults, type Loaded, type UiSession } from './ui_lib.ts'

let s = null as unknown as UiSession
let release: (() => void) | null = null
async function init() {
  if (s) return
  await new Promise<void>((ok) => { void withBrowserLock(() => new Promise<void>((r) => { release = r; ok() })) })
  s = await openUi('server')
}
const T = (name: string, fn: () => Promise<void>) => test(name, async () => { await init(); await fn() })
after(async () => { await s?.close(); release?.(); uiResults().flush() })

const clean = (t: string | null) => (t ?? '').replace(/\s+/g, ' ').trim()

interface Family { kind: string | null; count: number; text: string; picks: number[] }
interface Shown {
  status: string | null; groups: number; joints: number; seated: number; bodies: number; other: number
  headline: string; summary: string
  families: Family[]
  evidence: string; group_rows: number
  candidates: { count: number; text: string; picks: number[] }[]
  settings_unchanged: boolean
}

async function read(): Promise<Shown> {
  const before = JSON.stringify(await store(s.page, `(s) => s.settings`))
  await s.page.locator(tid('outline-geometry-file')).click()
  const sec = s.page.locator(tid('connections-section'))
  await sec.waitFor({ state: 'visible' })
  const num = async (a: string) => Number(await sec.getAttribute(`data-${a}`))
  const picked = async () => { const sel = await selected(s.page); return sel.every((e) => e.dim === 3) ? sorted(sel.map((e) => e.tag)) : [-1] }
  const families: Family[] = []
  const rows = sec.locator(tid('connections-family'))
  for (let k = 0; k < await rows.count(); k++) {
    const r = rows.nth(k)
    const fam = { kind: await r.getAttribute('data-kind'), count: Number(await r.getAttribute('data-count')), text: clean(await r.textContent()) }
    await clearSelection(s.page)
    await r.locator(tid('connections-locate')).click()   // selects the bodies and opens the selection's panel
    families.push({ ...fam, picks: await picked() })
    await s.page.locator(tid('outline-geometry-file')).click()
    await sec.waitFor({ state: 'visible' })
  }
  let evidence = ''
  let groupRows = 0
  if (await rows.count()) {
    await rows.first().locator(tid('connections-toggle')).click()
    const ev = rows.first().locator(tid('connections-evidence'))
    await ev.waitFor({ state: 'visible' })
    evidence = clean(await ev.textContent())
    groupRows = await ev.locator(tid('connections-group')).count()
  }
  const candidates: Shown['candidates'] = []
  const cands = sec.locator(tid('connections-candidate'))
  for (let k = 0; k < await cands.count(); k++) {
    const r = cands.nth(k)
    const c = { count: Number(await r.getAttribute('data-count')), text: clean(await r.textContent()) }
    await clearSelection(s.page)
    await r.locator('button').click()
    candidates.push({ ...c, picks: await picked() })
    await s.page.locator(tid('outline-geometry-file')).click()
    await sec.waitFor({ state: 'visible' })
  }
  const head = sec.locator(tid('connections-headline'))
  const sum = sec.locator(tid('connections-summary'))
  return {
    status: await sec.getAttribute('data-status'), groups: await num('groups'), joints: await num('joints'), seated: await num('seated'),
    bodies: await num('bodies'), other: await num('other'), headline: clean(await head.textContent()),
    summary: (await sum.count()) ? clean(await sum.textContent()) : '', families, evidence, group_rows: groupRows, candidates,
    settings_unchanged: JSON.stringify(await store(s.page, `(s) => s.settings`)) === before,
  }
}

async function check(id: string, fn: (L: Loaded, got: Shown) => { ok: boolean; expected: unknown }) {
  const meta = { id: `ui/server/connections/${id}`, feature: 'ui.connections', geometry: id }
  let L: Loaded
  try { L = await loadCorpus(s, id) } catch (e) { if (e instanceof ImportFailed) { await blockedRows([meta], e); return } throw e }
  await row(s, meta, async () => {
    const got = await read()
    const { ok, expected } = fn(L, got)
    return { status: ok ? 'pass' : 'fail', expected, actual: got, evidence: [await shot(s.page, `server-${id}-connections`)] }
  })
}

interface TruthGroup { kind: string; bolt: string; nut: string | null; washers: string[] }

T('ui/server/connections/J07', () => check('J07', (L, got) => {
  const truth = (entry('J07').truth as unknown as { fasteners: { groups: TruthGroup[]; counts: Record<string, number> } }).fasteners
  const bodiesOf = (kind: string) => sorted(truth.groups.filter((g) => g.kind === kind).flatMap((g) => [g.bolt, ...(g.nut ? [g.nut] : []), ...g.washers]).map((k) => L.tag(k)))
  const expected = {
    status: 'done', groups: truth.counts.groups, joints: truth.counts.groups, seated: 0, bodies: truth.counts.fastener_bodies, other: 0,
    headline: 'Connections · 9 bolted joints',
    families: [{ kind: 'bolt_nut', count: truth.counts.bolt_nut, name: 'Hex_bolt_M10x40', picks: bodiesOf('bolt_nut') },
      { kind: 'stud_nut', count: truth.counts.stud_nut, name: 'Stud_M10x33', picks: bodiesOf('stud_nut') }],
    evidence_says: ['named "Hex_bolt_M10x40"', 'shank diameter 10', 'ends in the nut Hex_nut_M10', 'Flange_A'], group_rows: 8,
  }
  const ok = got.status === 'done' && got.groups === 9 && got.joints === 9 && got.seated === 0 && got.bodies === 34 && got.other === 0
    && got.headline === expected.headline && got.summary.includes('34 fastener bodies in 9 pre-selected groups') && got.summary.includes('read-only')
    && got.families.length === 2
    && expected.families.every((f, k) => got.families[k].kind === f.kind && got.families[k].count === f.count && got.families[k].text.includes(f.name)
      && got.families[k].picks.join() === f.picks.join())
    && got.families[0].picks.length === 32 && got.families[1].picks.length === 2
    && expected.evidence_says.every((w) => got.evidence.includes(w)) && got.group_rows === 8
    && got.candidates.length === 0 && got.settings_unchanged
  return { ok, expected }
}))

T('ui/server/connections/G01', () => check('G01', (L, got) => {
  const fam = (entry('G01').truth as unknown as { instancing: { families: { name: string; bodies: string[] }[] } }).instancing.families.find((f) => f.name === 'M5_bolt')!
  const bolts = sorted(fam.bodies.map((k) => L.tag(k)))
  const expected = { status: 'done', groups: 0, other: 12, headline: 'Connections · No bolted joint found', candidate: { count: 12, name: 'M5_bolt', picks: bolts, says: ['by name and shape', 'head does not bear'] } }
  const c = got.candidates[0]
  const ok = got.status === 'done' && got.groups === 0 && got.joints === 0 && got.bodies === 0 && got.other === 12 && got.headline === expected.headline
    && got.families.length === 0 && got.candidates.length === 1 && c.count === 12 && c.text.includes('M5_bolt') && c.picks.join() === bolts.join()
    && expected.candidate.says.every((w) => c.text.includes(w)) && got.settings_unchanged
  return { ok, expected }
}))
