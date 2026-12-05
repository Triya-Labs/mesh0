/** Help guide (pre-beta PR-3), server mode: open Help from the top bar of a loaded workspace, visit every chapter,
 * check that every screenshot loaded and nothing logged an error, then close it (Esc and browser Back) and check the
 * workspace kept its project, selection and camera. Also the shortcut dialog's "Full guide" link (chapter 7's table
 * lists every shortcut) and the standalone /help route. Plain node assertions: no raw/ui.json rows. */
import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { withBrowserLock } from '../../harness/index.ts'
import { camera, loadCorpus, openUi, setView, store, tid, waitStore, type UiSession } from './ui_lib.ts'

let s = null as unknown as UiSession
let release: (() => void) | null = null
async function init() {
  if (s) return
  await new Promise<void>((ok) => { void withBrowserLock(() => new Promise<void>((r) => { release = r; ok() })) })
  s = await openUi('server')
}
after(async () => { await s?.close(); release?.() })

const CHAPTERS = ['quickstart', 'workspace-tour', 'geometry-prep', 'selection-and-controls', 'quality-and-failures', 'export', 'shortcuts-faq']
const helpParam = () => new URL(s.page.url()).searchParams.get('help')
const close = (a: number[], b: number[]) => a.every((v, i) => Math.abs(v - b[i]) < 1e-6)

interface State { pid: string; selected: string; cam: Awaited<ReturnType<typeof camera>> }
async function state(): Promise<State> {
  return { pid: await store<string>(s.page, `(s) => s.project.id`), selected: JSON.stringify(await store(s.page, `(s) => s.selected`)), cam: await camera(s.page) }
}
function assertSame(a: State, b: State, how: string) {
  assert.equal(b.pid, a.pid, `${how}: same project`)
  assert.equal(b.selected, a.selected, `${how}: same selection`)
  assert.ok(close(b.cam.position, a.cam.position) && close(b.cam.direction, a.cam.direction) && b.cam.zoom === a.cam.zoom && b.cam.ortho === a.cam.ortho, `${how}: camera unchanged ${JSON.stringify([a.cam, b.cam])}`)
}

/** Every <img> of the guide scrolled into view and decoded. */
async function imagesLoaded(): Promise<{ n: number; broken: string[] }> {
  const imgs = s.page.locator(`${tid('help-view')} img`)
  const n = await imgs.count()
  for (let i = 0; i < n; i++) await imgs.nth(i).scrollIntoViewIfNeeded()
  await s.page.waitForFunction(() => [...document.querySelectorAll<HTMLImageElement>('[data-testid="help-view"] img')].every((i) => i.complete), null, { timeout: 20_000 }).catch(() => undefined)
  const broken = await s.page.$$eval(`${tid('help-view')} img`, (els) => (els as HTMLImageElement[]).filter((i) => !(i.complete && i.naturalWidth > 0)).map((i) => i.src))
  return { n, broken }
}

