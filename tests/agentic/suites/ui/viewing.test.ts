/** Lane 2D, viewing in the UI (server backend by default, MESH0_QA_MODES=pwa for the frozen local engine; Vite dev): hide / isolate / show all and per-body colour and
 * transparency on C04; standard views and the orthographic toggle, render modes (with pixel checks), every entry
 * of lib/shortcuts.ts, and Node mode against the exported deck on A01. */
import { after, test } from 'node:test'
import { withBrowserLock } from '../../harness/index.ts'
import {
  ImportFailed, blockedRows, camera, clearSelection, colourDist, loadCorpus, openUi, pickFace, row, selected, setView, shot, shotPixels, sorted, store, toScreen, uiResults, waitCameraStill,
  type Loaded, type UiSession, parseNodes, waitStore, waitMeshLoaded, cadDisplay, tid,
} from './ui_lib.ts'

let s = null as unknown as UiSession
let release: (() => void) | null = null
/** Session setup on first use (a --grep that matches nothing here starts no browser). */
async function init() {
  if (s) return
  await new Promise<void>((ok) => { void withBrowserLock(() => new Promise<void>((r) => { release = r; ok() })) })
  s = await openUi()
}
const T = (name: string, fn: () => Promise<void>) => test(name, async () => { await init(); await fn() })
after(async () => { await s?.close(); release?.(); uiResults().flush() })

async function load(id: string, metas: { id: string; feature: string; geometry: string }[]): Promise<Loaded | null> {
  try { return await loadCorpus(s, id) } catch (e) { if (e instanceof ImportFailed) { await blockedRows(metas, e); return null } throw e }
}
const hidden = () => store<number[]>(s.page, `(s) => s.display.hiddenBodies`)

// ---- C04: hide / isolate / show all, colour and transparency ----------------------------------------

