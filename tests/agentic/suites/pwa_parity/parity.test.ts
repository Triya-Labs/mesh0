/** Lane 2E, part 1: the whole corpus through both drivers with one shared scenario (import → topology → default mesh →
 * .inp), then `oracles/parity` on the pair (topology exact, volumes 1e-6, element counts ±10 %, verdicts exact, deck
 * structure). Rows: one per case per mode (`scenario/<case>/<mode>`, what PARITY_MATRIX.md needs: timings, heap and RSS
 * peaks, counts, verdict) and one parity row per case (`parity/<case>/pwa`). Server and PWA run one after the other so
 * their timings do not compete for the CPU. Re-run one case: tests/agentic/run.sh pwa_parity --grep "parity A01". */
import { after, describe, test } from 'node:test'
import { withBrowserLock, laneResults, runRow } from '../../harness/index.ts'
import {
  closeBrowser, corpusCases, evidenceFor, gradeScenario, LANE, parityOf, pwaSlot, rerun, runScenario, scenarioActual, scenarioMetrics, serverSlot,
  expectation, type ScenarioResult,
} from './common.ts'

const results = laneResults(LANE)
const server = serverSlot()
const pwa = pwaSlot()
after(async () => { await Promise.all([server.close(), pwa.close()]); await closeBrowser() })

/** Already logged (docs/qa-audit/FINDINGS_LOG.md): confirmed here in both modes, not rediscovered. */
const KNOWN: Record<string, string> = {
  A03: 'F-4: sphere fails import with default healing',
  'D01-iges': 'F-7: IGES imports as faces only',
  'D01-stl': 'F-8: STL body volume reported as 0',
  'D05-stl_closed': 'F-8: STL body volume reported as 0',
  D02: 'F-5: inch STEP reports source_units mm',
  'F05-iges_bad_units': 'F-6: IGES with bad units segfaults the geometry worker',
  F02: 'F-10: edge-only contact gives no interface',
}

/** Milestone 2 plan §5.3 (D05): cases whose server mesh is expected to fail cleanly. Parity then also requires the
 * failure itself to match: both sides failed, with the same diagnostics category. */
const EXPECT_MESH_FAILED = new Set(['D05-stl_leaky'])
const category = (r: ScenarioResult) => (r.mesh.diagnostics as { category?: string } | null)?.category ?? null

describe('server vs PWA parity over the corpus', () => {
  for (const c of corpusCases()) {
    const name = `parity ${c.id}`
    test(name, { timeout: 20 * 60_000 }, async () => {
      const runs: Partial<Record<'server' | 'pwa', ScenarioResult>> = {}
      for (const slot of [server, pwa]) {
        const mode = slot === server ? 'server' : 'pwa'
        const work = async () => {
          await runRow(results, { id: `${LANE}/scenario/${c.id}/${mode}`, feature: 'pwa.parity', geometry: c.geometry, mode, command: rerun(name) }, async () => {
            const d = await slot.get()
            const r = await runScenario(d, c)
            runs[mode] = r
            const g = gradeScenario(c, r)
            if (g.status === 'error') throw new Error(`infra: ${g.notes.join('; ')}`) // retried once by runRow
            const ex = expectation(c)
            const evidence = g.status === 'pass' ? [] : await evidenceFor(d, `${c.id}-${mode}`, { scenario: scenarioActual(r) })
            return {
              status: g.status,
              expected: { file: c.file, should_import: ex.should_import, should_mesh: ex.should_mesh, why: ex.why || undefined, budget_s: c.entry.budget_s },
              actual: scenarioActual(r),
              metrics: scenarioMetrics(r),
              evidence,
              notes: [...g.notes, KNOWN[c.id] && g.status !== 'pass' ? `known: ${KNOWN[c.id]}` : ''].filter(Boolean).join('\n'),
            }
          })
        }
        if (mode === 'pwa') await withBrowserLock(work)
        else await work()
      }

      await runRow(results, { id: `${LANE}/parity/${c.id}/pwa`, feature: 'pwa.parity', geometry: c.geometry, mode: 'pwa', command: rerun(name) }, async () => {
        const a = runs.server, b = runs.pwa
        if (!a || !b) return { status: 'skip', notes: `a scenario did not complete (server ${!!a}, pwa ${!!b}): see the scenario rows` }
        const p = await parityOf(a, b)
        if (p.status === 'error') throw new Error(p.notes.join('; '))
        const expectFailed = EXPECT_MESH_FAILED.has(c.id)
        if (expectFailed) {
          if (a.mesh.status !== 'failed') p.diffs.push(`server mesh: expected failed (a clean refusal), got ${a.mesh.status}`)
          if (a.mesh.status === 'failed' && b.mesh.status === 'failed' && category(a) !== category(b)) p.diffs.push(`failure category: ${category(a)} vs ${category(b)}`)
          if (p.diffs.length) p.status = 'fail'
        }
        return {
          status: p.status,
          expected: { tolerances: { topology: 'exact', volume_rel: 1e-6, area_rel: 1e-6, elements_rel: 0.1, dof_rel: 0.1, verdict: 'exact', deck: 'same element types, sets, surfaces, ties' }, server: { import: a.import.status, mesh: a.mesh.status }, ...(expectFailed ? { server_mesh: 'failed', failure_category: 'same on both sides' } : {}) },
          actual: { pwa: { import: b.import.status, mesh: b.mesh.status }, ...(expectFailed ? { category: { server: category(a), pwa: category(b) } } : {}), diffs: p.diffs, checks: p.oracle?.checks.map((ch) => ({ name: ch.name, status: ch.status, server: ch.expected, pwa: ch.actual, detail: ch.detail })) ?? [] },
          metrics: {
            import_ratio_pwa_over_server: a.import.seconds ? +(b.import.seconds / a.import.seconds).toFixed(2) : null,
            mesh_ratio_pwa_over_server: a.mesh.seconds && b.mesh.status === 'succeeded' ? +(b.mesh.seconds / a.mesh.seconds).toFixed(2) : null,
            elements_server: a.summary?.num_elements ?? null, elements_pwa: b.summary?.num_elements ?? null,
            failed_checks: p.diffs.length,
          },
          notes: [...p.notes, ...p.diffs.slice(0, 12)].join('\n'),
        }
      })
    })
  }
})
