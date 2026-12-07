/** Wave B PR-B5, UI lane (always the FastAPI backend): hex meshing in an assembly. The body panel offers the mesh
 * method of a single body, the choice is saved with the project, and a hex mesh of the C04 assembly shows which
 * bodies were swept, which keep tetrahedra and why, and the ties to the neighbours.
 *
 * Oracle: the settings and the mesh summary the API serves for what the page did, and the part. C04 is a base plate
 * with two blocks standing on it, each a box. With tetrahedra chosen for block1, the base and block2 are swept as
 * blocks of one conformal mesh (PR-B4: touching sweepable bodies share their nodes), and block1 is tied to the base.
 * The page is read through its test ids. */
import { after, test } from 'node:test'
import { withBrowserLock } from '../../harness/index.ts'
import { ImportFailed, blockedRows, loadCorpus, openUi, row, shot, store, tid, uiResults, waitStore, type Loaded, type UiSession } from './ui_lib.ts'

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

interface Choice { id: string; method: string; enabled?: boolean; bodies: { dim: number; tag: number; fingerprint?: { size: number } | null }[] }
interface Summary {
  num_elements: number
  element_counts: Record<string, number>
  warnings: string[]
  hex?: { method: string; bodies?: number; swept_bodies?: number; tet_bodies?: number; hex_fraction?: number; ties?: number; chosen_tet_bodies?: number }
  per_body: { tag: number; elements: number; method?: string; method_chosen?: string; reason?: { code: string; text: string }; conformal_with?: number[] }[]
}

async function generate(): Promise<{ status: string; error: string | null; mesh: string | null }> {
  const n0 = await store<number>(s.page, `(s) => Object.values(s.jobs).filter((j) => j.kind === 'mesh').length`)
  await s.page.locator(tid('generate-mesh')).click()
  return waitStore(s.page, `(s, m, n0) => {
    const mesh = Object.values(s.jobs).filter((j) => j.kind === 'mesh')
    if (mesh.length <= n0) return null
    const last = s.activeJobId ? s.jobs[s.activeJobId] : null
    if (Object.values(s.jobs).some((j) => j.status === 'running' || j.status === 'queued') || !last || last.kind !== 'mesh') return null
    if (last.status === 'succeeded' && (!s.meshBuffers || s.activeMeshId !== (last.result && last.result.mesh_id))) return null
    return { status: last.status, error: last.error || null, mesh: s.activeMeshId }
  }`, n0, 120_000, 400)
}

const choices = (page: UiSession['page']) => store<Choice[]>(page, `(s) => (s.settings.hex_methods ?? []).map((h) => ({ id: h.id, method: h.method, enabled: h.enabled, bodies: h.bodies.map((e) => ({ dim: e.dim, tag: e.tag, fingerprint: e.fingerprint ? { size: e.fingerprint.size } : null })) }))`)