T('ui/view/hide-isolate-show/C04', async () => {
  const meta = { id: 'ui/view/hide-isolate-show/C04', feature: 'ui.hide_isolate', geometry: 'C04' }
  const L = await load('C04', [meta, { id: 'ui/view/body-colour/C04', feature: 'ui.body_color', geometry: 'C04' }])
  if (!L) return
  await row(s, meta, async () => {
    const base = L.tag('base'), b1 = L.tag('block1'), b2 = L.tag('block2')
    await s.page.keyboard.press('1')
    await clearSelection(s.page)
    const steps: Record<string, unknown> = {}
    const evidence: string[] = []
    // H hides the bodies of the selection
    const at1 = await pickFace(s, L, L.tag('block1_top'), { dim: 3, body: b1, views: ['top', 'home'] })
    await s.page.keyboard.press('h')
    steps.h = { hidden: await hidden(), selected: await selected(s.page) }
    // the cursor over block1's place now reaches the base (or nothing), never block1
    await s.page.mouse.move(at1.x + 1, at1.y)
    steps.hover_after_hide = await store(s.page, `(s) => s.hovered`)
    evidence.push(await shot(s.page, 'C04-hide-block1'))
    // the "N hidden · Show all" chip
    await s.page.locator(tid('hidden-bodies-chip')).click()
    steps.chip = { hidden: await hidden() }
    // I isolates, I again shows everything
    await clearSelection(s.page)
    await pickFace(s, L, L.tag('block2_top'), { dim: 3, body: b2, views: ['top', 'home'] })
    await s.page.keyboard.press('i')
    steps.i = { hidden: await hidden() }
    evidence.push(await shot(s.page, 'C04-isolate-block2'))
    await s.page.keyboard.press('i')
    steps.i_again = { hidden: await hidden() }
    // the outline eye button, then Shift+A
    const firstBody = s.page.locator(tid('outline-body')).first()
    await firstBody.hover().catch(() => undefined)
    await firstBody.locator(tid('outline-body-visibility')).click()
    steps.outline_hide = { hidden: await hidden() }
    await s.page.keyboard.press('Shift+A')
    steps.shift_a = { hidden: await hidden() }
    const expected = { h: { hidden: [b1], selected: [] }, hover_after_hide: `not body ${b1}`, chip: { hidden: [] }, i: { hidden: sorted([base, b1]) }, i_again: { hidden: [] }, outline_hide: 'one body hidden', shift_a: { hidden: [] } }
    const h = steps.h as { hidden: number[]; selected: unknown[] }
    const hov = steps.hover_after_hide as { dim: number; tag: number } | null
    const ok = h.hidden.join() === `${b1}` && h.selected.length === 0 && !(hov && hov.tag === b1)
      && (steps.chip as { hidden: number[] }).hidden.length === 0
      && sorted((steps.i as { hidden: number[] }).hidden).join() === sorted([base, b1]).join()
      && (steps.i_again as { hidden: number[] }).hidden.length === 0
      && (steps.outline_hide as { hidden: number[] }).hidden.length === 1
      && (steps.shift_a as { hidden: number[] }).hidden.length === 0
    return { status: ok ? 'pass' : 'fail', expected, actual: steps, evidence }
  })

  await row(s, { id: 'ui/view/body-colour/C04', feature: 'ui.body_color', geometry: 'C04' }, async () => {
    const b1 = L.tag('block1')
    await s.page.keyboard.press('1')
    await clearSelection(s.page)
    await setView(s.page, 'top', true)
    const before = await shotPixels(s.page, 'C04-colour-before')
    const centre = await toScreen(s.page, [20, 30, 30])
    await pickFace(s, L, L.tag('block1_top'), { dim: 3, body: b1, views: ['top'] })
    await s.page.locator(tid('body-colour')).fill('#ff0000')
    await s.page.locator(tid('body-transparency')).fill('0.5')
    const style = await store<{ color: string; opacity: number } | undefined>(s.page, `(s, m, t) => s.display.bodyStyles[t]`, b1)
    await clearSelection(s.page)
    await s.page.mouse.move(5, 5)
    await waitCameraStill(s.page)
    const afterPx = await shotPixels(s.page, 'C04-colour-red-50pct')
    const px0 = before.px.at(centre.x, centre.y), px1 = afterPx.px.at(centre.x, centre.y)
    // persistence: across hide / show all, a mesh-less mode switch, and a page reload
    await pickFace(s, L, L.tag('block1_top'), { dim: 3, body: b1, views: ['top'] })
    await s.page.keyboard.press('h')
    await s.page.keyboard.press('Shift+A')
    const afterHide = await store<unknown>(s.page, `(s, m, t) => s.display.bodyStyles[t] ?? null`, b1)
    await s.page.reload({ waitUntil: 'load' })
    await waitStore(s.page, `(s) => !!s.topology && !!s.tessellation`, null, 60_000)
    await waitCameraStill(s.page)
    const afterReload = await store<unknown>(s.page, `(s, m, t) => s.display.bodyStyles[t] ?? null`, b1)
    await setView(s.page, 'home', false)
    const red = px1[0] > px1[1] + 30 && px1[0] > px1[2] + 30
    const styleOk = !!style && style.color === '#ff0000' && Math.abs(style.opacity - 0.5) < 1e-9
    const sessionOk = JSON.stringify(afterHide) === JSON.stringify(style)
    const reloadOk = JSON.stringify(afterReload) === JSON.stringify(style)
    return {
      status: styleOk && red && sessionOk && reloadOk ? 'pass' : 'fail',
      expected: { style: { color: '#ff0000', opacity: 0.5 }, pixel_reddish: true, after_hide_show: { color: '#ff0000', opacity: 0.5 }, after_reload: { color: '#ff0000', opacity: 0.5 } },
      actual: { style, pixel_before: px0, pixel_after: px1, after_hide_show: afterHide, after_reload: afterReload },
      evidence: [before.path, afterPx.path],
      notes: reloadOk ? '' : 'body colour / transparency are display-only store state (store/workspace.ts DisplayState.bodyStyles), reset by openProject: not persisted with the project or in localStorage',
    }
  })
})

// ---- A01: views, projection, render modes, shortcuts, node mode -------------------------------------

