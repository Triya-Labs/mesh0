/** Lane 2D, selection tools in the PWA UI (local engine, Vite dev) on B05 (selection fixture) and C04 (3 bodies).
 * Seeds are picked with real clicks on the canvas; tools are run with the Inspector buttons, the right-click menu and
 * the keyboard; results are read from the live store and compared with the manifest's selection_sets (by locator). */
import { after, test } from 'node:test'
import { entry, type Locator } from '../../harness/index.ts'
import {
  ImportFailed, blockedRows, clearSelection, dragBox, loadCorpus, openUi, pickFace, row, selected, setView, shot, sorted, store, toScreen, uiResults,
  type Loaded, type UiSession,
} from './ui_lib.ts'
import { withBrowserLock } from '../../harness/index.ts'

let s = null as unknown as UiSession
let B05: Loaded | null = null
let B05err: Error | null = null
let release: (() => void) | null = null

/** Session setup on first use (a --grep that matches nothing here starts no browser). */
async function init() {
  if (s) return
  await new Promise<void>((resolveLock) => {
    void withBrowserLock(() => new Promise<void>((r) => { release = r; resolveLock() }))
  })
  s = await openUi('local')
  try { B05 = await loadCorpus(s, 'B05') } catch (e) { if (e instanceof ImportFailed) B05err = e; else throw e }
}
const T = (name: string, fn: () => Promise<void>) => test(name, async () => { await init(); await fn() })
after(async () => { await s?.close(); release?.(); uiResults().flush() })

const sets = (entry('B05') as unknown as { truth: { selection_sets: Record<string, { seed: string | string[]; expand: string; expect?: string[]; expect_count_minus?: number }> } }).truth.selection_sets
const BUTTON: Record<string, string> = { tangent: 'Tangent chain', same_radius: 'Same radius', same_size: 'Same area' }
const FEATURE: Record<string, string> = { tangent: 'ui.select.tangent', same_radius: 'ui.select.same_radius', same_size: 'ui.select.same_size', invert: 'ui.select.invert' }

for (const [name, spec] of Object.entries(sets)) {
  T(`ui/select/${name}/B05`, async () => {
    const meta = { id: `ui/select/${name}/B05`, feature: FEATURE[spec.expand], geometry: 'B05' }
    if (!B05) { await blockedRows([meta], B05err!); return }
    await row(s, meta, async () => {
      const L = B05!
      await s.page.keyboard.press('2') // face mode (shortcut)
      await clearSelection(s.page)
      const seeds = Array.isArray(spec.seed) ? spec.seed : [spec.seed]
      const picks = []
      for (const [i, n] of seeds.entries()) picks.push(await pickFace(s, L, L.tag(n), { additive: i > 0 }))
      const seedTags = seeds.map((n) => L.tag(n))
      const before = (await selected(s.page)).map((e) => e.tag)
      if (sorted(before).join() !== sorted(seedTags).join()) return { status: 'fail', expected: { seed: seedTags }, actual: { selected_after_clicks: before, picks }, evidence: [await shot(s.page, `B05-${name}-seed`)], notes: 'real clicks did not select the seed faces' }
      if (spec.expand === 'invert') {
        await s.page.getByRole('button', { name: 'Invert', exact: true }).click()
        const after = (await selected(s.page))
        const total = L.topo.faces.length
        const tags = after.map((e) => e.tag)
        const ok = after.every((e) => e.dim === 2) && tags.length === total - seedTags.length && !seedTags.some((t) => tags.includes(t)) && new Set([...tags, ...seedTags]).size === total
        const evidence = [await shot(s.page, `B05-${name}`)]
        return { status: ok ? 'pass' : 'fail', expected: { count: total - seedTags.length, excludes: seedTags }, actual: { count: tags.length, tags: sorted(tags) }, evidence, metrics: { faces: total } }
      }
      await s.page.getByRole('button', { name: BUTTON[spec.expand], exact: true }).click()
      await s.page.waitForTimeout(100)
      const got = sorted((await selected(s.page)).filter((e) => e.dim === 2).map((e) => e.tag))
      const want = sorted(spec.expect!.map((n) => L.tag(n)))
      const evidence = [await shot(s.page, `B05-${name}`)]
      return { status: got.join() === want.join() ? 'pass' : 'fail', expected: { faces: want, names: spec.expect }, actual: { faces: got }, evidence, notes: `seed picked in view ${picks.map((p) => p.view).join(',')}` }
    })
  })
}

