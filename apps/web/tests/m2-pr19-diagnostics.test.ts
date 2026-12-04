/** PR-19 (F-29, C-8, D05, M1-N3): the self-intersection finder names the failing faces in the browser engine too
 * (Delaunay's PLC error names none), controls on suppressed bodies say so instead of "no longer exist", and a leaky
 * STL refuses solid meshing. Twin: services/mesher/tests/test_m2_pr19_diagnostics.py. */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { test } from 'node:test'
import { diagnose } from '../src/engine/diagnostics.ts'
import { runGeometry } from '../src/engine/geometry.ts'
import { MAX_PAIRS, intersectingPairs, logLines } from '../src/engine/intersect.ts'
import { NoVolumeError, dropSuppressed, noVolumeMessage, runMesh } from '../src/engine/mesh.ts'
import { withDefaults, type MeshSettingsInput } from '../src/engine/settings.ts'
import type { JobLogLine, MeshSettings } from '../src/lib/types.ts'
import { PYTHON_SKIP, ROOT, newGmsh, python, quiet } from './helpers.ts'

const CORPUS = join(ROOT, 'tests/corpus')
const corpus = (p: string) => new Uint8Array(readFileSync(join(CORPUS, p)))

// ---- finder ---------------------------------------------------------------------------------------------------------
const tris = (...ts: number[][][]) => ({ xyz: Float64Array.from(ts.flat(2)), nodes: Float64Array.from(ts.flatMap((_, i) => [3 * i, 3 * i + 1, 3 * i + 2])), n: ts.length })
const BASE = [[0, 0, 0], [2, 0, 0], [0, 2, 0]]

test('crossing triangles are found with the crossing point', () => {
  const t = tris(BASE, [[0.5, 0.5, -1], [0.5, 0.5, 1], [1.5, 0.2, 0.5]])
  const r = intersectingPairs(t.xyz, t.nodes, t.n)
  assert.equal(r.length, 1)
  assert.deepEqual(r[0].slice(0, 2), [0, 1])
  assert.ok(Math.abs(r[0][2][2]) < 1e-12)
})

test('touching, coplanar, separate and node-sharing triangles are not reported', () => {
  for (const other of [[[0, 0, 0], [2, 0, 0], [0, -2, 0]], [[0.2, 0.2, 0], [1, 0.2, 0], [0.2, 1, 0]], [[0.5, 0.5, 0], [0.5, 0.5, 1], [1, 0.5, 1]], [[0, 0, 1], [2, 0, 1], [0, 2, 1]]]) {
    const t = tris(BASE, other)
    assert.deepEqual(intersectingPairs(t.xyz, t.nodes, t.n), [], JSON.stringify(other))
  }
  const t = tris(BASE, [[0, 0, 0], [0.5, 0.5, -1], [0.5, 0.5, 1]])
  t.nodes[3] = t.nodes[0] // shares node 0: neighbours
  assert.deepEqual(intersectingPairs(t.xyz, t.nodes, t.n), [])
  t.nodes[3] = 99
  assert.equal(intersectingPairs(t.xyz, t.nodes, t.n).length, 1)
})

test('the finder stops at the limit', () => {
  const rows: number[][][] = []
  for (let k = 0; k < 80; k++) {
    const x = 3 * k
    rows.push([[x, 0, 0], [x + 2, 0, 0], [x, 2, 0]], [[x + 0.5, 0.5, -1], [x + 0.5, 0.5, 1], [x + 1.5, 0.2, 0.5]])
  }
  const t = tris(...rows)
  assert.equal(intersectingPairs(t.xyz, t.nodes, t.n).length, MAX_PAIRS)
})

/** A deterministic soup of small triangles, many of them crossing. */
function soup(n: number): number[][][] {
  let s = 12345
  const rnd = () => ((s = (s * 1103515245 + 12345) % 2147483648) / 2147483648)
  const out: number[][][] = []
  for (let i = 0; i < n; i++) {
    const c = [rnd() * 10, rnd() * 10, rnd() * 10]
    out.push([0, 1, 2].map(() => c.map((v) => v + (rnd() - 0.5) * 1.5)))
  }
  return out
}

test('Python and TypeScript find the same pairs in the same order', { skip: PYTHON_SKIP }, () => {
  for (const n of [300, 1500]) {
    const ts = soup(n)
    const t = tris(...ts)
    const ours = intersectingPairs(t.xyz, t.nodes, t.n)
    const theirs = python(`
import json, sys
import numpy as np
from mesh0_mesher.worker.intersect import intersecting_pairs
t = np.asarray(json.load(sys.stdin), dtype=float)
print(json.dumps(intersecting_pairs(t, np.arange(3 * len(t)).reshape(-1, 3))))`, ts) as [number, number, number[]][]
    assert.ok(ours.length > 10 && ours.length <= MAX_PAIRS)
    assert.deepEqual(ours.map((p) => p.slice(0, 2)), theirs.map((p) => p.slice(0, 2)))
    ours.forEach((p, k) => p[2].forEach((v, c) => assert.ok(Math.abs(v - theirs[k][2][c]) < 1e-9)))
  }
})

