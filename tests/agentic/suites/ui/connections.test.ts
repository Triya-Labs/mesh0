/** Wave D PR-D5 and PR-D6, UI lane (always the FastAPI backend): the Connections panel of the geometry inspector.
 *
 * Oracle: the manifest.
 *   J07 bolted flange pair  `truth.fasteners`: 9 joints (8 bolt + nut, 1 stud + nut), 34 fastener bodies. The panel
 *                           shows two rows (the eight bolts share a name), each opens to the evidence (name, shape,
 *                           context) and its groups; "select the fastener bodies" of a row selects exactly the bolts,
 *                           washers and nuts the manifest lists for those joints.
 *   G01 instanced assembly  the 12 bolts (`truth.instancing.families`) stand 1 mm above the plate: listed as
 *                           candidates with the reason, none pre-selected, no joint claimed.
 *   J07 idealised (PR-D6)   one click on "Idealise selected" accepts the nine joints the import pre-selected (nothing
 *                           is in the settings before the click): two choices (M10 bolts x 8, M10 studs x 1), 34
 *                           bodies leave the mesh, the preload shown is the rule's 25,200 N; a preload typed for the
 *                           stud is saved. The flange pair is listed as one mesh (shared nodes, no choice). Generate:
 *                           the mesh panel says 9 beam bolts and 34 bodies left out, and the deck the API serves for
 *                           that mesh has 9 *PRE-TENSION SECTION, 18 *COUPLING and names the typed preload.
 * The page is read through its test ids; the buttons are checked by what they select. Reading the panel changes
 * nothing: the saved settings are the same before and after; only "Idealise selected" writes to them. */
import { after, test } from 'node:test'
import { entry, withBrowserLock } from '../../harness/index.ts'
import { ImportFailed, blockedRows, clearSelection, loadCorpus, openUi, row, selected, shot, sorted, store, tid, uiResults, waitStore, type Loaded, type UiSession } from './ui_lib.ts'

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
    && got.headline === expected.headline && got.summary.includes('34 fastener bodies in 9 pre-selected groups') && got.summary.includes('Nothing is idealised until you ask')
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

interface Choice { id: string | null; count: number; preload: number; source: string | null; text: string }

