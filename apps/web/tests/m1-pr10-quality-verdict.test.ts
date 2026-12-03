/** PR-10 (F-1, N-1, C-4, N-2, C-6, C-7, F-37 threshold) in the TypeScript engine, against worker/quality.py and
 * mesh_worker.py: SICN floor and NaN rule, layer-aware edge ratio, relative WARN threshold, tie nodes as info. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { runGeometry } from '../src/engine/geometry.ts'
import { runMesh, type MeshOutput } from '../src/engine/mesh.ts'
import { coincidentGroups, evaluateGates, gateMasks, gateSummary, nodeChecks, LAYER_ASPECT_WARN, SICN_FAIL, WARN_FRACTION } from '../src/engine/quality.ts'
import { fingerprintOf } from '../src/engine/remap.ts'
import { withDefaults } from '../src/engine/settings.ts'
import type { BodyGroup, GateRule, GeometryTopology } from '../src/lib/types.ts'
import { PYTHON_SKIP, newGmsh, python, quiet, sample } from './helpers.ts'

type Mesh = Extract<MeshOutput, { mode: 'mesh' }>
const rules = (rows: GateRule[]) => Object.fromEntries(rows.map((r) => [r.id, r.count]))

/** Deterministic pseudo-random numbers (same sequence on every run). */
function rng(seed: number): () => number {
  let s = seed >>> 0
  return () => ((s = (s * 1664525 + 1013904223) >>> 0) / 2 ** 32)
}

test('approved thresholds', () => {
  assert.equal(SICN_FAIL, 0.01)
  assert.equal(LAYER_ASPECT_WARN, 100)
  assert.equal(WARN_FRACTION, 0.0005)
})

test('gates, node checks and verdict match the Python twin (masks, NaN, layers, ties, threshold)', { skip: PYTHON_SKIP }, () => {
  const r = rng(10)
  // blocks: 300 linear tets, 40 hexes, 60 wedges, 20 triangles
  const blocks = [{ gmshType: 4, tags: Array.from({ length: 300 }, (_, i) => i) }, { gmshType: 5, tags: Array.from({ length: 40 }, (_, i) => i) },
    { gmshType: 6, tags: Array.from({ length: 60 }, (_, i) => i) }, { gmshType: 2, tags: Array.from({ length: 20 }, (_, i) => i) }]
  const n = 420
  const pick = (vals: number[], p: number, base: () => number) => Float64Array.from({ length: n }, () => (r() < p ? vals[Math.floor(r() * vals.length)] : base()))
  const arrays = {
    sicn: pick([NaN, -0.2, 0, 3.3e-7, 0.01, 0.0137], 0.08, () => 0.05 + r()),
    jacobian: pick([NaN, 0.01, 0.025, 0.05, 0.1], 0.08, () => 0.1 + r()),
    aspect: pick([10, 12, 30, 44.6, 99, 100, 150, Infinity], 0.15, () => 1 + 5 * r()),
    skewness: pick([NaN, 0.95], 0.05, () => 0.8 * r()),
    min_angle: pick([NaN, 4, 8], 0.05, () => 20 + 40 * r()),
    max_angle: pick([NaN, 165, 175], 0.05, () => 90 + 50 * r()),
    shape_factor: pick([NaN, 5e-5], 0.05, () => 0.2 + r()),
  }
  // nodes: a few coincident groups, one across a hash-cell boundary, some on a tie
  const coords: number[] = []
  for (let i = 0; i < 200; i++) coords.push(100 * r(), 100 * r(), 100 * r())
  coords.push(...coords.slice(0, 3), ...coords.slice(3, 6), ...coords.slice(3, 6), 50 - 1e-12, 0, 0, 50 + 1e-12, 0, 0)
  const tie = [0, 200, 3, 201]
  const conn = Int32Array.from({ length: coords.length / 3 - 5 }, (_, i) => i)
  for (const order of [1, 2]) {
    const g = evaluateGates(arrays, gateMasks(blocks, order))
    const nodes = nodeChecks(Float64Array.from(coords), [conn], 170, tie)
    const summary = gateSummary(g.status, [...g.rules, ...nodes])
    const py = python(`
import json, sys
import numpy as np
from mesh0_mesher.worker.quality import evaluate_gates, gate_masks, gate_summary, node_checks
d = json.load(sys.stdin)
arrays = {k: np.array([np.nan if v is None else (np.inf if v == "inf" else v) for v in a], dtype=float) for k, a in d["arrays"].items()}
blocks = [{"gmsh_type": b["gmshType"], "tags": np.array(b["tags"])} for b in d["blocks"]]
status, rules = evaluate_gates(arrays, **gate_masks(blocks, d["order"]))
rules += node_checks(np.array(d["coords"], dtype=float).reshape(-1, 3), [np.array(d["conn"])], 170.0, np.array(d["tie"]))
print(json.dumps({"status": status.tolist(), "summary": gate_summary(status, rules)}))`, {
      arrays: Object.fromEntries(Object.entries(arrays).map(([k, a]) => [k, Array.from(a, (v) => (Number.isNaN(v) ? null : v === Infinity ? 'inf' : v))])),
      blocks, order, coords, conn: Array.from(conn), tie,
    }) as { status: number[]; summary: unknown }
    assert.deepEqual(Array.from(g.status), py.status, `order ${order}`)
    assert.deepEqual(summary, py.summary, `order ${order}`)
    const rc = rules(summary.rules)
    assert.ok(rc.sicn_fail > 0 && rc.non_finite > 0 && rc.inverted > 0, JSON.stringify(rc))
    assert.equal(summary.verdict, 'fail')
    // groups {0,200} and {3,201,202}: the first is all on the tie; the second has 202 off it; the cell-boundary pair is a duplicate
    assert.equal(rc.tie_nodes, 1)
    assert.equal(rc.duplicate_nodes, 3)
    assert.equal(rc.free_nodes, 5)
  }
})

