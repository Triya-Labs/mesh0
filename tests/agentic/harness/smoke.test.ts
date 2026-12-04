/** Harness smoke tests (Gate 1): both drivers boot their target, load services/mesher/samples/bracket.step, mesh it,
 * export .inp and agree on topology counts; the preview build's service worker serves a project offline; a job past
 * its budget is cancelled and reported as `timeout` without hanging; every child process is gone afterwards.
 * Depends only on the committed samples (not on the corpus or oracles). Failure evidence: harness/.cache/smoke/. */
import assert from 'node:assert/strict'
import { resolve } from 'node:path'
import { after, test } from 'node:test'
import type { Browser } from 'playwright'
import { captureFailure, launchBrowser, withBrowserLock } from './browser.ts'
import { pwaDriver, serverDriver, type Driver, type MeshSettings } from './drivers.ts'
import { locate, asTessellation } from './locate.ts'
import { sampleFile } from './corpus.ts'
import { CACHE } from './paths.ts'
import { liveChildren, startApi, startViteDev, withTargets } from './servers.ts'

const EVIDENCE = resolve(CACHE, 'smoke')
const bracket = sampleFile('bracket.step')
const counts = (t: { bodies: unknown[]; faces: unknown[]; edges: unknown[]; vertices: unknown[] }) => ({ bodies: t.bodies.length, faces: t.faces.length, edges: t.edges.length, vertices: t.vertices.length })

let browser: Browser | null = null
async function sharedBrowser(): Promise<Browser> {
  browser ??= await launchBrowser()
  return browser
}
after(async () => { await browser?.close() })

/** The whole scenario, written once for both modes. */
async function scenario(d: Driver) {
  const p = await d.createProject(`smoke ${d.label}`)
  assert.match(p.id, /^prj_/)
  const geo = await d.importGeometry(p.id, bracket)
  assert.equal(geo.status, 'succeeded', `${d.label} geometry job: ${geo.error}`)
  const topo = await d.topology(p.id)
  assert.equal((await d.project(p.id)).geometry?.status, 'ready')

  // the locator twin resolves a point on each face back to that face (first triangle's centroid)
  const tess = asTessellation(await d.tessellation(p.id))!
  const P = tess.buffers.positions, I = tess.buffers.indices
  for (const f of tess.meta.faces) {
    const c = [0, 1, 2].map((k) => (P[3 * I[f.start] + k] + P[3 * I[f.start + 1] + k] + P[3 * I[f.start + 2] + k]) / 3)
    assert.equal(locate(topo, { dim: 2, point: c }, tess).tag, f.tag, `${d.label}: face ${f.tag} locator`)
  }

  const settings = await d.getSettings(p.id)
  const { job, mesh } = await d.meshAndWait(p.id, 'smoke', settings)
  assert.equal(job.status, 'succeeded', `${d.label} mesh job: ${job.error}`)
  assert.ok(mesh && mesh.num_elements > 100, 'mesh summary')
  const inp = await d.exportText(p.id, mesh!.id, 'inp')
  assert.ok(inp.startsWith('*HEADING'), inp.slice(0, 80))
  assert.match(inp, /\*ELEMENT, TYPE=C3D10, ELSET=ALL_C3D10/)
  assert.match(inp, /\*NODE/)
  // H-1: byte exports through the Driver (the .msh may be binary); the .inp bytes are the text export's bytes
  const msh = await d.exportBytes(p.id, mesh!.id, 'msh')
  assert.ok(msh instanceof Uint8Array && msh.length > 1000, `${d.label}: .msh bytes`)
  assert.equal(new TextDecoder().decode(msh.subarray(0, 11)), '$MeshFormat', `${d.label}: .msh header`)
  assert.deepEqual(await d.exportBytes(p.id, mesh!.id, 'inp'), new TextEncoder().encode(inp), `${d.label}: .inp bytes = exportText`)
  return { pid: p.id, settings, topology: counts(topo), elements: mesh!.num_elements, inpBytes: inp.length }
}

/** A mesh far too fine for a 1.5 s budget: must come back as timeout and the backend must cancel it. */
async function overBudget(d: Driver, pid: string, settings: MeshSettings) {
  const s: MeshSettings = structuredClone(settings)
  s.global_settings.size_mode = 'manual'
  s.global_settings.max_size = 0.8
  s.global_settings.min_size = 0.4
  const t0 = Date.now()
  const job = await d.createMesh(pid, 'too fine', s)
  const done = await d.waitJob(job.id, 1500)
  const elapsed = Date.now() - t0
  assert.equal(done.status, 'timeout', `${d.label}: ${JSON.stringify({ status: done.status, error: done.error })}`)
  assert.equal(done.budget_ms, 1500)
  assert.equal(done.status_after_cancel, 'cancelled', `${d.label}: backend status after cancel`)
  assert.ok(elapsed < 1500 + 15_000, `${d.label}: returned after ${elapsed} ms`)
}

