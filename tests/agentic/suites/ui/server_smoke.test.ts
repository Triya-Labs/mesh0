/** Lane 2D, one server-mode smoke: the same UI on Vite dev with VITE_BACKEND=server against a fresh FastAPI.
 * Checks that the selection, view, mesh, histogram and Node-mode paths work when the data comes from the service
 * (topology, tessellation, M0B mesh buffer and the .inp deck over HTTP). */
import { after, test } from 'node:test'
import { entry, withBrowserLock } from '../../harness/index.ts'
import { ImportFailed, blockedRows, camera, clearSelection, loadCorpus, openUi, pickFace, row, selected, setView, shot, sorted, store, toScreen, uiResults, waitCameraStill, VIEW_DIRS, type Loaded, type UiSession, openQualityTab, parseNodes, waitMeshLoaded, tid } from './ui_lib.ts'

let s = null as unknown as UiSession
let release: (() => void) | null = null
/** Session setup on first use (a --grep that matches nothing here starts no browser). */
async function init() {
  if (s) return
  await new Promise<void>((ok) => { void withBrowserLock(() => new Promise<void>((r) => { release = r; ok() })) })
  s = await openUi('server')
}
/** After a view key (Numpad1, Numpad5): the key is handled and the camera tween starts a few frames later on a slow
 * runner, so a still-camera poll alone can return on the old view, or on a pause mid-tween (CI run 47463330394 read
 * forward [-0.126, 0.989, -0.081] after Numpad1). Wait for the target state first, like ui_lib setView (M3-N6), then for
 * a still camera. Times out silently: the row's own assertion then reports what the camera shows. */
async function waitCamera(page: UiSession['page'], want: (c: Awaited<ReturnType<typeof camera>>) => boolean, timeoutMs = 10_000): Promise<void> {
  const t0 = Date.now()
  while (Date.now() - t0 < timeoutMs) {
    if (want(await camera(page))) break
    await page.waitForTimeout(100)
  }
  await waitCameraStill(page)
}
const near = (a: number[], b: number[]) => a.every((x, i) => Math.abs(x - b[i]) < 2e-3)

const T = (name: string, fn: () => Promise<void>) => test(name, async () => { await init(); await fn() })
after(async () => { await s?.close(); release?.(); uiResults().flush() })

T('ui/server/api-mode', async () => {
  await row(s, { id: 'ui/server/api-mode', feature: 'ui.server_mode', geometry: 'n/a' }, async () => {
    const mode = await s.page.evaluate(async () => { const src = '/src/lib/api.ts'; const m = await import(/* @vite-ignore */ src); return { mode: m.api.mode ?? null, isLocal: m.isLocal } })
    return { status: mode.isLocal === false ? 'pass' : 'fail', expected: { isLocal: false }, actual: mode }
  })
})

T('ui/server/select-tangent/B05', async () => {
  const meta = { id: 'ui/server/select-tangent/B05', feature: 'ui.select.tangent', geometry: 'B05' }
  let L: Loaded
  try { L = await loadCorpus(s, 'B05') } catch (e) { if (e instanceof ImportFailed) { await blockedRows([meta], e); return } throw e }
  await row(s, meta, async () => {
    const spec = (entry('B05').truth as { selection_sets: Record<string, { seed: string; expect: string[] }> }).selection_sets.tangent_chain_from_side_ymin
    await s.page.keyboard.press('2')
    await clearSelection(s.page)
    await pickFace(s, L, L.tag(spec.seed))
    await s.page.locator(tid('select-tangent')).click()
    const got = sorted((await selected(s.page)).map((e) => e.tag))
    const want = sorted(spec.expect.map((n) => L.tag(n)))
    return { status: got.join() === want.join() ? 'pass' : 'fail', expected: want, actual: got, evidence: [await shot(s.page, 'server-B05-tangent')] }
  })
})

