/** PR-12 (F-22, D1): proximity refinement beats the size floor for gaps at least as wide as the floor; narrower gaps
 * stay floored and are reported. Twin of services/mesher/tests/test_m2_pr12_proximity_floor.py. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { runMesh, type MeshOutput } from '../src/engine/mesh.ts'
import { withDefaults, type MeshSettingsInput } from '../src/engine/settings.ts'
import { parseM0B, type MeshMeta } from '../src/lib/m0b.ts'
import { proximityFloorNotes, proximityGroups, proximitySizes, type ProximityPair, type Sizes } from '../src/engine/sizing.ts'
import { PYTHON_SKIP, newGmsh, python, sample } from './helpers.ts'

// faces 1/2: a 1 mm wall; faces 3/4: a 0.3 mm slot; faces 5/6: a 40 mm gap (no refinement needed)
const PAIRS: ProximityPair[] = [[1, 2, 1.0], [3, 4, 0.3], [5, 6, 40.0]]
const FACES = new Set([1, 2, 3, 4, 5, 6])
const HMAX = 4.0, HMIN_FREE = 0.2, FLOOR = 0.537 // B01-like: floored hmin = 0.537
const close = (a: number, b: number) => assert.ok(Math.abs(a - b) < 1e-12, `${a} vs ${b}`)

test('a gap wider than the floor goes below it; a narrower one stays floored', () => {
  const best = proximitySizes(PAIRS, FACES, HMAX, FLOOR, 3, FLOOR, HMIN_FREE)
  close(best.get(1)![0], 1 / 3)
  assert.equal(best.get(1)![2], false)
  close(best.get(3)![0], FLOOR)
  assert.equal(best.get(3)![2], true)
  assert.ok(!best.has(5) && !best.has(6))
  // the unfloored minimum still bounds the size
  close(proximitySizes([[1, 2, 0.6]], FACES, HMAX, FLOOR, 10, FLOOR, HMIN_FREE).get(1)![0], HMIN_FREE)
  // callers that pass no floor information keep the old rule max(gap / cells, hmin)
  close(Math.min(...proximityGroups(PAIRS, FACES, HMAX, FLOOR, 3).map((g) => g[1])), FLOOR)
  assert.equal(proximityGroups(PAIRS, FACES, HMAX, FLOOR, 3, FLOOR, HMIN_FREE).length, 2)
})

test('notes report the limited faces and the lowered minimum', () => {
  const sizes: Sizes = { hmax: HMAX, hmin: FLOOR, effective_min: FLOOR, floor: FLOOR, hmin_free: HMIN_FREE }
  assert.deepEqual(proximityFloorNotes(PAIRS, FACES, sizes, 3), [
    'Proximity limited by the size floor to 0.56 cells across on 2 face(s)',
    'Minimum size lowered to 0.3333 so that proximity refinement is honoured',
  ])
  assert.deepEqual(proximityFloorNotes([], FACES, sizes, 3), [])
})

test('sizes, groups and notes agree with the Python worker', { skip: PYTHON_SKIP }, () => {
  const cases = [[3, FLOOR, HMIN_FREE], [3, null, HMIN_FREE], [10, FLOOR, HMIN_FREE], [2, 0.25, 0.1]] as [number, number | null, number][]
  const theirs = python(`
import json, sys
from mesh0_mesher.worker.sizing import proximity_floor_notes, proximity_groups
d = json.load(sys.stdin)
out = []
for cells, floor, free in d["cases"]:
    hmin = max(free, floor) if floor is not None else free
    sizes = {"hmax": d["hmax"], "hmin": hmin, "effective_min": hmin, "floor": floor, "hmin_free": free}
    out.append({"groups": proximity_groups(d["pairs"], set(d["faces"]), d["hmax"], hmin, cells, floor, free),
                "notes": proximity_floor_notes(d["pairs"], set(d["faces"]), sizes, cells)})
print(json.dumps(out))`, { cases, pairs: PAIRS, faces: [...FACES], hmax: HMAX }) as { groups: [number[], number, number][]; notes: string[] }[]
  cases.forEach(([cells, floor, free], i) => {
    const hmin = floor !== null ? Math.max(free, floor) : free
    const sizes: Sizes = { hmax: HMAX, hmin, effective_min: hmin, floor, hmin_free: free }
    assert.deepEqual(proximityGroups(PAIRS, FACES, HMAX, hmin, cells, floor, free), theirs[i].groups, `case ${i}`)
    assert.deepEqual(proximityFloorNotes(PAIRS, FACES, sizes, cells), theirs[i].notes, `case ${i}`)
  })
})

type Mesh = Extract<MeshOutput, { mode: 'mesh' }>

async function mesh(settings: MeshSettingsInput, logs: string[]): Promise<Mesh> {
  const { gmsh } = await newGmsh()
  const s = withDefaults(settings)
  s.global_settings.threads = 1
  const r = runMesh(gmsh, { filename: 'thin_plate.step', source: sample('thin_plate.step'), settings: s, mode: 'mesh', bodyNames: { 1: 'Main' }, meshName: 't' },
    { progress() {}, log: (t: string) => logs.push(t) })
  assert.equal(r.mode, 'mesh')
  return r as Mesh
}

/** thickness / median z-extent of the tets (see mesh.test.ts). */
function elementsThroughThickness(r: Mesh, thickness: number): number {
  const { buffers: b, meta } = parseM0B<MeshMeta>(r.buffer)
  const t = meta.types.find((x) => x.corners === 4)!
  const c = b[t.buffer]
  const ext: number[] = []
  for (let e = 0; e < t.count; e++) {
    let lo = Infinity, hi = -Infinity
    for (let k = 0; k < 4; k++) {
      const z = b.nodes[c[e * t.corners + k] * 3 + 2]
      lo = Math.min(lo, z)
      hi = Math.max(hi, z)
    }
    ext.push(hi - lo)
  }
  ext.sort((x, y) => x - y)
  const n = ext.length
  return thickness / (n % 2 ? ext[(n - 1) / 2] : (ext[n / 2 - 1] + ext[n / 2]) / 2)
}

test('proximity beats the floor on the thin plate (floor 0.866 > 2 mm / 3)', async () => {
  const logs: string[] = []
  const r = await mesh({ global_settings: { element_order: 1, capture_proximity: true }, healing: { small_feature_fraction: 0.012 } }, logs)
  assert.ok(logs.some((t) => t.startsWith('Minimum size lowered to 0.6667 so that proximity refinement')), logs.join('\n'))
  assert.ok(!logs.some((t) => t.includes('Proximity limited by the size floor')), logs.join('\n'))
  assert.ok(elementsThroughThickness(r, 2) > 2.2, String(elementsThroughThickness(r, 2)))
})

test('gaps under the floor stay floored and are reported (floor 2.16)', async () => {
  const logs: string[] = []
  await mesh({ global_settings: { element_order: 1, capture_proximity: true }, healing: { small_feature_fraction: 0.03 } }, logs)
  assert.ok(logs.some((t) => t.startsWith('Proximity limited by the size floor to 0.92 cells across on 2 face(s)')), logs.join('\n'))
})
