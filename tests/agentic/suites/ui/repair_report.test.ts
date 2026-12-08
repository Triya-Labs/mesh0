/** Wave C PR-C2, UI lane (always the FastAPI backend): the repair loop from the workspace. G03 as imported has three
 * strip faces 2 to 4 micron wide; without repair its default mesh fails the quality gate on every element that
 * stands on them. With the default settings ("Mesh to spec": repair on, the gate's own target) the mesh job repairs
 * them, and the page shows what was done: the counts before and after, the operators, the largest node move, the
 * volume change, the absorbed faces, and a box around the repaired places in the viewport.
 *
 * Oracle: the mesh summary the API serves for the mesh the page made (its `repair` report and its gates), and the
 * part: G03's manifest entry says how many strip faces it has and how wide they are, so the largest node move is at
 * most the widest strip and the three strip faces are the faces the repair absorbs.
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

interface RepairSummary {
  num_elements: number
  gates: { verdict: string; failed_elements: number }
  warnings: string[]
  repair?: {
    status: string; changed: boolean; largest_node_move: number; volume_before: number; volume_after: number
    before: { failing: number; tetrahedra: number }; after: { failing: number; tetrahedra: number }
    operators: { name: string; kept: boolean; steps?: number }[]
    absorbed?: { faces: number[] }; regions?: { bbox?: number[] }[]
  }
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

T('ui/server/repair_report/G03', async () => {
  const metas = [
    { id: 'ui/server/repair_report/G03/contract', feature: 'ui.repair_contract', geometry: 'G03' },
    { id: 'ui/server/repair_report/G03/mesh', feature: 'ui.repair_report', geometry: 'G03' },
    { id: 'ui/server/repair_report/G03/region', feature: 'ui.repair_report', geometry: 'G03' },
    { id: 'ui/server/repair_report/G03/off', feature: 'ui.repair_contract', geometry: 'G03' },
  ]
  let L: Loaded
  try { L = await loadCorpus(s, 'G03') } catch (e) { if (e instanceof ImportFailed) { await blockedRows(metas, e); return } throw e }
  const page = s.page
  const vt = (L.entry.mesh_expect as { virtual_topology: { strip_faces: number; widths: number[] } }).virtual_topology
  const widest = Math.max(...vt.widths)

  // "Mesh to spec" in the global settings: repair is on, the target is the gate's fail line, nothing else is set
  await row(s, metas[0], async () => {
    await page.locator(tid('outline-global-settings')).click()
    const section = page.locator(tid('mesh-to-spec'))
    await section.waitFor({ state: 'visible', timeout: 10_000 })
    const closed = await page.locator(tid('repair-mode')).count()
    await section.click()
    await page.locator(tid('repair-mode')).waitFor({ state: 'visible' })
    const value = async (id: string) => page.locator(`${tid(id)} input`).inputValue()
    const shown = {
      mode: await page.locator(tid('repair-mode')).getAttribute('data-value'), min_sicn: await value('repair-min-sicn'), edge_ratio: await value('repair-edge-ratio'),
      cap: await value('repair-cap'), deviation: await value('repair-deviation'), remesh: await page.locator(tid('repair-remesh')).getAttribute('data-value'),
    }
    const saved = await store<{ repair?: string; repair_contract?: Record<string, unknown> }>(page, `(s) => ({ repair: s.settings.global_settings.repair, repair_contract: s.settings.global_settings.repair_contract })`)
    const expected = { closed_by_default: 0, mode: 'auto', min_sicn: 0.01, edge_ratio: '', cap: '', deviation: 20, remesh: 'on' }
    const ok = closed === 0 && shown.mode === 'auto' && Number(shown.min_sicn) === 0.01 && shown.edge_ratio === '' && shown.cap === '' && Number(shown.deviation) === 20 && shown.remesh === 'on'
      && (saved.repair ?? 'auto') === 'auto'
    await page.locator(tid('repair-remesh')).scrollIntoViewIfNeeded()
    return { status: ok ? 'pass' : 'fail', expected, actual: { closed_by_default: closed, ...shown, saved }, evidence: [await shot(page, 'server-G03-mesh-to-spec')] }
  })

  // the mesh made with those settings: repaired, and the page says what the summary says
  let made: RepairSummary | null = null
  await row(s, metas[1], async () => {
    const job = await generate()
    if (job.status !== 'succeeded' || !job.mesh) return { status: 'fail', expected: { mesh_job: 'succeeded' }, actual: job }
    const m = await s.driver.mesh(L.pid, job.mesh) as unknown as RepairSummary
    made = m
    const r = m.repair
    if (!r) return { status: 'fail', expected: { repair: 'a report' }, actual: { repair: null } }
    const line = page.locator(tid('mesh-repair'))
    await line.waitFor({ state: 'visible', timeout: 10_000 })
    const panel = { status: await line.getAttribute('data-status'), text: clean(await line.textContent()) }
    const ev1 = await shot(page, 'server-G03-repair-mesh')
    const st = await store<{ open: boolean; tab: string }>(page, `(s) => ({ open: s.dockOpen, tab: s.dockTab })`)
    if (!(st.open && st.tab === 'quality')) await page.locator(tid('dock-tab-quality')).click()
    const card = page.locator(tid('repair-report'))
    await card.waitFor({ state: 'visible', timeout: 10_000 })
    const kept = r.operators.filter((o) => o.kept)
    const shown = {
      status: await card.getAttribute('data-status'), before: Number(await card.getAttribute('data-before')), after: Number(await card.getAttribute('data-after')),
      absorbed: Number(await card.getAttribute('data-absorbed')), regions: Number(await card.getAttribute('data-regions')),
      counts: clean(await page.locator(tid('repair-counts')).textContent()), move: clean(await page.locator(tid('repair-move')).textContent()),
      volume: clean(await page.locator(tid('repair-volume')).textContent()), causes: clean(await page.locator(tid('repair-causes')).textContent()),
      operators_kept: await card.locator('[data-kept="true"]').count(), absorbed_text: clean(await page.locator(tid('repair-absorbed')).textContent()),
      message: clean(await page.locator(tid('repair-message')).textContent()),
    }
    const ev2 = await shot(page, 'server-G03-repair-report')
    const volumePercent = 100 * (r.volume_after - r.volume_before) / r.volume_before
    const expected = {
      summary: { status: 'repaired', failing_after: 0, verdict: 'pass or warn', largest_node_move: `<= ${widest} (the widest strip)`, volume_change_percent: '|x| < 0.001', absorbed_faces: vt.strip_faces },
      mesh_panel: { status: 'repaired', text: `${r.before.failing} → 0` },
      report_card: { status: 'repaired', before: r.before.failing, after: 0, absorbed: vt.strip_faces, operators_kept: kept.length, causes: 'short boundary edge', message: 'were repaired' },
    }
    const summaryOk = r.status === 'repaired' && r.changed && r.before.failing > 50 && r.after.failing === 0 && m.gates.verdict !== 'fail' && m.gates.failed_elements === 0
      && r.largest_node_move > 0 && r.largest_node_move <= widest * 1.1 && Math.abs(volumePercent) < 0.001 && (r.absorbed?.faces.length ?? 0) === vt.strip_faces && kept.some((o) => o.name === 'collapse')
    const ok = summaryOk && panel.status === 'repaired' && panel.text.includes(`${r.before.failing} → 0`)
      && shown.status === 'repaired' && shown.before === r.before.failing && shown.after === 0 && shown.absorbed === vt.strip_faces && shown.regions === (r.regions?.length ?? 0) && shown.regions > 0
      && shown.counts === `${r.before.failing} → 0` && shown.causes.includes('short boundary edge') && shown.operators_kept === kept.length && shown.absorbed_text.includes(`${vt.strip_faces} CAD faces`)
      && shown.message.includes('were repaired') && shown.volume.endsWith('%')
    return {
      status: ok ? 'pass' : 'fail', expected,
      actual: { summary: { status: r.status, before: r.before, after: r.after, verdict: m.gates.verdict, largest_node_move: r.largest_node_move, volume_change_percent: volumePercent, absorbed: r.absorbed, operators: r.operators.map((o) => [o.name, o.kept, o.steps ?? null]) }, mesh_panel: panel, report_card: shown },
      metrics: { failing_before: r.before.failing, elements: m.num_elements }, evidence: [ev1, ev2],
    }
  })

  // the repaired places in the viewport: one box per patch, drawn over the mesh, and the view goes to them
  await row(s, metas[2], async () => {
    if (!made?.repair) return { status: 'fail', expected: { mesh: 'made in the row before' }, actual: null }
    const button = page.locator(tid('repair-show'))
    await button.waitFor({ state: 'visible', timeout: 10_000 })
    const before = { pressed: await button.getAttribute('aria-pressed'), show: await store<boolean>(page, `(s) => !!s.display.showRepair`) }
    await button.click()
    await waitStore(page, `(s) => (s.display.showRepair && s.display.mode === 'mesh') || null`, null, 10_000)
    await page.waitForTimeout(600)
    const on = { pressed: await button.getAttribute('aria-pressed'), text: clean(await button.textContent()), mode: await store<string>(page, `(s) => s.display.mode`) }
    const ev1 = await shot(page, 'server-G03-repair-region')
    await button.click()
    await waitStore(page, `(s) => !s.display.showRepair || null`, null, 10_000)
    const off = { pressed: await button.getAttribute('aria-pressed'), text: clean(await button.textContent()) }
    const boxes = (made.repair.regions ?? []).filter((g) => (g.bbox?.length ?? 0) === 6).length
    const expected = { before: { pressed: 'false', show: false }, on: { pressed: 'true', text: 'Hide repaired region', mode: 'mesh' }, off: { pressed: 'false' }, boxes: '>= 1, one per repaired patch' }
    const ok = before.pressed === 'false' && !before.show && on.pressed === 'true' && on.text.includes('Hide repaired region') && on.mode === 'mesh' && off.pressed === 'false'
      && off.text.includes('Show repaired region') && boxes >= 1 && boxes === (made.repair.regions?.length ?? 0)
    return { status: ok ? 'pass' : 'fail', expected, actual: { before, on, off, boxes }, evidence: [ev1] }
  })

  // repair switched off in "Mesh to spec": the same part fails the gate as it did before Wave C, and the page says so
  await row(s, metas[3], async () => {
    await page.locator(tid('outline-global-settings')).click()
    if (!(await page.locator(tid('repair-mode')).count())) await page.locator(tid('mesh-to-spec')).click()
    await page.locator(`${tid('repair-mode')} [role="switch"], ${tid('repair-mode')} input, ${tid('repair-mode')} button`).first().click()
    await waitStore(page, `(s) => s.settings.global_settings.repair === 'off' || null`, null, 10_000)
    const hidden = await page.locator(tid('repair-min-sicn')).count()
    const job = await generate()
    if (job.status !== 'succeeded' || !job.mesh) return { status: 'fail', expected: { mesh_job: 'succeeded' }, actual: job }
    const m = await s.driver.mesh(L.pid, job.mesh) as unknown as RepairSummary
    const st = await store<{ open: boolean; tab: string }>(page, `(s) => ({ open: s.dockOpen, tab: s.dockTab })`)
    if (!(st.open && st.tab === 'quality')) await page.locator(tid('dock-tab-quality')).click()
    await page.waitForTimeout(300)
    const shown = { report_card: await page.locator(tid('repair-report')).count(), mesh_line: await page.locator(tid('mesh-repair')).count() }
    const ev = await shot(page, 'server-G03-repair-off')
    const expected = { contract_fields_hidden: 0, summary: { repair_status: 'off', verdict: 'fail', failed_elements: `${made?.repair?.before.failing ?? '> 50'} (about what the repair counted)` }, report_card: 0, mesh_line: 0 }
    const ok = hidden === 0 && m.repair?.status === 'off' && m.gates.verdict === 'fail' && m.gates.failed_elements > 50 && shown.report_card === 0 && shown.mesh_line === 0
    return { status: ok ? 'pass' : 'fail', expected, actual: { contract_fields_hidden: hidden, summary: { repair_status: m.repair?.status, verdict: m.gates.verdict, failed_elements: m.gates.failed_elements }, ...shown }, evidence: [ev] }
  })
})