T('ui/select/invert-bodies/C04', async () => {
  // C04 in body mode: invert of one body selects the other two (uses its own page load)
  const meta = { id: 'ui/select/invert-bodies/C04', feature: 'ui.select.invert', geometry: 'C04' }
  let L: Loaded
  try { L = await loadCorpus(s, 'C04') } catch (e) { if (e instanceof ImportFailed) { await blockedRows([meta], e); return } throw e }
  await row(s, meta, async () => {
    await s.page.keyboard.press('1') // body mode
    await clearSelection(s.page)
    const block1 = L.tag('block1')
    // a face of block1's top, picked as a body
    const face = L.tag('block1_top')
    const at = await pickFace(s, L, face, { dim: 3, body: block1 })
    const sel = await selected(s.page)
    // the body Inspector has no selection tools: use the viewport's right-click menu
    await s.page.mouse.click(at.x, at.y, { button: 'right' })
    await s.page.getByRole('menuitem', { name: /^Invert/ }).click()
    const after = await selected(s.page)
    const want = sorted([L.tag('base'), L.tag('block2')])
    const got = sorted(after.filter((e) => e.dim === 3).map((e) => e.tag))
    const ok = sel.length === 1 && sel[0].tag === block1 && got.join() === want.join() && after.length === 2
    return { status: ok ? 'pass' : 'fail', expected: { picked: block1, inverted: want }, actual: { picked: sel, inverted: got }, evidence: [await shot(s.page, 'C04-invert-bodies')] }
  })
  // back to B05 for the remaining tests
  if (B05) B05 = await loadCorpus(s, 'B05')
})

T('ui/select/behind/B05', async () => {
  const meta = { id: 'ui/select/behind/B05', feature: 'ui.select.behind', geometry: 'B05' }
  if (!B05) { await blockedRows([meta], B05err!); return }
  await row(s, meta, async () => {
    const L = B05!
    await s.page.keyboard.press('2')
    await clearSelection(s.page)
    // top view: a vertical ray through the top face at the 'top' locator meets the top face, then the bottom face
    await setView(s.page, 'top')
    const loc = (L.entry.locators as Record<string, Locator>).top
    const q = await toScreen(s.page, loc.point)
    await s.page.mouse.move(q.x, q.y)
    const stack = await store<{ dim: number; tag: number }[]>(s.page, `(s) => s.pickStack`)
    await s.page.mouse.click(q.x, q.y)
    const first = await selected(s.page)
    await s.page.keyboard.press('n') // select other (shortcut)
    const second = await selected(s.page)
    await s.page.keyboard.press('n')
    const third = await selected(s.page)
    // the same through the right-click menu ("Select other")
    await s.page.mouse.click(q.x, q.y, { button: 'right' })
    const menuItem = s.page.getByRole('menuitem', { name: /Select other/ })
    const hasMenu = await menuItem.count() > 0
    const menuDisabled = hasMenu ? await menuItem.first().isDisabled() : null
    const stackAtMenu = await store<{ dim: number; tag: number }[]>(s.page, `(s) => s.pickStack`)
    const menuShot = await shot(s.page, 'B05-select-behind-menu')
    if (hasMenu && !menuDisabled) await menuItem.first().click()
    const stackAfterMenu = await store<{ dim: number; tag: number }[]>(s.page, `(s) => s.pickStack`)
    const fourth = await selected(s.page)
    const toasts = await store<string[]>(s.page, `(s) => s.toasts.map((t) => t.title)`)
    const top = L.tag('top'), bottom = L.tag('bottom')
    const ok = stack.length >= 2 && stack[0].tag === top && stack[1].tag === bottom
      && first.length === 1 && first[0].tag === top && second.length === 1 && second[0].tag === bottom
      && third.length === 1 && third[0].tag === (stack.length > 2 ? stack[2].tag : top)
    const menuOk = !hasMenu || (fourth.length === 1 && fourth[0].tag !== third[0]?.tag)
    return {
      status: ok && menuOk ? 'pass' : 'fail',
      expected: { stack_head: [top, bottom], click: top, n1: bottom, n2: stack.length > 2 ? stack[2].tag : top, menu_changes_pick: true },
      actual: { stack: stack.map((e) => e.tag), click: first, n1: second, n2: third, menu: hasMenu ? fourth : 'no Select other menu item', menu_item_disabled: menuDisabled, stack_when_menu_open: stackAtMenu.map((e) => e.tag), stack_after_menu_click: stackAfterMenu.map((e) => e.tag), toasts_after_menu: toasts },
      evidence: [menuShot, await shot(s.page, 'B05-select-behind')],
    }
  })
})