test('the log line is parsed into failing faces, identically in both engines', { skip: PYTHON_SKIP }, () => {
  const lines = logLines([{ faces: [1, 9], pairs: 3, point: [6.25, 8.808321, 1e-12] }, { faces: [1, 8], pairs: 2, point: [6.8, 6.25, 0] }])
  assert.equal(lines[0], 'Self-intersection: surface 1 and surface 9 at (6.25, 8.80832, 1e-12)')
  const cases = [
    { error: 'Volume meshing failed: PLC Error:  A segment and a facet intersect at point', log: lines.map((text) => ({ level: 'warning' as const, text })) },
    { error: 'Volume meshing failed: x', log: [{ level: 'info' as const, text: logLines([])[0] }] },
    { error: noVolumeMessage({ format: '.stl', mesh_shell: { stats: { free_edges: 3, nonmanifold_edges: 0 } } as never }), log: [] },
  ]
  const ours = cases.map((c) => diagnose(c.error, c.log))
  assert.equal(ours[0].category, 'intersection')
  assert.deepEqual(ours[0].entities, [{ dim: 2, tag: 1 }, { dim: 2, tag: 9 }, { dim: 2, tag: 8 }])
  assert.deepEqual(ours[0].point, [6.25, 8.80832, 1e-12])
  assert.deepEqual(ours[1].entities, [])
  assert.equal(ours[2].category, 'empty_volume')
  const theirs = python('import json, sys\nfrom mesh0_mesher.worker.diagnostics import diagnose\n'
    + 'print(json.dumps([diagnose(c["error"], [(l["level"], l["text"]) for l in c["log"]]) for c in json.load(sys.stdin)]))', cases)
  assert.deepEqual(ours, theirs)
})

// ---- F01 in the browser engine (Delaunay) -----------------------------------------------------------------------------
test('F01 with Delaunay names the bottom face and a side face piercing it', async () => {
  const log: Pick<JobLogLine, 'level' | 'text'>[] = []
  const emit = { progress() {}, log: (text: string, level: JobLogLine['level'] = 'info') => { log.push({ level, text }) } }
  const s = withDefaults({ global_settings: { deterministic: true } }) as MeshSettings
  const { gmsh } = await newGmsh()
  let error = ''
  assert.throws(() => runMesh(gmsh, { filename: 'F01.step', source: corpus('F/F01_self_intersecting.step'), settings: s, mode: 'mesh', bodyNames: {}, meshName: 't' }, emit), (e: Error) => { error = e.message; return true })
  assert.ok(log.some((l) => l.text.startsWith('Self-intersection: surface')), JSON.stringify(log.slice(-8)))
  const d = diagnose(error, log)
  assert.equal(d.category, 'intersection')
  const g = await newGmsh()
  const topo = runGeometry(g.gmsh, { filename: 'F01.step', source: corpus('F/F01_self_intersecting.step'), healing: withDefaults().healing }, quiet).topology
  const faces = d.entities.filter((e) => e.dim === 2).map((e) => topo.faces.find((f) => f.tag === e.tag)!)
  assert.ok(faces.some((f) => Math.abs(f.bbox[2]) < 1e-6 && Math.abs(f.bbox[5]) < 1e-6), 'the bottom face is named')
  assert.ok(faces.some((f) => f.bbox[2] < -1e-6), 'a side face piercing the bottom is named')
  assert.ok(d.point && Math.abs(d.point[2]) < 1e-6)
})

// ---- D05: leaky STL refuses solid meshing ----------------------------------------------------------------------------
const LEAKY = 'D/D05_stl_sphere_and_leaky.leaky.stl'

test('a leaky STL refuses solid meshing and still meshes as a surface', async () => {
  const { gmsh } = await newGmsh()
  const input = { filename: 'leaky.stl', source: corpus(LEAKY), mode: 'mesh' as const, bodyNames: {}, meshName: 't' }
  assert.throws(() => runMesh(gmsh, { ...input, settings: withDefaults({}) as MeshSettings }, quiet), (e: Error) => {
    assert.ok(e instanceof NoVolumeError)
    assert.equal(e.message, 'The STL surface is not closed (3 open edges), so it has no volume to fill with solid elements. Close the holes in the source, or mesh it as a surface.')
    return true
  })
  const g = await newGmsh()
  const r = runMesh(g.gmsh, { ...input, settings: withDefaults({ global_settings: { element_type: 'surface_tri' } }) as MeshSettings }, quiet)
  assert.equal(r.mode, 'mesh')
})

test('a CAD surface model keeps the warned surface fallback', async () => {
  const { gmsh } = await newGmsh()
  const r = runMesh(gmsh, { filename: 'D04.step', source: corpus('D/D04_open_shell_box.step'), settings: withDefaults({}) as MeshSettings, mode: 'mesh', bodyNames: {}, meshName: 't' }, quiet)
  assert.ok(r.mode === 'mesh' && r.summary.warnings.some((w) => w.includes('No solid body available')))
})

