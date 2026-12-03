/** PR-08 (F-4) in the TypeScript engine, against geometry_io.py / geometry_worker.py: a sphere (A03) imports and meshes
 * with default healing because bodies whose pole edges healing would remove stay unhealed; the display tessellation
 * skips a face gmsh cannot mesh instead of failing the import. */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { test } from 'node:test'
import { runGeometry, tessellate, tessellationWarning } from '../src/engine/geometry.ts'
import { degenerateCurves, initGmsh, lostPoles } from '../src/engine/geometryIo.ts'
import { runMesh, type MeshOutput } from '../src/engine/mesh.ts'
import { withDefaults } from '../src/engine/settings.ts'
import type { GeometryTopology, HealingSettings } from '../src/lib/types.ts'
import { PYTHON_SKIP, ROOT, diff, newGmsh, python, quiet, runPythonWorker, tmp } from './helpers.ts'

type Mesh = Extract<MeshOutput, { mode: 'mesh' }>
const A03 = join(ROOT, 'tests/corpus/A/A03_sphere_r50.step')
const SPHERE_V = (4 / 3) * Math.PI * 50 ** 3
const SPHERE_I = (2 / 5) * SPHERE_V * 50 ** 2
const bytes = (p: string) => new Uint8Array(readFileSync(p))
const nameOf = (p: string) => p.split('/').pop()!

async function topology(path: string, healing: Partial<HealingSettings> = {}): Promise<GeometryTopology> {
  const { gmsh } = await newGmsh()
  return runGeometry(gmsh, { filename: nameOf(path), source: bytes(path), healing: withDefaults({ healing }).healing }, quiet).topology
}

/** Box, sphere, cone (apex = degenerated edge), box, written by native gmsh (BREP: the STEP writer prints to stdout). */
function multiBodyBrep(): string {
  const path = join(tmp('mesh0-pr08-'), 'multi.brep')
  python(`
import json, sys, gmsh
p = json.load(sys.stdin)
gmsh.initialize(); gmsh.option.setNumber("General.Terminal", 0)
o = gmsh.model.occ
o.addBox(30, 0, 0, 10, 10, 10); o.addSphere(0, 0, 0, 10); o.addCone(60, 0, 0, 0, 0, 10, 5, 0); o.addBox(80, 0, 0, 10, 10, 10)
o.synchronize(); gmsh.write(p); gmsh.finalize()
print("null")`, path)
  return path
}

test('A03 imports with default healing: pole edges kept, volume and inertia exact', async () => {
  const t = await topology(A03)
  assert.deepEqual([t.stats.bodies, t.stats.faces, t.stats.edges], [1, 1, 3])
  const b = t.bodies[0]
  const I = b.inertia ?? []
  assert.ok(Math.abs(b.volume - SPHERE_V) / SPHERE_V < 1e-6)
  for (const k of [0, 4, 8]) assert.ok(Math.abs(I[k] - SPHERE_I) / SPHERE_I < 1e-6)
  for (const k of [1, 2, 3, 5, 6, 7]) assert.ok(Math.abs(I[k]) < 1e-6 * SPHERE_I)
  assert.ok(t.warnings.some((w) => w.startsWith('Healing left body 1 unhealed')), JSON.stringify(t.warnings))
  assert.ok(!t.warnings.some((w) => w.includes('could not be tessellated')))
})

test('A03 meshes (linear and quadratic tets)', async () => {
  for (const order of [1, 2] as const) {
    const { gmsh } = await newGmsh()
    const s = withDefaults({ global_settings: { element_order: order, threads: 1 } })
    const r = runMesh(gmsh, { filename: nameOf(A03), source: bytes(A03), settings: s, mode: 'mesh', bodyNames: {}, meshName: 'a03' }, quiet) as Mesh
    assert.ok(r.inp.join('').includes(order === 2 ? 'C3D10' : 'C3D4'))
  }
})

test('A03 topology identical to the Python worker', { skip: PYTHON_SKIP }, async () => {
  for (const healing of [{}, { enabled: false }]) {
    const ours = await topology(A03, healing)
    const py = runPythonWorker('geometry_worker', { source_path: A03, filename: nameOf(A03), healing })
    const theirs = JSON.parse(readFileSync(join(py.out, 'topology.json'), 'utf8'))
    assert.equal(diff(ours, theirs, 1e-7), null, JSON.stringify(healing))
  }
})

