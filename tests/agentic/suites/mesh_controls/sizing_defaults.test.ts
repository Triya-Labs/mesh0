/** PR-20 (Milestone 3): fineness drives the mesh (F-32) and prism-layer jobs are reproducible (M2-N3). Server rows only:
 * the browser engine is frozen at a2251b8 and ignores the automatic curvature angle (MILESTONE_3_PLAN.md).
 *
 * fineness/F03: F03 (perforated block) at fineness 0.2 and 0.5, default otherwise: the element count at 0.5 is at least
 * 1.5 × the count at 0.2 (the automatic curvature angle and minimum size follow fineness, together with the maximum).
 * The upper level was 0.8 until the per-part cap: F03 at 0.8 is one body of 2.29 M tetrahedra, above the cap's
 * 1,000,000 ceiling, so no service can mesh it (0.5 gives about 795 k). The required ratio is unchanged.
 * determinism/A01_prism_body: A01 with body prism layers (5 × 0.2 mm, growth 1.2, linear; the inflation/A01/prism_body
 * recipe) meshed three times: same node and element counts per type and the same verdict in every run, the job meshed on
 * one thread with Delaunay, and every deck valid with positive Jacobian winding. */
import { test } from 'node:test'
import { runRow, type Outcome } from '../../harness/index.ts'
import { blocked, defaults, eachMode, geometry, inflation, LANE, meshFiles, r4, ref, results, validateDeck } from './common.ts'

test('fineness/F03', { timeout: 30 * 60_000 }, async () => {
  await eachMode(async (d, mode) => {
    if (mode !== 'server') return
    const g = await geometry(d, 'F03')
    const expected = { count_at_0_5_over_count_at_0_2: '>= 1.5', fineness: [0.2, 0.5] }
    await runRow(results, { id: `${LANE}/fineness/F03/${mode}`, feature: 'mesh.sizing.fineness', geometry: 'F03', mode, command: `tests/agentic/run.sh ${LANE} --grep fineness/F03` }, async (): Promise<Outcome> => {
      if (!g.ok) return blocked(g, expected)
      const out: Record<string, { elements: number | null; seconds: number | null; error: string | null; status: string }> = {}
      for (const f of [0.2, 0.5]) {
        const m = await meshFiles(d, g, `fineness_${f}`, await defaults(d, g, { fineness: f }), { msh: false })
        out[String(f)] = { elements: m.mesh?.num_elements ?? null, seconds: r4(m.seconds), error: m.error, status: m.job.status }
      }
      const lo = out['0.2'], hi = out['0.5']
      if (lo.elements == null || hi.elements == null) {
        const timeout = lo.status === 'timeout' || hi.status === 'timeout'
        return { status: timeout ? 'timeout' : 'fail', expected, actual: out, notes: 'a mesh did not complete' }
      }
      const ratio = hi.elements / lo.elements
      const ok = ratio >= 1.5
      return { status: ok ? 'pass' : 'fail', expected, actual: { ...out, ratio: r4(ratio) }, metrics: { elements_0_2: lo.elements, elements_0_5: hi.elements, ratio: r4(ratio), seconds_mesh: r4((lo.seconds ?? 0) + (hi.seconds ?? 0)) }, notes: ok ? '' : `count at 0.5 is ${r4(ratio)} × the count at 0.2` }
    })
  })
})

test('determinism/A01_prism_body', { timeout: 60 * 60_000 }, async () => {
  await eachMode(async (d, mode) => {
    if (mode !== 'server') return
    const g = await geometry(d, 'A01')
    const o = { first: 0.2, growth: 1.2, layers: 5 }
    const expected = { runs: 3, same: ['num_nodes', 'num_elements', 'element_counts', 'verdict'], threads_used: 1, algorithm_3d_used: 'delaunay', deck: 'valid, positive Jacobian winding' }
    await runRow(results, { id: `${LANE}/determinism/A01_prism_body/${mode}`, feature: 'mesh.inflation.prism', geometry: 'A01', mode, command: `tests/agentic/run.sh ${LANE} --grep determinism/A01` }, async (): Promise<Outcome> => {
      if (!g.ok) return blocked(g, expected)
      const runs = []
      for (let k = 0; k < 3; k++) {
        const s = await defaults(d, g, { element_order: 1 })
        s.inflation_controls = [inflation('body', [ref(g, 'body')], { ...o, method: 'prism_layers' })]
        const m = await meshFiles(d, g, `determinism_${k}`, s, { msh: false })
        if (!m.mesh) {
          runs.push({ run: k, status: m.job.status, error: m.error })
          continue
        }
        const vd = await validateDeck(m.inp!, { mesh_only: true }, ['syntax', 'node_count_per_type', 'ccx_element_types', 'winding_positive_jacobian'])
        runs.push({
          run: k, status: m.job.status, nodes: m.mesh.num_nodes, elements: m.mesh.num_elements, element_counts: m.mesh.element_counts, verdict: m.mesh.gates?.verdict ?? null,
          threads_used: m.mesh.threads_used ?? null, algorithm_3d_used: m.mesh.algorithm_3d_used ?? null, retries: m.mesh.retries ?? [], deck_ok: vd.ok, deck_failed: vd.failed.map((c) => c.name), seconds: r4(m.seconds),
        })
      }
      const done = runs.filter((r) => 'nodes' in r) as Array<Record<string, unknown>>
      const key = (r: Record<string, unknown>) => JSON.stringify([r.nodes, r.elements, r.element_counts, r.verdict])
      const same = done.length === 3 && new Set(done.map(key)).size === 1
      const det = done.every((r) => r.threads_used === 1 && r.algorithm_3d_used === 'delaunay')
      const decks = done.every((r) => r.deck_ok === true)
      const ok = same && det && decks
      const timeout = runs.some((r) => r.status === 'timeout')
      return {
        status: ok ? 'pass' : timeout ? 'timeout' : 'fail', expected, actual: { runs },
        metrics: { elements: (done[0]?.elements as number | undefined) ?? null, seconds_mesh: r4(done.reduce((a, r) => a + ((r.seconds as number | null) ?? 0), 0)) },
        notes: ok ? '' : [done.length < 3 && `${3 - done.length} run(s) did not complete`, !same && 'counts or verdict differ between runs', !det && 'not meshed on one thread with Delaunay', !decks && 'deck check failed'].filter(Boolean).join('; '),
      }
    })
  })
})
