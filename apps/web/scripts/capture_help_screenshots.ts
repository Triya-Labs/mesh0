/** Captures the Help guide's screenshots into public/docs/ (npm run docs:screenshots). Re-runnable: every run starts
 * a fresh FastAPI service and Vite dev server in server mode (tests/agentic ui_lib `openUi('server')`), imports the
 * corpus parts it needs, drives the UI through data-testid selectors and keys, waits for a still camera and two
 * animation frames, checks the viewport is not blank, and writes 1440x900 palette PNGs (scripts/png_quantize.ts).
 *
 *   cd apps/web && npm run docs:screenshots            # all seven
 *   cd apps/web && npm run docs:screenshots -- 04 05   # only the ones whose name starts with these */
import { writeFileSync } from 'node:fs'
import { resolve } from 'node:path'
import type { Page } from 'playwright'
import { entry, withBrowserLock } from '../../../tests/agentic/harness/index.ts'
import {
  IDLE, clearSelection, decodePng, loadCorpus, openQualityTab, openUi, pickFace, setView, store, tid, toScreen, waitCameraStill, waitMeshLoaded, waitStore,
  type UiSession,
} from '../../../tests/agentic/suites/ui/ui_lib.ts'
import { quantizeToPng } from './png_quantize.ts'

const OUT = resolve(import.meta.dirname, '../public/docs')
const only = process.argv.slice(2)
const want = (name: string) => !only.length || only.some((p) => name.startsWith(p))

/** Toasts ("Mesh generated", …) would cover the inspector. Clicking one closes open menus, so call it before opening
 * a menu that should show. */
async function dismissToasts(page: Page): Promise<void> {
  for (const b of await page.locator(tid('toast-dismiss')).all()) await b.click().catch(() => undefined)
}

/** Neutral pointer (no hover chip), still camera, two rendered frames. */
async function settle(page: Page): Promise<void> {
  await dismissToasts(page)
  await page.mouse.move(1435, 895)
  await waitCameraStill(page)
  await page.evaluate(() => new Promise<void>((r) => requestAnimationFrame(() => requestAnimationFrame(() => r()))))
  await page.waitForTimeout(250)
}

/** Screenshot -> blank check on the viewport canvas -> palette PNG in public/docs/. */
async function capture(page: Page, name: string): Promise<void> {
  await settle(page)
  const buf = await page.screenshot()
  const px = decodePng(buf)
  if (px.width !== 1440 || px.height !== 900) throw new Error(`${name}: ${px.width}x${px.height}, expected 1440x900`)
  const box = await page.locator('canvas').first().boundingBox()
  if (box) {
    const seen = new Set<string>()
    for (let i = 0; i < 400; i++) {
      const x = box.x + ((i % 20) + 0.5) * (box.width / 20), y = box.y + (Math.floor(i / 20) + 0.5) * (box.height / 20)
      seen.add(px.at(x, y).map((v) => v >> 4).join())
    }
    if (seen.size < 4) throw new Error(`${name}: the viewport looks blank (${seen.size} colours)`)
  }
  const png = quantizeToPng(px)
  writeFileSync(resolve(OUT, `${name}.png`), png)
  console.log(`${name}.png  ${(png.length / 1024).toFixed(0)} KB`)
}

async function generateAndWait(s: UiSession): Promise<string> {
  const n0 = await store<number>(s.page, `(s) => Object.values(s.jobs).filter((j) => j.kind === 'mesh').length`)
  await s.page.locator(tid('generate-mesh')).click()
  return waitStore<string>(s.page, `(s, m, n0) => {
    const mesh = Object.values(s.jobs).filter((j) => j.kind === 'mesh')
    const last = s.activeJobId ? s.jobs[s.activeJobId] : null
    if (mesh.length <= n0 || !(${IDLE}) || !last || last.kind !== 'mesh') return null
    if (last.status === 'succeeded' && !s.meshBuffers) return null
    return last.status
  }`, n0, 180_000, 400)
}