test('healing skips only the bodies with pole edges; same as the Python worker', { skip: PYTHON_SKIP }, async () => {
  const path = multiBodyBrep()
  const ours = await topology(path)
  assert.deepEqual([ours.stats.bodies, ours.stats.faces, ours.stats.edges, ours.stats.vertices], [4, 15, 30, 20])
  assert.ok(ours.warnings.some((w) => w.startsWith('Healing left bodies 2, 3 unhealed')))
  const py = runPythonWorker('geometry_worker', { source_path: path, filename: 'multi.brep', healing: {} })
  const theirs = JSON.parse(readFileSync(join(py.out, 'topology.json'), 'utf8'))
  assert.equal(diff(ours, theirs, 1e-7), null)
})

test('lostPoles finds the bodies healing stripped', async () => {
  const { gmsh } = await newGmsh()
  initGmsh(gmsh, 1)
  try {
    gmsh.model.add('t')
    const o = gmsh.model.occ
    o.addSphere(0, 0, 0, 10)
    o.addBox(30, 0, 0, 10, 10, 10)
    o.synchronize()
    const before = degenerateCurves(gmsh, 3)
    assert.deepEqual([...before], [[1, 2]])
    assert.deepEqual(lostPoles(gmsh, 3, before), [])
    o.healShapes([], 1e-8, true, true, true, false, false)
    o.synchronize()
    assert.deepEqual(lostPoles(gmsh, 3, before), [1])
    assert.deepEqual(lostPoles(gmsh, 3, new Map()), [])
  } finally {
    gmsh.finalize()
  }
})

/** Two spheres stripped of their pole edges next to a box: gmsh cannot mesh either sphere face. */
const STRIPPED = `
o = gmsh.model.occ
o.addSphere(0, 0, 0, 10); o.addBox(30, 0, 0, 10, 10, 10); o.addSphere(60, 0, 0, 5); o.synchronize()
o.healShapes([], 1e-8, True, True, True, False, False); o.synchronize()`

test('the display tessellation skips faces it cannot mesh, like the Python worker', { skip: PYTHON_SKIP }, async () => {
  const { gmsh } = await newGmsh()
  initGmsh(gmsh, 1)
  let ours: { faces: number[]; triangles: number; warnings: string[]; onlyVisible: number }
  try {
    gmsh.model.add('t')
    const o = gmsh.model.occ
    o.addSphere(0, 0, 0, 10); o.addBox(30, 0, 0, 10, 10, 10); o.addSphere(60, 0, 0, 5); o.synchronize()
    o.healShapes([], 1e-8, true, true, true, false, false); o.synchronize()
    const warnings: string[] = []
    const { meta } = tessellate(gmsh, 80, warnings)
    ours = { faces: (meta.faces as { tag: number }[]).map((f) => f.tag), triangles: meta.triangles as number, warnings, onlyVisible: gmsh.option.getNumber('Mesh.MeshOnlyVisible').value }
  } finally {
    gmsh.finalize()
  }
  assert.deepEqual(ours.faces, [2, 3, 4, 5, 6, 7])
  assert.deepEqual(ours.warnings, [tessellationWarning([1, 8], ['Impossible to mesh periodic surface 1'])])
  assert.equal(ours.onlyVisible, 0)
  const theirs = python(`
import json, sys, gmsh
from mesh0_mesher.worker import ipc, geometry_worker as gw
from mesh0_mesher.worker.geometry_io import init_gmsh
ipc.log = lambda *a, **k: None
init_gmsh(threads=1); gmsh.model.add("t")
${STRIPPED}
w = []
_, meta = gw.tessellate(80.0, w)
print(json.dumps({"faces": [f["tag"] for f in meta["faces"]], "triangles": meta["triangles"], "warnings": w,
                  "onlyVisible": gmsh.option.getNumber("Mesh.MeshOnlyVisible")}))`, null)
  assert.deepEqual(ours, theirs)
})

test('tessellation warning wording', () => {
  assert.equal(tessellationWarning([4], []), 'Face 4 could not be tessellated for display and is not drawn. Meshing it will probably fail too.')
  assert.equal(tessellationWarning([1, 8], ['boom']), 'Faces 1, 8 could not be tessellated for display and are not drawn (gmsh: boom). Meshing them will probably fail too.')
})
