/** Wave A, PR-A4: the Defeature panel on the FastAPI backend (the OCP kernel only runs in the service).
 * G02 carries two 1 mm holes, a 12 mm hole, two 0.5 mm fillets, a 0.4 mm chamfer and three engraved glyphs, each with a
 * closed-form volume in the manifest (truth.defeature). The rows drive the panel with real clicks and typing:
 *   ui/server/defeature/candidates/G02  Find features lists the eight candidates per kind; a row click selects its faces
 *   ui/server/defeature/apply-delta/G02 Apply rebuilds the geometry; the change report shows the analytic volume change
 * Screenshots before and after go to docs/qa-audit/evidence/ui (server-G02-defeature-before / -after). */
import { after, test } from 'node:test'
import { entry, withBrowserLock } from '../../harness/index.ts'
import { IDLE, ImportFailed, blockedRows, loadCorpus, openUi, row, selected, shot, store, tid, uiResults, waitCameraStill, waitStore, type Loaded, type UiSession } from './ui_lib.ts'

interface DefeatureTruth {
  limits: Record<string, number | null>
  counts: Record<string, number>
  features: { name: string; kind: string; volume: number }[]
  after: { volume: number; faces: number }
}

let s = null as unknown as UiSession
let release: (() => void) | null = null
async function init() {
  if (s) return
  await new Promise<void>((ok) => { void withBrowserLock(() => new Promise<void>((r) => { release = r; ok() })) })
  s = await openUi('server')
}
after(async () => { await s?.close(); release?.(); uiResults().flush() })

const rel = (a: number, b: number) => Math.abs(a - b) / Math.max(Math.abs(a), Math.abs(b), 1e-300)

test('ui/server/defeature/G02', async () => {
  await init()
  const metas = ['candidates', 'apply-delta'].map((k) => ({ id: `ui/server/defeature/${k}/G02`, feature: 'defeature', geometry: 'G02' }))
  let L: Loaded
  try { L = await loadCorpus(s, 'G02') } catch (e) { if (e instanceof ImportFailed) { await blockedRows(metas, e); return } throw e }
  const truth = (entry('G02').truth as unknown as { defeature: DefeatureTruth; volume: number }).defeature
  const volume0 = (entry('G02').truth as unknown as { volume: number }).volume
  const page = s.page

  await row(s, metas[0], async () => {
    await page.locator(tid('outline-defeature')).click()
    await page.locator(tid('defeature-panel')).waitFor({ timeout: 10_000 })
    // limits typed per kind; text stays automatic (empty field)
    for (const [kind, limit] of Object.entries(truth.limits)) {
      if (limit == null) continue
      const input = page.locator(`${tid(`defeature-kind-${kind}`)} input.input`)
      await input.fill(String(limit))
      await input.press('Enter')
    }
    await page.locator(tid('defeature-find')).click()
    await page.locator(tid('defeature-candidates')).waitFor({ timeout: 60_000 })
    const rows = page.locator(tid('defeature-candidate'))
    const kinds = await rows.evaluateAll((els) => els.map((e) => (e as HTMLElement).dataset.kind ?? ''))
    const counts: Record<string, number> = {}
    for (const k of kinds) counts[k] = (counts[k] ?? 0) + 1
    // locate: a click on the through-hole's row selects its face in the viewport
    await page.locator(`${tid('defeature-candidate', { kind: 'holes' })} button`).first().click()
    await waitCameraStill(page)
    const picked = (await selected(page)).map((e) => e.tag)
    const holes = [L.tag('hole_through'), L.tag('hole_blind'), L.tag('hole_blind_bottom')]
    const before = await shot(page, 'server-G02-defeature-before')
    const facesNow = await store<number>(page, `(s) => s.topology.stats.faces`)
    const ok = JSON.stringify(counts) === JSON.stringify(truth.counts) && picked.length > 0 && picked.every((t) => holes.includes(t)) && facesNow === 37
    return { status: ok ? 'pass' : 'fail', expected: { counts: truth.counts, picked_within: holes, faces: 37 }, actual: { counts, picked, faces: facesNow }, evidence: [before] }
  })

  await row(s, metas[1], async () => {
    await page.locator(tid('defeature-apply')).click()
    await waitStore(page, `(s) => !!s.topology?.defeature?.totals && s.project?.geometry?.status === 'ready' && ${IDLE}`, null, 120_000)
    // the mapping report opens after every rebuild: read it, then close it for the screenshot of the panel
    const done = page.getByRole('button', { name: 'Done', exact: true })
    const removedBadge = await page.locator(tid('mapping-removed')).count()
    if (await done.count()) await done.click()
    await page.locator(tid('defeature-report')).waitFor({ timeout: 20_000 })
    await page.locator(tid('defeature-report')).scrollIntoViewIfNeeded()
    await waitCameraStill(page)
    const shown = Number(await page.locator(tid('defeature-volume-delta')).getAttribute('data-value'))
    const volAfter = Number(await page.locator(tid('defeature-volume-after')).getAttribute('data-value'))
    const faces = Number(await page.locator(tid('defeature-faces')).getAttribute('data-value'))
    const engine = await page.locator(tid('defeature-engine')).getAttribute('data-value')
    const removed = Number(await page.locator(tid('defeature-report')).getAttribute('data-removed'))
    const valid = await page.locator(tid('defeature-report')).getAttribute('data-valid')
    const text = (await page.locator(tid('defeature-volume-delta')).innerText()).trim()
    const want = 100 * (truth.after.volume - volume0) / volume0
    const topoFaces = await store<number>(page, `(s) => s.topology.stats.faces`)
    const afterShot = await shot(page, 'server-G02-defeature-after')
    const ok = rel(shown, want) < 1e-6 && rel(volAfter, truth.after.volume) < 1e-9 && faces === truth.after.faces && topoFaces === truth.after.faces
      && engine === 'ocp' && removed === truth.features.length && valid === 'true' && text.startsWith('+0.0512')
    return {
      status: ok ? 'pass' : 'fail',
      expected: { volume_delta_percent: want, volume_after: truth.after.volume, faces: truth.after.faces, engine: 'ocp', removed: truth.features.length, valid: 'true' },
      actual: { volume_delta_percent: shown, text, volume_after: volAfter, faces, topology_faces: topoFaces, engine, removed, valid, mapping_removed_notice: removedBadge }, evidence: [afterShot],
    }
  })
})