T('ui/server/mesh-views-histogram-node/A01', async () => {
  const metas = ['views', 'histogram', 'node-mode'].map((k) => ({ id: `ui/server/${k}/A01`, feature: k === 'views' ? 'ui.views' : k === 'histogram' ? 'ui.histogram' : 'ui.node_mode', geometry: 'A01' }))
  let L: Loaded
  try { L = await loadCorpus(s, 'A01') } catch (e) { if (e instanceof ImportFailed) { await blockedRows(metas, e); return } throw e }
  await row(s, metas[0], async () => {
    const front = VIEW_DIRS.front
    await s.page.keyboard.press('Numpad1')
    await waitCamera(s.page, (c) => near(c.direction, front.forward) && near(c.up, front.up))
    const c = await camera(s.page)
    await s.page.keyboard.press('Numpad5')
    await waitCamera(s.page, (k) => k.ortho !== c.ortho)
    const o = await camera(s.page)
    await s.page.keyboard.press('Numpad5')
    await waitCamera(s.page, (k) => k.ortho === c.ortho)
    const ok = Math.abs(c.direction[1] - 1) < 2e-3 && o.ortho && !c.ortho
    return { status: ok ? 'pass' : 'fail', expected: { front_forward: [0, 1, 0], ortho_after_numpad5: true }, actual: { forward: c.direction, ortho: [c.ortho, o.ortho] }, evidence: [await shot(s.page, 'server-A01-front-ortho')] }
  })
  await s.page.locator(tid('generate-mesh')).click()
  await waitMeshLoaded(s.page).catch(() => undefined)
  const mid = await store<string | null>(s.page, `(s) => s.meshBuffers ? s.activeMeshId : null`)
  if (!mid) { await blockedRows(metas.slice(1), new Error('A01 mesh did not load in server mode')); return }
  await row(s, metas[1], async () => {
    await openQualityTab(s.page)
    const q = await store<{ name: string; label: string; counts: number[] }>(s.page, `(s) => s.meshes.find((m) => m.id === s.activeMeshId).quality[0]`)
    const i = q.counts.indexOf(Math.max(...q.counts))
    const bin = s.page.locator(tid('hist-bin', { metric: q.name, bin: i }))
    await bin.click()
    const r = await store<{ count: number }>(s.page, `(s) => { const iso = s.display.isolate; const b = s.meshBuffers.buffers['q_' + iso.metric]; let count = 0; for (let e = 0; e < b.length; e++) if (b[e] >= iso.lo && (b[e] < iso.hi || iso.hi === Infinity)) count++; return { count } }`)
    const ev = await shot(s.page, 'server-A01-histogram')
    await bin.click()
    return { status: r.count === q.counts[i] ? 'pass' : 'fail', expected: { metric: q.name, bin: i, count: q.counts[i] }, actual: { recount: r.count }, evidence: [ev] }
  })
  await row(s, metas[2], async () => {
    await s.page.keyboard.press('5')
    await setView(s.page, 'front', true)
    const p = await toScreen(s.page, [37, 0, 61])
    await s.page.mouse.move(p.x, p.y)
    await s.page.mouse.click(p.x, p.y)
    const picked = await store<{ id: number; xyz: number[] }[]>(s.page, `(s) => s.pickedNodes`)
    const deck = parseNodes(await s.driver.exportText(L.pid, mid, 'inp'))
    const d = picked[0] ? deck.get(picked[0].id) : null
    const dist = picked[0] ? Math.hypot(...picked[0].xyz.map((v, k) => v - [37, 0, 61][k])) : null
    // the node must match its deck line and lie near the clicked point (within 1.5 x the default size, 4 % of the diagonal)
    const ok = !!d && d.every((v, k) => Math.abs(v - picked[0].xyz[k]) <= 1e-4 * Math.max(1, Math.abs(v))) && dist !== null && dist < 0.06 * Math.hypot(100, 100, 100)
    const ev = await shot(s.page, 'server-A01-node-mode')
    await s.page.keyboard.press('2')
    return { status: ok ? 'pass' : 'fail', expected: { deck_line: d, clicked_world_point: [37, 0, 61], distance_to_click: '< 10.4 mm' }, actual: { picked, distance_to_click: dist }, evidence: [ev] }
  })
})