T('ui/server/hex_assemblies/C04', async () => {
  const metas = [
    { id: 'ui/server/hex_assemblies/C04/body_method', feature: 'ui.body_mesh_method', geometry: 'C04' },
    { id: 'ui/server/hex_assemblies/C04/mesh', feature: 'ui.hex_assembly_report', geometry: 'C04' },
    { id: 'ui/server/hex_assemblies/C04/back_to_settings', feature: 'ui.body_mesh_method', geometry: 'C04' },
  ]
  let L: Loaded
  try { L = await loadCorpus(s, 'C04') } catch (e) { if (e instanceof ImportFailed) { await blockedRows(metas, e); return } throw e }
  const page = s.page
  const [base, block1, block2] = [L.tag('base'), L.tag('block1'), L.tag('block2')]
  const control = page.locator(tid('body-mesh-method'))
  const volume = L.topo.bodies.find((b) => b.tag === block1)!.volume

  // the body panel: a body follows the mesh settings until a method is chosen for it; the choice is saved
  await row(s, metas[0], async () => {
    await page.locator(tid('outline-global-settings')).click()
    await page.locator('button[title^="Hexahedral: swept"]').click()
    await page.locator(tid('hex-note')).waitFor({ state: 'visible' })
    await page.locator(tid('outline-body', { 'body-tag': block1 })).click()
    await control.waitFor({ state: 'visible', timeout: 10_000 })
    const before = { value: await control.getAttribute('data-value'), options: (await control.locator('option').allTextContents()).map(clean), stored: await choices(page) }
    await control.locator('select').selectOption('tet')
    await page.locator(tid('body-mesh-method', { value: 'tet' })).waitFor({ state: 'visible', timeout: 5_000 })
    await waitStore(page, `(s) => !s.settingsDirty`, null, 15_000)
    const stored = await choices(page)
    const saved = ((await s.driver.getSettings(L.pid)) as unknown as { hex_methods?: Choice[] }).hex_methods ?? []
    const hint = clean(await control.locator('xpath=preceding-sibling::span//span[@title]').first().getAttribute('title').catch(() => ''))
    const ev = await shot(page, 'server-C04-body-mesh-method')
    // the other block still follows the settings
    await page.locator(tid('outline-body', { 'body-tag': block2 })).click()
    await page.locator(tid('body-mesh-method', { value: 'default' })).waitFor({ state: 'visible', timeout: 5_000 })
    const expected = {
      before: { value: 'default', options: ['As the mesh settings (swept hexahedra)', 'Swept hexahedra', 'Tetrahedra'], stored: [] },
      after: { stored: [{ method: 'tet', bodies: [block1] }], saved: [{ method: 'tet', bodies: [block1], fingerprint_size: volume }], hint_says: 'keeps tetrahedra while the other bodies are swept', other_block: 'default' },
    }
    const one = (list: Choice[]) => list.length === 1 && list[0].method === 'tet' && list[0].bodies.length === 1 && list[0].bodies[0].dim === 3 && list[0].bodies[0].tag === block1
    const ok = before.value === 'default' && JSON.stringify(before.options) === JSON.stringify(expected.before.options) && before.stored.length === 0
      && one(stored) && one(saved) && Math.abs((saved[0].bodies[0].fingerprint?.size ?? 0) - volume) <= 1e-6 * volume && hint.includes(expected.after.hint_says)
    return { status: ok ? 'pass' : 'fail', expected, actual: { before, after: { stored, saved, hint: hint.slice(0, 200) } }, evidence: [ev] }
  })

  // the mesh: the base and block2 swept as one conformal mesh, block1 with tetrahedra as chosen and tied to the base
  await row(s, metas[1], async () => {
    const job = await generate()
    if (job.status !== 'succeeded' || !job.mesh) return { status: 'fail', expected: { mesh_job: 'succeeded' }, actual: job }
    const m = await s.driver.mesh(L.pid, job.mesh) as unknown as Summary
    const by = Object.fromEntries(m.per_body.map((b) => [b.tag, b]))
    const line = page.locator(tid('mesh-hex'))
    await line.waitFor({ state: 'visible', timeout: 10_000 })
    const panel = { swept: Number(await line.getAttribute('data-swept')), tets: Number(await line.getAttribute('data-tets')), text: clean(await line.textContent()) }
    const ev1 = await shot(page, 'server-C04-hex-assembly-mesh')
    const st = await store<{ open: boolean; tab: string }>(page, `(s) => ({ open: s.dockOpen, tab: s.dockTab })`)
    if (!(st.open && st.tab === 'statistics')) await page.locator(tid('dock-tab-statistics')).click()
    const stat = async (tag: number) => {
      const el = page.locator(tid('body-hex', { body: tag }))
      await el.waitFor({ state: 'visible', timeout: 10_000 })
      return { method: await el.getAttribute('data-method'), chosen: await el.getAttribute('data-chosen'), warning: ((await el.getAttribute('class')) ?? '').includes('text-warning'), text: clean(await el.textContent()) }
    }
    const stats = { base: await stat(base), block1: await stat(block1), block2: await stat(block2) }
    const ev2 = await shot(page, 'server-C04-hex-assembly-statistics')
    const expected = {
      summary: { hex: { method: 'auto', swept_bodies: 2, tet_bodies: 1, chosen_tet_bodies: 1, ties: 1 }, base: { method: 'sweep', conformal_with: [block2] }, block1: { method: 'tet', reason: 'chosen', method_chosen: 'tet' },
        block2: { method: 'sweep', conformal_with: [base] }, warning_says: ['joined by a tie (*TIE)', 'blocks of one conformal mesh'] },
      mesh_panel: { swept: 2, tets: 1, text: ['2 of 3 bodies swept', '1 with tetrahedra as chosen', '1 tie to neighbours'] },
      statistics: { base: { method: 'sweep', chosen: '', warning: false, text: ['swept', `one mesh with body ${block2}`] }, block1: { method: 'tet', chosen: 'tet', warning: false, text: 'tetrahedra (chosen for this body)' },
        block2: { method: 'sweep', warning: false, text: ['swept', `one mesh with body ${base}`] } },
    }
    const summaryOk = m.hex?.method === 'auto' && m.hex.swept_bodies === 2 && m.hex.tet_bodies === 1 && m.hex.chosen_tet_bodies === 1 && m.hex.ties === 1
      && by[base]?.method === 'sweep' && JSON.stringify(by[base].conformal_with) === JSON.stringify([block2]) && by[block1]?.method === 'tet' && by[block1].reason?.code === 'chosen' && by[block1].method_chosen === 'tet'
      && by[block2]?.method === 'sweep' && JSON.stringify(by[block2].conformal_with) === JSON.stringify([base])
      && expected.summary.warning_says.every((t) => m.warnings.some((w) => w.includes(t))) && !m.warnings.some((w) => w.includes('not swept'))
      && Object.keys(m.element_counts).sort().join() === 'C3D10,C3D20R' && m.element_counts.C3D20R === by[base].elements + by[block2].elements
    const ok = summaryOk && panel.swept === 2 && panel.tets === 1 && expected.mesh_panel.text.every((w) => panel.text.includes(w))
      && stats.base.method === 'sweep' && stats.base.chosen === '' && !stats.base.warning && expected.statistics.base.text.every((w) => stats.base.text.includes(w))
      && stats.block1.method === 'tet' && stats.block1.chosen === 'tet' && !stats.block1.warning && stats.block1.text.includes(expected.statistics.block1.text)
      && stats.block2.method === 'sweep' && !stats.block2.warning && expected.statistics.block2.text.every((w) => stats.block2.text.includes(w))
    return {
      status: ok ? 'pass' : 'fail', expected,
      actual: { summary: { element_counts: m.element_counts, hex: m.hex, bodies: m.per_body.map((b) => ({ tag: b.tag, method: b.method, method_chosen: b.method_chosen ?? null, reason: b.reason?.code ?? null })), warnings: m.warnings }, mesh_panel: panel, statistics: stats },
      metrics: { elements: m.num_elements }, evidence: [ev1, ev2],
    }
  })

  // back to the mesh settings: the entry is gone, on the page and on the server
  await row(s, metas[2], async () => {
    await page.locator(tid('outline-body', { 'body-tag': block1 })).click()
    await page.locator(tid('body-mesh-method', { value: 'tet' })).waitFor({ state: 'visible', timeout: 10_000 })
    await control.locator('select').selectOption('default')
    await page.locator(tid('body-mesh-method', { value: 'default' })).waitFor({ state: 'visible', timeout: 5_000 })
    await waitStore(page, `(s) => !s.settingsDirty`, null, 15_000)
    const stored = await choices(page)
    const saved = ((await s.driver.getSettings(L.pid)) as unknown as { hex_methods?: Choice[] }).hex_methods ?? []
    const ev = await shot(page, 'server-C04-body-mesh-method-default')
    const ok = stored.length === 0 && saved.length === 0
    return { status: ok ? 'pass' : 'fail', expected: { stored: [], saved: [] }, actual: { stored, saved }, evidence: [ev] }
  })
})
