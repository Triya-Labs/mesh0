/** PR-06 (F-16, F-40, F-8, F-38, F-39, F-17) in the TypeScript engine, against mesh_shell.py / geometry_io.py /
 * geometry_worker.py / sizing.py: closure is checked on the input triangles (a leaky STL gets a "not closed" warning and
 * no volume), mass properties come from the closed triangle shell, the display shows the input triangles, curvature
 * sizing is off for mesh sources and the faces come from our own classification, so both engines get the same
 * topology and mass properties bit for bit. */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { test } from 'node:test'
import { runGeometry } from '../src/engine/geometry.ts'
import { initGmsh } from '../src/engine/geometryIo.ts'
import { buildShell, closureWarning, massProperties } from '../src/engine/meshShell.ts'
import { runMesh, type MeshOutput } from '../src/engine/mesh.ts'
import { applyGlobal } from '../src/engine/sizing.ts'
import { withDefaults } from '../src/engine/settings.ts'
import type { GeometryTopology } from '../src/lib/types.ts'
import { PYTHON_SKIP, ROOT, newGmsh, python, quiet, runPythonWorker } from './helpers.ts'

type Mesh = Extract<MeshOutput, { mode: 'mesh' }>
const D = join(ROOT, 'tests/corpus/D')
const D01 = join(D, 'D01_bar_format_parity.stl')
const D05_CLOSED = join(D, 'D05_stl_sphere_and_leaky.closed.stl')
const D05_LEAKY = join(D, 'D05_stl_sphere_and_leaky.leaky.stl')
const manifest = JSON.parse(readFileSync(join(ROOT, 'tests/corpus/manifest.json'), 'utf8')) as { geometries: { id: string; truth: any }[] }
const truth = (id: string) => manifest.geometries.find((g) => g.id === id)!.truth
const nameOf = (p: string) => p.split('/').pop()!
const bytes = (p: string) => new Uint8Array(readFileSync(p))

const CUBE = [0, 0, 0, 1, 0, 0, 1, 1, 0, 0, 1, 0, 0, 0, 1, 1, 0, 1, 1, 1, 1, 0, 1, 1]
const CUBE_TRIS = [0, 2, 1, 0, 3, 2, 4, 5, 6, 4, 6, 7, 0, 1, 5, 0, 5, 4, 1, 2, 6, 1, 6, 5, 2, 3, 7, 2, 7, 6, 3, 0, 4, 3, 4, 7]
const near = (a: number, b: number, tol: number) => Math.abs(a - b) <= tol

async function topology(path: string): Promise<{ topo: GeometryTopology; triangles: number }> {
  const { gmsh } = await newGmsh()
  const r = runGeometry(gmsh, { filename: nameOf(path), source: bytes(path), healing: withDefaults({}).healing }, quiet)
  return { topo: r.topology, triangles: r.triangles }
}

test('cube: closed, CAD-like topology, exact mass properties', () => {
  const sh = buildShell(CUBE, CUBE_TRIS)
  assert.ok(sh.closed)
  assert.equal(closureWarning(sh.stats), null)
  assert.deepEqual([sh.faces.length, sh.curves.length, sh.points.length], [6, 12, 8])
  const b = sh.bodies[0]
  assert.ok(near(b.volume, 1, 1e-12) && near(b.area, 6, 1e-12))
  b.centroid.forEach((c) => assert.ok(near(c, 0.5, 1e-12)))
  b.inertia.forEach((v, k) => assert.ok(near(v, k % 4 === 0 ? 1 / 6 : 0, 1e-12), `I[${k}] = ${v}`))
})

test('cube: reversed or mixed orientation still gives volume +1', () => {
  const flipped: number[] = []
  for (let k = 0; k < CUBE_TRIS.length; k += 3) flipped.push(CUBE_TRIS[k], CUBE_TRIS[k + 2], CUBE_TRIS[k + 1])
  for (const tris of [flipped, [...CUBE_TRIS.slice(0, 18), ...flipped.slice(18)]]) {
    const sh = buildShell(CUBE, tris)
    assert.ok(sh.closed && near(sh.bodies[0].volume, 1, 1e-12))
  }
})

