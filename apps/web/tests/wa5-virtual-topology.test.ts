/** Wave A, PR-A5: the workspace side of virtual topology 2.0 (server backend). The two operations live in the same
 * list as the splits; these helpers are what keeps "pending", "stale mesh" and the suggestion card right for them. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { meshStaleness } from '../src/lib/meshStatus.ts'
import { DEFAULT_SETTINGS } from '../src/lib/types.ts'
import type { GeometryOperation, MeshSettings, MeshSummary, SplitOperation, VirtualTopologySuggestion } from '../src/lib/types.ts'
import { describeSuggestion, geometryOperations, isSplitOp, isVirtualTopologyOp, limitNow, operationKey, operationMeshKey, operationsFor, roundLimitUp } from '../src/lib/virtualTopology.ts'

const split: SplitOperation = { id: 'op_s', name: 'Split 1', kind: 'split', enabled: true, body: { dim: 3, tag: 1 }, point: [0, 0, 5], normal: [0, 0, 1], keep: 'both', scale: 1 }
const SUG: VirtualTopologySuggestion = {
  limit: 0.004387618979584713,
  strip_faces: [{ tag: 3, width: 0.0019997, length: 15.002, into: [2, 4] }, { tag: 5, width: 0.0019997, length: 15.002, into: [4, 6] }, { tag: 8, width: 0.0039989, length: 15.004, into: [7, 9] }],
  short_edges: [],
}
let n = 0
const id = (p: string) => `${p}_${++n}`
const withOps = (ops: GeometryOperation[]): MeshSettings => ({ ...DEFAULT_SETTINGS, operations: ops as SplitOperation[] })

test('the suggested limit is rounded up, so it still covers every listed feature', () => {
  assert.equal(roundLimitUp(0.004387618979584713), 0.00439)
  assert.equal(roundLimitUp(0.02022), 0.0203)
  assert.equal(roundLimitUp(0.004), 0.004)
  assert.equal(roundLimitUp(123.4), 124)
  assert.ok(roundLimitUp(SUG.limit) >= SUG.limit && roundLimitUp(SUG.limit) < SUG.limit * 1.01)
  assert.equal(roundLimitUp(0), 0)
})

test('one operation of each kind is made from a suggestion, at its limit and the import scale', () => {
  const [faces, edges] = operationsFor(SUG, 25.4, id)
  assert.deepEqual([faces.kind, faces.max_width, faces.scale, faces.enabled], ['merge_faces', 0.00439, 25.4, true])
  assert.deepEqual([edges.kind, edges.max_length, edges.scale, edges.enabled], ['collapse_edges', 0.00439, 25.4, true])
  assert.notEqual(faces.id, edges.id)
  // the limit follows a later change of units, like a split's point
  assert.ok(Math.abs(limitNow(faces, 1) - 0.00439 / 25.4) < 1e-15)
  assert.equal(limitNow(edges, 25.4), 0.00439)
})

test('the operations list is read as a mix of splits and virtual-topology operations', () => {
  const [faces, edges] = operationsFor(SUG, 1, id)
  const ops = geometryOperations(withOps([faces, split, edges]))
  assert.deepEqual(ops.map(isVirtualTopologyOp), [true, false, true])
  assert.deepEqual(ops.map(isSplitOp), [false, true, false])
  // an operation saved before kinds existed is a split
  assert.equal(isSplitOp({ ...split, kind: undefined } as unknown as GeometryOperation), true)
  assert.deepEqual(geometryOperations({}), [])
})

test('a changed limit or switch makes the operations pending; a new name does not', () => {
  const [faces] = operationsFor(SUG, 1, id)
  const key = (o: GeometryOperation) => JSON.stringify(operationKey(o))
  assert.equal(key(faces), key({ ...faces, name: 'renamed', outdated: true }))
  assert.notEqual(key(faces), key({ ...faces, max_width: 0.01 }))
  assert.notEqual(key(faces), key({ ...faces, enabled: false }))
  assert.notEqual(key(faces), key({ ...faces, scale: 25.4 }))
  // splits keep the key they had (id, enabled, keep, point, normal, body)
  assert.deepEqual(operationKey(split), ['op_s', true, 'both', [0, 0, 5], [0, 0, 1], 1])
  assert.deepEqual(operationMeshKey(split), [1, [0, 0, 5], [0, 0, 1], 'both'])
})

test('a mesh is stale when a virtual-topology operation was added or changed since', () => {
  const [faces, edges] = operationsFor(SUG, 1, id)
  const before = withOps([split])
  const mesh = (s: MeshSettings) => ({ id: 'm', settings: s, geometry_hash: null }) as unknown as MeshSummary
  assert.equal(meshStaleness(mesh(before), null, before).outOfDate, false)
  const after = withOps([faces, edges, split])
  assert.deepEqual(meshStaleness(mesh(before), null, after).reasons, ['Healing or geometry operations changed'])
  assert.equal(meshStaleness(mesh(after), null, after).outOfDate, false)
  const raised = withOps([{ ...faces, max_width: 0.02 }, edges, split])
  assert.equal(meshStaleness(mesh(after), null, raised).outOfDate, true)
  // a disabled operation does not change the geometry
  const off = withOps([{ ...faces, enabled: false }, { ...edges, enabled: false }, split])
  assert.equal(meshStaleness(mesh(before), null, off).outOfDate, false)
})

test('the suggestion card names what was found, with the smallest size', () => {
  const fmt = (v: number) => String(Number(v.toPrecision(3)))
  assert.equal(describeSuggestion(SUG, 'mm', fmt), '3 strip faces (narrowest 0.002 mm)')
  assert.equal(describeSuggestion({ limit: 1, strip_faces: SUG.strip_faces.slice(0, 1), short_edges: [{ tag: 7, length: 0.0031 }, { tag: 9, length: 0.0012 }] }, 'mm', fmt),
    '1 strip face (narrowest 0.002 mm) and 2 short edges (shortest 0.0012 mm)')
  assert.equal(describeSuggestion({ limit: 1, strip_faces: [], short_edges: [] }, 'mm', fmt), '')
})