async function guarded<T>(name: string, d: Driver | null, fn: () => Promise<T>): Promise<T> {
  try {
    return await fn()
  } catch (e) {
    await captureFailure(d?.page ?? null, d?.watcher ?? null, EVIDENCE, name, { error: String((e as Error)?.stack ?? e), target_logs: d?.target.logs().slice(-8000) })
    throw e
  }
}

test('server and PWA drivers: bracket.step imports, meshes and exports with the same topology', { timeout: 600_000 }, async () => {
  const server = await serverDriver()
  try {
    await withBrowserLock(async () => {
      const pwa = await pwaDriver({ browser: await sharedBrowser() })
      try {
        const [s, w] = await Promise.all([guarded('server-scenario', server, () => scenario(server)), guarded('pwa-scenario', pwa, () => scenario(pwa))])
        assert.deepEqual(w.topology, s.topology)
        assert.deepEqual(s.topology, { bodies: 1, faces: 14, edges: s.topology.edges, vertices: s.topology.vertices })
        // gmsh 4.15 natively vs gmsh-wasm 5.0: element counts agree within the plan's parity band (±10 %)
        assert.ok(Math.abs(w.elements - s.elements) <= 0.1 * s.elements, `elements server ${s.elements} vs pwa ${w.elements}`)
        await Promise.all([guarded('server-timeout', server, () => overBudget(server, s.pid, s.settings)), guarded('pwa-timeout', pwa, () => overBudget(pwa, w.pid, w.settings))])
        const errors = pwa.watcher!.errors()
        assert.deepEqual(errors, [], 'no console errors, page errors, crashes, WebGL loss or worker errors')
      } finally {
        await pwa.close()
      }
    })
  } finally {
    await server.close()
  }
})

test('PWA preview build: the service worker serves the app and a project offline', { timeout: 600_000 }, async () => {
  await withBrowserLock(async () => {
    const d = await pwaDriver({ offline: true, browser: await sharedBrowser() })
    try {
      await guarded('pwa-offline', d, async () => {
        const page = d.page!
        assert.equal(d.label, 'pwa-offline')
        assert.equal(await page.evaluate(() => self.crossOriginIsolated), true)
        assert.ok(await page.evaluate(() => !!navigator.serviceWorker.controller), 'page is controlled by the service worker')
        // really offline: a URL the service worker has not cached fails
        const reachable = await page.evaluate((u) => fetch(u, { cache: 'no-store' }).then(() => true, () => false), `${d.target.url}/not-cached-${Date.now()}.txt`)
        assert.equal(reachable, false)
        const p = await d.createProject('offline smoke')
        const geo = await d.importGeometry(p.id, bracket)
        assert.equal(geo.status, 'succeeded', String(geo.error))
        assert.equal((await d.topology(p.id)).faces.length, 14)
        // reload while offline: the app shell, gmsh-wasm and the stored project all come back
        await page.reload({ waitUntil: 'load' })
        await page.waitForFunction(() => !!(window as unknown as { __mesh0QA?: unknown }).__mesh0QA)
        assert.equal((await d.project(p.id)).geometry?.status, 'ready')
        const { job } = await d.meshAndWait(p.id, 'offline', await d.getSettings(p.id))
        assert.equal(job.status, 'succeeded', String(job.error))
        assert.deepEqual(d.watcher!.errors().filter((e) => !/Failed to load resource|not-cached-/.test(e.text)), [])
      })
    } finally {
      await d.close()
    }
  })
})

test('Vite dev with VITE_BACKEND=server proxies /api to the service, and the page runs remoteApi', { timeout: 300_000 }, async () => {
  const api = await startApi()
  try {
    await withTargets([startViteDev({ backend: 'server', apiUrl: api.url })], async ([vite]) => {
      const health = await (await fetch(`${vite.url}/api/health`)).json()
      assert.equal(health.status, 'ok')
      await withBrowserLock(async () => {
        const ctx = await (await sharedBrowser()).newContext()
        try {
          const page = await ctx.newPage()
          await page.goto(vite.url + '/')
          const mode = await page.evaluate(async () => { const src = '/src/lib/api.ts'; return (await import(/* @vite-ignore */ src)).api.mode })
          assert.equal(mode, 'server')
        } finally {
          await ctx.close()
        }
      })
    })
  } finally {
    await api.stop()
  }
})

test('teardown: no harness child process is left running', () => {
  assert.equal(liveChildren(), 0)
})
