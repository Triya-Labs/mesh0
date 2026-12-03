/** Geometry job: the TypeScript engine on gmsh-wasm against the Python worker on native gmsh. */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { test } from 'node:test'
import { runGeometry } from '../src/engine/geometry.ts'
import { withDefaults } from '../src/engine/settings.ts'
import { parseM0B } from '../src/lib/m0b.ts'
import { PYTHON_SKIP, SAMPLES, diff, maxOf, newGmsh, quiet, runPythonWorker, sample } from './helpers.ts'

const CASES: [string, number][] = [['bracket', 1], ['housing', 4], ['tiny_features', 1], ['flange', 1]]

for (const [name, bodies] of CASES) {
  test(`${name}: topology report and tessellation`, async () => {
    const { gmsh } = await newGmsh()
    const r = runGeometry(gmsh, { filename: `${name}.step`, source: sample(`${name}.step`), healing: withDefaults().healing }, quiet)
    const topo = r.topology
    assert.equal(topo.stats.bodies, bodies)
    assert.ok((topo.stats.faces as number) > 5 && topo.diagonal > 0)
    const tess = parseM0B<{ faces: unknown[]; triangles: number }>(r.tessellation)
    const b = tess.buffers
    assert.equal(b.positions.length, b.faceId.length * 3)
    assert.equal(b.positions.length, b.normals.length)
    assert.ok(maxOf(b.indices) < b.positions.length / 3)
    assert.equal(tess.meta.faces.length, topo.stats.faces)
    assert.equal(tess.meta.triangles, b.indices.length / 3)
    if (name === 'tiny_features') {
      const kinds = new Set(topo.small_features.map((f) => f.kind))
      assert.ok(kinds.has('short_edge') && kinds.has('sliver_face'))
    }
  })

  test(`${name}: topology identical to the Python worker`, { skip: PYTHON_SKIP }, async () => {
    const { gmsh } = await newGmsh()
    const ours = runGeometry(gmsh, { filename: `${name}.step`, source: sample(`${name}.step`), healing: withDefaults().healing }, quiet).topology
    const py = runPythonWorker('geometry_worker', { source_path: join(SAMPLES, `${name}.step`), filename: `${name}.step`, healing: {} })
    const theirs = JSON.parse(readFileSync(join(py.out, 'topology.json'), 'utf8'))
    // every value derived from the B-rep (tags, types, areas, volumes, bboxes, adjacency, small features, suggested
    // sizes, units) must match; only floating-point noise from a different OCC build is tolerated
    assert.equal(diff(ours, theirs, 1e-7), null)
  })
}

test('STL input is classified into faces and closed into a volume', async () => {
  const { gmsh } = await newGmsh()
  // make an STL with gmsh itself
  gmsh.initialize()
  gmsh.option.setNumber('General.Terminal', 0)
  gmsh.FS.writeFile('/b.step', sample('bracket.step'))
  gmsh.model.occ.importShapes('/b.step')
  gmsh.model.occ.synchronize()
  gmsh.option.setNumber('Mesh.MeshSizeMax', 4)
  gmsh.model.mesh.generate(2)
  gmsh.option.setNumber('Mesh.Binary', 1)
  gmsh.write('/b.stl')
  const stl = gmsh.FS.readFile('/b.stl') as Uint8Array
  gmsh.finalize()
  const r = runGeometry(gmsh, { filename: 'bracket.stl', source: stl, healing: withDefaults().healing }, quiet)
  assert.equal(r.topology.stats.bodies, 1)
  assert.equal(r.topology.stats.source_kind, 'mesh')
  assert.ok((r.topology.stats.faces as number) >= 14)
  // STL has no unit: the only warning says how its numbers were read
  assert.deepEqual(r.topology.warnings, ['STL files carry no length unit; numbers were read as millimetres.'])
})

test('unsupported formats are rejected with the service message', async () => {
  const { gmsh } = await newGmsh()
  assert.throws(() => runGeometry(gmsh, { filename: 'part.dwg', source: new Uint8Array(4), healing: withDefaults().healing }, quiet), /Unsupported geometry format '\.dwg'/)
})
