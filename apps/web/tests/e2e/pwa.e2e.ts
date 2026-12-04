/** End-to-end: the production build in headless Chromium, with no meshing service anywhere.
 * Build first (npm run build); run with npm run test:e2e. Screenshots land in test-results/. */
import assert from 'node:assert/strict'
import { mkdirSync, readdirSync, readFileSync, statSync } from 'node:fs'
import { resolve } from 'node:path'
import { after, before, test } from 'node:test'
import { chromium, type Browser, type BrowserContext, type Page } from 'playwright'
import { preview, type PreviewServer } from 'vite'
const WEB = resolve(import.meta.dirname, '../..')
const SHOTS = resolve(WEB, 'test-results')
mkdirSync(SHOTS, { recursive: true })

let server: PreviewServer
let browser: Browser
let context: BrowserContext
let page: Page
let url: string
const errors: string[] = []

before(async () => {
  server = await preview({ root: WEB, preview: { port: 4179, strictPort: true, host: '127.0.0.1' }, logLevel: 'warn' })
  url = `http://127.0.0.1:4179/`
  browser = await chromium.launch()
  context = await browser.newContext({ acceptDownloads: true, viewport: { width: 1440, height: 900 } })
  page = await context.newPage()
  page.on('pageerror', (e) => errors.push(e.message))
  page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text()) })
})

after(async () => {
  await browser?.close()
  await new Promise<void>((r) => server?.httpServer.close(() => r()))
})

async function waitForToast(title: string, timeout = 180_000) {
  await page.getByText(title, { exact: true }).first().waitFor({ timeout })
}

async function download(fmt: string): Promise<string> {
  const [dl] = await Promise.all([page.waitForEvent('download', { timeout: 120_000 }), page.locator(`[data-export="${fmt}"]`).click()])
  return readFileSync((await dl.path())!, 'utf8')
}

test('the app is a cross-origin isolated, installable PWA', async () => {
  await page.goto(url)
  await page.getByText('Industry-grade meshing that runs entirely in your browser.').waitFor()
  assert.equal(await page.evaluate(() => self.crossOriginIsolated), true)
  // the service worker installs and precaches the app, gmsh-wasm and the samples
  await page.evaluate(() => navigator.serviceWorker.ready)
  const cached = await page.evaluate(async () => {
    const keys = await caches.keys()
    const c = await caches.open(keys.find((k) => k.startsWith('mesh0-'))!)
    return (await c.keys()).map((r) => new URL(r.url).pathname)
  })
  for (const p of ['/', '/gmsh/wasm.json', '/gmsh/gmsh-core.wasm.0', '/gmsh/gmsh-core.wasm.1', '/gmsh/gmsh.mjs', '/samples/bracket.step', '/manifest.webmanifest', '/icons/icon-512.png']) assert.ok(cached.includes(p), p)
  const manifest = await (await page.request.get(`${url}manifest.webmanifest`)).json()
  assert.equal(manifest.display, 'standalone')
  assert.ok(manifest.icons.some((i: { sizes: string }) => i.sizes === '512x512'))
})

test('every file fits static hosts (Cloudflare Pages: at most 25 MiB per file)', () => {
  const walk = (d: string): string[] => readdirSync(d, { withFileTypes: true }).flatMap((e) => (e.isDirectory() ? walk(resolve(d, e.name)) : [resolve(d, e.name)]))
  const big = walk(resolve(WEB, 'dist')).filter((f) => statSync(f).size > 25 * 1024 * 1024)
  assert.deepEqual(big, [])
})