test('help/docs server/ open from the top bar, every chapter and image, close keeps the workspace', async () => {
  await init()
  await loadCorpus(s, 'A01')
  await setView(s.page, 'home')
  await s.page.locator(tid('outline-body')).first().click()
  const before = await state()
  assert.ok(JSON.parse(before.selected).length > 0, 'a body is selected before opening Help')
  s.watcher.clear()

  // open from the top bar
  await s.page.locator(tid('open-help')).click()
  await s.page.locator(tid('help-view')).waitFor()
  assert.equal(helpParam(), 'quickstart')
  assert.equal(await s.page.locator('canvas').count(), 1, 'the workspace stays mounted under Help')

  // every chapter from the nav: URL, anchor in view
  for (const id of CHAPTERS) {
    await s.page.locator(tid(`help-nav-${id}`)).click()
    await waitStore(s.page, `(s, m, id) => new URL(location.href).searchParams.get('help') === id`, id, 5_000)
    const sec = s.page.locator(tid(`help-chapter-${id}`))
    await sec.waitFor()
    // the scroll runs in an effect after the URL changes: wait for it (slow 2 vCPU runners), then assert
    const inView = await s.page.waitForFunction((id) => {
      const box = document.querySelector(`[data-testid="help-chapter-${id}"]`)!.getBoundingClientRect()
      const view = document.querySelector('[data-testid="help-content"]')!.getBoundingClientRect()
      return box.top < view.bottom && box.bottom > view.top
    }, id, { timeout: 5_000 }).then(() => true, () => false)
    assert.ok(inView, `${id} is scrolled into view`)
    assert.ok((await sec.locator('h2').innerText()).length > 0, `${id} has a heading`)
  }
  const img = await imagesLoaded()
  assert.equal(img.n, 7, 'seven screenshots')
  assert.deepEqual(img.broken, [], 'every screenshot loaded')

  // Esc closes and the workspace is as it was
  await s.page.keyboard.press('Escape')
  await s.page.locator(tid('help-view')).waitFor({ state: 'detached' })
  assert.equal(helpParam(), null)
  assertSame(before, await state(), 'after Esc')

  // browser Back closes too
  await s.page.locator(tid('open-help')).click()
  await s.page.locator(tid('help-view')).waitFor()
  await s.page.locator(tid('help-nav-export')).click()
  await s.page.goBack()
  await s.page.locator(tid('help-view')).waitFor({ state: 'detached' })
  assert.equal(helpParam(), null)
  assertSame(before, await state(), 'after Back')

  assert.deepEqual(s.watcher.errors().map((e) => `${e.kind}: ${e.text}`), [], 'no console or page errors')
  assert.deepEqual(s.watcher.events.filter((e) => e.kind === 'requestfailed' && e.text.includes('/docs/')).map((e) => e.text), [], 'no failed screenshot requests')
})

test('help/docs server/ shortcuts dialog Full guide opens chapter 7 with every shortcut', async () => {
  await init()
  // independent of the first test: a workspace without Help open
  if (await s.page.locator(tid('help-view')).count()) await s.page.locator(tid('help-close')).click()
  if (!(await s.page.locator('canvas').count())) await loadCorpus(s, 'A01')
  await s.page.locator(tid('help-view')).waitFor({ state: 'detached' })
  await s.page.mouse.move(700, 300)
  await s.page.keyboard.press('Shift+Slash')
  await s.page.locator(tid('shortcuts-full-guide')).click()
  await s.page.locator(tid('help-view')).waitFor()
  assert.equal(helpParam(), 'shortcuts-faq')
  const rows = await s.page.locator(`${tid('help-shortcut-table')} [data-shortcut]`).evaluateAll((els) => els.map((e) => e.getAttribute('data-shortcut')))
  const all = await s.page.evaluate(async () => { const src = '/src/lib/shortcuts.ts'; return (await import(/* @vite-ignore */ src)).SHORTCUTS.map((x: { action: string }) => x.action) })
  assert.deepEqual([...rows].sort(), [...all].sort(), 'chapter 7 lists every shortcut')
  await s.page.locator(tid('help-close')).click()
  await s.page.locator(tid('help-view')).waitFor({ state: 'detached' })
  assert.equal(await s.page.getByRole('dialog').count(), 0, 'no dialog left open')
})

test('help/docs server/ standalone /help route and the projects page button', async () => {
  await init()
  await s.page.goto(`${s.target.url}/help#export`, { waitUntil: 'load' })
  await s.page.locator(tid('help-view')).waitFor()
  const sec = await s.page.locator(tid('help-chapter-export')).boundingBox()
  const view = await s.page.locator(tid('help-content')).boundingBox()
  assert.ok(sec && view && Math.abs(sec.y - view.y) < 40, 'the #export anchor is scrolled to the top')
  await s.page.locator(tid('help-close')).click()
  await s.page.waitForURL((u) => u.pathname === '/')
  await s.page.locator(tid('open-help')).click()
  await s.page.waitForURL((u) => u.pathname === '/help')
  await s.page.locator(tid('help-chapter-quickstart')).waitFor()
})
