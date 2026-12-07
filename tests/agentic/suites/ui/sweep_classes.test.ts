/** Wave B PR-B1, UI lane (always the FastAPI backend): the outline and the inspector show the sweep class of a body,
 * and for a body that is not sweepable the reason and the face in the way.
 *
 * Oracle: the manifest. `mesh_expect.sweep_class` gives the class of every body (declared in the corpus generator
 * from how the part is built), and the locators name the faces:
 *   A06 bar          one-to-one along X; the ends are the locators `fixed_end` and `tip`, the other 4 faces are sides
 *   H01 stepped shaft stacked along X; three segments, so 4 cap levels (the two ends and the two shoulders)
 *   H07 plate + boss  not sweepable; the face in the way is one of the round faces (`hole`, `boss_wall`, `bore`)
 * The page is read through its test ids; the face buttons are checked by what they select. */
import { after, test } from 'node:test'
import { entry } from '../../harness/index.ts'
import { ImportFailed, blockedRows, clearSelection, loadCorpus, openUi, row, selected, shot, sorted, tid, uiResults, type Loaded, type UiSession } from './ui_lib.ts'
import { withBrowserLock } from '../../harness/index.ts'

let s = null as unknown as UiSession
let release: (() => void) | null = null
async function init() {
  if (s) return
  await new Promise<void>((ok) => { void withBrowserLock(() => new Promise<void>((r) => { release = r; ok() })) })
  s = await openUi('server')
}
const T = (name: string, fn: () => Promise<void>) => test(name, async () => { await init(); await fn() })
after(async () => { await s?.close(); release?.(); uiResults().flush() })

interface Shown {
  outline: { text: string; class: string | null; axis: string | null; title: string | null }
  panel: { class: string | null; analysed: string | null; axis: string | null; reason: string | null }
  line: string; why: string
  source: number[]; target: number[]; sides: number[]; linking: number; levels: number | null
  blocking: { count: number; faces: number[] } | null
  summary: string
}

const text = async (id: string) => ((await s.page.locator(tid(id)).first().textContent()) ?? '').replace(/\s+/g, ' ').trim()

/** what a face button of the sweep rows selects (empty when the row has no such button) */
async function picks(id: string): Promise<number[]> {
  const b = s.page.locator(tid(id))
  if (!(await b.count())) return []
  await clearSelection(s.page)
  await b.first().click()
  const sel = await selected(s.page)
  return sel.every((e) => e.dim === 2) ? sorted(sel.map((e) => e.tag)) : [-1]
}

async function read(L: Loaded): Promise<Shown> {
  const body = L.topo.bodies[0].tag
  const tag = s.page.locator(tid('outline-body', { 'body-tag': body })).locator(tid('outline-body-sweep'))
  const outline = { text: ((await tag.textContent()) ?? '').trim(), class: await tag.getAttribute('data-class'), axis: await tag.getAttribute('data-axis'), title: await tag.getAttribute('title') }
  await s.page.locator(tid('outline-body', { 'body-tag': body })).click()
  const panel = s.page.locator(tid('body-sweep'))
  await panel.waitFor({ state: 'visible' })
  const attrs = { class: await panel.getAttribute('data-class'), analysed: await panel.getAttribute('data-analysed'), axis: await panel.getAttribute('data-axis'), reason: await panel.getAttribute('data-reason') }
  const line = await text('body-sweep-line')
  const why = await text('body-sweep-why')
  const linkBtn = s.page.locator(tid('body-sweep-linking'))
  const linking = (await linkBtn.count()) ? Number(await linkBtn.getAttribute('data-count')) : 0
  const lv = s.page.locator(tid('body-sweep-levels'))
  const levels = (await lv.count()) ? Number(await lv.first().getAttribute('data-value')) : null
  const source = await picks('body-sweep-source')
  await s.page.locator(tid('outline-body', { 'body-tag': body })).click()
  const target = await picks('body-sweep-target')
  await s.page.locator(tid('outline-body', { 'body-tag': body })).click()
  const sides = await picks('body-sweep-sides')
  await s.page.locator(tid('outline-body', { 'body-tag': body })).click()
  const blockBtn = s.page.locator(tid('body-sweep-blocking'))
  let blocking: Shown['blocking'] = null
  if (await blockBtn.count()) {
    const count = Number(await blockBtn.getAttribute('data-count'))
    blocking = { count, faces: await picks('body-sweep-blocking') }
  }
  // the geometry panel sums the bodies up
  await s.page.locator(tid('outline-geometry-file')).click()
  const sum = s.page.locator(tid('geometry-sweep'))
  await sum.waitFor({ state: 'visible' })
  const summary = ((await sum.textContent()) ?? '').replace(/\s+/g, ' ').trim()
  await s.page.locator(tid('outline-body', { 'body-tag': body })).click()
  await panel.waitFor({ state: 'visible' })
  return { outline, panel: attrs, line, why, source, target, sides, linking, levels, blocking, summary }
}

