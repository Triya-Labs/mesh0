/** Wave B PR-B4, UI lane (always the FastAPI backend): a body cut into sweepable blocks. The outline and the body
 * panel say that the L-bracket H03 is sweepable in two blocks, the viewport draws the cut before any mesh, "Keep
 * these cuts" records the cut in the settings and the Prep Recipe, and a hex mesh comes out all hexahedra with the
 * recorded cut applied.
 *
 * Oracle: the manifest and how H03 is built (tests/corpus/generate_corpus.py): two legs of thickness 8 that meet in
 * one inside corner, the straight edge from (8, 0, 8) to (8, 60, 8); one plane cut there gives two prisms. The cut
 * face is the rectangle x = 8, y 0..60, z 0..8. What the page did is read back from the service: the saved settings,
 * the recipe document and the mesh summary.
 * The page is read through its test ids. */
import { after, test } from 'node:test'
import { withBrowserLock } from '../../harness/index.ts'
import { ImportFailed, blockedRows, clearSelection, colourDist, loadCorpus, openUi, row, selected, shot, shotPixels, store, tid, toScreen, uiResults, waitCameraStill, waitStore, type Loaded, type UiSession } from './ui_lib.ts'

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
const T_LEG = 8, LY = 60                 // H03: leg thickness and depth
const CORNER = [T_LEG, LY / 2, T_LEG]    // the middle of the inside-corner edge
const CUT_COLOUR = [251, 146, 60]        // #fb923c, the cut face of the preview