/** World rectangle (top view, ortho) → page rectangle. */
async function rectFor(lo: number[], hi: number[], z: number) {
  const a = await toScreen(s.page, [lo[0], hi[1], z]) // top-left on screen (+Y up)
  const b = await toScreen(s.page, [hi[0], lo[1], z])
  return { a, b }
}

T('ui/select/box-window-shift-drag/B05', async () => {
  const meta = { id: 'ui/select/box-window-shift-drag/B05', feature: 'ui.select.box', geometry: 'B05' }
  if (!B05) { await blockedRows([meta], B05err!); return }
  await row(s, meta, async () => {
    const L = B05!
    await s.page.keyboard.press('2')
    await clearSelection(s.page)
    await setView(s.page, 'top', true)
    const hole = L.topo.faces.find((f) => f.tag === L.tag('hole10_0'))!
    const m = 2 // mm margin around the hole's bbox in XY; nothing else lies entirely inside
    const { a, b } = await rectFor([hole.bbox[0] - m, hole.bbox[1] - m], [hole.bbox[3] + m, hole.bbox[4] + m], 20)
    // left to right = window; a real Shift+drag on the canvas
    await dragBox(s.page, a, b, { shift: true })
    const got = sorted((await selected(s.page)).map((e) => e.tag))
    const want = [L.tag('hole10_0')]
    const evidence = [await shot(s.page, 'B05-box-window')]
    await setView(s.page, 'home', false)
    return { status: got.join() === want.join() ? 'pass' : 'fail', expected: { faces: want }, actual: { faces: got }, evidence, notes: 'ortho top view, rectangle = hole10_0 bbox ± 2 mm, drawn left to right with Shift held' }
  })
})

T('ui/select/box-crossing-boxmode/B05', async () => {
  const meta = { id: 'ui/select/box-crossing-boxmode/B05', feature: 'ui.select.box', geometry: 'B05' }
  if (!B05) { await blockedRows([meta], B05err!); return }
  await row(s, meta, async () => {
    const L = B05!
    await s.page.keyboard.press('2')
    await clearSelection(s.page)
    await setView(s.page, 'top', true)
    const hole = L.topo.faces.find((f) => f.tag === L.tag('hole10_0'))!
    const m = 2
    const { a, b } = await rectFor([hole.bbox[0] - m, hole.bbox[1] - m], [hole.bbox[3] + m, hole.bbox[4] + m], 20)
    await s.page.keyboard.press('b') // box mode on (shortcut)
    const boxMode = await store<boolean>(s.page, `(s) => s.boxMode`)
    // right to left = crossing (touches); plain drag in box mode replaces the selection
    await dragBox(s.page, b, a)
    const got = sorted((await selected(s.page)).map((e) => e.tag))
    await s.page.keyboard.press('b')
    // touching the rectangle in XY: the hole wall, the top plate face and the bottom face (box select ignores occlusion)
    const want = sorted([L.tag('hole10_0'), L.tag('top'), L.tag('bottom')])
    const evidence = [await shot(s.page, 'B05-box-crossing')]
    await setView(s.page, 'home', false)
    return { status: boxMode && got.join() === want.join() ? 'pass' : 'fail', expected: { box_mode: true, faces: want }, actual: { box_mode: boxMode, faces: got }, evidence, notes: 'ortho top view; crossing selects through (no occlusion test), so the hidden bottom face counts' }
  })
})

