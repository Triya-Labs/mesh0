/** Lane 2E, part 2: offline PWA. On the production build (vite preview of harness/.cache/dist-pwa), run the core 8
 * (A01, A03, A06, B01, C01, C04, D01 step, F01) once online and once with the network cut after the service worker took
 * control (`context.setOffline(true)`). The offline results must equal the online run of the same build: same step
 * outcomes, same topology, same element counts and verdict, same deck structure (`oracles/parity` with zero element
 * tolerance, since both sides run the same gmsh-wasm). Also checks the service worker itself: the page is controlled,
 * cross-origin isolated, uncached URLs fail, no app asset is requested from the network while offline, and a reload
 * offline brings back the app and the stored projects. Re-run: tests/agentic/run.sh pwa_parity --grep offline */
import { after, describe, test } from 'node:test'
import { laneResults, runRow, startPreview, withBrowserLock, type Target } from '../../harness/index.ts'
import { closeBrowser, corpusCases, evidenceFor, gradeScenario, LANE, parityOf, pwaSlot, rerun, runScenario, scenarioActual, scenarioMetrics, type Case, type DriverSlot, type ScenarioResult } from './common.ts'

const CORE = ['A01-step', 'A03', 'A06', 'B01', 'C01', 'C04', 'D01-step', 'F01']
const results = laneResults(LANE)
let preview: Target | null = null
let online: DriverSlot | null = null
let offline: DriverSlot | null = null

async function slots(): Promise<{ online: DriverSlot; offline: DriverSlot }> {
  preview ??= await startPreview()
  online ??= pwaSlot({ target: preview })
  offline ??= pwaSlot({ target: preview, offline: true })
  return { online, offline }
}
after(async () => {
  await Promise.all([online?.close(), offline?.close()])
  await preview?.stop()
  await closeBrowser()
})

const cases = (): Case[] => {
  const all = corpusCases()
  return CORE.map((id) => {
    const c = all.find((x) => x.id === id)
    if (!c) throw new Error(`core case ${id} not in the corpus`)
    return c
  })
}
const pidsOffline: Record<string, string> = {}