test('noVolumeMessage matches the Python twin', { skip: PYTHON_SKIP }, () => {
  const cases = [{ free_edges: 1, nonmanifold_edges: 0 }, { free_edges: 0, nonmanifold_edges: 4 }, { free_edges: 0, nonmanifold_edges: 0 }, { free_edges: 1234, nonmanifold_edges: 2 }]
  const ours = cases.map((st) => noVolumeMessage({ format: '.obj', mesh_shell: { stats: st } as never }))
  const theirs = python('import json, sys\nfrom mesh0_mesher.worker.mesh_worker import no_volume_message\n'
    + 'print(json.dumps([no_volume_message({"format": ".obj", "mesh_shell": {"stats": s}}) for s in json.load(sys.stdin)]))', cases)
  assert.deepEqual(ours, theirs)
  assert.ok(ours[3].includes('(1,234 open edges)'))
})

// ---- C-8: controls on suppressed bodies ------------------------------------------------------------------------------
const SUPPRESSED_CASE = {
  sizing_controls: [{ id: 'a', name: 'B top', kind: 'face', entities: [{ dim: 2, tag: 7 }] }, { id: 'b', name: 'Mixed', kind: 'face', entities: [{ dim: 2, tag: 7 }, { dim: 2, tag: 3 }] }, { id: 'c', name: 'Kept', kind: 'face', entities: [{ dim: 2, tag: 3 }] }],
  inflation_controls: [{ id: 'i', name: 'B wall layers', entities: [{ dim: 2, tag: 8 }] }],
  named_selections: [{ id: 'n', name: 'B_SET', entities: [{ dim: 2, tag: 8 }] }, { id: 'm', name: 'KEEP', entities: [{ dim: 2, tag: 3 }, { dim: 3, tag: 2 }] }],
} as MeshSettingsInput

test('dropSuppressed classifies and strips like the Python twin', { skip: PYTHON_SKIP }, () => {
  const w: string[] = []
  const r = dropSuppressed(withDefaults(SUPPRESSED_CASE) as MeshSettings, new Set(['2:7', '2:8', '3:2']), w)
  const ours = {
    warnings: w, sizing: r.sizing_controls.map((c) => [c.enabled, c.entities.map((e) => e.tag)]), inflation: r.inflation_controls.map((c) => [c.enabled, c.entities.map((e) => e.tag)]),
    selections: r.named_selections.map((c) => [c.name, c.entities.map((e) => e.tag)]),
  }
  const theirs = python(`
import json, sys
from mesh0_mesher.models import MeshSettings
from mesh0_mesher.worker.mesh_worker import drop_suppressed
w = []
r = drop_suppressed(MeshSettings.model_validate(json.load(sys.stdin)), {(2, 7), (2, 8), (3, 2)}, w)
print(json.dumps({"warnings": w, "sizing": [[c.enabled, [e.tag for e in c.entities]] for c in r.sizing_controls],
  "inflation": [[c.enabled, [e.tag for e in c.entities]] for c in r.inflation_controls],
  "selections": [[c.name, [e.tag for e in c.entities]] for c in r.named_selections]}))`, SUPPRESSED_CASE)
  assert.deepEqual(ours, theirs)
  assert.deepEqual(w.slice(0, 2), ["Sizing 'B top' applies to a suppressed body; it is skipped.", "Sizing 'Mixed' partly applies to a suppressed body: 1 entity skipped."])
})

test('E02 canonical settings: controls on suppressed body B say so, none is reported stale', { skip: PYTHON_SKIP }, async () => {
  // the corpus settings resolved on v1 by the exact OpenCASCADE locator (the same helper the Python twin uses)
  const raw = python('import json, sys\nsys.path.insert(0, "tests")\nfrom test_m2_pr19_diagnostics import _e02_settings\nprint(json.dumps(_e02_settings()))', null) as MeshSettingsInput
  const s = withDefaults(raw) as MeshSettings
  s.global_settings = { ...s.global_settings, element_order: 1, fineness: 0.2 }
  const { gmsh } = await newGmsh()
  const r = runMesh(gmsh, { filename: 'E02.step', source: corpus('E/E02_assembly_reordered.v1.step'), settings: s, mode: 'mesh', bodyNames: {}, meshName: 't' }, quiet)
  assert.equal(r.mode, 'mesh')
  if (r.mode !== 'mesh') return
  assert.ok(r.summary.warnings.includes("Sizing 'B top' applies to a suppressed body; it is skipped."), r.summary.warnings.join(' | '))
  assert.ok(r.summary.warnings.includes("Inflation 'B wall layers' applies to a suppressed body; it is skipped."))
  assert.deepEqual(r.summary.warnings.filter((w) => w.includes('no longer exist') || w.includes('no valid')), [])
})