T('ui/select/saved-selection-sizing/B05', async () => {
  const meta = { id: 'ui/select/saved-selection-sizing/B05', feature: 'ui.saved_selection', geometry: 'B05' }
  if (!B05) { await blockedRows([meta], B05err!); return }
  await row(s, meta, async () => {
    const L = B05!
    await s.page.keyboard.press('2')
    await clearSelection(s.page)
    const holes = ['hole10_0', 'hole10_1', 'hole10_2', 'hole10_3'].map((n) => L.tag(n))
    for (const [i, t] of holes.entries()) await pickFace(s, L, t, { additive: i > 0 })
    // Inspector quick action "Selection" creates a named selection from the current selection
    await s.page.getByRole('button', { name: 'Selection', exact: true }).click()
    const ns = await store<{ id: string; name: string; entities: { dim: number; tag: number }[] }[]>(s.page, `(s) => s.settings.named_selections`)
    const set = ns[ns.length - 1]
    // a face sizing control from the outline's "+" next to "Sizing controls" (empty selection first)
    await clearSelection(s.page)
    await s.page.getByTitle('Add sizing controls').click()
    const ctl0 = await store<{ id: string; kind: string }[]>(s.page, `(s) => s.settings.sizing_controls`)
    const ctl = ctl0[ctl0.length - 1]
    // bind it to the set: the "Scope from" select
    const sel = s.page.locator('select').filter({ has: s.page.locator(`option[value="${set.id}"]`) })
    await sel.selectOption(set.id)
    const bound = await store<{ id: string; kind: string; named_selection: string | null; entities: { dim: number; tag: number }[] }>(s.page, `(s, m, id) => s.settings.sizing_controls.find((c) => c.id === id)`, ctl.id)
    // grow the set by the two 6 mm holes (pick, open the set, "Add") and check the control follows
    const extra = ['hole6_0', 'hole6_1'].map((n) => L.tag(n))
    // open the set first (the outline row shows its entities in the viewport), then pick, then "+ Add"
    await s.page.getByText(set.name, { exact: true }).first().click()
    await clearSelection(s.page)
    for (const [i, t] of extra.entries()) await pickFace(s, L, t, { additive: i > 0 })
    const shotSet = await shot(s.page, 'B05-saved-selection-before-add')
    await s.page.getByRole('button', { name: /\+ Add/ }).first().click()
    await s.page.waitForTimeout(1200) // autosave (800 ms)
    const follow = await store<{ entities: { dim: number; tag: number }[]; named_selection: string | null }>(s.page, `(s, m, id) => s.settings.sizing_controls.find((c) => c.id === id)`, ctl.id)
    const saved = await s.driver.getSettings(L.pid)
    const savedCtl = saved.sizing_controls.find((c) => c.id === ctl.id)
    const want1 = sorted(holes), want2 = sorted([...holes, ...extra])
    const ok = ctl.kind === 'face' && sorted(set.entities.map((e) => e.tag)).join() === want1.join()
      && bound?.named_selection === set.id && sorted(bound.entities.map((e) => e.tag)).join() === want1.join()
      && sorted(follow.entities.map((e) => e.tag)).join() === want2.join()
      && savedCtl?.named_selection === set.id && sorted((savedCtl?.entities ?? []).map((e) => e.tag)).join() === want2.join()
    return {
      status: ok ? 'pass' : 'fail',
      expected: { set: want1, control_kind: 'face', bound_entities: want1, after_adding_hole6: want2, saved: { named_selection: set.id, entities: want2 } },
      actual: { set: sorted(set.entities.map((e) => e.tag)), control_kind: ctl.kind, bound: bound && { named_selection: bound.named_selection, entities: sorted(bound.entities.map((e) => e.tag)) }, after: sorted(follow.entities.map((e) => e.tag)), saved: savedCtl && { named_selection: savedCtl.named_selection, entities: sorted(savedCtl.entities.map((e) => e.tag)) } },
      evidence: [shotSet, await shot(s.page, 'B05-saved-selection-sizing')],
    }
  })
})