test('cube with a missing triangle: not closed, no body, a clear warning', () => {
  const sh = buildShell(CUBE, CUBE_TRIS.slice(3))
  assert.ok(!sh.closed)
  assert.equal(sh.bodies.length, 0)
  assert.equal(sh.stats.free_edges, 3)
  assert.match(closureWarning(sh.stats) ?? '', /not closed \(3 free edges/)
})

test('a cube inside a cube is a cavity', () => {
  const outer = CUBE.map((c) => 10 * c)
  const inner = CUBE.map((c) => 4 + 2 * c)
  const sh = buildShell([...outer, ...inner], [...CUBE_TRIS, ...CUBE_TRIS.map((v) => v + 8)])
  assert.equal(sh.bodies.length, 1)
  assert.ok(near(sh.bodies[0].volume, 992, 1e-9))
  assert.ok(near(sh.bodies[0].inertia[0], (1000 * 200) / 12 - (8 * 8) / 12, 1e-6))
  assert.deepEqual(massProperties([]).inertia, [])
})

test('buildShell is bit-identical to mesh_shell.build_shell (cube, cavity, leaky)', { skip: PYTHON_SKIP }, () => {
  const cases = [
    { coords: CUBE, tris: CUBE_TRIS },
    { coords: [...CUBE.map((c) => 10 * c), ...CUBE.map((c) => 4 + 2 * c)], tris: [...CUBE_TRIS, ...CUBE_TRIS.map((v) => v + 8)] },
    { coords: CUBE, tris: CUBE_TRIS.slice(3) },
  ]
  const py = python(`
import json, sys
from mesh0_mesher.worker.mesh_shell import build_shell
out = []
for c in json.load(sys.stdin):
    s = build_shell([float(v) for v in c["coords"]], c["tris"])
    out.append({"points": s["points"], "curves": s["curves"], "faces": s["faces"], "bodies": s["bodies"], "stats": s["stats"]})
print(json.dumps(out))`, cases) as any[]
  cases.forEach((c, i) => {
    const s = buildShell(c.coords, c.tris)
    assert.deepEqual(JSON.parse(JSON.stringify({ points: s.points, curves: s.curves, faces: s.faces, bodies: s.bodies, stats: s.stats })), py[i])
  })
})

test('D05 leaky: "not closed" warning, no body, quick', async () => {
  const t0 = Date.now()
  const { topo, triangles } = await topology(D05_LEAKY)
  assert.ok(Date.now() - t0 < 20_000)
  assert.equal(topo.stats.bodies, 0)
  assert.equal(triangles, 19019)
  assert.ok(topo.warnings.some((w) => /not closed \(3 free edges/.test(w)), JSON.stringify(topo.warnings))
})

test('D05 closed: volume within 1 % of the sphere, exact for the triangles', async () => {
  const { topo, triangles } = await topology(D05_CLOSED)
  const t = truth('D05')
  assert.equal(topo.stats.bodies, 1)
  assert.equal(triangles, 19020)
  const b = topo.bodies[0]
  assert.ok(Math.abs(b.volume - t.volume) / t.volume < 0.01)
  assert.ok(near(b.volume, t.stl.closed.triangle_volume, 1e-9 * b.volume))
  assert.ok(near(b.area, t.stl.closed.triangle_area, 1e-9 * b.area))
})

test('D01 / D05: the topology report matches the Python worker exactly', { skip: PYTHON_SKIP }, async () => {
  for (const p of [D01, D05_CLOSED, D05_LEAKY]) {
    const { topo, triangles } = await topology(p)
    const py = runPythonWorker('geometry_worker', { source_path: p, filename: nameOf(p), healing: {} })
    const pt = JSON.parse(readFileSync(join(py.out, 'topology.json'), 'utf8')) as GeometryTopology
    assert.equal(py.result.triangles, triangles)
    assert.deepEqual(topo.stats, pt.stats)
    assert.deepEqual(topo.warnings, pt.warnings)
    assert.deepEqual(topo.bodies.map((b) => [b.volume, b.area, b.centroid, b.inertia, b.face_tags]), pt.bodies.map((b) => [b.volume, b.area, b.centroid, b.inertia, b.face_tags]))
    assert.deepEqual(topo.faces.map((f) => [f.tag, f.area, f.edge_tags]), pt.faces.map((f) => [f.tag, f.area, f.edge_tags]))
    assert.deepEqual(topo.edges.map((e) => [e.tag, e.length, e.vertex_tags]), pt.edges.map((e) => [e.tag, e.length, e.vertex_tags]))
  }
})

test('curvature sizing is off for mesh sources', async () => {
  const { gmsh } = await newGmsh()
  initGmsh(gmsh, 1)
  try {
    const gs = withDefaults({}).global_settings
    assert.ok(gs.capture_curvature)
    applyGlobal(gmsh, gs, 100, true)
    assert.ok(gmsh.option.getNumber('Mesh.MeshSizeFromCurvature').value > 0)
    applyGlobal(gmsh, gs, 100, true, undefined, 0, true)
    assert.equal(gmsh.option.getNumber('Mesh.MeshSizeFromCurvature').value, 0)
    assert.equal(gmsh.option.getNumber('Mesh.HighOrderOptimize').value, 0)
  } finally {
    gmsh.finalize()
  }
})

/** Delaunay 3D in both engines (the browser's mesher since PR-07): like with like. Native HXT (gmsh 4.15) and
 * gmsh-wasm HXT (5.0) fill the D05 sphere's interior 12 % apart from identical surface meshes; that gap is HXT's, not
 * the STL pipeline's (Delaunay: 1.6 %). */
test('D01 / D05 STL mesh quickly; element counts within 10 % of the Python worker', { skip: PYTHON_SKIP }, async () => {
  for (const p of [D01, D05_CLOSED]) {
    const settings = withDefaults({ global_settings: { threads: 1, algorithm_3d: 'delaunay' } })
    const { gmsh } = await newGmsh()
    const t0 = Date.now()
    const r = runMesh(gmsh, { filename: nameOf(p), source: bytes(p), settings, mode: 'mesh', bodyNames: {}, meshName: 'stl' }, quiet) as Mesh
    assert.ok(Date.now() - t0 < 60_000, `${nameOf(p)} took ${Date.now() - t0} ms`)
    const py = runPythonWorker('mesh_worker', { source_path: p, filename: nameOf(p), settings, mode: 'mesh' })
    const pn = (py.result.summary as Mesh['summary']).num_elements
    const n = r.summary.num_elements
    assert.ok(Math.abs(n - pn) / pn < 0.1, `${nameOf(p)}: ${n} vs ${pn}`)
  }
})

test('D05 leaky: the mesh job ends (surface mesh) instead of hanging', async () => {
  const { gmsh } = await newGmsh()
  const t0 = Date.now()
  let ended = false
  try {
    runMesh(gmsh, { filename: nameOf(D05_LEAKY), source: bytes(D05_LEAKY), settings: withDefaults({ global_settings: { threads: 1 } }), mode: 'mesh', bodyNames: {}, meshName: 'leaky' }, quiet)
    ended = true
  } catch {
    ended = true // a clean failure is fine
  }
  assert.ok(ended && Date.now() - t0 < 60_000)
})