async function main() {
  let release: () => void = () => undefined
  await new Promise<void>((ok) => { void withBrowserLock(() => new Promise<void>((r) => { release = r; ok() })) })
  const s = await openUi('server')
  try {
    // 01, 02: three-body assembly (two blocks on a base plate, in two body groups)
    if (want('01') || want('02')) {
      await loadCorpus(s, 'C04')
      await setView(s.page, 'home')
      if (want('01')) {
        await s.page.locator(tid('outline-body')).first().click()
        await capture(s.page, '01-workspace-overview')
        await s.page.keyboard.press('Escape')
      }
      if (want('02')) {
        await s.page.locator(tid('outline-geometry-file')).click()
        await s.page.getByText('Contacts', { exact: false }).first().scrollIntoViewIfNeeded().catch(() => undefined)
        await capture(s.page, '02-geometry-prep-contacts')
      }
    }
    // 03: tangent chain on the selection fixture, then a face sizing control from it
    if (want('03')) {
      const L = await loadCorpus(s, 'B05')
      await s.page.keyboard.press('2')
      await clearSelection(s.page)
      const spec = (entry('B05').truth as { selection_sets: Record<string, { seed: string }> }).selection_sets.tangent_chain_from_side_ymin
      await pickFace(s, L, L.tag(spec.seed))
      await s.page.locator(tid('select-tangent')).click()
      await s.page.locator(tid('quick-sizing')).click()
      await setView(s.page, 'home')
      await capture(s.page, '03-selection-and-sizing')
    }
    // 04, 05, 07: cube mesh, quality, an isolated bin with a picked node, the shortcuts dialog
    if (want('04') || want('05') || want('07')) {
      await loadCorpus(s, 'A01')
      const st = await generateAndWait(s)
      if (st !== 'succeeded') throw new Error(`A01 mesh ${st}`)
      await waitMeshLoaded(s.page)
      await openQualityTab(s.page)
      await setView(s.page, 'home')
      if (want('04')) await capture(s.page, '04-mesh-result-and-quality')
      if (want('05')) {
        await s.page.keyboard.press('5')
        const p = await toScreen(s.page, [50, 0, 70])
        await s.page.mouse.click(p.x, p.y)
        await waitStore(s.page, `(s) => s.pickedNodes.length > 0`, null, 10_000)
        // the lowest non-empty bin of element quality: the worst elements of the mesh
        const q = await store<{ name: string; counts: number[] }>(s.page, `(s) => s.meshes.find((m) => m.id === s.activeMeshId).quality[0]`)
        const bin = q.counts.findIndex((c) => c > 0)
        await s.page.locator(tid('hist-bin', { metric: q.name, bin })).click()
        await capture(s.page, '05-histogram-isolate-and-node-mode')
        await s.page.locator(tid('hist-bin', { metric: q.name, bin })).click()
        await s.page.keyboard.press('2')
      }
      if (want('07')) {
        await s.page.keyboard.press('Shift+Slash')
        await s.page.getByRole('dialog').waitFor()
        // the dialog's backdrop blur posterises in a 256-colour palette: dim the workspace without blurring it, so
        // the Export buttons of the mesh inspector stay readable next to the dialog
        const style = await s.page.addStyleTag({ content: '.backdrop-blur-sm { backdrop-filter: none !important; }' })
        await capture(s.page, '07-export-and-shortcuts')
        await style.evaluate((el) => (el as Element).remove())
        await s.page.keyboard.press('Escape')
      }
    }
    // 06: a self-intersecting part that cannot be meshed; locate the failing faces, open the retry menu
    if (want('06')) {
      await loadCorpus(s, 'F01')
      const st = await generateAndWait(s)
      if (st !== 'failed') throw new Error(`F01 mesh ${st}, expected a failure`)
      const card = s.page.locator(tid('diagnostics-card'))
      await card.waitFor()
      await card.locator(tid('diagnostics-locate')).click()
      await dismissToasts(s.page)
      await card.locator(tid('diagnostics-retry')).click()
      const menu = card.locator(tid('diagnostics-retry-menu'))
      await menu.waitFor()
      // the dock is 240 px high: scroll the card so the retry options show under the failure reason
      await menu.evaluate((el) => el.scrollIntoView({ block: 'end' }))
      await capture(s.page, '06-failure-diagnostics')
    }
  } finally {
    await s.close()
    release()
  }
}

main().catch((e) => { console.error(e); process.exit(1) })
