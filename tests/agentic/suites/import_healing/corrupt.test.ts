/** Lane 2A: corrupt and leaky inputs fail cleanly, and the known gaps, in each mode.
 *
 * F05 (zero-byte, truncated, PNG renamed .step, IGES with bad units): a clean 4xx or a failed job whose message says
 * what is wrong, inside the budget; never a hang, an HTTP 500 or a worker crash. After each one the same backend must
 * still import A01 (the crash did not take the engine down). D05 leaky STL: a clean warning or error that the surface
 * is not closed, never a hang. Known gaps (STEP body names, NS_ tags, BRepCheck) are recorded as `known_gap`. */
import { test } from 'node:test'
import { ApiError, budgetFor, corpusFile, entry, type Outcome } from '../../harness/index.ts'
import { driver, importFile, jobSummary, knownGap, meta, MODES, pageErrors, row, topoSummary, type Mode } from './common.ts'

/** Messages that mean the engine crashed rather than rejected the file. */
const CRASH = /exited with code|signal|segmentation|null function|unreachable|RuntimeError|out of memory|abort/i

async function healthy(mode: Mode): Promise<{ ok: boolean; detail: string }> {
  const d = await driver(mode)
  const A01 = entry('A01')
  const i = await importFile(d, A01, 'step', budgetFor(mode, A01))
  return { ok: i.job.status === 'succeeded' && i.topo?.bodies.length === 1, detail: `A01 after: ${i.job.status}${i.job.error ? ` (${i.job.error})` : ''}` }
}

function corruptCases(mode: Mode) {
  const F05 = entry('F05')
  const expect = (F05.truth as Record<string, any>).expect_import
  for (const kind of Object.keys(F05.files)) {
    const name = `corrupt F05 ${kind} ${mode}`
    test(name, { timeout: 5 * 60_000 }, async () => {
      const d = await driver(mode)
      await row(meta('import.errors', 'F05', mode, name, kind), d, async (): Promise<Outcome> => {
        d.watcher?.clear()
        const p = await d.createProject(`F05 ${kind}`)
        const t0 = performance.now()
        let outcome: Record<string, unknown>
        let clean = false
        let why = ''
        try {
          const job = await d.importGeometry(p.id, corpusFile(F05, kind), budgetFor(mode, F05))
          const msg = job.error ?? job.message ?? ''
          outcome = { ...jobSummary(job), log_tail: (job.log ?? []).slice(-3).map((l) => l.text) }
          if (job.status === 'timeout') return { status: 'timeout', expected: expect[kind], actual: outcome, metrics: { seconds: (performance.now() - t0) / 1000 } }
          if (job.status === 'succeeded') why = 'a corrupt file imported as if it were valid'
          else if (!msg.trim()) why = 'failed without a message'
          else if (CRASH.test(msg)) why = `the engine crashed instead of rejecting the file: "${msg}"`
          else clean = true
        } catch (e) {
          const status = e instanceof ApiError ? e.status : 0
          outcome = { http_status: status, detail: e instanceof ApiError ? e.detail : String(e) }
          if (status >= 400 && status < 500) clean = true
          else if (status >= 500) why = `HTTP ${status}`
          else throw e // not an HTTP answer: harness problem
        }
        const errs = pageErrors(d)
        const h = await healthy(mode)
        if (!h.ok) { clean = false; why = [why, `the backend is unusable afterwards: ${h.detail}`].filter(Boolean).join('; ') }
        return {
          status: clean ? 'pass' : 'fail',
          expected: expect[kind],
          actual: { ...outcome, page_errors: errs, after: h.detail },
          metrics: { seconds: (performance.now() - t0) / 1000 },
          notes: [why, kind === 'iges_bad_units' && !clean ? 'FINDINGS_LOG F-6 (bad-units IGES crashes the geometry worker)' : ''].filter(Boolean).join('\n'),
        }
      })
    })
  }
}

function leakyCase(mode: Mode) {
  const D05 = entry('D05')
  const name = `corrupt D05 leaky ${mode}`
  test(name, { timeout: 5 * 60_000 }, async () => {
    const d = await driver(mode)
    const want = (D05.truth as Record<string, any>).stl.leaky
    await row(meta('import.stl', 'D05', mode, name, 'leaky'), d, async (): Promise<Outcome> => {
      const i = await importFile(d, D05, 'stl_leaky', budgetFor(mode, D05))
      const actual = { job: jobSummary(i.job), report: topoSummary(i.topo), page_errors: pageErrors(d) }
      const metrics = { import_s: i.seconds }
      if (i.job.status === 'timeout') return { status: 'timeout', expected: want.expect, actual, metrics, notes: `a ${want.triangles}-triangle STL with one missing triangle ran past the ${i.job.budget_ms} ms budget (cancelled: ${i.job.status_after_cancel})` }
      const msg = i.job.error ?? ''
      if (i.job.status !== 'succeeded') return { status: msg && !CRASH.test(msg) ? 'pass' : 'fail', expected: want.expect, actual, metrics, notes: msg ? '' : 'failed without a message' }
      const warned = (i.topo?.warnings ?? []).some((w) => /clos|open|leak|hole|watertight|free edge|gap/i.test(w))
      return { status: warned ? 'pass' : 'fail', expected: want.expect, actual, metrics, notes: warned ? '' : 'imported without any warning that the surface is not closed' }
    })
  })
}

for (const mode of MODES) {
  corruptCases(mode)
  leakyCase(mode)
  test(`known gaps ${mode}`, () => {
    const why = 'known gap (brief): the OCCT/XDE stage waits on the server-vs-browser system-of-record decision'
    knownGap(meta('import.step_names', 'D01', mode, `known gaps ${mode}`), `STEP body names are not read; ${why}`)
    knownGap(meta('import.ns_tags', 'D01', mode, `known gaps ${mode}`), `NS_ named-selection tags in STEP are not read; ${why}`)
    knownGap(meta('healing.brepcheck', 'D04', mode, `known gaps ${mode}`), `no BRepCheck validity report; ${why}`)
  })
}
