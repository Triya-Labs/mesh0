/** Lane 2D, PR-21 (F-35): on the server, every non-empty histogram bin of every quality metric isolates exactly the
 * count its bar and isolation label show. The recount reads the float32 q_* mesh buffer with the UI's own rule
 * (lib/gates.ts inRange, half-open, edge bins open-ended, NaN in no bin); a second click clears the isolation. */
import { after, test } from 'node:test'
import { withBrowserLock } from '../../harness/index.ts'
import { ImportFailed, blockedRows, loadCorpus, openQualityTab, openUi, row, shot, store, uiResults, waitMeshLoaded, tid, type UiSession } from './ui_lib.ts'

let s = null as unknown as UiSession
let release: (() => void) | null = null
/** Session setup on first use (a --grep that matches nothing here starts no browser). */
async function init() {
  if (s) return
  await new Promise<void>((ok) => { void withBrowserLock(() => new Promise<void>((r) => { release = r; ok() })) })
  s = await openUi('server')
}
const T = (name: string, fn: () => Promise<void>) => test(name, async () => { await init(); await fn() })
after(async () => { await s?.close(); release?.(); uiResults().flush() })

interface Q { name: string; label: string; counts: number[] }

T('ui/quality/histogram-all-bins/A01/server', async () => {
  const meta = { id: 'ui/quality/histogram-all-bins/A01/server', feature: 'ui.histogram', geometry: 'A01' }
  try { await loadCorpus(s, 'A01') } catch (e) { if (e instanceof ImportFailed) { await blockedRows([meta], e); return } throw e }
  await row(s, meta, async () => {
    await s.page.locator(tid('generate-mesh')).click()
    await waitMeshLoaded(s.page).catch(() => undefined)
    const mid = await store<string | null>(s.page, `(s) => s.meshBuffers ? s.activeMeshId : null`)
    if (!mid) return { status: 'fail', expected: 'A01 meshes on the server', actual: 'no mesh loaded', notes: 'blocked_by: mesh failed' }
    await openQualityTab(s.page)
    const qs = await store<Q[]>(s.page, `(s) => s.meshes.find((m) => m.id === s.activeMeshId).quality`)
    const bins: Record<string, unknown>[] = []
    const totals: Record<string, unknown>[] = []
    const evidence: string[] = []
    let ok = qs.length > 0
    for (const q of qs) {
      // every element with a defined value is in exactly one bin
      const defined = await store<number>(s.page, `(s, _m, name) => { const b = s.meshBuffers.buffers['q_' + name]; let n = 0; for (let e = 0; e < b.length; e++) if (!Number.isNaN(b[e])) n++; return n }`, q.name)
      const sum = q.counts.reduce((a, b) => a + b, 0)
      totals.push({ metric: q.name, bin_sum: sum, defined_values: defined, pass: sum === defined })
      ok &&= sum === defined
      const card = s.page.locator(tid('quality-metric-card', { metric: q.name }))
      for (let i = 0; i < q.counts.length; i++) {
        if (q.counts[i] === 0) continue
        await card.locator(tid('hist-bin', { bin: i })).click()
        const r = await store<{ iso: { metric: string; lo: number | string; hi: number | string; label: string } | null; count: number }>(s.page, `(s) => {
          const iso = s.display.isolate
          const buf = iso ? s.meshBuffers.buffers['q_' + iso.metric] : null
          let count = 0
          if (buf) for (let e = 0; e < buf.length; e++) { const v = buf[e]; if (v >= iso.lo && (v < iso.hi || iso.hi === Infinity)) count++ }
          return { iso, count }
        }`)
        const labelCount = Number(/· ([\d,]+) elements/.exec(r.iso?.label ?? '')?.[1]?.replace(/,/g, '') ?? NaN)
        const pass = !!r.iso && r.iso.metric === q.name && r.count === q.counts[i] && labelCount === q.counts[i]
        // second click on the same bar clears the isolation
        await card.locator(tid('hist-bin', { bin: i })).click()
        const cleared = await store<unknown>(s.page, `(s) => s.display.isolate`) === null
        ok &&= pass && cleared
        if (!pass || !cleared) {
          bins.push({ metric: q.name, bin: i, bin_count: q.counts[i], recount_in_range: r.count, label_count: labelCount, range: r.iso && [r.iso.lo, r.iso.hi], cleared })
          if (evidence.length < 3) evidence.push(await shot(s.page, `server-A01-histogram-${q.name}-bin${i}`))
        } else bins.push({ metric: q.name, bin: i, n: q.counts[i] })
      }
    }
    return {
      status: ok ? 'pass' : 'fail',
      expected: 'server mode, every non-empty bin of every metric: recount from the q_* buffer = bin count = label count; second click clears; bin counts sum to the defined (non-NaN) values',
      actual: { metrics: totals, bins_clicked: bins.length, mismatches: bins.filter((b) => !('n' in b)) },
      evidence, metrics: { metrics_checked: qs.length, bins_clicked: bins.length },
    }
  })
})
