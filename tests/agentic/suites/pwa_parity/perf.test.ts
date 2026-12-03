/** Lane 2E, part 3: performance envelope per mode. F03 (perforated block) and F04 (1000:1 needle) are meshed at default
 * settings and then ever finer (manual max/min size = suggested × 0.7, 0.5, 0.35, 0.25) until a rung fails or runs out
 * of its manifest budget (F03 120 s server / 240 s browser, F04 60 / 120). Each rung records wall clock, gmsh's own mesh
 * time, elements, page JS heap peak and renderer / service RSS peak, worker errors and crashes. A final row per mode
 * names the largest mesh that completed within budget, over these rungs and every corpus scenario of the parity test.
 * Re-run: tests/agentic/run.sh pwa_parity --grep perf */
import { after, describe, test } from 'node:test'
import { budgetFor, corpusFile, entry, laneResults, runRow, withBrowserLock, type Driver, type MeshSettings } from '../../harness/index.ts'
import { closeBrowser, evidenceFor, LANE, pwaSlot, rerun, round, serverSlot, startSampler, type DriverSlot } from './common.ts'

const results = laneResults(LANE)
const server = serverSlot()
const pwa = pwaSlot()
after(async () => { await Promise.all([server.close(), pwa.close()]); await closeBrowser() })

const RUNGS = [1, 0.7, 0.5, 0.35, 0.25, 0.15, 0.1]
const fmt = (f: number) => (f === 1 ? 'default' : `x${f}`)

async function ladder(slot: DriverSlot, mode: 'server' | 'pwa', gid: string) {
  const e = entry(gid)
  const budget = budgetFor(mode, e)
  const d: Driver = await slot.get()
  const p = await d.createProject(`2E perf ${gid} ${mode}`)
  const f = corpusFile(e)
  const imp = await d.importGeometry(p.id, { name: f.name, bytes: f.bytes }, budget)
  const base = await d.getSettings(p.id)
  const topo = imp.status === 'succeeded' ? await d.topology(p.id) : null
  let stop = false
  for (const factor of RUNGS) {
    const name = `perf ${gid}`
    await runRow(results, { id: `${LANE}/perf/${gid}/${fmt(factor)}/${mode}`, feature: 'perf.scaling', geometry: gid, mode, command: rerun(name) }, async () => {
      if (imp.status !== 'succeeded') return { status: 'fail', actual: { import: imp.status, error: imp.error }, notes: 'import failed: no ladder' }
      if (stop) return { status: 'skip', notes: 'a coarser rung already failed or ran out of budget' }
      const s: MeshSettings = structuredClone(base)
      if (factor !== 1) {
        s.global_settings.size_mode = 'manual'
        s.global_settings.max_size = topo!.suggested.max_size * factor
        s.global_settings.min_size = topo!.suggested.min_size * factor
      }
      d.watcher?.clear()
      const sampler = startSampler(d)
      let peaks = { heap_peak_mb: null as number | null, rss_peak_mb: 0 }
      const t0 = performance.now()
      let out: Awaited<ReturnType<Driver['meshAndWait']>>
      try {
        out = await d.meshAndWait(p.id, `${gid} ${fmt(factor)}`, s, budget)
      } finally {
        await sampler.stop().then((x) => { peaks = x })
      }
      const { job, mesh } = out
      const seconds = (performance.now() - t0) / 1000
      const errs = d.watcher?.errors().map((x) => `${x.kind}: ${x.text}`.slice(0, 300)) ?? []
      const crashed = errs.some((x) => x.startsWith('crash')) || !!d.page?.isClosed()
      const status = job.status === 'succeeded' && !crashed ? 'pass' : job.status === 'timeout' ? 'timeout' : 'fail'
      if (status !== 'pass') stop = true
      return {
        status,
        expected: { budget_s: budget / 1000, max_size: factor === 1 ? 'auto' : round(s.global_settings.max_size ?? 0, 4), min_size: factor === 1 ? 'auto' : round(s.global_settings.min_size ?? 0, 4) },
        actual: { job: job.status, error: job.error ?? null, status_after_cancel: job.status_after_cancel ?? null, verdict: mesh?.gates?.verdict ?? null, page_errors: errs.slice(0, 10) },
        metrics: {
          factor, mesh_s: round(seconds), gmsh_mesh_s: mesh?.mesh_seconds != null ? round(mesh.mesh_seconds) : null,
          elements: mesh?.num_elements ?? null, nodes: mesh?.num_nodes ?? null, elements_per_s: mesh ? Math.round(mesh.num_elements / seconds) : null,
          heap_peak_mb: peaks.heap_peak_mb, rss_peak_mb: peaks.rss_peak_mb, crashed: crashed ? 1 : 0, worker_errors: errs.filter((x) => x.startsWith('worker-error')).length,
        },
        notes: status === 'timeout' ? `ran out of the ${budget / 1000} s budget at this rung (envelope edge)` : status === 'fail' ? `mesh ${job.status}: ${job.error ?? ''}${crashed ? ' (page crashed)' : ''}` : '',
        evidence: status === 'pass' ? [] : await evidenceFor(d, `perf-${gid}-${fmt(factor)}-${mode}`),
      }
    })
  }
}

describe('performance envelope', () => {
  for (const gid of ['F03', 'F04']) {
    test(`perf ${gid}`, { timeout: 60 * 60_000 }, async () => {
      await ladder(server, 'server', gid)
      await withBrowserLock(() => ladder(pwa, 'pwa', gid))
    })
  }

  test('perf largest within budget', { timeout: 60_000 }, async () => {
    for (const mode of ['server', 'pwa'] as const) {
      await runRow(results, { id: `${LANE}/perf/largest/${mode}`, feature: 'perf.budget', geometry: '-', mode, command: rerun('perf') }, async () => {
        const ok = results.rows().filter((r) => r.mode === mode && (r.status === 'pass' || r.status === 'flaky') && typeof r.metrics.elements === 'number' && (r.id.includes('/perf/') || r.id.includes('/scenario/')))
        if (!ok.length) return { status: 'skip', notes: 'no completed meshes recorded yet: run the parity and perf tests first' }
        const best = ok.reduce((a, b) => ((b.metrics.elements as number) > (a.metrics.elements as number) ? b : a))
        const slowest = ok.reduce((a, b) => (Number(b.metrics.mesh_s ?? 0) > Number(a.metrics.mesh_s ?? 0) ? b : a))
        const timeouts = results.rows().filter((r) => r.mode === mode && r.status === 'timeout').map((r) => r.id)
        const heap = Math.max(...results.rows().filter((r) => r.mode === mode).map((r) => Number(r.metrics.heap_peak_mb ?? 0)))
        const rss = Math.max(...results.rows().filter((r) => r.mode === mode).map((r) => Number(r.metrics.rss_peak_mb ?? 0)))
        return {
          status: 'pass',
          actual: { largest: best.id, slowest: slowest.id, timeouts },
          metrics: { largest_elements: best.metrics.elements as number, largest_mesh_s: (best.metrics.mesh_s as number) ?? null, slowest_mesh_s: Number(slowest.metrics.mesh_s ?? 0), timeouts: timeouts.length, heap_peak_mb: mode === 'pwa' ? heap : null, rss_peak_mb: rss },
          notes: `largest mesh completed within budget in ${mode} mode: ${best.metrics.elements} elements (${best.id})`,
        }
      })
    }
  })
})
