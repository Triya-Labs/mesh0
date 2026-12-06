/** Wave A PR-A2, UI lane (always the FastAPI backend): the outline groups the copies of one shape for corpus part G01
 * (instanced import, large-assembly mode), the inspector names the shape, the count and the prototype, and the
 * Interfaces panel says "checking" while the follow-on interface stage runs.
 *
 * Oracle: the manifest's `instancing` truth of G01 (the generator places 12 bolts and 4 blocks by construction and
 * leaves the plate and the mirrored brackets unique). The import is switched to the instanced path through the UI
 * (Healing & units, Large-assembly mode On, Re-import geometry), so the page also takes the geometry when the job
 * reports it ready and the final report when the interface stage ends. */
import { after, test } from 'node:test'
import { asTessellation, entry, locate, withBrowserLock, type Locator } from '../../harness/index.ts'
import { ImportFailed, blockedRows, clearSelection, loadCorpus, openUi, row, selected, shot, sorted, store, tid, uiResults, waitStore, type Loaded, type UiSession } from './ui_lib.ts'

/** manifest truth: families name their bodies by locator key (file order), `unique` are the bodies no other body repeats */
interface Truth { prototypes: number; families: { name: string; count: number; bodies: string[] }[]; unique: string[] }

let s = null as unknown as UiSession
let release: (() => void) | null = null
async function init() {
  if (s) return
  await new Promise<void>((ok) => { void withBrowserLock(() => new Promise<void>((r) => { release = r; ok() })) })
  s = await openUi('server')
}
const T = (name: string, fn: () => Promise<void>) => test(name, async () => { await init(); await fn() })
after(async () => { await s?.close(); release?.(); uiResults().flush() })

const groups = () => s.page.locator(tid('outline-instance-group')).evaluateAll((els) => els.map((e) => ({ label: (e.textContent ?? '').trim(), prototype: Number(e.getAttribute('data-prototype')), count: Number(e.getAttribute('data-count')) })))
const bodyRows = () => s.page.locator(tid('outline-body')).evaluateAll((els) => els.map((e) => ({ tag: Number(e.getAttribute('data-body-tag')), name: (e.textContent ?? '').trim() })))