interface Cut { id: string; enabled?: boolean; outdated?: boolean; body: { dim: number; tag: number; fingerprint?: { size: number } | null }; point: number[]; normal: number[]; edges: { dim: number; tag: number; fingerprint?: { size: number; centroid: number[] } | null }[] }
interface Summary {
  num_elements: number
  element_counts: Record<string, number>
  warnings: string[]
  gates?: { verdict: string }
  hex?: { method: string; bodies?: number; swept_bodies?: number; tet_bodies?: number; hex_fraction?: number; ties?: number }
  per_body: { tag: number; elements: number; method?: string; class?: string; blocks?: { block: number; elements: number }[]; scaled_jacobian?: { min: number; median: number }
    partition?: { cuts: { point: number[]; normal: number[]; edges: number[] }[]; blocks: number; interfaces: number; recorded?: boolean; volume_change: number }
    conformal?: { faces_between_blocks: number; free_faces_inside: number; joined_nodes: number } }[]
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

const cuts = (page: UiSession['page']) => store<Cut[]>(page, `(s) => (s.settings.partitions ?? []).map((c) => ({ id: c.id, enabled: c.enabled, outdated: c.outdated, body: { dim: c.body.dim, tag: c.body.tag }, point: c.point, normal: c.normal, edges: c.edges.map((e) => ({ dim: e.dim, tag: e.tag })) }))`)
const near = (a: number[], b: number[], tol = 1e-6) => a.length === b.length && a.every((v, i) => Math.abs(v - b[i]) <= tol)

T('ui/server/hex_blocks/H03', async () => {
  const metas = [
    { id: 'ui/server/hex_blocks/H03/preview', feature: 'ui.block_preview', geometry: 'H03' },
    { id: 'ui/server/hex_blocks/H03/keep_cuts', feature: 'ui.block_partition', geometry: 'H03' },
    { id: 'ui/server/hex_blocks/H03/mesh', feature: 'ui.hex_blocks_report', geometry: 'H03' },
  ]
  let L: Loaded
  try { L = await loadCorpus(s, 'H03') } catch (e) { if (e instanceof ImportFailed) { await blockedRows(metas, e); return } throw e }
  const page = s.page
  const body = L.topo.bodies[0].tag
  const panel = page.locator(tid('body-blocks'))
  // the inside-corner edge, found in the service's topology by where it is
  const corner = L.topo.edges.filter((e) => near(e.centroid ?? [], CORNER, 1e-6) && Math.abs(e.length - LY) <= 1e-6).map((e) => e.tag)

  // the outline and the body panel: sweepable in two blocks; the preview draws the cut face in the viewport
  await row(s, metas[0], async () => {
    const tag = page.locator(tid('outline-body', { 'body-tag': body })).locator(tid('outline-body-sweep'))
    const outline = { text: clean(await tag.textContent()), class: await tag.getAttribute('data-class') }
    await page.locator(tid('outline-body', { 'body-tag': body })).click()
    await panel.waitFor({ state: 'visible', timeout: 10_000 })
    const sweep = page.locator(tid('body-sweep'))
    const shown = {
      class: await sweep.getAttribute('data-class'), line: clean(await page.locator(tid('body-sweep-line')).textContent()), why: clean(await page.locator(tid('body-sweep-why')).textContent()),
      blocks: Number(await panel.getAttribute('data-blocks')), cuts: Number(await panel.getAttribute('data-cuts')), state: await panel.getAttribute('data-state'),
      blocks_line: await page.locator(tid('body-blocks-line')).getAttribute('data-value'), block_rows: clean(await page.locator(tid('body-blocks-line')).textContent()), volume_change: Number(await page.locator(tid('body-blocks-volume')).getAttribute('data-value')),
      // a body in blocks has no single source and target: those rows are not shown
      one_sweep_rows: (await page.locator(tid('body-sweep-source')).count()) + (await page.locator(tid('body-sweep-linking')).count()),
    }
    await clearSelection(page)
    await page.locator(tid('outline-body', { 'body-tag': body })).click()
    await panel.waitFor({ state: 'visible', timeout: 10_000 })
    await page.locator(tid('body-blocks-edges')).click()
    const picked = (await selected(page)).filter((e) => e.dim === 1).map((e) => e.tag)
    // back to the body panel, the bracket seen from a corner so that the cut face is in view
    await clearSelection(page)
    await page.locator(tid('outline-body', { 'body-tag': body })).click()
    await panel.waitFor({ state: 'visible', timeout: 10_000 })
    await waitCameraStill(page)
    const at = await toScreen(page, [T_LEG, LY / 2, T_LEG / 2])   // the middle of the cut face
    const before = await shotPixels(page, 'server-H03-blocks-before')
    await page.locator(tid('body-blocks-preview')).click()
    await page.locator(tid('body-blocks', { shown: 'true' })).waitFor({ state: 'visible', timeout: 5_000 })
    await page.waitForTimeout(400)
    const after = await shotPixels(page, 'server-H03-blocks-preview')
    // the cut face is drawn over the model (no depth test): its colour shows at its middle, where there was none
    const tone = (px: typeof after.px) => { let best = Infinity; for (let dx = -3; dx <= 3; dx++) for (let dy = -3; dy <= 3; dy++) best = Math.min(best, colourDist(px.at(Math.round(at.x) + dx, Math.round(at.y) + dy), CUT_COLOUR)); return best }
    let changed = 0
    for (let x = 0; x < after.px.width; x += 2) for (let y = 0; y < after.px.height; y += 2) if (colourDist(after.px.at(x, y), before.px.at(x, y)) > 24) changed++
    const pixels = { cut_tone_before: Math.round(tone(before.px)), cut_tone_after: Math.round(tone(after.px)), changed }
    // hiding the blocks takes the drawing away again
    await page.locator(tid('body-blocks-preview')).click()
    await page.locator(tid('body-blocks', { shown: 'false' })).waitFor({ state: 'visible', timeout: 5_000 })
    await page.locator(tid('body-blocks-preview')).click()
    await page.locator(tid('body-blocks', { shown: 'true' })).waitFor({ state: 'visible', timeout: 5_000 })
    const expected = {
      outline: { text: '2 blocks', class: 'blocks' },
      panel: { class: 'blocks', line_says: 'Sweepable: 2 blocks, 1 cut', why_says: 'plane cuts at its inside corners', blocks: 2, cuts: 1, state: 'searched',
        blocks_line: '2 blocks: one-to-one along X, one-to-one along Z', block_rows: ['Block 1', 'one-to-one along X', 'Block 2', 'one-to-one along Z'], volume_change_at_most: 1e-9, one_sweep_rows: 0 },
      cut_edges: corner,
      pixels: { cut_tone_before_over: 80, cut_tone_after_under: 80, changed_over: 200 },
    }
    const ok = outline.text === expected.outline.text && outline.class === 'blocks'
      && shown.class === 'blocks' && shown.line.endsWith(expected.panel.line_says) && shown.why.includes(expected.panel.why_says) && shown.blocks === 2 && shown.cuts === 1 && shown.state === 'searched'
      && shown.blocks_line === expected.panel.blocks_line && expected.panel.block_rows.every((w) => shown.block_rows.includes(w)) && shown.volume_change <= 1e-9 && shown.one_sweep_rows === 0
      && corner.length === 1 && picked.length === 1 && picked[0] === corner[0]
      && pixels.cut_tone_before > 80 && pixels.cut_tone_after < 80 && pixels.changed > 200
    return { status: ok ? 'pass' : 'fail', expected, actual: { outline, panel: shown, cut_edges: picked, pixels }, evidence: [before.path, after.path] }
  })

  // "Keep these cuts": the cut is recorded with the body and the edge it starts from, saved, and in the recipe
  await row(s, metas[1], async () => {
    const before = await cuts(page)
    await page.locator(tid('body-blocks-apply')).click()
    await page.locator(tid('body-blocks', { state: 'recorded' })).waitFor({ state: 'visible', timeout: 5_000 })
    await waitStore(page, `(s) => !s.settingsDirty`, null, 15_000)
    const stored = await cuts(page)
    const saved = ((await s.driver.getSettings(L.pid)) as unknown as { partitions?: Cut[] }).partitions ?? []
    const recipe = await (await fetch(`${s.api!.url}/api/projects/${L.pid}/geometry/recipe`)).json() as { steps: { kind: string; point?: number[]; normal?: number[]; body?: { kind: string; size: number }; edges?: { kind: string; size: number; centroid: number[] }[] }[] }
    const steps = recipe.steps.filter((x) => x.kind === 'partition')
    const state = clean(await page.locator(tid('body-blocks-state')).textContent())
    const release = await page.locator(tid('body-blocks-release')).count()
    const ev = await shot(page, 'server-H03-blocks-kept')
    const volume = L.topo.bodies[0].volume
    const expected = {
      before: [],
      stored: [{ body: body, point: CORNER, normal: [1, 0, 0], edges: corner }],
      saved: [{ body: body, body_fingerprint_size: volume, edges: corner, edge_fingerprint: { size: LY, centroid: CORNER } }],
      recipe: [{ kind: 'partition', body: { kind: 'body', size: volume }, point: CORNER, normal: [1, 0, 0], edges: [{ kind: 'edge', size: LY, centroid: CORNER }] }],
      panel: { state_says: 'recorded in the Prep Recipe', release_button: 1 },
    }
    const one = (list: Cut[]) => list.length === 1 && list[0].body.dim === 3 && list[0].body.tag === body && near(list[0].point, CORNER) && near(list[0].normal.map(Math.abs), [1, 0, 0])
      && list[0].edges.length === 1 && list[0].edges[0].dim === 1 && list[0].edges[0].tag === corner[0] && !list[0].outdated
    const st = steps[0]
    const ok = before.length === 0 && one(stored) && one(saved)
      && Math.abs((saved[0].body.fingerprint?.size ?? 0) - volume) <= 1e-6 * volume && Math.abs((saved[0].edges[0].fingerprint?.size ?? 0) - LY) <= 1e-6 && near(saved[0].edges[0].fingerprint?.centroid ?? [], CORNER)
      && steps.length === 1 && st.body?.kind === 'body' && Math.abs((st.body?.size ?? 0) - volume) <= 1e-6 * volume && near(st.point ?? [], CORNER) && near((st.normal ?? []).map(Math.abs), [1, 0, 0])
      && st.edges?.length === 1 && st.edges[0].kind === 'edge' && Math.abs(st.edges[0].size - LY) <= 1e-6 && near(st.edges[0].centroid, CORNER)
      && state.includes(expected.panel.state_says) && release === 1
    return { status: ok ? 'pass' : 'fail', expected, actual: { before, stored, saved, recipe: steps, panel: { state, release_button: release } }, evidence: [ev] }
  })

  // the mesh: all hexahedra, swept in the two blocks of the recorded cut, one conformal mesh
  await row(s, metas[2], async () => {
    await page.locator(tid('outline-global-settings')).click()
    await page.locator('button[title^="Hexahedral: swept"]').click()
    await page.locator(tid('hex-note')).waitFor({ state: 'visible' })
    await waitStore(page, `(s) => !s.settingsDirty`, null, 15_000)
    const job = await generate()
    if (job.status !== 'succeeded' || !job.mesh) return { status: 'fail', expected: { mesh_job: 'succeeded' }, actual: job }
    const m = await s.driver.mesh(L.pid, job.mesh) as unknown as Summary
    const b = m.per_body[0]
    const line = page.locator(tid('mesh-hex'))
    await line.waitFor({ state: 'visible', timeout: 10_000 })
    const mesh_panel = { swept: Number(await line.getAttribute('data-swept')), tets: Number(await line.getAttribute('data-tets')), text: clean(await line.textContent()) }
    const ev1 = await shot(page, 'server-H03-blocks-mesh')
    const st = await store<{ open: boolean; tab: string }>(page, `(s) => ({ open: s.dockOpen, tab: s.dockTab })`)
    if (!(st.open && st.tab === 'statistics')) await page.locator(tid('dock-tab-statistics')).click()
    const el = page.locator(tid('body-hex', { body }))
    await el.waitFor({ state: 'visible', timeout: 10_000 })
    const statistics = { method: await el.getAttribute('data-method'), warning: ((await el.getAttribute('class')) ?? '').includes('text-warning'), text: clean(await el.textContent()), title: clean(await el.getAttribute('title')) }
    const ev2 = await shot(page, 'server-H03-blocks-statistics')
    const expected = {
      summary: { element_types: ['C3D20R'], verdict_not: 'fail', hex: { method: 'auto', swept_bodies: 1, tet_bodies: 0, hex_fraction: 1 },
        body: { method: 'sweep', class: 'blocks', blocks: 2, partition: { cuts: 1, blocks: 2, interfaces: 1, recorded: true, cut_point: CORNER, volume_change_at_most: 1e-9 },
          conformal: { free_faces_inside: 0, faces_between_blocks_over: 0 }, scaled_jacobian: { min_at_least: 0.35, median_at_least: 0.85 } }, no_fallback_warning: true },
      mesh_panel: { swept: 1, tets: 0, text: ['1 of 1 body swept', '100% hexahedra'] },
      statistics: { method: 'sweep', warning: false, text_starts: 'swept in 2 blocks', title_says: '1 cut (recorded), 2 blocks' },
    }
    const p = b.partition, c = b.conformal
    const summaryOk = Object.keys(m.element_counts).join() === 'C3D20R' && m.element_counts.C3D20R === m.num_elements && m.gates?.verdict !== 'fail'
      && m.hex?.method === 'auto' && m.hex.swept_bodies === 1 && m.hex.tet_bodies === 0 && m.hex.hex_fraction === 1 && !m.hex.ties
      && b.method === 'sweep' && b.class === 'blocks' && b.blocks?.length === 2 && b.blocks.reduce((n, x) => n + x.elements, 0) === m.num_elements
      && !!p && p.cuts.length === 1 && p.blocks === 2 && p.interfaces === 1 && p.recorded === true && near(p.cuts[0].point, CORNER) && Math.abs(p.volume_change) <= 1e-9
      && !!c && c.free_faces_inside === 0 && c.faces_between_blocks > 0 && c.joined_nodes > 0
      && (b.scaled_jacobian?.min ?? 0) >= 0.35 && (b.scaled_jacobian?.median ?? 0) >= 0.85
      && !m.warnings.some((w) => w.includes('not swept'))
    const ok = summaryOk && mesh_panel.swept === 1 && mesh_panel.tets === 0 && expected.mesh_panel.text.every((w) => mesh_panel.text.includes(w))
      && statistics.method === 'sweep' && !statistics.warning && statistics.text.startsWith(expected.statistics.text_starts) && statistics.title.startsWith(expected.statistics.title_says)
    return {
      status: ok ? 'pass' : 'fail', expected,
      actual: { summary: { element_counts: m.element_counts, verdict: m.gates?.verdict ?? null, hex: m.hex, body: { method: b.method, class: b.class, blocks: b.blocks?.map((x) => x.elements), partition: p, conformal: c, scaled_jacobian: b.scaled_jacobian }, warnings: m.warnings },
        mesh_panel, statistics },
      metrics: { elements: m.num_elements }, evidence: [ev1, ev2],
    }
  })
})
