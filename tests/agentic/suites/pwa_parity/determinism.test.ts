/** Lane 2E, part 5 (Milestone 2, PR-17, F-37): deterministic meshing gives the same mesh run after run. Three server
 * runs of the shared scenario (deterministic mode: one thread, Delaunay) on the parts whose verdict used to change
 * between runs must give identical element and node counts and the same gate verdict.
 * Rows: `determinism/<case>/server`. Re-run: tests/agentic/run.sh pwa_parity --grep "determinism". */
import { after, describe, test } from 'node:test'
import { laneResults, runRow } from '../../harness/index.ts'
import { closeBrowser, corpusCases, LANE, rerun, runScenario, serverSlot, type ScenarioResult } from './common.ts'

const CASES = ['B05', 'C02', 'D01-step', 'F03']
const RUNS = 3

const results = laneResults(LANE)
const server = serverSlot()
after(async () => { await server.close(); await closeBrowser() })

describe('deterministic meshing is reproducible (server)', () => {
  for (const c of corpusCases().filter((x) => CASES.includes(x.id))) {
    const name = `determinism ${c.id}`
    test(name, { timeout: 30 * 60_000 }, async () => {
      await runRow(results, { id: `${LANE}/determinism/${c.id}/server`, feature: 'mesh.deterministic', geometry: c.geometry, mode: 'server', command: rerun(name) }, async () => {
        const d = await server.get()
        const runs: ScenarioResult[] = []
        for (let i = 0; i < RUNS; i++) runs.push(await runScenario(d, c))
        const failed = runs.filter((r) => r.mesh.status !== 'succeeded' || !r.summary)
        if (failed.some((r) => r.mesh.status === 'error' || r.import.status === 'error')) throw new Error(`infra: ${failed.map((r) => r.mesh.error ?? r.import.error).join('; ')}`)
        const seen = runs.map((r) => ({
          mesh: r.mesh.status,
          elements: r.summary?.num_elements ?? null,
          nodes: r.summary?.num_nodes ?? null,
          verdict: r.summary?.gates?.verdict ?? null,
          failed_elements: r.summary?.gates?.failed_elements ?? null,
          warned_elements: r.summary?.gates?.warned_elements ?? null,
          deterministic: r.summary?.deterministic ?? null,
          threads_used: r.summary?.threads_used ?? null,
          algorithm_3d_used: r.summary?.algorithm_3d_used ?? null,
          gmsh_version: r.summary?.gmsh_version ?? null,
          retries: r.summary?.retries ?? null,
        }))
        const key = (s: (typeof seen)[number]) => JSON.stringify([s.mesh, s.elements, s.nodes, s.verdict])
        const same = seen.every((s) => key(s) === key(seen[0]))
        const notes: string[] = []
        if (!same) notes.push(`runs differ: ${seen.map(key).join(' | ')}`)
        if (failed.length) notes.push(`mesh did not succeed in ${failed.length} of ${RUNS} runs: ${failed.map((r) => r.mesh.error).join('; ')}`)
        if (seen.some((s) => s.deterministic !== true)) notes.push('summary does not report deterministic: true')
        return {
          status: same && !failed.length && seen.every((s) => s.deterministic === true) ? 'pass' : 'fail',
          expected: { runs: RUNS, identical: ['mesh status', 'num_elements', 'num_nodes', 'gates.verdict'], deterministic: true },
          actual: { runs: seen },
          metrics: { elements: seen[0].elements, mesh_seconds_max: Math.max(...runs.map((r) => +r.mesh.seconds.toFixed(2))) },
          notes: notes.join('\n'),
        }
      })
    })
  }
})