test('sample project: geometry, estimate, mesh and .inp export, all in the browser', async () => {
  await page.getByRole('button', { name: 'New project' }).first().click()
  await page.getByRole('button', { name: /^Bracket/ }).click()
  await page.getByRole('button', { name: 'Create project' }).click()
  await page.waitForURL(/\/p\/prj_/)
  await waitForToast('Geometry ready')
  await page.getByText('units mm · 1 bodies · 14 faces').waitFor()
  // the estimate runs automatically once the geometry is ready
  await page.getByText('Free', { exact: true }).waitFor({ timeout: 120_000 })
  await page.screenshot({ path: resolve(SHOTS, 'pwa-geometry.png') })
  await page.getByRole('button', { name: /Generate mesh/ }).click()
  await waitForToast('Mesh generated')
  await page.getByText(/C3D10 \d/).first().waitFor()
  await page.screenshot({ path: resolve(SHOTS, 'pwa-mesh.png') })
  // quality gates verdict, and clicking a histogram bin isolates those elements in the viewport
  await page.getByText('Quality gates', { exact: true }).first().waitFor()
  await page.locator('svg rect.cursor-pointer').last().click()
  await page.getByText('Isolated', { exact: true }).waitFor()
  await page.screenshot({ path: resolve(SHOTS, 'pwa-quality-isolate.png') })
  await page.getByRole('button', { name: 'Show all', exact: true }).click()
  await page.getByText('Isolated', { exact: true }).waitFor({ state: 'detached' })
  const deck = await download('inp')
  assert.ok(deck.startsWith('*HEADING\nmesh0 - Mesh 1 - bracket.step'))
  assert.ok(deck.includes('*ELEMENT, TYPE=C3D10, ELSET=ALL_C3D10'))
  assert.ok(deck.includes('*ELSET, ELSET=BODY_BODY_1'))
  const vtk = await download('vtk') // derived from the .msh master by a worker on first request
  assert.ok(vtk.startsWith('# vtk DataFile'))
  // out-of-date marks: a settings change flags the mesh in the outline, the inspector and the Generate card
  assert.equal(await page.locator('[data-testid="active-mesh-stale"]').count(), 0)
  await page.getByText('Global settings', { exact: true }).click()
  await page.getByRole('button', { name: 'Linear', exact: true }).click()
  await page.locator('[data-testid="active-mesh-stale"]').waitFor()
  assert.match(await page.locator('[data-status="warning"]', { hasText: 'Mesh 1' }).getAttribute('title') ?? '', /Global mesh settings changed/)
  await page.screenshot({ path: resolve(SHOTS, 'pwa-mesh-out-of-date.png') })
  await page.getByRole('button', { name: 'Quadratic', exact: true }).click()
  await page.locator('[data-testid="active-mesh-stale"]').waitFor({ state: 'detached' })
  await page.waitForTimeout(1500) // let the settings autosave (800 ms) store quadratic again before the next test reloads
})

test('interfaces: overlaps, contacts and gaps are reported, and two bodies can be measured', async () => {
  await page.goto(url)
  await page.getByRole('button', { name: 'New project' }).first().click()
  await page.getByRole('button', { name: /^Overlaps and gaps/ }).click()
  await page.getByRole('button', { name: 'Create project' }).click()
  await page.waitForURL(/\/p\/prj_/)
  await waitForToast('Geometry ready')
  await page.getByText('2 interfaces found · 1 gap').waitFor()
  await page.screenshot({ path: resolve(SHOTS, 'pwa-interfaces.png') })
  await page.getByRole('button', { name: /Issues/ }).click()
  await page.getByText('Interference · 2').waitFor()
  await page.screenshot({ path: resolve(SHOTS, 'pwa-interference-issues.png') })
  // locate the gap: selects both bodies; measure between them
  await page.getByTitle('Locate').last().click()
  await page.getByRole('button', { name: /^Measure Body \d+ to Body \d+/ }).click()
  await page.getByText('Closest points').waitFor({ timeout: 60_000 })
  assert.equal(await page.getByText('Distance', { exact: true }).locator('xpath=..').innerText().then((t) => t.replace(/\s+/g, ' ').trim()), 'Distance 0.05 mm')
  await page.screenshot({ path: resolve(SHOTS, 'pwa-measure.png') })
})

