/** Fast tests of the harness building blocks (no servers, no browser). */
import assert from 'node:assert/strict'
import { existsSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import type { GeometryTopology } from '../../../apps/web/src/lib/types.ts'
import type { Tessellation } from '../../../apps/web/src/lib/m0b.ts'
import { budgetFor, TimeoutError, withDeadline } from './budget.ts'
import { acquireSlot, tryAcquire } from './locks.ts'
import { closestOnTriangle, locate, LocateError } from './locate.ts'
import { runOracle } from './oracle.ts'
import { laneResults, runRow } from './results.ts'

test('budgets: defaults per mode, manifest override, scale', () => {
  assert.equal(budgetFor('server'), 30_000)
  assert.equal(budgetFor('pwa'), 60_000)
  assert.equal(budgetFor('pwa-offline', { budget_s: { server: 120, browser: 240 } }), 240_000)
  assert.equal(budgetFor('server', { budget_s: { server: 120 } }), 120_000)
})

test('withDeadline cancels and rejects with TimeoutError, without waiting for the work', async () => {
  let cancelled = false
  const t0 = Date.now()
  await assert.rejects(withDeadline('slow step', 100, new Promise(() => {}), () => { cancelled = true }), TimeoutError)
  assert.ok(cancelled)
  assert.ok(Date.now() - t0 < 2000)
  assert.equal(await withDeadline('fast step', 1000, Promise.resolve(7)), 7)
})

test('results: rows merge by id; an error then a pass is flaky; TimeoutError is timeout', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'qa-results-'))
  const r = laneResults('demo', { dir })
  const meta = { id: 'demo/x/A01/server', feature: 'mesh.tet', geometry: 'A01', mode: 'server' as const }
  const row1 = await runRow(r, meta, async (attempt) => { if (attempt === 1) throw new Error('port in use'); return { status: 'pass' } })
  assert.equal(row1.status, 'flaky')
  assert.match(row1.notes, /attempt 1: error: Error: port in use/)
  const row2 = await runRow(r, { ...meta, id: 'demo/y/A01/server' }, async () => { throw new TimeoutError('mesh', 5) })
  assert.equal(row2.status, 'timeout')
  const row3 = await runRow(r, { ...meta, id: 'demo/z/A01/server' }, async () => { throw new Error('always') })
  assert.equal(row3.status, 'error')
  await runRow(r, meta, async () => ({ status: 'fail', expected: 1, actual: 2 })) // same id: replaced
  const file = JSON.parse(readFileSync(join(dir, 'demo.json'), 'utf8'))
  assert.equal(file.lane, 'demo')
  assert.equal(file.rows.length, 3)
  assert.equal(file.rows.find((x: { id: string }) => x.id === meta.id).status, 'fail')
  assert.ok(file.env.gmsh_py !== undefined && file.commit)
  // a second writer keeps the existing rows
  assert.equal(laneResults('demo', { dir }).rows().length, 3)
})

test('locks: exclusive, stale owner taken over, counting slots', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'qa-locks-'))
  const path = join(dir, 'x.lock')
  const release = tryAcquire(path)
  assert.ok(release)
  assert.equal(tryAcquire(path), null)
  release!()
  assert.ok(!existsSync(path))
  writeFileSync(path, JSON.stringify({ pid: 2 ** 22 + 12345 })) // no such process
  const again = tryAcquire(path)
  assert.ok(again, 'a lock whose owner is gone is taken over')
  again!()
  const a = await acquireSlot(`qa-test-${process.pid}`, 2)
  const b = await acquireSlot(`qa-test-${process.pid}`, 2)
  await assert.rejects(acquireSlot(`qa-test-${process.pid}`, 2, 300))
  a(); b()
})

test('oracle runner: a missing oracle is an error, never a pass', async () => {
  const r = await runOracle('no_such_oracle_qa', { x: 1 }, { timeoutMs: 30_000 })
  assert.equal(r.status, 'error')
  assert.match(r.error ?? '', /No module named|exit/)
})

// two unit squares, z = 0 (face 1) and z = 1 (face 2), plus their edges along x at y = 0
function twoSquares(): { topo: GeometryTopology; tess: Tessellation } {
  const positions = new Float32Array([0, 0, 0, 1, 0, 0, 1, 1, 0, 0, 1, 0, 0, 0, 1, 1, 0, 1, 1, 1, 1, 0, 1, 1])
  const normals = new Float32Array([0, 0, 1, 0, 0, 1, 0, 0, 1, 0, 0, 1, 0, 0, 1, 0, 0, 1, 0, 0, 1, 0, 0, 1])
  const indices = new Uint32Array([0, 1, 2, 0, 2, 3, 4, 5, 6, 4, 6, 7])
  const edgePositions = new Float32Array([0, 0, 0, 1, 0, 0, 0, 0, 1, 1, 0, 1])
  const tess = {
    meta: { kind: 'tessellation', faces: [{ tag: 1, start: 0, count: 6 }, { tag: 2, start: 6, count: 6 }], edges: [{ tag: 11, start: 0, count: 2 }, { tag: 12, start: 2, count: 2 }], triangles: 4, bbox: [0, 0, 0, 1, 1, 1] },
    buffers: { positions, normals, indices, edgePositions },
    shapes: {},
  } as unknown as Tessellation
  const topo = {
    diagonal: Math.sqrt(3),
    vertices: [{ tag: 21, xyz: [0, 0, 0], edge_tags: [] }, { tag: 22, xyz: [1, 0, 0], edge_tags: [] }],
    bodies: [], faces: [{ tag: 1, bbox: [0, 0, 0, 1, 1, 0] }, { tag: 2, bbox: [0, 0, 1, 1, 1, 1] }], edges: [],
  } as unknown as GeometryTopology
  return { topo, tess }
}

test('locate: faces, edges, vertices; ambiguity and misses are errors', () => {
  const { topo, tess } = twoSquares()
  const q = closestOnTriangle([0.2, 0.2, 5], [0, 0, 0], [1, 0, 0], [0, 1, 0])
  assert.ok(Math.hypot(q[0] - 0.2, q[1] - 0.2, q[2]) < 1e-12)
  assert.equal(locate(topo, { dim: 2, point: [0.5, 0.5, 1] }, tess).tag, 2)
  assert.equal(locate(topo, { dim: 2, point: [0.3, 0.6, 0], normal: [0, 0, 1] }, tess).tag, 1)
  assert.equal(locate(topo, { dim: 1, point: [0.5, 0, 1] }, tess).tag, 12)
  assert.equal(locate(topo, { dim: 0, point: [1, 0, 0] }, tess).tag, 22)
  assert.throws(() => locate(topo, { dim: 2, point: [0.5, 0.5, 0.5] }, tess), LocateError) // equidistant
  assert.throws(() => locate(topo, { dim: 2, point: [5, 5, 5] }, tess), LocateError) // too far
  assert.throws(() => locate(topo, { dim: 0, point: [0.5, 0, 0] }, tess), LocateError)
  // without a tessellation, bbox containment must be unique
  assert.equal(locate(topo, { dim: 2, point: [0.5, 0.5, 1] }).tag, 2)
})