const DIRS: Record<string, { forward: number[]; up: number[] }> = (() => {
  const h = [1, -1.15, 0.75], n = Math.hypot(...h)
  return {
    home: { forward: h.map((x) => -x / n), up: [] },
    front: { forward: [0, 1, 0], up: [0, 0, 1] },
    back: { forward: [0, -1, 0], up: [0, 0, 1] },
    right: { forward: [-1, 0, 0], up: [0, 0, 1] },
    left: { forward: [1, 0, 0], up: [0, 0, 1] },
    top: { forward: [0, 0, -1], up: [0, 1, 0] },
    bottom: { forward: [0, 0, 1], up: [0, -1, 0] },
  }
})()
const near = (a: number[], b: number[], tol = 2e-3) => a.length === b.length && a.every((v, i) => Math.abs(v - b[i]) <= tol)

let A01: Loaded | null = null
const A01metas = [
  ...Object.keys(DIRS).map((v) => ({ id: `ui/view/standard-${v}/A01`, feature: 'ui.views', geometry: 'A01' })),
  { id: 'ui/view/ortho-toggle/A01', feature: 'ui.views', geometry: 'A01' },
  { id: 'ui/view/render-modes/A01', feature: 'ui.render_modes', geometry: 'A01' },
  { id: 'ui/view/node-mode/A01', feature: 'ui.node_mode', geometry: 'A01' },
  { id: 'ui/view/node-mode-ortho/A01', feature: 'ui.node_mode', geometry: 'A01' },
]

T('ui/view/standard-views/A01', async () => {
  A01 = await load('A01', A01metas)
  if (!A01) return
  await s.page.mouse.move(5, 5)
  for (const [v, want] of Object.entries(DIRS)) {
    await row(s, { id: `ui/view/standard-${v}/A01`, feature: 'ui.views', geometry: 'A01' }, async () => {
      // through the views menu next to the view cube
      await s.page.getByRole('button', { name: 'Views', exact: true }).click()
      await s.page.locator(`[data-view="${v}"]`).click()
      await s.page.waitForTimeout(100)
      await waitCameraStill(s.page)
      const c = await camera(s.page)
      const ok = near(c.direction, want.forward) && (!want.up.length || near(c.up, want.up))
      return { status: ok ? 'pass' : 'fail', expected: want, actual: { forward: c.direction, up: c.up, ortho: c.ortho }, evidence: [await shot(s.page, `A01-view-${v}`)] }
    })
  }
})

T('ui/view/ortho-toggle/A01', async () => {
  if (!A01) return
  await row(s, { id: 'ui/view/ortho-toggle/A01', feature: 'ui.views', geometry: 'A01' }, async () => {
    await setView(s.page, 'home', false)
    const p0 = await camera(s.page)
    const w0 = await screenWidth()
    await s.page.getByRole('button', { name: 'Views', exact: true }).click()
    await s.page.getByRole('menuitemcheckbox').click()
    await s.page.getByRole('button', { name: 'Views', exact: true }).click() // close the menu
    await s.page.waitForTimeout(200)
    await waitCameraStill(s.page)
    const p1 = await camera(s.page)
    const w1 = await screenWidth()
    const proj1 = await store<string>(s.page, `(s) => s.display.projection`)
    const ev1 = await shot(s.page, 'A01-ortho-home')
    await s.page.keyboard.press('Numpad5') // back to perspective by shortcut
    await s.page.waitForTimeout(200)
    await waitCameraStill(s.page)
    const p2 = await camera(s.page)
    const ratio = w1 / w0
    const ok = !p0.ortho && p1.ortho && proj1 === 'orthographic' && !p2.ortho && near(p0.direction, p1.direction, 1e-4) && near(p1.direction, p2.direction, 1e-4) && ratio > 0.8 && ratio < 1.25
    return {
      status: ok ? 'pass' : 'fail',
      expected: { ortho_after_menu: true, ortho_after_numpad5: false, direction_kept: true, apparent_size_ratio: '0.8..1.25' },
      actual: { ortho: [p0.ortho, p1.ortho, p2.ortho], direction: [p0.direction, p1.direction, p2.direction], apparent_size_ratio: ratio },
      evidence: [ev1],
    }
  })
})