test('coincident groups chain and cross hash-cell boundaries', () => {
  const g = coincidentGroups(Float64Array.from([0.5 - 1e-9, 0, 0, 0.5 + 1e-9, 0, 0, 3, 3, 3, 3, 3, 3 + 0.9e-6, 3, 3, 3 + 1.8e-6, 9, 9, 9]), 1e-6)
  assert.deepEqual(Array.from(g), [0, 0, 2, 2, 2, 5])
})

test('relative WARN threshold: 5 of 10,000 warned pass, 6 warn; FAIL stays absolute', () => {
  const n = 10_000
  const simplex = new Uint8Array(n).fill(1)
  const base = () => ({ sicn: new Float64Array(n).fill(0.5), skewness: new Float64Array(n).fill(0.1) })
  for (const [warned, verdict] of [[0, 'pass'], [5, 'pass'], [6, 'warn']] as const) {
    const a = base()
    a.skewness.fill(0.95, 0, warned)
    const g = evaluateGates(a, simplex)
    const s = gateSummary(g.status, g.rules)
    assert.equal(s.verdict, verdict)
    assert.equal(s.warnings_below_threshold, verdict === 'pass' && warned > 0)
    assert.equal(rules(s.rules).skewness_warn, warned)
  }
  const a = base()
  a.sicn[7] = -0.1
  const g = evaluateGates(a, simplex)
  assert.equal(gateSummary(g.status, g.rules).verdict, 'fail')
})

test('housing with the lid in its own group: tie nodes are info, the verdict is not FAIL (F-1)', async () => {
  const src = sample('housing.step')
  const { gmsh: g0 } = await newGmsh()
  const topo: GeometryTopology = runGeometry(g0, { filename: 'housing.step', source: src, healing: withDefaults({}).healing }, quiet).topology
  const lid = [...topo.bodies].filter((b) => b.volume > 10000).sort((a, b) => b.centroid[2] - a.centroid[2])[0].tag
  const ref = (t: number) => ({ dim: 3 as const, tag: t, fingerprint: fingerprintOf(topo, 3, t) })
  const groups: BodyGroup[] = [
    { id: 'grp_lid', name: 'Lid', bodies: [ref(lid)], scale: topo.scale_applied ?? 1, outdated: false, unresolved: [] },
    { id: 'grp_base', name: 'Base', bodies: topo.bodies.filter((b) => b.tag !== lid).map((b) => ref(b.tag)), scale: topo.scale_applied ?? 1, outdated: false, unresolved: [] },
  ]
  const s = withDefaults({ healing: { body_groups: groups }, global_settings: { threads: 1 } })
  const { gmsh } = await newGmsh()
  const r = runMesh(gmsh, { filename: 'housing.step', source: src, settings: s, mode: 'mesh', bodyNames: {}, meshName: 'housing' }, quiet) as Mesh
  const gates = r.summary.gates!
  const rc = rules(gates.rules)
  assert.ok(r.inp.join('').includes('*TIE,'))
  assert.equal(rc.duplicate_nodes, 0, JSON.stringify(rc))
  assert.ok(rc.tie_nodes > 0, JSON.stringify(rc))
  assert.equal(gates.rules.find((x) => x.id === 'tie_nodes')!.level, 'info')
  assert.notEqual(gates.verdict, 'fail')
})