const declared = (id: string) => (entry(id).mesh_expect as unknown as { sweep_class: Record<string, string[]> }).sweep_class.step[0]

async function check(id: string, fn: (L: Loaded, got: Shown) => { ok: boolean; expected: unknown }) {
  const meta = { id: `ui/server/sweep/${id}`, feature: 'ui.sweep_class', geometry: id }
  let L: Loaded
  try { L = await loadCorpus(s, id) } catch (e) { if (e instanceof ImportFailed) { await blockedRows([meta], e); return } throw e }
  await row(s, meta, async () => {
    const got = await read(L)
    const { ok, expected } = fn(L, got)
    return { status: ok ? 'pass' : 'fail', expected, actual: got, evidence: [await shot(s.page, `server-${id}-sweep-class`)] }
  })
}

T('ui/server/sweep/A06', () => check('A06', (L, got) => {
  const ends = sorted([L.tag('fixed_end'), L.tag('tip')])
  const all = sorted(L.topo.faces.map((f) => f.tag))
  const sides = all.filter((t) => !ends.includes(t))
  const expected = { class: declared('A06'), outline: '1:1 X', line: 'Sweepable: one-to-one along X', ends, sides, linking_edges: 4, summary: '1 of 1 body sweepable (1 one-to-one)' }
  const ok = expected.class === 'one_to_one' && got.panel.class === 'one_to_one' && got.panel.analysed === 'true' && got.panel.axis === 'X' && got.panel.reason === ''
    && got.outline.text === expected.outline && got.outline.class === 'one_to_one' && got.outline.axis === 'X'
    && got.line.includes(expected.line) && got.why.length > 0
    && got.source.length === 1 && got.target.length === 1 && sorted([...got.source, ...got.target]).join() === ends.join()
    && got.sides.join() === sides.join() && got.linking === 4 && got.levels === null && got.blocking === null
    && got.summary.includes(expected.summary)
  return { ok, expected }
}))

T('ui/server/sweep/H01', () => check('H01', (L, got) => {
  const caps = sorted(['fixed_end', 'tip', 'shoulder_1', 'shoulder_2'].map((n) => L.tag(n)))
  const all = sorted(L.topo.faces.map((f) => f.tag))
  const sides = all.filter((t) => !caps.includes(t))
  const expected = { class: declared('H01'), outline: 'stack X', line: 'Sweepable: stacked along X, 4 cap levels', caps, sides, cap_levels: 4, summary: '1 of 1 body sweepable (1 stacked)' }
  const ok = expected.class === 'stacked' && got.panel.class === 'stacked' && got.panel.analysed === 'true' && got.panel.axis === 'X'
    && got.outline.text === expected.outline && got.outline.class === 'stacked'
    && got.line.includes(expected.line) && got.levels === 4
    && sorted([...got.source, ...got.target]).join() === caps.join() && got.sides.join() === sides.join() && got.sides.length === 3
    && got.linking === 3 && got.blocking === null && got.summary.includes(expected.summary)
  return { ok, expected }
}))

T('ui/server/sweep/H07', () => check('H07', (L, got) => {
  const round = sorted(['hole', 'boss_wall', 'bore'].map((n) => L.tag(n)))
  const expected = { class: declared('H07'), outline: 'no sweep', line: 'Not sweepable', reason: 'round_imprint_on_wall', face_in_the_way_one_of: round, why_says: ['round', 'face'], summary: '0 of 1 body sweepable' }
  const face = got.blocking?.faces ?? []
  const ok = expected.class === 'none' && got.panel.class === 'none' && got.panel.analysed === 'true' && got.panel.reason === expected.reason
    && got.outline.text === expected.outline && got.outline.class === 'none' && (got.outline.title ?? '').includes('Not sweepable')
    && got.line.includes(expected.line) && !got.line.includes('Sweepable:')
    && got.why.toLowerCase().includes('round') && face.length === 1 && got.why.includes(`face ${face[0]}`) && round.includes(face[0])
    && got.blocking?.count === 1 && got.source.length === 0 && got.target.length === 0 && got.sides.length === 0 && got.linking === 0
    && got.summary.includes(expected.summary)
  return { ok, expected }
}))