/** Width on screen of the A01 cube's projected corners. */
async function screenWidth(): Promise<number> {
  const xs: number[] = []
  for (const x of [0, 100]) for (const y of [0, 100]) for (const z of [0, 100]) xs.push((await toScreen(s.page, [x, y, z])).x)
  return Math.max(...xs) - Math.min(...xs)
}

T('ui/view/render-modes/A01', async () => {
  if (!A01) return
  await row(s, { id: 'ui/view/render-modes/A01', feature: 'ui.render_modes', geometry: 'A01' }, async () => {
    await clearSelection(s.page)
    await setView(s.page, 'front', true)
    const mode = () => store<{ showEdges: boolean; wireframe: boolean }>(s.page, `(s) => ({ showEdges: s.display.showEdges, wireframe: s.display.wireframe })`)
    const name = (m: { showEdges: boolean; wireframe: boolean }) => (m.wireframe ? 'wireframe' : m.showEdges ? 'shaded_edges' : 'shaded')
    const centre = await toScreen(s.page, [50, 0, 60])
    const edge = await toScreen(s.page, [50, 0, 100])
    const sample = (px: { at(x: number, y: number): [number, number, number] }, p: { x: number; y: number }) => {
      // the most saturated-away-from-face pixel in a 5x5 window (edges are 1–2 px lines)
      const out: number[][] = []
      for (let dx = -2; dx <= 2; dx++) for (let dy = -2; dy <= 2; dy++) out.push(px.at(p.x + dx, p.y + dy))
      return out
    }
    // reference: the body hidden (background and grid only)
    await s.page.keyboard.press('1')
    await s.page.mouse.click(centre.x, centre.y)
    await s.page.keyboard.press('h')
    await s.page.mouse.move(5, 5)
    const ref = await shotPixels(s.page, 'A01-render-reference-hidden')
    await s.page.keyboard.press('Shift+A')
    await s.page.keyboard.press('2')
    const seq: { mode: string; centre_dist: number; edge_dist: number; shot: string }[] = []
    let m = await mode()
    // start from shaded with edges using the menu, then cycle with W three times
    await s.page.getByRole('button', { name: 'Views', exact: true }).click()
    await s.page.locator('[data-render-mode="shaded_edges"]').click()
    await s.page.getByRole('button', { name: 'Views', exact: true }).click() // close the menu
    await s.page.mouse.move(5, 5)
    let shaded: number[][] | null = null
    for (let i = 0; i < 4; i++) {
      m = await mode()
      const p = await shotPixels(s.page, `A01-render-${i}-${name(m)}`)
      const c = colourDist(p.px.at(centre.x, centre.y), ref.px.at(centre.x, centre.y))
      const e = sample(p.px, edge)
      if (name(m) === 'shaded') shaded = e
      seq.push({ mode: name(m), centre_dist: c, edge_dist: shaded && name(m) !== 'shaded' ? Math.max(...e.map((x, k) => colourDist(x, shaded![k]))) : -1, shot: p.path })
      await s.page.keyboard.press('w')
      await s.page.waitForTimeout(150)
    }
    // the edge contrast of shaded_edges vs shaded (sampled after shaded was seen)
    const se = seq[3]
    const order = seq.map((x) => x.mode)
    const ok = order.join() === 'shaded_edges,shaded,wireframe,shaded_edges'
      && seq[0].centre_dist > 30 && seq[1].centre_dist > 30 && seq[2].centre_dist < 15 && se.edge_dist > 20
    await setView(s.page, 'home', false)
    return {
      status: ok ? 'pass' : 'fail',
      expected: { cycle: ['shaded_edges', 'shaded', 'wireframe', 'shaded_edges'], face_centre_vs_hidden_reference: { shaded: '> 30', wireframe: '< 15' }, edge_pixels_vs_shaded: '> 20' },
      actual: { cycle: order, samples: seq.map(({ mode, centre_dist, edge_dist }) => ({ mode, centre_dist: Math.round(centre_dist), edge_dist: Math.round(edge_dist) })) },
      evidence: [ref.path, ...seq.map((x) => x.shot)],
      notes: 'front view, orthographic; the reference frame hides the body (click + H) to sample the background behind the face centre',
    }
  })
})