test('selection tools: tangent chain from the boss and select other behind a face', async () => {
  await page.goto(url)
  await page.getByRole('button', { name: 'New project' }).first().click()
  await page.getByRole('button', { name: /^Bracket/ }).click()
  await page.getByRole('button', { name: 'Create project' }).click()
  await page.waitForURL(/\/p\/prj_/)
  await waitForToast('Geometry ready')
  await page.waitForTimeout(1000)
  // the boss's outer cylinder sits at the middle of the canvas in the initial view
  const box = (await page.locator('canvas').first().boundingBox())!
  const x = box.x + box.width * 0.495, y = box.y + box.height * 0.5
  await page.mouse.move(x, y)
  await page.mouse.click(x, y)
  await page.getByText('Cylinder', { exact: true }).waitFor()
  await page.mouse.click(x, y, { button: 'right' })
  await page.getByRole('menuitem', { name: 'Tangent chain' }).click()
  await waitForToast('Added 2 tangent faces', 10_000)
  await page.getByText('3 selected').waitFor()
  await page.screenshot({ path: resolve(SHOTS, 'pwa-tangent-chain.png') })
  // the boss's top face hides the bore behind it
  const xTop = box.x + box.width * 0.5, yTop = box.y + box.height * 0.45
  await page.mouse.move(xTop, yTop)
  await page.mouse.click(xTop, yTop)
  await page.getByText('Plane', { exact: true }).waitFor()
  await page.keyboard.press('n')
  await page.getByText('Cylinder', { exact: true }).waitFor()
})

test('box select: a window round the part selects every face, Escape clears', async () => {
  await page.keyboard.press('Escape')
  const box = (await page.locator('canvas').first().boundingBox())!
  const at = (fx: number, fy: number) => [box.x + box.width * fx, box.y + box.height * fy] as const
  await page.keyboard.down('Shift')
  await page.mouse.move(...at(0.15, 0.25))
  await page.mouse.down()
  await page.mouse.move(...at(0.5, 0.6), { steps: 4 })
  await page.mouse.move(...at(0.9, 0.9), { steps: 4 })
  await page.getByText('Window: entirely inside').waitFor()
  await page.mouse.up()
  await page.keyboard.up('Shift')
  await page.getByText('14 selected').waitFor()
  await page.keyboard.press('Escape')
  // right to left over the bore: a crossing box picks faces through the part as well
  await page.getByRole('button', { name: 'Box select' }).click()
  await page.mouse.move(...at(0.62, 0.52))
  await page.mouse.down()
  await page.mouse.move(...at(0.5, 0.42), { steps: 4 })
  await page.getByText('Crossing: touches').waitFor()
  await page.mouse.up()
  await page.getByText(/^\d+ selected/).waitFor()
  await page.getByRole('button', { name: 'Box select' }).click()
})

test('visibility: body colour and transparency, isolate, hide, show all', async () => {
  await page.goto(url)
  await page.getByRole('button', { name: 'New project' }).first().click()
  await page.getByRole('button', { name: /^Overlaps and gaps/ }).click()
  await page.getByRole('button', { name: 'Create project' }).click()
  await page.waitForURL(/\/p\/prj_/)
  await waitForToast('Geometry ready')
  const rows = page.locator('.tree-row').filter({ hasText: /^Body \d/ })
  const n = await rows.count()
  await rows.nth(0).click()
  await page.getByLabel('Body colour').fill('#e0583c')
  await rows.nth(1).click()
  const slider = page.locator('input[type=range]').first()
  await slider.focus()
  for (let i = 0; i < 10; i++) await page.keyboard.press('ArrowRight')
  await page.getByText('50%', { exact: true }).waitFor()
  await rows.nth(0).click()
  await page.mouse.move(10, 10)
  await page.keyboard.press('i')
  await page.getByText(`${n - 1} hidden · Show all`).waitFor()
  await page.screenshot({ path: resolve(SHOTS, 'pwa-isolate.png') })
  await page.keyboard.press('Shift+A')
  await page.getByText(/hidden · Show all/).waitFor({ state: 'detached' })
  await rows.nth(2).click()
  await page.keyboard.press('h')
  await page.getByText('1 hidden · Show all').click()
  await page.getByText(/hidden · Show all/).waitFor({ state: 'detached' })
})