describe('offline PWA (service worker) vs online PWA, core 8', () => {
  test('offline service worker', { timeout: 10 * 60_000 }, async () => {
    await withBrowserLock(async () => {
      await runRow(results, { id: `${LANE}/offline/service-worker/pwa-offline`, feature: 'pwa.offline', geometry: '-', mode: 'pwa-offline', command: rerun('offline service worker') }, async () => {
        const d = await (await slots()).offline.get()
        const page = d.page!
        const checks: Record<string, unknown> = {}
        checks.controlled = await page.evaluate(() => !!navigator.serviceWorker.controller)
        checks.cross_origin_isolated = await page.evaluate(() => self.crossOriginIsolated)
        checks.uncached_url_fails = !(await page.evaluate((u) => fetch(u, { cache: 'no-store' }).then(() => true, () => false), `${d.target.url}/not-cached-${Date.now()}.txt`))
        const cache = await page.evaluate(async () => {
          const out: { name: string; entries: number; urls: string[] }[] = []
          for (const n of await caches.keys()) {
            const keys = await (await caches.open(n)).keys()
            out.push({ name: n, entries: keys.length, urls: keys.map((k) => new URL(k.url).pathname) })
          }
          return out
        })
        const urls = cache.flatMap((c) => c.urls)
        checks.cache_entries = urls.length
        checks.caches_wasm = urls.some((u) => /\.wasm/.test(u))
        checks.caches_index = urls.some((u) => u === '/' || u.endsWith('/index.html'))
        const ok = checks.controlled === true && checks.cross_origin_isolated === true && checks.uncached_url_fails === true && checks.caches_wasm === true && checks.caches_index === true
        return {
          status: ok ? 'pass' : 'fail',
          expected: { controlled: true, cross_origin_isolated: true, uncached_url_fails: true, caches_wasm: true, caches_index: true },
          actual: { ...checks, caches: cache.map((c) => ({ name: c.name, entries: c.entries, wasm: c.urls.filter((u) => /wasm/.test(u)) })) },
          metrics: { cache_entries: urls.length },
          evidence: ok ? [] : await evidenceFor(d, 'offline-service-worker', { cache }),
        }
      })
    })
  })

  for (const c of cases()) {
    const name = `offline ${c.id}`
    test(name, { timeout: 20 * 60_000 }, async () => {
      await withBrowserLock(async () => {
        const s = await slots()
        let on: ScenarioResult | null = null
        let off: ScenarioResult | null = null
        await runRow(results, { id: `${LANE}/offline/${c.id}/pwa-preview-online`, feature: 'pwa.offline', geometry: c.geometry, mode: 'pwa', command: rerun(name) }, async () => {
          const d = await s.online.get()
          on = await runScenario(d, c)
          const g = gradeScenario(c, on)
          if (g.status === 'error') throw new Error(`infra: ${g.notes.join('; ')}`)
          return { status: g.status, expected: { build: 'preview (production) build, network on' }, actual: scenarioActual(on), metrics: scenarioMetrics(on), notes: g.notes.join('\n'), evidence: g.status === 'pass' ? [] : await evidenceFor(d, `${c.id}-preview-online`) }
        })
        await runRow(results, { id: `${LANE}/offline/${c.id}/pwa-offline`, feature: 'pwa.offline', geometry: c.geometry, mode: 'pwa-offline', command: rerun(name) }, async () => {
          const d = await s.offline.get()
          const before = d.watcher!.events.length
          off = await runScenario(d, c)
          const net = d.watcher!.events.slice(before).filter((e) => e.kind === 'requestfailed' && !/not-cached-/.test(e.text)).map((e) => e.text)
          const projects = await d.page!.evaluate(async () => (await (window as unknown as { __mesh0QA: { api: { projects?: () => Promise<{ id: string; name: string }[]> } } }).__mesh0QA.api.projects?.()) ?? [])
          const mine = (projects as { id: string; name: string }[]).find((p) => p.name === `2E ${c.id} pwa-offline`)
          if (mine) pidsOffline[c.id] = mine.id
          const g = gradeScenario(c, off)
          if (g.status === 'error') throw new Error(`infra: ${g.notes.join('; ')}`)
          const notes = [...g.notes]
          let status = g.status
          if (on) {
            const p = await parityOf(on, off, { elements_rel: 0, dof_rel: 0, volume_rel: 1e-9, area_rel: 1e-9 })
            if (p.status === 'error') throw new Error(p.notes.join('; '))
            if (p.status === 'fail') { status = 'fail'; notes.push('offline differs from the online run of the same build:', ...p.diffs) }
          } else {
            notes.push('online run missing: offline graded against the manifest only')
          }
          if (net.length) { status = 'fail'; notes.push(`network requests failed while offline (asset not in the service worker cache): ${net.slice(0, 5).join('; ')}`) }
          return {
            status,
            expected: { equals: 'online preview run (step outcomes, topology exact, elements and DOF exact, verdict, deck structure)', network_requests_failed: 0 },
            actual: { ...scenarioActual(off), network_failed: net.slice(0, 10) },
            metrics: { ...scenarioMetrics(off), network_failed: net.length, online_elements: on ? (on as ScenarioResult).summary?.num_elements ?? null : null },
            notes: notes.join('\n'),
            evidence: status === 'pass' ? [] : await evidenceFor(d, `${c.id}-offline`, { online: on ? scenarioActual(on) : null }),
          }
        })
      })
    })
  }

  test('offline reload keeps the app and the stored projects', { timeout: 10 * 60_000 }, async () => {
    await withBrowserLock(async () => {
      await runRow(results, { id: `${LANE}/offline/reload/pwa-offline`, feature: 'pwa.offline', geometry: 'A01', mode: 'pwa-offline', command: rerun('offline reload') }, async () => {
        const d = await (await slots()).offline.get()
        const page = d.page!
        await page.reload({ waitUntil: 'load' })
        await page.waitForFunction(() => !!(window as unknown as { __mesh0QA?: unknown }).__mesh0QA, undefined, { timeout: 60_000 })
        const want = Object.entries(pidsOffline)
        const back: Record<string, { geometry: string | null; meshes: number } | string> = {}
        for (const [cid, pid] of want) {
          try {
            const p = await d.project(pid)
            back[cid] = { geometry: p.geometry?.status ?? null, meshes: p.mesh_ids.length }
          } catch (e) { back[cid] = String((e as Error).message) }
        }
        const lost = want.filter(([cid]) => typeof back[cid] === 'string').map(([cid]) => cid)
        const status = want.length === 0 ? 'skip' : lost.length ? 'fail' : 'pass'
        return {
          status,
          expected: { projects_after_offline_reload: want.length },
          actual: back,
          metrics: { projects: want.length, lost: lost.length },
          notes: want.length === 0 ? 'no offline project ids recorded (api.projects missing or offline cases not run)' : lost.length ? `lost after reload: ${lost.join(', ')}` : '',
          evidence: status === 'fail' ? await evidenceFor(d, 'offline-reload') : [],
        }
      })
    })
  })
})