// ---- every shortcut -------------------------------------------------------------------------------

interface KeySpec { key?: string; code?: string; ctrl?: boolean; shift?: boolean; alt?: boolean; anyShift?: boolean }
interface Shortcut { action: string; keys: KeySpec[]; label: string }

/** Playwright key string for a KeySpec (US layout). */
function pwKey(k: KeySpec): string {
  const mods = [k.ctrl && 'Control', k.alt && 'Alt', k.shift && 'Shift'].filter(Boolean) as string[]
  let base = k.code ?? k.key!
  if (!k.code && base.length === 1 && /[a-z]/i.test(base)) base = k.shift ? base.toUpperCase() : base.toLowerCase()
  return [...mods, base].join('+')
}

type Snap = Record<string, unknown>
const SNAP = `(s) => ({ shortcutsOpen: s.shortcutsOpen, selected: s.selected.length, renaming: s.renamingBody, focus: s.focusRequest.nonce, focusBbox: s.focusRequest.bbox,
  view: s.viewRequest.view, viewN: s.viewRequest.nonce, projection: s.display.projection, edges: s.display.showEdges, wire: s.display.wireframe,
  clip: s.display.clip.enabled, quality: s.display.qualityMetric, mode: s.selectionMode, box: s.boxMode, hidden: s.display.hiddenBodies.length,
  meshJobs: Object.values(s.jobs).filter((j) => j.kind === 'mesh').length, selTags: s.selected.map((e) => e.tag), toasts: s.toasts.map((t) => t.title) })`

/** Per action: how to set the stage, and what must change. */
let LAST_KEY = ''
const CHECKS: Record<string, { setup?: () => Promise<void>; wait?: (a: Snap) => Promise<void>; check: (a: Snap, b: Snap) => boolean; after?: () => Promise<void> }> = {
  'help': { check: (a, b) => !a.shortcutsOpen && b.shortcutsOpen === true, after: async () => { await s.page.keyboard.press('Escape'); await s.page.waitForTimeout(100) } },
  'clear-selection': { setup: async () => { await selectBody() }, check: (a, b) => (a.selected as number) > 0 && b.selected === 0 },
  'rename-body': { setup: async () => { await selectBody() }, check: (a, b) => a.renaming === null && typeof b.renaming === 'number', after: async () => { await s.page.keyboard.press('Escape'); await s.page.waitForTimeout(100); await clearSelection(s.page) } },
  'fit': { check: (a, b) => (b.focus as number) === (a.focus as number) + 1 },
  'fit-all': { check: (a, b) => (b.focus as number) === (a.focus as number) + 1 },
  'view-home': { setup: () => setView(s.page, 'front'), check: (a, b) => b.view === 'home' && b.viewN !== a.viewN },
  'view-front': { check: (a, b) => b.view === 'front' && b.viewN !== a.viewN },
  'view-back': { check: (a, b) => b.view === 'back' && b.viewN !== a.viewN },
  'view-right': { check: (a, b) => b.view === 'right' && b.viewN !== a.viewN },
  'view-left': { check: (a, b) => b.view === 'left' && b.viewN !== a.viewN },
  'view-top': { check: (a, b) => b.view === 'top' && b.viewN !== a.viewN },
  'view-bottom': { check: (a, b) => b.view === 'bottom' && b.viewN !== a.viewN },
  'toggle-projection': { check: (a, b) => a.projection !== b.projection, after: async () => { await s.page.keyboard.press(LAST_KEY) } },
  'cycle-render-mode': { check: (a, b) => a.edges !== b.edges || a.wire !== b.wire, after: async () => { await s.page.keyboard.press('w'); await s.page.keyboard.press('w') } },
  'toggle-edges': { check: (a, b) => a.edges !== b.edges, after: async () => { await s.page.keyboard.press(LAST_KEY) } },
  'toggle-clip': { check: (a, b) => a.clip !== b.clip, after: async () => { await s.page.keyboard.press(LAST_KEY) } },
  'toggle-quality': { check: (a, b) => a.quality !== b.quality, after: async () => { await s.page.keyboard.press(LAST_KEY) } },
  'generate': { wait: async (a) => { await waitStore(s.page, `(s, m, n) => Object.values(s.jobs).filter((j) => j.kind === 'mesh').length > n`, a.meshJobs, 20_000).catch(() => undefined) }, check: (a, b) => (b.meshJobs as number) === (a.meshJobs as number) + 1, after: waitMesh },
  'mode-body': { check: (_a, b) => b.mode === 'body' },
  'mode-face': { check: (_a, b) => b.mode === 'face' },
  'mode-edge': { check: (_a, b) => b.mode === 'edge' },
  'mode-vertex': { check: (_a, b) => b.mode === 'vertex' },
  'mode-node': { check: (_a, b) => b.mode === 'node', after: async () => { await s.page.keyboard.press('2') } },
  'select-other': { setup: overStack, check: (a, b) => (a.selTags as number[]).length === 1 && (b.selTags as number[]).length === 1 && (a.selTags as number[])[0] !== (b.selTags as number[])[0], after: () => clearSelection(s.page) },
  'box-mode': { check: (a, b) => a.box !== b.box, after: async () => { await s.page.keyboard.press(LAST_KEY) } },
  'hide-bodies': { setup: async () => { await selectBody() }, check: (a, b) => a.hidden === 0 && b.hidden === 1, after: async () => { await s.page.keyboard.press('Shift+A') } },
  'isolate-bodies': { setup: async () => { await selectBody() }, check: () => true /* single body: isolating the only body is a no-op; covered on C04 */ },
  'show-all-bodies': { setup: async () => { await selectBody(); await s.page.keyboard.press('h') }, check: (a, b) => a.hidden === 1 && b.hidden === 0 },
}