test('offline: projects persist and meshing still works without a network', async () => {
  await context.setOffline(true)
  await page.goto(url)
  await page.getByText('Bracket', { exact: true }).first().waitFor()
  await page.getByText('Bracket', { exact: true }).first().click()
  await page.waitForURL(/\/p\/prj_/)
  await page.getByText('units mm · 1 bodies · 14 faces').waitFor({ timeout: 60_000 })
  await page.getByRole('button', { name: /Generate mesh/ }).click()
  await waitForToast('Mesh generated')
  await page.screenshot({ path: resolve(SHOTS, 'pwa-offline-mesh.png') })
  const deck = await download('inp')
  assert.ok(deck.includes('*ELEMENT, TYPE=C3D10'))
  await context.setOffline(false)
})

test('replacing the geometry keeps controls attached and shows the mapping report', async () => {
  await page.goto(url)
  await page.getByRole('button', { name: 'New project' }).first().click()
  await page.getByRole('button', { name: /^Bracket/ }).click()
  await page.getByRole('button', { name: 'Create project' }).click()
  await page.waitForURL(/\/p\/prj_/)
  await waitForToast('Geometry ready')
  // a named selection on the body, and the body renamed with F2
  const body = page.locator('.tree-row').filter({ hasText: 'Body 1' }).first()
  await body.click()
  await page.getByRole('button', { name: 'Selection', exact: true }).click()
  await body.click()
  await page.keyboard.press('F2')
  await page.getByLabel('Body name').fill('Bracket plate')
  await page.keyboard.press('Enter')
  await page.getByText('Bracket plate', { exact: true }).first().waitFor()
  page.once('dialog', (d) => void d.accept())
  await page.locator('.tree-row').filter({ hasText: 'bracket.step' }).first().click()
  await page.getByTitle('Replace geometry (upload a new file)').waitFor()
  const [chooser] = await Promise.all([page.waitForEvent('filechooser'), page.getByTitle('Replace geometry (upload a new file)').click()])
  await chooser.setFiles(resolve(WEB, '../../services/mesher/samples/bracket_moved_hole.step'))
  await page.getByText('Controls after replacing bracket.step').waitFor({ timeout: 180_000 })
  await page.screenshot({ path: resolve(SHOTS, 'pwa-mapping-report.png') })
  await page.getByRole('button', { name: 'Done' }).click()
  await page.getByText('Bracket plate', { exact: true }).first().waitFor()
})

test('split a body by the section plane and rebuild the geometry', async () => {
  // continues in the project of the previous test
  await page.keyboard.press('x') // section plane on (mid-plane in z)
  const body = page.locator('.tree-row').filter({ hasText: 'Bracket plate' }).first()
  await body.click()
  await page.getByRole('button', { name: 'Split body by plane' }).click()
  await page.getByRole('button', { name: 'In front' }).waitFor()
  await page.getByRole('button', { name: 'Apply and rebuild geometry' }).click()
  await page.getByText(/· 2 bodies ·/).first().waitFor({ timeout: 180_000 })
  await page.getByText('Up to date').waitFor({ timeout: 60_000 })
  await page.screenshot({ path: resolve(SHOTS, 'pwa-split.png') })
})

