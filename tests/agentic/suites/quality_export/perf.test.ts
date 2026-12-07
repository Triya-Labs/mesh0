/** Lane 2C: performance and element-count scaling, both modes, with the manifest budgets (F03 120 s server / 240 s
 * browser, F04 60 / 120).
 *  perf.budget   every mesh finishes (succeeded) inside its budget; F04 at default fineness stays under
 *                mesh_expect.max_elements_default and its gates flag the aspect ratio.
 *  perf.scaling  F03 at fineness 0.2 / 0.4 / 0.5: element counts grow monotonically; records seconds, elements per
 *                second, the log-log slope of time vs elements and (PWA) the JS heap after each mesh.
 * F03's levels were 0.2 / 0.5 / 0.8 until the per-part cap: at 0.8 the block is one body of 2.29 M tetrahedra, above
 * the cap's 1,000,000 ceiling, so no service can mesh it. 0.5 (about 795 k) is the largest level with a margin under
 * the ceiling; the budgets and the checks are unchanged. F04 keeps 0.5 / 0.8. The element count of F03 moves in steps
 * (0.2: 305 k, 0.3 and 0.35: 325 k, 0.4 and 0.45: 617 k, 0.5: 795 k), hence 0.4 in the middle. */
import { describe, test as it } from 'node:test'
import { budgetFor, entry, sampleHeap, type Mode } from '../../harness/index.ts'
import { addRow, driver, importEntry, MODES, resetDriver, withGlobal } from './common.ts'

const LEVELS = [0.2, 0.4, 0.5]

interface Point { fineness: number; status: string; seconds: number; mesh_seconds: number | null; elements: number | null; nodes: number | null; heap_mb: number | null; verdict: string | null; warned: number | null; rules: Record<string, number> }

async function sweep(mode: Mode, geo: string, levels: number[]): Promise<{ points: Point[]; importSeconds: number; budgetMs: number }> {
  const d = await driver(mode)
  const e = entry(geo)
  const budgetMs = budgetFor(mode, e)
  const t0 = performance.now()
  const im = await importEntry(d, e)
  const importSeconds = (performance.now() - t0) / 1000
  if (im.job.status !== 'succeeded') throw new Error(`${geo} import ${im.job.status}: ${im.job.error}`)
  const base = await d.getSettings(im.pid)
  const points: Point[] = []
  for (const f of levels) {
    const t = performance.now()
    const { job, mesh } = await d.meshAndWait(im.pid, `fineness ${f}`, withGlobal(base, { fineness: f }), budgetMs)
    const seconds = (performance.now() - t) / 1000
    const heap = d.page ? await sampleHeap(d.page).catch(() => null) : null
    points.push({
      fineness: f, status: job.status, seconds, mesh_seconds: mesh?.mesh_seconds ?? mesh?.wall_seconds ?? null, elements: mesh?.num_elements ?? null, nodes: mesh?.num_nodes ?? null,
      heap_mb: heap ? Math.round(heap.usedJSHeapSize / 1e5) / 10 : null, verdict: mesh?.gates?.verdict ?? null, warned: mesh?.gates?.warned_elements ?? null,
      rules: Object.fromEntries((mesh?.gates?.rules ?? []).filter((r) => r.count > 0).map((r) => [r.id, r.count])),
    })
  }
  return { points, importSeconds, budgetMs }
}

function slope(p: Point[]): number | null {
  const q = p.filter((x) => x.elements && x.seconds > 0)
  if (q.length < 2) return null
  const xs = q.map((x) => Math.log(x.elements!)), ys = q.map((x) => Math.log(x.seconds))
  const mx = xs.reduce((a, b) => a + b) / xs.length, my = ys.reduce((a, b) => a + b) / ys.length
  const num = xs.reduce((a, x, i) => a + (x - mx) * (ys[i] - my), 0), den = xs.reduce((a, x) => a + (x - mx) ** 2, 0)
  return den > 0 ? Math.round((num / den) * 100) / 100 : null
}