T('ui/server/connections/J07/idealise', async () => {
  const meta = { id: 'ui/server/connections/J07/idealise', feature: 'ui.connections_idealise', geometry: 'J07' }
  let L: Loaded
  try { L = await loadCorpus(s, 'J07') } catch (e) { if (e instanceof ImportFailed) { await blockedRows([meta], e); return } throw e }
  await row(s, meta, async () => {
    const page = s.page
    const accepted = () => store<number>(page, `(s) => ((s.settings.connections || {}).fasteners || []).reduce((n, f) => n + f.bolts.length, 0)`)
    await page.locator(tid('outline-geometry-file')).click()
    const sec = page.locator(tid('connections-section'))
    await sec.waitFor({ state: 'visible' })
    const button = sec.locator(tid('connections-idealise'))
    const before = { accepted: await accepted(), ticked: await sec.locator(`${tid('connections-pick')}:checked`).count(), to_idealise: Number(await button.getAttribute('data-count')),
      choices: await sec.locator(tid('connections-choices')).count() }
    await button.click()
    await waitStore(page, `(s) => ((s.settings.connections || {}).fasteners || []).length === 2 && !s.settingsDirty ? true : null`)
    const box = sec.locator(tid('connections-choices'))
    await box.waitFor({ state: 'visible' })
    const readChoices = async (): Promise<Choice[]> => {
      const out: Choice[] = []
      const rows = box.locator(tid('connections-choice'))
      for (let k = 0; k < await rows.count(); k++) {
        const r = rows.nth(k)
        out.push({ id: await r.getAttribute('data-id'), count: Number(await r.getAttribute('data-count')), preload: Number(await r.getAttribute('data-preload')),
          source: await r.getAttribute('data-preload-source'), text: clean(await r.textContent()) })
      }
      return out
    }
    const after = { accepted: await accepted(), bolts: Number(await box.getAttribute('data-bolts')), left_out: Number(await box.getAttribute('data-left-out')), choices: await readChoices(),
      families: await sec.locator(tid('connections-family')).evaluateAll((els) => els.map((e) => Number(e.getAttribute('data-idealised')))),
      to_idealise: Number(await button.getAttribute('data-count')) }
    // a preload typed for the stud
    const input = box.locator(`${tid('connections-choice')}[data-id="fst_M10_stud_nut"] ${tid('connections-preload')} input`)
    await input.fill('20000')
    await input.press('Enter')
    await waitStore(page, `(s) => ((s.settings.connections || {}).fasteners || []).some((f) => f.preload === 20000) && !s.settingsDirty ? true : null`)
    const typed = (await readChoices()).find((c) => c.id === 'fst_M10_stud_nut')
    // the two flanges share their nodes on this import: listed, with no choice
    const table = sec.locator(tid('connections-interfaces'))
    const interfaces = { rows: Number(await table.getAttribute('data-count')), separate: Number(await table.getAttribute('data-separate')),
      kinds: await table.locator(tid('connections-interface')).evaluateAll((els) => els.map((e) => e.getAttribute('data-kind'))), selects: await table.locator(tid('connections-interface-kind')).count() }
    const ev1 = await shot(page, 'server-J07-connections-idealised')
    // generate, and read the mesh panel and the deck of that mesh
    const n0 = await store<number>(page, `(s) => Object.values(s.jobs).filter((j) => j.kind === 'mesh').length`)
    await page.locator(tid('generate-mesh')).click()
    const job = await waitStore<{ status: string; error: string | null; mesh: string | null }>(page, `(s, m, n0) => {
      const mesh = Object.values(s.jobs).filter((j) => j.kind === 'mesh')
      if (mesh.length <= n0) return null
      const last = s.activeJobId ? s.jobs[s.activeJobId] : null
      if (Object.values(s.jobs).some((j) => j.status === 'running' || j.status === 'queued') || !last || last.kind !== 'mesh') return null
      if (last.status === 'succeeded' && (!s.meshBuffers || s.activeMeshId !== (last.result && last.result.mesh_id))) return null
      return { status: last.status, error: last.error || null, mesh: last.status === 'succeeded' ? s.activeMeshId : null }
    }`, n0, 180_000, 400)
    let panel: Record<string, unknown> = {}
    let deck = { pretension: 0, couplings: 0, beams: 0, typed_preload: false, bodies: [] as string[] }
    const evidence = [ev1]
    if (job.mesh) {
      await page.locator(`${tid('mesh-row')}[data-mesh-id="${job.mesh}"]`).click()
      const line = page.locator(tid('mesh-connections'))
      await line.waitFor({ state: 'visible' })
      panel = { bolts: Number(await line.getAttribute('data-bolts')), left_out: Number(await line.getAttribute('data-left-out')), contact_pairs: Number(await line.getAttribute('data-contact-pairs')),
        preload_total: Number(await line.getAttribute('data-preload-total')), text: clean(await line.textContent()) }
      const text = await (await fetch(`${s.api!.url}/api/projects/${L.pid}/meshes/${job.mesh}/export/inp`)).text()
      const count = (re: RegExp) => (text.match(re) ?? []).length
      deck = { pretension: count(/^\*PRE-TENSION SECTION/gm), couplings: count(/^\*COUPLING/gm), beams: count(/^\*ELEMENT, TYPE=B31/gm),
        typed_preload: text.replace(/\n\*\*\s+/g, ' ').includes('preload 20000 N (set by the user)'), bodies: [...text.matchAll(/^\*ELSET, ELSET=(BODY_\w+)/gm)].map((m) => m[1]).sort() }
      await page.getByText('Mesh generated').waitFor({ state: 'hidden', timeout: 15000 }).catch(() => undefined)   // the toast covers the top of the panel
      await line.scrollIntoViewIfNeeded()
      evidence.push(await shot(page, 'server-J07-connections-mesh'))
    }
    const expected = {
      before: { accepted: 0, ticked: 2, to_idealise: 9, choices: 0 },
      after: { accepted: 9, bolts: 9, left_out: 34, families: [8, 1], to_idealise: 0, choices: [{ id: 'fst_M10_bolt_nut', count: 8, preload: 25200, source: 'rule' }, { id: 'fst_M10_stud_nut', count: 1, preload: 25200, source: 'rule' }] },
      typed: { preload: 20000, source: 'user' }, interfaces: { separate: 0, selects: 0, flange_pair: 'merged' }, job: 'succeeded',
      panel: { bolts: 9, left_out: 34, contact_pairs: 0, preload_total: 8 * 25200 + 20000 },
      deck: { pretension: 9, couplings: 18, beams: 9, typed_preload: true, bodies: ['BODY_FLANGE_A', 'BODY_FLANGE_B'] },
    }
    const ok = before.accepted === 0 && before.ticked === 2 && before.to_idealise === 9 && before.choices === 0
      && after.accepted === 9 && after.bolts === 9 && after.left_out === 34 && after.families.join() === '8,1' && after.to_idealise === 0
      && after.choices.length === 2 && expected.after.choices.every((c, k) => after.choices[k].id === c.id && after.choices[k].count === c.count && after.choices[k].preload === c.preload && after.choices[k].source === c.source)
      && typed?.preload === 20000 && typed.source === 'user'
      && interfaces.rows >= 1 && interfaces.separate === 0 && interfaces.selects === 0 && interfaces.kinds.every((k) => k === 'merged')
      && job.status === 'succeeded' && panel.bolts === 9 && panel.left_out === 34 && panel.contact_pairs === 0 && panel.preload_total === expected.panel.preload_total
      && String(panel.text).includes('9 beam bolts') && String(panel.text).includes('34 fastener bodies left out')
      && deck.pretension === 9 && deck.couplings === 18 && deck.beams === 9 && deck.typed_preload && deck.bodies.join() === expected.deck.bodies.join()
    return { status: ok ? 'pass' : 'fail', expected, actual: { before, after, typed, interfaces, job, panel, deck }, evidence }
  })
})