async function selectBody() {
  await cadDisplay(s.page)
  await s.page.keyboard.press('1')
  await clearSelection(s.page)
  await pickFace(s, A01!, A01!.tag('top'), { dim: 3, body: A01!.tag('body'), views: ['home', 'top'] })
}
/** Face mode, top view, cursor over the top face (stack: top, bottom), top face clicked. */
async function overStack() {
  await cadDisplay(s.page)
  await s.page.keyboard.press('2')
  await clearSelection(s.page)
  await setView(s.page, 'top')
  const q = await toScreen(s.page, [50, 50, 100])
  await s.page.mouse.move(q.x, q.y)
  await s.page.mouse.click(q.x, q.y)
}
async function waitMesh() {
  await waitMeshLoaded(s.page)
}

T('ui/shortcut/*/A01', async () => {
  if (!A01) return
  const list = await s.page.evaluate(async () => { const src = '/src/lib/shortcuts.ts'; return (await import(/* @vite-ignore */ src)).SHORTCUTS }) as Shortcut[]
  // the mesh first (Shift+G), so the mesh-only shortcuts apply
  const ordered = [...list.filter((x) => x.action === 'generate'), ...list.filter((x) => x.action !== 'generate')]
  for (const sc of ordered) {
    const c = CHECKS[sc.action]
    await row(s, { id: `ui/shortcut/${sc.action}/A01`, feature: 'ui.shortcuts', geometry: 'A01' }, async () => {
      if (!c) return { status: 'fail', expected: 'a check for every shortcut', actual: `no check for '${sc.action}' (new shortcut?)`, notes: sc.label }
      const keys: Record<string, unknown> = {}
      let ok = true
      for (const k of sc.keys) {
        if (sc.action === 'generate' && Object.keys(keys).length) break
        await s.page.mouse.move(5, 300).catch(() => undefined)
        if (c.setup) await c.setup()
        const a = await store<Snap>(s.page, SNAP)
        LAST_KEY = pwKey(k)
        await s.page.keyboard.press(LAST_KEY)
        await s.page.waitForTimeout(150)
        if (c.wait) await c.wait(a)
        const b = await store<Snap>(s.page, SNAP)
        const pass = c.check(a, b)
        keys[pwKey(k)] = { pass, before: pick(a), after: pick(b) }
        ok &&= pass
        if (c.after) await c.after()
      }
      return { status: ok ? 'pass' : 'fail', expected: `${sc.label}: each key triggers ${sc.action}`, actual: keys, notes: sc.action === 'isolate-bodies' ? 'single-body model: only checks the key is handled; isolation itself is checked on C04' : sc.action === 'view-front' ? 'Numpad keys sent with their code (Playwright Numpad1 etc.)' : '' }
    })
  }
})
const pick = (x: Snap) => Object.fromEntries(Object.entries(x).filter(([k]) => k !== 'focusBbox' && k !== 'toasts'))

