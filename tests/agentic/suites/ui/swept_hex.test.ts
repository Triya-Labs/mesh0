/** Wave B PR-B2, UI lane (always the FastAPI backend): "Hex" means swept. The settings panel says so, the legacy
 * subdivision switch is under Advanced only, and a hex mesh of the A06 bar shows its method, its source mesh, its
 * layers and its scaled Jacobian.
 *
 * Oracle: the mesh summary the API serves for the mesh the page made (what was swept, with which source, how many
 * layers), and the part: A06 is a 200 x 20 x 20 bar, swept along X from a four-sided end face (the mapped rule), so
 * every element is a C3D20R and the element count is quads x layers.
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

interface HexSummary {
  num_elements: number
  element_counts: Record<string, number>
  hex?: { method: string; bodies?: number; swept_bodies?: number; tet_bodies?: number; hex_fraction?: number }
  per_body: { tag: number; elements: number; method?: string; source_rung?: string; source_quads?: number; layers?: number; scaled_jacobian?: { min: number; median: number } }[]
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

T('ui/server/swept_hex/A06', async () => {
  const metas = [
    { id: 'ui/server/swept_hex/A06/settings', feature: 'ui.hex_method', geometry: 'A06' },
    { id: 'ui/server/swept_hex/A06/mesh', feature: 'ui.hex_report', geometry: 'A06' },
    { id: 'ui/server/swept_hex/A06/legacy_switch', feature: 'ui.hex_method', geometry: 'A06' },
  ]
  let L: Loaded
  try { L = await loadCorpus(s, 'A06') } catch (e) { if (e instanceof ImportFailed) { await blockedRows(metas, e); return } throw e }
  const page = s.page
  const note = page.locator(tid('hex-note'))
  const method = page.locator(tid('hex-method'))

  // the settings panel: Hex is the swept mesher; the legacy switch is not on the page until Advanced is opened
  await row(s, metas[0], async () => {
    await page.locator(tid('outline-global-settings')).click()
    const hex = page.locator('button[title^="Hexahedral: swept"]')
    const title = await hex.getAttribute('title')
    const before = { note: await note.count(), method: await method.count(), advanced: await page.locator(tid('advanced-section')).count() }
    await hex.click()
    await note.waitFor({ state: 'visible' })
    const shown = {
      title, note_method: await note.getAttribute('data-method'), note: clean(await note.textContent()),
      formulation: await page.locator(tid('hex-formulation')).getAttribute('data-value'),
      generate: clean(await page.locator(tid('generate-mesh')).textContent()),
      switch_before_advanced: await method.count(),
    }
    const ev1 = await shot(page, 'server-A06-hex-settings')
    await page.locator(tid('advanced-section')).click()
    await method.waitFor({ state: 'visible' })
    const opened = { value: await method.getAttribute('data-value'), options: (await method.locator('option').allTextContents()).map(clean) }
    const ev2 = await shot(page, 'server-A06-hex-advanced')
    const expected = {
      before_hex: { note: 0, method: 0, advanced: 0 }, title_says: 'swept', note_method: 'auto', note_says: ['Swept hexahedra', 'tetrahedra', 'why'], formulation: 'C3D20R',
      generate_names: 'C3D20R', switch_before_advanced: 0, switch_under_advanced: { value: 'auto', options: ['Swept (recommended)', 'Subdivision of a tet mesh (legacy)'] },
    }
    const ok = before.note === 0 && before.method === 0 && before.advanced === 0 && !!title?.includes('swept')
      && shown.note_method === 'auto' && expected.note_says.every((w) => shown.note.includes(w)) && shown.formulation === 'C3D20R' && shown.generate.includes('C3D20R')
      && shown.switch_before_advanced === 0 && opened.value === 'auto' && JSON.stringify(opened.options) === JSON.stringify(expected.switch_under_advanced.options)
    return { status: ok ? 'pass' : 'fail', expected, actual: { before_hex: before, ...shown, switch_under_advanced: opened }, evidence: [ev1, ev2] }
  })

  // the mesh: method, source, layers and scaled Jacobian on the page are those of the summary the API serves
  await row(s, metas[1], async () => {
    const job = await generate()
    if (job.status !== 'succeeded' || !job.mesh) return { status: 'fail', expected: { mesh_job: 'succeeded' }, actual: job }
    const m = await s.driver.mesh(L.pid, job.mesh) as unknown as HexSummary
    const b = m.per_body[0]
    const line = page.locator(tid('mesh-hex'))
    await line.waitFor({ state: 'visible', timeout: 10_000 })
    const panel = { swept: Number(await line.getAttribute('data-swept')), tets: Number(await line.getAttribute('data-tets')), fraction: Number(await line.getAttribute('data-fraction')), text: clean(await line.textContent()) }
    const ev1 = await shot(page, 'server-A06-hex-mesh')
    const st = await store<{ open: boolean; tab: string }>(page, `(s) => ({ open: s.dockOpen, tab: s.dockTab })`)
    if (!(st.open && st.tab === 'statistics')) await page.locator(tid('dock-tab-statistics')).click()
    const body = page.locator(tid('body-hex', { body: b.tag }))
    await body.waitFor({ state: 'visible', timeout: 10_000 })
    const stat = { method: await body.getAttribute('data-method'), rung: await body.getAttribute('data-rung'), text: clean(await body.textContent()) }
    const ev2 = await shot(page, 'server-A06-hex-statistics')
    const sj = (v: number) => (Math.floor(v * 100) / 100).toFixed(2)
    const expected = {
      summary: { element_counts: { C3D20R: 'quads x layers' }, hex: { method: 'auto', swept_bodies: 1, tet_bodies: 0, hex_fraction: 1 }, body: { method: 'sweep', source_rung: 'mapped' } },
      mesh_panel: { swept: 1, tets: 0, fraction: 1, text: ['1 of 1 body swept', '100% hexahedra'] },
      statistics: { method: 'sweep', rung: 'mapped', text: ['swept', 'mapped', `${b.layers} layers`, b.scaled_jacobian ? `scaled Jacobian min ${sj(b.scaled_jacobian.min)}, median ${sj(b.scaled_jacobian.median)}` : 'scaled Jacobian'] },
    }
    const summaryOk = Object.keys(m.element_counts).join() === 'C3D20R' && m.hex?.method === 'auto' && m.hex.swept_bodies === 1 && m.hex.tet_bodies === 0 && m.hex.hex_fraction === 1
      && b.method === 'sweep' && b.source_rung === 'mapped' && (b.source_quads ?? 0) * (b.layers ?? 0) === m.num_elements && (b.scaled_jacobian?.min ?? 0) >= 0.35
    const ok = summaryOk && panel.swept === 1 && panel.tets === 0 && panel.fraction === 1 && expected.mesh_panel.text.every((w) => panel.text.includes(w))
      && stat.method === 'sweep' && stat.rung === 'mapped' && expected.statistics.text.every((w) => stat.text.includes(w))
    return {
      status: ok ? 'pass' : 'fail', expected,
      actual: { summary: { element_counts: m.element_counts, hex: m.hex, body: b }, mesh_panel: panel, statistics: stat },
      metrics: { elements: m.num_elements, layers: b.layers ?? null }, evidence: [ev1, ev2],
    }
  })

  // the legacy switch: subdivision is said to be the legacy method, and switching back gives the swept note again
  await row(s, metas[2], async () => {
    await page.locator(tid('outline-global-settings')).click()
    if (!(await method.count())) await page.locator(tid('advanced-section')).click()
    await method.locator('select').selectOption('subdivision')
    await page.locator(`${tid('hex-note')}[data-method="subdivision"]`).waitFor({ state: 'visible', timeout: 5_000 })
    const legacy = { note: clean(await note.textContent()), stored: await store<string | null>(page, `(s) => s.settings.global_settings.hex_method ?? null`), swept_formulation: await page.locator(tid('hex-formulation')).count() }
    const ev = await shot(page, 'server-A06-hex-legacy')
    await method.locator('select').selectOption('auto')
    await page.locator(`${tid('hex-note')}[data-method="auto"]`).waitFor({ state: 'visible', timeout: 5_000 })
    const back = { note_method: await note.getAttribute('data-method'), stored: await store<string | null>(page, `(s) => s.settings.global_settings.hex_method ?? null`) }
    const expected = { legacy: { note_says: ['subdividing a tetrahedral mesh', 'legacy'], stored: 'subdivision', swept_formulation: 0 }, back: { note_method: 'auto', stored: 'auto' } }
    const ok = expected.legacy.note_says.every((w) => legacy.note.includes(w)) && legacy.stored === 'subdivision' && legacy.swept_formulation === 0 && back.note_method === 'auto' && back.stored === 'auto'
    return { status: ok ? 'pass' : 'fail', expected, actual: { legacy, back }, evidence: [ev] }
  })
})
