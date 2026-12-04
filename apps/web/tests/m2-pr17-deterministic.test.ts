/** PR-17 (F-37, F-17, F-26, M1-N1) in the TypeScript engine, twin of services/mesher/tests/test_m2_pr17_deterministic.py:
 * deterministic option (one thread, Delaunay), parity metadata in the summary, the single deterministic retry and the
 * non-finite node guard. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { NonFiniteNodesError, nonFiniteNodes, runMesh, type MeshOutput } from '../src/engine/mesh.ts'
import { withDefaults } from '../src/engine/settings.ts'
import { algorithm3dFor, runsDeterministic, threadsFor } from '../src/engine/sizing.ts'
import { browserMeshSettings } from '../src/local/browserMesh.ts'
import { DEFAULT_GLOBAL, type GlobalMeshSettings } from '../src/lib/types.ts'
import type { Emitter, Gmsh } from '../src/engine/gmsh.ts'
import { PYTHON_SKIP, newGmsh, python, quiet, sample } from './helpers.ts'

type Mesh = Extract<MeshOutput, { mode: 'mesh' }>

const CASES: Partial<GlobalMeshSettings>[] = [
  {},
  { deterministic: true },
  { deterministic: true, algorithm_3d: 'frontal', threads: 8 },
  { threads: 1, algorithm_3d: 'delaunay' },
  { threads: 1, algorithm_3d: 'hxt' },
  { element_type: 'hexahedral' },
]

test('deterministic means one thread and Delaunay, same rule as the Python twin', { skip: PYTHON_SKIP }, () => {
  assert.equal(DEFAULT_GLOBAL.deterministic, false)
  const ts = CASES.map((c) => { const g = { ...DEFAULT_GLOBAL, ...c }; return [threadsFor(g), algorithm3dFor(g), runsDeterministic(g)] })
  const py = python(`
import json, sys
from mesh0_mesher.models import GlobalMeshSettings
from mesh0_mesher.worker.sizing import algorithm_3d_for, runs_deterministic, threads_for
out = []
for c in json.load(sys.stdin):
    g = GlobalMeshSettings(**c)
    out.append([threads_for(g), algorithm_3d_for(g), runs_deterministic(g)])
print(json.dumps(out))`, CASES)
  assert.deepEqual(ts, py)
  assert.deepEqual(ts[1], [1, 'delaunay', true])
})

test('every browser mesh is deterministic', () => {
  for (const algorithm_3d of ['hxt', 'delaunay'] as const) {
    const s = browserMeshSettings(withDefaults({ global_settings: { algorithm_3d, threads: 8 } })).settings
    assert.equal(runsDeterministic(s.global_settings), true)
  }
})

test('non-finite node count and message', () => {
  assert.equal(nonFiniteNodes(new Float64Array(9)), 0)
  assert.equal(nonFiniteNodes(Float64Array.from([0, NaN, 0, 0, 0, 0, Infinity, -Infinity, 0])), 2)
  assert.equal(new NonFiniteNodesError(2).message, '2 nodes have non-finite coordinates; no deck was written')
  assert.equal(new NonFiniteNodesError(1).message, '1 node has non-finite coordinates; no deck was written')
})

/** Puts NaN in the first node that collectMesh reads (the first all-nodes query after "Computing quality metrics"), on the
 * first `badRuns` attempts. Returns the emitter to pass to runMesh and a counter of the poisoned collections. */
function poison(gmsh: Gmsh, badRuns: number): { emit: Emitter; collections: () => number; logs: string[] } {
  let armed = false
  let n = 0
  const logs: string[] = []
  const mesh = gmsh.model.mesh
  const real = mesh.getNodes.bind(mesh)
  mesh.getNodes = ((...args: Parameters<typeof real>) => {
    const r = real(...args)
    if (armed && args[0] === -1 && args[1] === -1) {
      armed = false
      n++
      if (n <= badRuns) {
        const coord = Float64Array.from(r.coord)
        coord[1] = NaN
        return { ...r, coord }
      }
    }
    return r
  }) as typeof mesh.getNodes
  const emit: Emitter = {
    progress(_v: number, phase: string) { if (phase === 'quality') armed = true },
    log(text: string) { logs.push(text) },
  }
  return { emit, collections: () => n, logs }
}

const input = (deterministic = false) => ({
  filename: 'bracket.step', source: sample('bracket.step'), mode: 'mesh' as const, bodyNames: {}, meshName: 'bracket',
  settings: withDefaults({ global_settings: { element_order: 1, fineness: 0.2, deterministic } }),
})

test('non-finite nodes: one deterministic retry, then a loud failure with no deck', async () => {
  const { gmsh } = await newGmsh()
  const p = poison(gmsh, 99)
  assert.throws(() => runMesh(gmsh, input(), p.emit), (e: Error) => e.message === '1 node has non-finite coordinates; no deck was written')
  assert.equal(p.collections(), 2, 'exactly one retry')
  assert.ok(p.logs.some((l) => l.includes('retrying once deterministically')))
})

test('non-finite nodes recovered by the deterministic retry', async () => {
  const { gmsh } = await newGmsh()
  const p = poison(gmsh, 1)
  const r = runMesh(gmsh, input(), p.emit) as Mesh
  assert.equal(p.collections(), 2)
  assert.deepEqual(r.summary.retries, ['non_finite_nodes: 1'])
  assert.equal(r.summary.deterministic, true)
  assert.equal(r.summary.threads_used, 1)
  assert.equal(r.summary.algorithm_3d_used, 'delaunay')
  assert.ok(!r.inp.join('').toLowerCase().includes('nan'))
})

test('a deterministic job is not retried', async () => {
  const { gmsh } = await newGmsh()
  const p = poison(gmsh, 99)
  assert.throws(() => runMesh(gmsh, input(true), p.emit), /non-finite coordinates; no deck was written/)
  assert.equal(p.collections(), 1)
})

test('summary reports what ran; deterministic runs are identical', async () => {
  const runs: Mesh[] = []
  for (let i = 0; i < 2; i++) {
    const { gmsh } = await newGmsh()
    runs.push(runMesh(gmsh, input(true), quiet) as Mesh)
  }
  const [a, b] = runs.map((r) => r.summary)
  assert.deepEqual([a.num_elements, a.num_nodes, a.gates.verdict], [b.num_elements, b.num_nodes, b.gates.verdict])
  assert.equal(a.deterministic, true)
  assert.equal(a.threads_used, 1)
  assert.equal(a.cpu_cores, 1)
  assert.equal(a.algorithm_3d_used, 'delaunay')
  assert.match(a.gmsh_version, /^5\./)
  assert.deepEqual(a.retries, [])
})