const CASES: { geo: string; levels: number[] }[] = [{ geo: 'F03', levels: LEVELS }, { geo: 'F04', levels: [0.5, 0.8] }]

for (const mode of MODES) {
  describe(`quality_export perf ${mode}`, () => {
    for (const c of CASES) {
      const test = `quality_export/perf/${c.geo}/${mode}`
      it(test, async () => {
        let r: Awaited<ReturnType<typeof sweep>> | null = null
        const errs: string[] = []
        for (let a = 1; a <= 2 && !r; a++) {
          try { r = await sweep(mode, c.geo, c.levels) } catch (e) { errs.push(`attempt ${a}: ${String((e as Error)?.stack ?? e).slice(0, 1500)}`); await resetDriver(mode) }
        }
        if (!r) {
          addRow({ test, id: `quality_export/${c.geo}/${mode}/perf.budget`, feature: 'perf.budget', geometry: c.geo, mode }, { status: 'error', notes: errs.join('\n') })
          return
        }
        const e = entry(c.geo)
        const me = (e.mesh_expect ?? {}) as { max_elements_default?: number; aspect_ratio_warn_expected?: boolean }
        const flaky = errs.length ? `flaky: ${errs[0]}` : ''
        for (const p of r.points) {
          const extra: string[] = []
          let ok = p.status === 'succeeded' && p.seconds * 1000 <= r.budgetMs
          if (c.geo === 'F04' && p.fineness === 0.5) {
            if (me.max_elements_default && (p.elements ?? Infinity) > me.max_elements_default) { ok = false; extra.push(`elements ${p.elements} > ${me.max_elements_default}`) }
            if (me.aspect_ratio_warn_expected && !(p.rules.aspect_warn > 0)) { ok = false; extra.push('no aspect_warn flagged') }
          }
          addRow({ test, id: `quality_export/${c.geo}/${mode}/perf.budget/fineness_${p.fineness}`, feature: 'perf.budget', geometry: c.geo, mode }, {
            status: ok ? (flaky ? 'flaky' : 'pass') : p.status === 'timeout' ? 'timeout' : 'fail',
            expected: { status: 'succeeded', within_s: r.budgetMs / 1000, ...(c.geo === 'F04' && p.fineness === 0.5 ? { max_elements: me.max_elements_default, aspect_warn: '> 0' } : {}) },
            actual: p, metrics: { elements: p.elements, mesh_seconds: p.mesh_seconds, heap_mb: p.heap_mb, import_seconds: r.importSeconds },
            notes: [extra.join('; '), flaky].filter(Boolean).join('\n'),
          }, p.seconds)
        }
        if (c.geo === 'F03') {
          const el = r.points.map((p) => p.elements ?? 0)
          const mono = el.every((x, i) => i === 0 || x > el[i - 1])
          addRow({ test, id: `quality_export/F03/${mode}/perf.scaling`, feature: 'perf.scaling', geometry: 'F03', mode }, {
            status: mono && r.points.every((p) => p.status === 'succeeded') ? (flaky ? 'flaky' : 'pass') : 'fail',
            expected: 'element count grows with fineness; every level meshes within budget',
            actual: r.points.map((p) => ({ fineness: p.fineness, elements: p.elements, seconds: Math.round(p.seconds * 100) / 100, el_per_s: p.elements ? Math.round(p.elements / p.seconds) : null, heap_mb: p.heap_mb })),
            metrics: { loglog_slope_time_vs_elements: slope(r.points), max_elements: Math.max(...el), max_seconds: Math.max(...r.points.map((p) => p.seconds)) },
            notes: [el[0] > 0 && el[el.length - 1] / el[0] < 1.5 ? `fineness ${LEVELS[0]} -> ${LEVELS[LEVELS.length - 1]} changes the element count by only x${(el[el.length - 1] / el[0]).toFixed(2)}: hole curvature sizing dominates, so "coarse" is not coarse on this part` : '', flaky].filter(Boolean).join('\n'),
          }, r.points.reduce((a, p) => a + p.seconds, 0))
        }
      })
    }
  })
}