test('a failed mesh explains itself: diagnostics card, Locate and the retry menu', async () => {
  await page.goto(url)
  await page.getByRole('button', { name: 'New project' }).first().click()
  await page.locator('input[type="file"]').setInputFiles(resolve(WEB, '../../services/mesher/samples/self_intersecting.step'))
  await page.getByRole('button', { name: 'Create project' }).click()
  await page.waitForURL(/\/p\/prj_/)
  await waitForToast('Geometry ready')
  await page.getByRole('button', { name: /Generate mesh/ }).click()
  await waitForToast('Meshing failed')
  const card = page.locator('[data-testid="diagnostics-card"]')
  await card.waitFor()
  assert.match(await card.innerText(), /intersects itself/)
  // The browser meshes 3D with Delaunay (PR-07: HXT's wasm trap kills the tab). gmsh's Delaunay boundary recovery reports
  // the intersection without its point or entities (getLastEntityError is empty too), so the card cannot name the face
  // here and Locate stays disabled; the server (HXT) still names it (tests/diagnostics.test.ts).
  assert.equal(await card.getByText(/^Surface \d+$/).count(), 0)
  assert.ok(await card.getByRole('button', { name: 'Locate' }).isDisabled())
  await page.locator('.tree-row').filter({ hasText: 'Last mesh job failed' }).waitFor()
  await card.getByRole('button', { name: /Retry/ }).click()
  await page.getByRole('menuitem', { name: /Retry with geometry healing|Retry with stronger healing/ }).waitFor()
  await page.screenshot({ path: resolve(SHOTS, 'pwa-mesh-diagnostics.png') })
  await page.keyboard.press('Escape')
})

test('viewport keys: shortcuts dialog, standard views, projection and render modes', async () => {
  await page.goto(url)
  await page.getByRole('button', { name: 'New project' }).first().click()
  await page.getByRole('button', { name: /^Bracket/ }).click()
  await page.getByRole('button', { name: 'Create project' }).click()
  await page.waitForURL(/\/p\/prj_/)
  await waitForToast('Geometry ready')
  await page.locator('canvas').first().click({ position: { x: 20, y: 300 } })
  await page.keyboard.press('?')
  await page.getByRole('heading', { name: 'Keyboard shortcuts' }).waitFor()
  await page.getByRole('dialog').getByText('Top view (+Z)').waitFor()
  await page.keyboard.press('Escape')
  await page.getByRole('dialog').waitFor({ state: 'detached' })
  await page.keyboard.press('Numpad7')
  await page.keyboard.press('Numpad5')
  await page.getByRole('button', { name: 'Views' }).click()
  await page.getByRole('menuitemcheckbox', { name: /Orthographic/ }).waitFor()
  await page.locator('[data-render-mode=shaded_edges][aria-checked=true]').waitFor()
  await page.keyboard.press('w')
  await page.keyboard.press('w')
  await page.locator('[data-render-mode=wireframe][aria-checked=true]').waitFor()
  await page.waitForTimeout(800)
  await page.screenshot({ path: resolve(SHOTS, 'pwa-top-ortho-wireframe.png') })
  await page.locator('[data-view=home]').click()
  await page.keyboard.press('Numpad5')
  await page.getByRole('button', { name: 'Views' }).click()
  await page.getByRole('menuitemcheckbox', { name: /Perspective/ }).waitFor()
  await page.keyboard.press('Escape')
  // node mode after meshing: click the mesh, get the nearest node id and coordinates
  await page.getByRole('button', { name: /Generate mesh/ }).click()
  await waitForToast('Mesh generated')
  await page.keyboard.press('w') // back to shaded with edges
  await page.locator('canvas').first().click({ position: { x: 20, y: 300 } })
  await page.keyboard.press('5')
  await page.getByLabel('Picked nodes').getByText('Click the mesh to pick the nearest node', { exact: false }).waitFor()
  const box = (await page.locator('canvas').first().boundingBox())!
  await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2)
  await page.locator('[data-node-id]').first().waitFor()
  await page.keyboard.down('Shift')
  await page.mouse.click(box.x + box.width / 2 + 40, box.y + box.height / 2 + 10)
  await page.keyboard.up('Shift')
  await page.locator('[data-node-id]').nth(1).waitFor()
  await page.getByText(/^distance /).waitFor()
  await page.screenshot({ path: resolve(SHOTS, 'pwa-node-pick.png') })
})

test('no page errors', () => {
  assert.deepEqual(errors.filter((e) => !/favicon|Failed to load resource/.test(e)), [])
})