T('ui/server/instances/G01', async () => {
  const metas = ['outline-groups', 'inspector', 'interfaces-checking'].map((k) => ({ id: `ui/server/instances/${k}/G01`, feature: k === 'interfaces-checking' ? 'ui.interfaces_status' : 'ui.instances', geometry: 'G01' }))
  let L: Loaded
  try { L = await loadCorpus(s, 'G01') } catch (e) { if (e instanceof ImportFailed) { await blockedRows(metas, e); return } throw e }
  const truth = (entry('G01').truth as unknown as { instancing: Truth }).instancing
  const total = L.topo.bodies.length
  const copies = truth.families.reduce((n, f) => n + f.count, 0)
  const before = { groups: await groups(), bodies: (await bodyRows()).length, instancing: L.topo.instancing ?? null }

  // switch the import to the instanced path through the UI; watch the Interfaces panel while the job runs
  await s.page.locator(tid('outline-healing')).click()
  await s.page.locator(tid('healing-large-assembly')).selectOption('on')
  let sawChecking = false
  const watch = (async () => {
    const t0 = Date.now()
    while (Date.now() - t0 < 90_000) {
      const st = await store<{ status: string | null; done: boolean }>(s.page, `(s) => ({ status: s.topology?.interface_status ?? null, done: !!s.topology?.instancing?.enabled && s.topology.interface_status !== 'checking' && Object.keys(s.watchers).length === 0 })`)
      if (st.status === 'checking') sawChecking = true
      if (st.done) return
      await s.page.waitForTimeout(40)
    }
  })()
  await s.page.locator(tid('healing-reimport')).click()
  await watch
  let ready = true
  try { await waitStore(s.page, `(s) => !!s.topology?.instancing?.enabled && s.topology.interface_status === 'done' && Object.keys(s.watchers).length === 0`, null, 30_000) } catch { ready = false }
  if (!ready) {
    const why = await store<unknown>(s.page, `(s) => ({ geometry: s.project?.geometry, instancing: s.topology?.instancing ?? null, interface_status: s.topology?.interface_status ?? null, kernel: s.topology?.kernel ?? null })`)
    await blockedRows(metas, new Error(`the instanced re-import of G01 did not finish in the page: ${JSON.stringify(why).slice(0, 600)}`))
    return
  }
  // a re-import ends with the "controls after rebuilding the geometry" report: close it
  const dialog = s.page.getByRole('dialog')
  await dialog.waitFor({ state: 'visible', timeout: 5_000 }).catch(() => undefined)
  if (await dialog.count()) { await s.page.keyboard.press('Escape'); await dialog.waitFor({ state: 'hidden', timeout: 5_000 }).catch(() => undefined) }
  const topo = await s.driver.topology(L.pid)
  const tess = asTessellation(await s.driver.tessellation(L.pid))
  const locs = (L.entry.locators ?? {}) as Record<string, Locator>
  /** tag of a body of the re-imported model, by its manifest locator (a point inside it) */
  const tagOf = (name: string) => locate(topo, locs[name], tess).tag

  await row(s, metas[0], async () => {
    const want = truth.families.map((f) => ({ label: `${f.name} × ${f.count}`, count: f.count })).sort((a, b) => a.label.localeCompare(b.label))
    const got = await groups()
    const lone = await bodyRows()
    // open the largest family: its members appear as body rows under the group
    const big = [...truth.families].sort((a, b) => b.count - a.count)[0]
    const g = s.page.locator(tid('outline-instance-group', { count: big.count })).first()
    await g.locator('button').first().click()
    const opened = await bodyRows()
    const proto = Number(await g.getAttribute('data-prototype'))
    const members = topo.bodies.filter((b) => b.prototype === proto).map((b) => b.tag)
    // the truth names the bodies by locator: the tags the rows must carry
    const uniqueTags = sorted(truth.unique.map(tagOf))
    const bigTags = sorted(big.bodies.map(tagOf))
    // a click on the group selects every body of the family
    await clearSelection(s.page)
    await g.click()
    const sel = await selected(s.page)
    const ok = before.groups.length === 0 && before.bodies === total
      && JSON.stringify(got.map((x) => ({ label: x.label, count: x.count })).sort((a, b) => a.label.localeCompare(b.label))) === JSON.stringify(want)
      && lone.length === total - copies && sorted(lone.map((r) => r.tag)).join() === uniqueTags.join()
      && opened.length === total - copies + big.count && sorted(members).join() === bigTags.join() && bigTags.every((t) => opened.some((r) => r.tag === t))
      && sel.every((e) => e.dim === 3) && sorted(sel.map((e) => e.tag)).join() === bigTags.join()
    return {
      status: ok ? 'pass' : 'fail',
      expected: { plain_import: { groups: 0, body_rows: total }, groups: want, single_body_rows: uniqueTags, rows_after_opening_largest: total - copies + big.count, members_of_largest: bigTags, selected_by_group_click: bigTags },
      actual: { plain_import: { groups: before.groups.length, body_rows: before.bodies, instancing: before.instancing }, groups: got, single_body_rows: lone, rows_after_opening_largest: opened.length, members_of_largest: sorted(members), selected_by_group_click: sorted(sel.map((e) => e.tag)) },
      evidence: [await shot(s.page, 'server-G01-instance-groups')],
    }
  })

  await row(s, metas[1], async () => {
    const big = [...truth.families].sort((a, b) => b.count - a.count)[0]
    const g = s.page.locator(tid('outline-instance-group', { count: big.count })).first()
    const proto = Number(await g.getAttribute('data-prototype'))
    const byTag = new Map(topo.bodies.map((b) => [b.tag, b]))
    const members = big.bodies.map((n) => byTag.get(tagOf(n))!)
    const third = members[2]
    if ((await g.getAttribute('data-open')) !== 'true') await g.locator('button').first().click()
    await s.page.locator(tid('outline-body', { 'body-tag': third.tag })).click()
    const panel = s.page.locator(tid('body-instance'))
    await panel.waitFor({ state: 'visible' })
    const copy = { prototype: Number(await panel.getAttribute('data-prototype')), count: Number(await panel.getAttribute('data-count')), text: ((await panel.textContent()) ?? '').replace(/\s+/g, ' ') }
    const ev = await shot(s.page, 'server-G01-instance-inspector')
    // a body that is the only one of its shape shows no instance rows
    const lone = tagOf(truth.unique[0])
    await s.page.locator(tid('outline-body', { 'body-tag': lone })).click()
    await s.page.waitForTimeout(100)
    const loneRows = await s.page.locator(tid('body-instance')).count()
    // the geometry panel gives the number of distinct shapes
    await s.page.locator(tid('outline-geometry-file')).click()
    const sum = s.page.locator(tid('geometry-instancing'))
    await sum.waitFor({ state: 'visible' })
    const summary = { prototypes: Number(await sum.getAttribute('data-prototypes')), bodies: Number(await sum.getAttribute('data-bodies')) }
    const ok = copy.prototype === members[0].tag && proto === members[0].tag && copy.count === big.count && copy.text.includes(`${big.name} × ${big.count}`) && copy.text.includes(`3 of ${big.count}`) && copy.text.includes(members[0].name)
      && loneRows === 0 && summary.prototypes === truth.prototypes && summary.bodies === total
    return {
      status: ok ? 'pass' : 'fail',
      expected: { body: third.name, shape: `${big.name} × ${big.count}`, position: `3 of ${big.count}`, copy_of: members[0].name, instance_rows_for_unique_body: 0, summary: { prototypes: truth.prototypes, bodies: total } },
      actual: { copy, instance_rows_for_unique_body: loneRows, summary },
      evidence: [ev],
    }
  })

  await row(s, metas[2], async () => {
    // the final report: the panel lists what the follow-on stage found
    await s.page.locator(tid('outline-geometry-file')).click()
    const sec = s.page.locator(tid('interfaces-section'))
    await sec.waitFor({ state: 'visible' })
    const done = { status: await sec.getAttribute('data-status'), interfaces: Number(await sec.getAttribute('data-interfaces')), gaps: Number(await sec.getAttribute('data-gaps')) }
    // the same page with a report that is still in the "checking" state (the service's own report with only the
    // status and the lists the follow-on stage fills changed): the panel must say so and must not claim "no interfaces"
    const url = `**/api/projects/${L.pid}/geometry/topology`
    await s.page.route(url, async (route) => {
      const res = await route.fetch()
      const body = JSON.parse((await res.text()).replace(/\bNaN\b/g, 'null')) as Record<string, unknown>
      await route.fulfill({ response: res, json: { ...body, interface_status: 'checking', interfaces: [], gaps: [] } })
    })
    await s.page.reload({ waitUntil: 'load' })
    await waitStore(s.page, `(s) => !!s.topology && !!s.tessellation && !s.geometryLoading`, null, 60_000)
    await s.page.locator(tid('outline-geometry-file')).click()
    await sec.waitFor({ state: 'visible' })
    const checking = { status: await sec.getAttribute('data-status'), text: ((await sec.textContent()) ?? '').replace(/\s+/g, ' ') }
    const ev = await shot(s.page, 'server-G01-interfaces-checking')
    await s.page.unroute(url)
    await s.page.reload({ waitUntil: 'load' })
    await waitStore(s.page, `(s) => !!s.topology && !!s.tessellation && !s.geometryLoading`, null, 60_000)
    await s.page.locator(tid('outline-geometry-file')).click()
    await sec.waitFor({ state: 'visible' })
    const again = await sec.getAttribute('data-status')
    const ok = done.status === 'done' && done.interfaces === topo.interfaces.length && done.gaps === topo.gaps.length && topo.interface_status === 'done'
      && checking.status === 'checking' && /Checking interfaces/.test(checking.text) && !/do not touch|interfaces found/.test(checking.text) && again === 'done'
    return {
      status: ok ? 'pass' : 'fail',
      expected: { final: { status: 'done', interfaces: topo.interfaces.length, gaps: topo.gaps.length }, while_checking: { status: 'checking', says: 'Checking interfaces…', claims_a_result: false }, after: 'done' },
      actual: { final: done, while_checking: checking, after: again },
      metrics: { checking_seen_during_the_real_job: sawChecking ? 'yes' : 'no' },
      notes: 'The "checking" state of the real job lasts about a second on G01, so whether the page showed it during the re-import is recorded as a metric, not gated; the gated check serves the service\'s report with interface_status "checking".',
      evidence: [ev],
    }
  })
})
