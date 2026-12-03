/** Quality gates (spec 4.3): angle metrics, gate rules, node checks and percentiles, against the Python twin. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { runMesh, type MeshOutput } from '../src/engine/mesh.ts'
import { elementAngles, evaluateGates, gateSummary, nodeChecks, percentile, simplexMask } from '../src/engine/quality.ts'
import { withDefaults } from '../src/engine/settings.ts'
import { parseM0B, type MeshMeta } from '../src/lib/m0b.ts'
import { PYTHON_SKIP, newGmsh, python, quiet, sample } from './helpers.ts'

const REG_TET = [0, 0, 0, 1, 0, 0, 0.5, Math.sqrt(3) / 2, 0, 0.5, Math.sqrt(3) / 6, Math.sqrt(2 / 3)]
const CUBE = [0, 0, 0, 1, 0, 0, 1, 1, 0, 0, 1, 0, 0, 0, 1, 1, 0, 1, 1, 1, 1, 0, 1, 1]

test('regular tet dihedrals are 70.53 deg and a cube has 90 deg corners', () => {
  const [tmin, tmax] = elementAngles(4, Int32Array.from([0, 1, 2, 3]), 4, Float64Array.from(REG_TET))
  assert.ok(Math.abs(tmin[0] - 70.5288) < 1e-3 && Math.abs(tmax[0] - 70.5288) < 1e-3, `${tmin[0]} ${tmax[0]}`)
  const [hmin, hmax] = elementAngles(5, Int32Array.from([0, 1, 2, 3, 4, 5, 6, 7]), 8, Float64Array.from(CUBE))
  assert.ok(Math.abs(hmin[0] - 90) < 1e-9 && Math.abs(hmax[0] - 90) < 1e-9)
  // a sliver: four almost coplanar points
  const [smin, smax] = elementAngles(4, Int32Array.from([0, 1, 2, 3]), 4, Float64Array.from([0, 0, 0, 1, 0, 0, 0, 1, 0, 1, 1, 0.01]))
  assert.ok(smin[0] < 5 && smax[0] > 170, `${smin[0]} ${smax[0]}`)
})

// deterministic pseudo-random coordinates
function rand(n: number, seed = 7): Float64Array {
  let s = seed
  return Float64Array.from({ length: n }, () => ((s = (s * 16807) % 2147483647) / 2147483647) * 10)
}

test('element angles, gates, node checks and percentiles match quality.py', { skip: PYTHON_SKIP }, () => {
  const coords = rand(40 * 3)
  const tets = Int32Array.from(rand(20 * 4, 11), (v) => Math.floor(v * 3.9) % 40)
  const hexes = Int32Array.from(rand(6 * 8, 13), (v) => Math.floor(v * 3.9) % 40)
  const wedges = Int32Array.from(rand(5 * 6, 17), (v) => Math.floor(v * 3.9) % 40)
  const ours = {
    tet: elementAngles(4, tets, 4, coords).map((a) => Array.from(a)),
    hex: elementAngles(5, hexes, 8, coords).map((a) => Array.from(a)),
    wedge: elementAngles(6, wedges, 6, coords).map((a) => Array.from(a)),
  }
  const theirs = python(`
import json, sys
import numpy as np
from mesh0_mesher.worker.quality import element_angles
d = json.load(sys.stdin)
c = np.array(d["coords"]).reshape(-1, 3)
out = {}
for k, t, w in (("tet", 4, 4), ("hex", 5, 8), ("wedge", 6, 6)):
    a, b = element_angles(t, np.array(d[k]).reshape(-1, w), c)
    out[k] = [[None if np.isnan(v) else v for v in a], [None if np.isnan(v) else v for v in b]]
print(json.dumps(out))`, { coords: Array.from(coords), tet: Array.from(tets), hex: Array.from(hexes), wedge: Array.from(wedges) }) as Record<string, (number | null)[][]>
  for (const k of ['tet', 'hex', 'wedge'] as const) {
    ours[k].forEach((arr, j) => arr.forEach((v, i) => {
      const t = theirs[k][j][i]
      if (t === null) assert.ok(Number.isNaN(v), `${k}[${j}][${i}] ${v}`)
      else assert.ok(Math.abs(v - t) < 1e-9, `${k}[${j}][${i}] ${v} vs ${t}`)
    }))
  }

  // gates on hand-made metric arrays that hit every rule and both angle families
  const arrays = {
    sicn: Float64Array.from([0.5, -0.1, 0.5, 0.5, 0.5, 0.5, 0.5, 0.5, 0.5, 0.5]),
    jacobian: Float64Array.from([0.9, 0.9, 0.01, 0.05, NaN, 0.9, 0.9, 0.9, 0.9, 0.9]),
    aspect: Float64Array.from([2, 2, 2, 2, 12, 40, 2, 2, 2, 2]),
    skewness: Float64Array.from([0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.95, 0.1, 0.1, 0.1]),
    min_angle: Float64Array.from([30, 30, 30, 30, 30, 30, 30, 4, 8, 30]),
    max_angle: Float64Array.from([100, 100, 100, 100, 100, 100, 100, 100, 100, 165]),
    shape_factor: Float64Array.from([0.5, 0.5, 0.5, 0.5, 0.5, 0.5, 0.5, 0.5, 0.5, 5e-5]),
  }
  const simplex = Uint8Array.from([1, 1, 1, 1, 1, 1, 1, 1, 0, 0])
  const g = evaluateGates(arrays, simplex)
  const nodes = nodeChecks(Float64Array.from([0, 0, 0, 1, 0, 0, 1, 0, 0, 2, 2, 2]), [Int32Array.from([0, 1, 2])], 10)
  const summary = gateSummary(g.status, [...g.rules, ...nodes])
  const sample = rand(1001, 5)
  const py = python(`
import json, sys
import numpy as np
from mesh0_mesher.worker.quality import evaluate_gates, gate_summary, node_checks
d = json.load(sys.stdin)
arrays = {k: np.array([np.nan if v is None else v for v in a], dtype=float) for k, a in d["arrays"].items()}
status, rules = evaluate_gates(arrays, np.array(d["simplex"], dtype=bool))
rules += node_checks(np.array(d["nodes"], dtype=float).reshape(-1, 3), [np.array([0, 1, 2])], 10.0)
s = np.array(d["sample"])
print(json.dumps({"status": status.tolist(), "summary": gate_summary(status, rules), "p": [float(np.percentile(s, 99.9)), float(np.percentile(s, 0.1))]}))`, {
    arrays: Object.fromEntries(Object.entries(arrays).map(([k, a]) => [k, Array.from(a, (v) => (Number.isNaN(v) ? null : v))])),
    simplex: Array.from(simplex), nodes: [0, 0, 0, 1, 0, 0, 1, 0, 0, 2, 2, 2], sample: Array.from(sample),
  }) as { status: number[]; summary: unknown; p: number[] }
  assert.deepEqual(Array.from(g.status), py.status)
  assert.deepEqual(summary, py.summary)
  assert.deepEqual(Array.from(g.status), [0, 2, 2, 1, 1, 1, 1, 1, 1, 1])
  assert.equal(summary.verdict, 'fail')
  assert.deepEqual(nodes.map((r) => r.count), [1, 1, 0]) // node 3 unused; nodes 1 and 2 coincide; no tie nodes
  assert.ok(Math.abs(percentile(sample, 99.9) - py.p[0]) < 1e-12 && Math.abs(percentile(sample, 0.1) - py.p[1]) < 1e-12)
  assert.deepEqual(Array.from(simplexMask([{ gmshType: 11, tags: [1, 2] }, { gmshType: 17, tags: [3] }])), [1, 1, 0])
})

test('meshes carry gates, a gate buffer, DOF and QUALITY_ element sets', async () => {
  const { gmsh } = await newGmsh()
  const s = withDefaults({ global_settings: { fineness: 0.4 } })
  s.global_settings.threads = 1
  const r = runMesh(gmsh, { filename: 'tiny_features.step', source: sample('tiny_features.step'), settings: s, mode: 'mesh', bodyNames: {}, meshName: 't' }, quiet) as Extract<MeshOutput, { mode: 'mesh' }>
  const { summary } = r
  assert.ok(summary.gates)
  assert.equal(summary.dof, 3 * summary.num_nodes)
  assert.deepEqual(summary.gates.rules.map((x) => x.id), ['inverted', 'sicn_fail', 'non_finite', 'jacobian_fail', 'jacobian_warn', 'aspect_warn', 'aspect_hard', 'min_angle_warn', 'max_angle_warn', 'shape_factor_warn', 'skewness_warn', 'free_nodes', 'duplicate_nodes', 'tie_nodes'])
  assert.equal(summary.gates.rules.find((x) => x.id === 'free_nodes')!.count, 0)
  assert.equal(summary.gates.rules.find((x) => x.id === 'duplicate_nodes')!.count, 0)
  for (const q of summary.quality) assert.ok(Number.isFinite(q.std) && q.tail != null, q.name)
  const { buffers, meta } = parseM0B<MeshMeta>(r.buffer)
  const gate = buffers.q_gate as Float32Array
  assert.equal(gate.length, meta.num_elements)
  assert.equal(gate.filter((v) => v === 0.5).length, summary.gates.warned_elements)
  const deck = r.inp.join('')
  // the tiny features force poorly shaped elements: they are listed in the deck
  assert.ok(summary.gates.warned_elements > 0)
  assert.ok(deck.includes('*ELSET, ELSET=QUALITY_WARN'))
  assert.equal(deck.includes('*ELSET, ELSET=QUALITY_FAIL'), summary.gates.failed_elements > 0)
})

test('histogram bins isolate the values they count, with open edge bins', async () => {
  const { binRange, inRange } = await import('../src/lib/gates.ts')
  const q = { range_min: 0, range_max: 1, counts: [0, 0, 0, 0] }
  assert.deepEqual(binRange(q, 0), [-Infinity, 0.25])
  assert.deepEqual(binRange(q, 1), [0.25, 0.5])
  assert.deepEqual(binRange(q, 3), [0.75, Infinity])
  assert.ok(inRange(-3, ...binRange(q, 0)) && inRange(0.25, ...binRange(q, 1)) && !inRange(0.5, ...binRange(q, 1)))
  assert.ok(inRange(1, ...binRange(q, 3)) && inRange(7, ...binRange(q, 3)))
})
