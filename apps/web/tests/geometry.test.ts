/** Geometry job: the TypeScript engine on gmsh-wasm against the Python worker on native gmsh. */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { test } from 'node:test'
import { runGeometry, writeSource } from '../src/engine/geometry.ts'
import { initGmsh, loadGeometry } from '../src/engine/geometryIo.ts'
import { bbox, entities } from '../src/engine/gmsh.ts'
import { runMeasure } from '../src/engine/measure.ts'
import type { EntityRef } from '../src/lib/types.ts'
import { withDefaults } from '../src/engine/settings.ts'
import { parseM0B } from '../src/lib/m0b.ts'
import { PYTHON_SKIP, SAMPLES, diff, maxOf, newGmsh, quiet, runPythonWorker, sample } from './helpers.ts'

const CASES: [string, number][] = [['bracket', 1], ['housing', 4], ['tiny_features', 1], ['flange', 1], ['interference', 5]]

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

test('interference: overlaps, contacts and gaps between bodies', async () => {
  const { gmsh } = await newGmsh()
  const topo = runGeometry(gmsh, { filename: 'interference.step', source: sample('interference.step'), healing: withDefaults().healing }, quiet).topology
  const vol = new Map(topo.bodies.map((b) => [b.tag, Math.round(b.volume)]))
  assert.deepEqual(topo.interfaces.map((i) => i.kind), ['overlap', 'contact'])
  const [overlap, contact] = topo.interfaces
  assert.ok(Math.abs(overlap.volume - 6000) < 1e-6 * 6000)
  assert.deepEqual([vol.get(overlap.body_a), vol.get(overlap.body_b)], [18000, 18000])
  assert.equal(overlap.overlap_bodies.length, 1)
  assert.equal(vol.get(overlap.overlap_bodies[0]), 6000)
  assert.ok(Math.abs(contact.area - 750) < 1e-6)
  assert.deepEqual([vol.get(contact.body_a), vol.get(contact.body_b)].sort(), [18000, 7500].sort())
  assert.equal(topo.gaps.length, 1)
  assert.ok(Math.abs(topo.gaps[0].distance - 0.05) < 1e-9)
  assert.equal(topo.stats.overlaps, 1)
  // a tighter gap tolerance drops the gap
  const { gmsh: g2 } = await newGmsh()
  const tight = runGeometry(g2, { filename: 'interference.step', source: sample('interference.step'), healing: { ...withDefaults().healing, gap_tolerance: 0.01 } }, quiet).topology
  assert.deepEqual(tight.gaps, [])
})

for (const name of ['interference', 'housing']) {
  test(`${name}: interface detection leaves the model the mesh job sees unchanged`, async () => {
    const snapshot = async (detect: boolean) => {
      const { gmsh } = await newGmsh()
      initGmsh(gmsh)
      gmsh.model.add('m')
      const path = writeSource(gmsh, `${name}.step`, sample(`${name}.step`))
      loadGeometry(gmsh, path, withDefaults().healing, quiet, detect)
      const out = [0, 1, 2, 3].map((d) => entities(gmsh, d).map(([dd, t]) => [t, ...bbox(gmsh, dd, t)]))
      gmsh.finalize()
      return out
    }
    assert.equal(diff(await snapshot(true), await snapshot(false), 1e-12), null)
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

test('measure: distance and angle between two entities, identical to the Python worker', async () => {
  const { gmsh } = await newGmsh()
  const topo = runGeometry(gmsh, { filename: 'interference.step', source: sample('interference.step'), healing: withDefaults().healing }, quiet).topology
  const gap = topo.gaps[0]
  const body = topo.bodies.find((b) => b.tag === gap.body_a)!
  const faces = topo.faces.filter((f) => body.face_tags.includes(f.tag))
  const top = faces.reduce((m, f) => (f.bbox[2] > m.bbox[2] ? f : m))
  const side = faces.find((f) => Math.abs(f.bbox[0] - f.bbox[3]) < 1e-6)!
  const edge = topo.edges.find((e) => top.edge_tags.includes(e.tag))!
  const cases: [EntityRef, EntityRef, number, number | null][] = [
    [{ dim: 3, tag: gap.body_a }, { dim: 3, tag: gap.body_b }, 0.05, null],
    [{ dim: 2, tag: top.tag }, { dim: 2, tag: side.tag }, 0, 90],
    [{ dim: 1, tag: edge.tag }, { dim: 2, tag: top.tag }, 0, 0],
  ]
  for (const [a, b, dist, angle] of cases) {
    const { gmsh: g } = await newGmsh()
    const m = runMeasure(g, { filename: 'interference.step', source: sample('interference.step'), healing: withDefaults().healing, a, b })
    assert.ok(Math.abs(m.distance - dist) < 1e-9, `${JSON.stringify([a, b])}: ${m.distance}`)
    if (angle === null) assert.equal(m.angle_deg, null)
    else assert.ok(Math.abs(m.angle_deg! - angle) < 1e-6, `${JSON.stringify([a, b])}: ${m.angle_deg}`)
    if (!PYTHON_SKIP) {
      const py = runPythonWorker('measure_worker', { source_path: join(SAMPLES, 'interference.step'), filename: 'interference.step', healing: {}, a, b })
      assert.equal(diff(m, (py.result as { measurement: unknown }).measurement, 1e-7), null)
    }
  }
  const { gmsh: g } = await newGmsh()
  assert.throws(() => runMeasure(g, { filename: 'interference.step', source: sample('interference.step'), healing: withDefaults().healing, a: { dim: 2, tag: 99999 }, b: { dim: 2, tag: top.tag } }), /No entity/)
})
