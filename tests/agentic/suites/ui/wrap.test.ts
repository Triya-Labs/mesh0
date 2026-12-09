/** Wave C PR-C4, UI lane (always the FastAPI backend): "Wrap and mesh". The self-intersecting part F01 cannot be
 * meshed; its failure card offers the wrap, one click meshes a watertight wrap of the part, and from then on the
 * viewport carries a banner with the volume delta and the largest distance from the source. Turning the wrap off
 * brings back the plain mesher for the next mesh; the banner of the wrapped mesh stays.
 *
 * Oracle: the job and the mesh summary the API serves for what the page did (the offer on the failed job's
 * diagnostics, the wrap report of the mesh), and arithmetic on that report: the delta on the page is
 * (volume - reference volume) / reference volume of the report. Nothing is read from the wrap's own log text.
 * The page is read through its test ids; no store action is called to make something happen. */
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

interface WrapSummary {
  num_elements: number
  element_counts: Record<string, number>
  warnings: string[]
  gates?: { verdict: string; failed_elements: number }
  settings: { global_settings: { wrap?: boolean } }
  wrap?: { banner: string; volume: number; reference_volume: number; reference: string; reference_exact?: boolean; reference_note?: string | null
    volume_delta_percent: number | null; distance: { max: number; mean: number; max_in_element_sizes?: number | null }; units: string
    proposal?: { element_size: number } | null } | null
}
interface JobEnd { status: string; error: string | null; mesh: string | null; diagnostics: { category: string; wrap?: { offered: boolean; reason: string; text: string } } | null }

/** Click something that starts a mesh job and wait for that job to end. */
async function meshJob(click: () => Promise<void>): Promise<JobEnd> {
  const n0 = await store<number>(s.page, `(s) => Object.values(s.jobs).filter((j) => j.kind === 'mesh').length`)
  await click()
  return waitStore(s.page, `(s, m, n0) => {
    const mesh = Object.values(s.jobs).filter((j) => j.kind === 'mesh')
    if (mesh.length <= n0) return null
    const last = s.activeJobId ? s.jobs[s.activeJobId] : null
    if (Object.values(s.jobs).some((j) => j.status === 'running' || j.status === 'queued') || !last || last.kind !== 'mesh') return null
    if (last.status === 'succeeded' && (!s.meshBuffers || s.activeMeshId !== (last.result && last.result.mesh_id))) return null
    return { status: last.status, error: last.error || null, mesh: last.status === 'succeeded' ? s.activeMeshId : null, diagnostics: (last.result && last.result.diagnostics) || null }
  }`, n0, 180_000, 400)
}

const sig = (v: number, digits = 3) => String(Number(v.toPrecision(digits)))
function delta(d: number): string {
  const r = Number(d.toFixed(2))
  return `${r > 0 ? '+' : r < 0 ? '-' : ''}${Math.abs(r).toFixed(2)} %`
}

