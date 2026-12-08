/** Wave C PR-C2: the repair report and the "Mesh to spec" contract in the web app (pure functions of lib/repair.ts;
 * the rendered panels are checked by tests/agentic/suites/ui/repair_report.test.ts). */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { absorbedLine, causeRows, contractOf, isDefaultContract, meshRepairLine, operatorLines, REPAIR_DEFAULTS, repairBoxes, repairStatus, volumeChangePercent, withContract } from '../src/lib/repair.ts'
import type { RepairReport } from '../src/lib/types.ts'

const fmtInt = (n: number) => String(n)
const causes = (n: number) => ({ short_boundary_edge: n, short_boundary_edge_apex_inside: 0, overlapping_boundary_edges: 0, boundary_feature: 0, interior: 0, other: 0 })
const row = (name: string, kept: boolean, before: number, after: number, steps?: number) => ({ name, cause: 'short_boundary_edge', elements_touched: 10, failing_before: before, failing_after: after, largest_node_move: kept ? 0.004 : 0, volume_before: 1000, volume_after: 999.9999, kept, seconds: 0.1, note: kept ? '' : 'no step was kept', ...(steps == null ? {} : { steps }) })
const REPAIRED: RepairReport = {
  api: 2, mode: 'auto', status: 'repaired', contract: { ...REPAIR_DEFAULTS }, changed: true,
  before: { tetrahedra: 12751, failing: 108, min_sicn: 0.0001, by_cause: causes(108) }, after: { tetrahedra: 12643, failing: 0, min_sicn: 0.29, by_cause: causes(0) },
  operators: [row('collapse', true, 108, 12, 39), row('snap', true, 12, 3, 7), row('peel', true, 3, 0, 3), row('mmg', false, 0, 0)],
  largest_node_move: 0.004, volume_before: 5400, volume_after: 5399.99995, curved_only: 0, patches: null, bodies: [],
  absorbed: { faces: [4, 7, 9], curves: [1, 2], selections: [] },
  regions: [{ body: 1, center: [15, 7.5, 10], radius: 7.5, bbox: [15, 0, 10, 15, 15, 10.002] }, { body: 1, center: [0, 0, 0], radius: 2 }],
  left: {}, seconds: 0.5, message: '108 element(s) at or below the target were repaired.',
}

test('the contract: defaults, clamping to what the server accepts, default detection', () => {
  assert.deepEqual(contractOf({}), REPAIR_DEFAULTS)
  assert.equal(contractOf({ repair_contract: { min_sicn: 0.05 } }).min_sicn, 0.05)
  assert.ok(isDefaultContract(undefined) && isDefaultContract({}) && isDefaultContract({ min_sicn: 0.01 }))
  assert.ok(!isDefaultContract({ local_remesh: false }) && !isDefaultContract({ max_edge_ratio: 20 }))
  assert.equal(withContract(undefined, { min_sicn: 0.001 }).min_sicn, 0.01, 'never below the gate')
  assert.equal(withContract(undefined, { max_edge_ratio: 200 }).max_edge_ratio, 30, 'never above the gate')
  assert.equal(withContract({ max_edge_ratio: 20 }, { max_edge_ratio: null }).max_edge_ratio, null)
  assert.equal(withContract(undefined, { max_elements: 1234.6 }).max_elements, 1235)
  assert.equal(withContract(undefined, { max_move_size_fraction: -1 }).max_move_size_fraction, 0)
  assert.deepEqual(withContract({ min_sicn: 0.05 }, { local_remesh: false }), { ...REPAIR_DEFAULTS, min_sicn: 0.05, local_remesh: false })
})

test('status badge, volume change, causes and operator lines of a report', () => {
  assert.deepEqual(repairStatus(REPAIRED), { label: 'Repaired', tone: 'success' })
  assert.equal(repairStatus({ ...REPAIRED, status: 'improved' }).tone, 'warning')
  assert.equal(repairStatus({ ...REPAIRED, status: 'unchanged' }).label, 'Not repaired')
  assert.equal(repairStatus({ ...REPAIRED, status: 'clean', changed: false }).label, 'Nothing to repair')
  assert.equal(repairStatus({ ...REPAIRED, status: 'clean', changed: true }).label, 'Curve guard')
  assert.ok(Math.abs(volumeChangePercent(REPAIRED)! + 9.26e-7) < 1e-8)
  assert.equal(volumeChangePercent({ ...REPAIRED, volume_before: null }), null)
  assert.deepEqual(causeRows(REPAIRED.before), [['short boundary edge', 108]])
  assert.deepEqual(causeRows(REPAIRED.after), [])
  const lines = operatorLines(REPAIRED)
  assert.deepEqual(lines.map((l) => [l.label, l.kept, l.steps]), [['Collapse of short boundary edges', true, 39], ['Snap of nodes onto the opposite edge', true, 7], ['Removal of flat elements on a face', true, 3], ['MMG inside the body', false, null]])
  assert.equal(new Set(lines.map((l) => l.key)).size, 4)
  assert.equal(absorbedLine(REPAIRED), '3 CAD faces (4, 7, 9)')
  assert.equal(absorbedLine({ ...REPAIRED, absorbed: undefined }), null)
})

test('the mesh panel line says nothing for a clean or switched-off repair', () => {
  assert.deepEqual(meshRepairLine({ repair: REPAIRED }, fmtInt), { value: '108 → 0', sub: 'failing elements · 3 operators' })
  assert.equal(meshRepairLine({ repair: { ...REPAIRED, status: 'clean', changed: false } }, fmtInt), null)
  assert.equal(meshRepairLine({ repair: { ...REPAIRED, status: 'off', before: null } }, fmtInt), null)
  assert.equal(meshRepairLine({ repair: null }, fmtInt), null)
  assert.equal(meshRepairLine({ repair: { ...REPAIRED, status: 'unchanged', operators: [row('collapse', false, 5, 5)], after: REPAIRED.before } }, fmtInt)?.sub, 'failing elements · nothing kept')
})

test('repaired regions become boxes for the viewer: the patch box when given, else the sphere, padded', () => {
  const boxes = repairBoxes(REPAIRED, 0.1)
  assert.deepEqual(boxes[0].map((v) => +v.toFixed(3)), [14.9, -0.1, 9.9, 15.1, 15.1, 10.102])
  assert.deepEqual(boxes[1], [-2.1, -2.1, -2.1, 2.1, 2.1, 2.1])
  assert.deepEqual(repairBoxes(null, 1), [])
  assert.deepEqual(repairBoxes({ ...REPAIRED, regions: undefined }, 1), [])
})