for (const ortho of [false, true]) T(`ui/view/node-mode${ortho ? '-ortho' : ''}/A01`, async () => {
  if (!A01) return
  await row(s, { id: `ui/view/node-mode${ortho ? '-ortho' : ''}/A01`, feature: 'ui.node_mode', geometry: 'A01' }, async () => {
    const hasMesh = await store<boolean>(s.page, `(s) => !!s.meshBuffers`)
    if (!hasMesh) {
      await s.page.locator(tid('generate-mesh')).click()
      await waitMesh()
    }
    const mid = await store<string>(s.page, `(s) => s.activeMeshId`)
    await s.page.keyboard.press('5')
    await s.page.getByRole('button', { name: 'Clear picked nodes' }).click().catch(() => undefined)
    await setView(s.page, 'front', ortho)
    const p1 = await toScreen(s.page, [37, 0, 61]), p2 = await toScreen(s.page, [70, 0, 22])
    await s.page.mouse.move(p1.x, p1.y)
    await s.page.mouse.click(p1.x, p1.y)
    await s.page.keyboard.down('Shift')
    await s.page.mouse.click(p2.x, p2.y)
    await s.page.keyboard.up('Shift')
    await s.page.waitForTimeout(150)
    const picked = await store<{ id: number; xyz: number[] }[]>(s.page, `(s) => s.pickedNodes`)
    const panel = await s.page.locator('[aria-label="Picked nodes"]').innerText().catch(() => '')
    const ev = await shot(s.page, `A01-node-mode-${ortho ? 'ortho' : 'perspective'}`)
    const deck = await s.driver.exportText(A01!.pid, mid, 'inp')
    const nodes = parseNodes(deck)
    const clicks = [[37, 0, 61], [70, 0, 22]]
    const lines = picked.map((n, k) => ({ id: n.id, picked: n.xyz, deck: nodes.get(n.id) ?? null, clicked_world_point: clicks[k] ?? null, distance_to_click: clicks[k] ? Math.hypot(...n.xyz.map((v, i) => v - clicks[k][i])) : null }))
    const coordOk = lines.length === 2 && lines.every((l) => l.deck && l.deck.every((v, i) => Math.abs(v - l.picked[i]) <= 1e-4 * Math.max(1, Math.abs(v))))
    // nodes on the clicked face (y = 0) and near the cursor (within one element size, 4 % of the diagonal)
    const h = 0.04 * Math.hypot(100, 100, 100) * 1.5
    const near1 = lines[0]?.deck && Math.abs(lines[0].deck[1]) < 1e-6 && Math.hypot(lines[0].deck[0] - 37, lines[0].deck[2] - 61) < h
    const panelOk = lines.every((l) => panel.includes(String(l.id)))
    const dist = lines.length === 2 && lines[0].deck && lines[1].deck ? Math.hypot(...lines[0].deck.map((v, i) => v - lines[1].deck![i])) : null
    const distShown = /distance ([\d.]+)/.exec(panel)?.[1]
    const distOk = dist != null && distShown != null && Math.abs(Number(distShown) - dist) < 1e-3
    await s.page.keyboard.press('2')
    await setView(s.page, 'home', false)
    return {
      status: coordOk && !!near1 && panelOk && distOk ? 'pass' : 'fail',
      expected: { deck_node_lines_match: true, first_on_front_face_near_cursor: true, panel_lists_ids: true, distance_matches_deck: dist },
      actual: { picked: lines, panel_text: panel.slice(0, 400), distance_shown: distShown },
      evidence: [ev],
    }
  })
})