T('ui/server/wrap/F01', async () => {
  const metas = [
    { id: 'ui/server/wrap/F01/offer', feature: 'ui.wrap_offer', geometry: 'F01' },
    { id: 'ui/server/wrap/F01/banner', feature: 'ui.wrap_banner', geometry: 'F01' },
    { id: 'ui/server/wrap/F01/off', feature: 'ui.wrap_banner', geometry: 'F01' },
  ]
  let L: Loaded
  try { L = await loadCorpus(s, 'F01') } catch (e) { if (e instanceof ImportFailed) { await blockedRows(metas, e); return } throw e }
  const page = s.page
  const card = page.locator(tid('diagnostics-card'))
  const offer = page.locator(tid('diagnostics-wrap'))
  const button = page.locator(tid('diagnostics-wrap-button'))
  const banner = page.locator(tid('wrap-banner'))
  const onNote = page.locator(tid('wrap-on'))

  // the part fails as it always did; the card now carries the offer the server made, and nothing has been wrapped
  await row(s, metas[0], async () => {
    const before = { banner: await banner.count(), on_note: await onNote.count(), wrap_setting: await store<boolean>(page, `(s) => !!s.settings.global_settings.wrap`) }
    const job = await meshJob(() => page.locator(tid('generate-mesh')).click())
    await card.waitFor({ state: 'visible', timeout: 10_000 }).catch(() => undefined)
    const shown = {
      card: await card.count(), offer: await offer.count(), reason: await offer.getAttribute('data-reason').catch(() => null),
      text: clean(await page.locator(tid('diagnostics-wrap-text')).textContent().catch(() => '')), button: clean(await button.textContent().catch(() => '')),
      banner: await banner.count(), on_note: await onNote.count(), wrap_setting: await store<boolean>(page, `(s) => !!s.settings.global_settings.wrap`),
      meshes: (await s.driver.project(L.pid)).mesh_ids.length,
    }
    const ev = await shot(page, 'server-F01-wrap-offer')
    const served = job.diagnostics?.wrap ?? null
    const expected = {
      before: { banner: 0, on_note: 0, wrap_setting: false }, job: 'failed', served_offer: { offered: true, reason: 'volume_mesh_failed' },
      card: { card: 1, offer: 1, reason: 'volume_mesh_failed', text: 'the text the server sent', button: 'Wrap and mesh', banner: 0, on_note: 0, wrap_setting: false, meshes: 0 },
    }
    const ok = before.banner === 0 && before.on_note === 0 && before.wrap_setting === false && job.status === 'failed'
      && served?.offered === true && served.reason === 'volume_mesh_failed'
      && shown.card === 1 && shown.offer === 1 && shown.reason === 'volume_mesh_failed' && shown.text === clean(served.text) && shown.button === 'Wrap and mesh'
      && shown.banner === 0 && shown.on_note === 0 && shown.wrap_setting === false && shown.meshes === 0
    return { status: ok ? 'pass' : 'fail', expected, actual: { before, job: { status: job.status, error: job.error, category: job.diagnostics?.category, wrap: served }, card: shown }, evidence: [ev] }
  })

  // one click: a wrapped mesh, and the banner says what the API's report of that mesh says
  let meshId: string | null = null
  await row(s, metas[1], async () => {
    const job = await meshJob(() => button.click())
    if (job.status !== 'succeeded' || !job.mesh) return { status: 'fail', expected: { mesh_job: 'succeeded' }, actual: job }
    meshId = job.mesh
    const m = await s.driver.mesh(L.pid, job.mesh) as unknown as WrapSummary
    const w = m.wrap
    if (!w || w.volume_delta_percent == null) return { status: 'fail', expected: { summary: 'a wrap report with a volume delta' }, actual: { wrap: w ?? null } }
    await banner.waitFor({ state: 'visible', timeout: 10_000 })
    const computed = (w.volume - w.reference_volume) / w.reference_volume * 100
    const shown = {
      mesh: await banner.getAttribute('data-mesh-id'), volume_delta: Number(await banner.getAttribute('data-volume-delta')), distance_max: Number(await banner.getAttribute('data-distance-max')),
      title: clean(await page.locator(tid('wrap-banner-title')).textContent()), volume: clean(await page.locator(tid('wrap-banner-volume')).textContent()),
      distance: clean(await page.locator(tid('wrap-banner-distance')).textContent()),
      on_note: await onNote.count(), card: await card.count(),
    }
    const ev1 = await shot(page, 'server-F01-wrap-banner')
    // the mesh's own panel repeats the numbers
    await page.locator(`${tid('mesh-row')}[data-mesh-id="${job.mesh}"]`).click()
    const panel = page.locator(tid('mesh-wrap'))
    await panel.waitFor({ state: 'visible', timeout: 10_000 })
    const inPanel = { volume_delta: Number(await panel.getAttribute('data-volume-delta')), distance_max: Number(await panel.getAttribute('data-distance-max')), text: clean(await panel.textContent()),
      proposal: await page.locator(tid('wrap-proposal')).count() }
    const ev2 = await shot(page, 'server-F01-wrap-mesh-panel')
    const expected = {
      summary: { elements: 'C3D10 only', verdict: 'pass or warn', first_warning: 'the banner sentence', wrap_setting: true, delta_is: '(volume - reference) / reference' },
      banner: { mesh: job.mesh, volume_delta: w.volume_delta_percent, distance_max: w.distance.max, title_starts: 'Wrapped geometry',
        // PR-D7: a source whose faces cross (F01) has its volume called approximate, with the reason the report gives;
        // the largest distance is also given in element sizes
        volume: `Volume ${delta(w.volume_delta_percent)} against the ${w.reference}${w.reference_exact === false ? ` (approximate: ${w.reference_note ?? 'the source does not close'})` : ''}`,
        distance: `Largest distance from the source ${sig(w.distance.max)} ${w.units} (${w.distance.max_in_element_sizes != null ? `${sig(w.distance.max_in_element_sizes, 2)} element sizes; ` : ''}mean ${sig(w.distance.mean)})` },
      generate_card_says_wrap_is_on: 1, failure_card_gone: 0,
      mesh_panel: { volume_delta: w.volume_delta_percent, distance_max: w.distance.max, text: ['Wrapped geometry', delta(w.volume_delta_percent), sig(w.distance.max)],
        proposal: w.proposal ? 1 : 0 },      // a finer size is proposed only where the report carries one (PR-D7)
    }
    const summaryOk = Object.keys(m.element_counts).join() === 'C3D10' && ['pass', 'warn'].includes(m.gates?.verdict ?? '') && m.gates?.failed_elements === 0
      && m.warnings[0] === w.banner && m.settings.global_settings.wrap === true && Math.abs(computed - w.volume_delta_percent) < 1e-9 && w.distance.max > w.distance.mean && w.distance.mean > 0
    const ok = summaryOk && shown.mesh === job.mesh && shown.volume_delta === w.volume_delta_percent && shown.distance_max === w.distance.max
      && shown.title.startsWith('Wrapped geometry') && shown.volume === expected.banner.volume && shown.distance === expected.banner.distance
      && shown.on_note === 1 && shown.card === 0
      && inPanel.volume_delta === w.volume_delta_percent && inPanel.distance_max === w.distance.max && expected.mesh_panel.text.every((t) => inPanel.text.includes(t))
      && inPanel.proposal === expected.mesh_panel.proposal
    return {
      status: ok ? 'pass' : 'fail', expected,
      actual: { summary: { element_counts: m.element_counts, gates: m.gates, first_warning: m.warnings[0], wrap: w, computed_delta: computed }, banner: shown, mesh_panel: inPanel },
      metrics: { elements: m.num_elements, volume_delta_percent: w.volume_delta_percent, distance_max: w.distance.max }, evidence: [ev1, ev2],
    }
  })

  // the way back: the wrap is off for the next mesh, the wrapped mesh keeps its banner and is marked out of date
  await row(s, metas[2], async () => {
    if (!meshId) return { status: 'fail', expected: 'a wrapped mesh from the row before', actual: null }
    await page.locator(tid('wrap-on')).locator(tid('wrap-off')).click()
    await onNote.waitFor({ state: 'detached', timeout: 5_000 }).catch(() => undefined)
    const after = {
      wrap_setting: await store<boolean>(page, `(s) => !!s.settings.global_settings.wrap`), on_note: await onNote.count(), banner: await banner.count(),
      banner_mesh: await banner.getAttribute('data-mesh-id').catch(() => null), out_of_date: await page.locator(tid('mesh-out-of-date')).count(),
    }
    const ev1 = await shot(page, 'server-F01-wrap-off')
    // and the plain mesher fails on F01 as before, with the offer again
    const job = await meshJob(() => page.locator(tid('generate-mesh')).click())
    await offer.waitFor({ state: 'visible', timeout: 10_000 }).catch(() => undefined)
    const again = { job: job.status, offer: await offer.count(), wrapped_meshes: (await s.driver.project(L.pid)).mesh_ids.length }
    const ev2 = await shot(page, 'server-F01-wrap-off-fails-again')
    const expected = { after: { wrap_setting: false, on_note: 0, banner: 1, banner_mesh: meshId, out_of_date: 1 }, again: { job: 'failed', offer: 1, wrapped_meshes: 1 } }
    const ok = after.wrap_setting === false && after.on_note === 0 && after.banner === 1 && after.banner_mesh === meshId && after.out_of_date === 1
      && again.job === 'failed' && again.offer === 1 && again.wrapped_meshes === 1
    return { status: ok ? 'pass' : 'fail', expected, actual: { after, again }, evidence: [ev1, ev2] }
  })
})
