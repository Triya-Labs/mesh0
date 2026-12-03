/** PR-03 (F-27, C-3): a mesh with missing elements is never a success (twin of
 * services/mesher/tests/test_m1_pr03_missing_elements.py).
 * - A volume that produced no elements fails the job instead of falling back to a surface-only "success".
 * - Pyramids from body inflation layers are split into two tets each; a deck that would still skip a type fails. */
import assert from 'node:assert/strict'
import { existsSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import { test } from 'node:test'
import { splitPyramids, unsupportedTypes } from '../src/engine/elements.ts'
import { runMesh, splitPyramidsInModel, type MeshOutput } from '../src/engine/mesh.ts'
import { withDefaults, type MeshSettingsInput } from '../src/engine/settings.ts'
import { parseM0B, type MeshMeta } from '../src/lib/m0b.ts'
import { ROOT, newGmsh, quiet } from './helpers.ts'

type Mesh = Extract<MeshOutput, { mode: 'mesh' }>
const CORPUS = join(ROOT, 'tests/corpus')
const A01 = join(CORPUS, 'A/A01_cube_100.step')
const F01 = join(CORPUS, 'F/F01_self_intersecting.step')
const NO_CORPUS = existsSync(A01) && existsSync(F01) ? false : 'QA corpus not present'

function tetVol(p: number[][]): number {
  const [a, b, c, d] = p
  const u = [b[0] - a[0], b[1] - a[1], b[2] - a[2]], v = [c[0] - a[0], c[1] - a[1], c[2] - a[2]], w = [d[0] - a[0], d[1] - a[1], d[2] - a[2]]
  return (u[0] * (v[1] * w[2] - v[2] * w[1]) - u[1] * (v[0] * w[2] - v[2] * w[0]) + u[2] * (v[0] * w[1] - v[1] * w[0])) / 6
}

function permutations(a: number[]): number[][] {
  if (a.length <= 1) return [a]
  return a.flatMap((x, i) => permutations([...a.slice(0, i), ...a.slice(i + 1)]).map((r) => [x, ...r]))
}

test('splitPyramids: two positive tets, volume preserved, diagonal through the smallest id', () => {
  const base = [[-1, -1, 0], [1, -1, 0], [1, 1, 0], [-1, 1, 0], [0, 0, 1]]
  for (const perm of permutations([0, 1, 2, 3])) {
    const ids = [...perm, 4]
    const coords: number[][] = []
    ids.forEach((id, k) => { coords[id] = base[k] }) // node id perm[k] sits at base corner k
    const t = splitPyramids(ids)
    assert.equal(t.length, 8)
    const v1 = tetVol(t.slice(0, 4).map((i) => coords[i]))
    const v2 = tetVol(t.slice(4, 8).map((i) => coords[i]))
    assert.ok(v1 > 0 && v2 > 0, `orientation ${perm}`)
    assert.ok(Math.abs(v1 + v2 - 4 / 3) < 1e-12)
    const diag = t.slice(0, 4).filter((n) => t.slice(4, 8).includes(n) && n !== 4)
    assert.ok(diag.includes(Math.min(...perm)))
  }
})

test('splitPyramids: back-to-back pyramids pick the same diagonal; rows follow elements', () => {
  const shared = (c: number[], apex: number) => { const t = splitPyramids(c); return t.slice(0, 4).filter((n) => t.slice(4).includes(n) && n !== apex).sort((a, b) => a - b) }
  assert.deepEqual(shared([5, 9, 2, 7, 11], 11), [2, 5])
  assert.deepEqual(shared([5, 7, 2, 9, 12], 12), [2, 5])
  const conn = Array.from({ length: 20 }, (_, i) => i)
  const out = splitPyramids(conn)
  assert.equal(out.length, 32)
  for (let e = 0; e < 4; e++) assert.deepEqual([...new Set(out.slice(e * 8, e * 8 + 8))].sort((a, b) => a - b), conn.slice(e * 5, e * 5 + 5))
})

test('unsupportedTypes', () => {
  assert.deepEqual(unsupportedTypes(['C3D4', 'C3D6', 'PYR5', 'PYR5', 'C3D20R']), ['PYR5'])
  assert.deepEqual(unsupportedTypes(['C3D10', 'C3D15', 'S6']), [])
})

async function meshFile(path: string, settings: MeshSettingsInput): Promise<Mesh> {
  const { gmsh } = await newGmsh()
  const s = withDefaults(settings)
  s.global_settings.threads = 1
  const r = runMesh(gmsh, { filename: path.split('/').pop()!, source: new Uint8Array(readFileSync(path)), settings: s, mode: 'mesh', bodyNames: { 1: 'Main' }, meshName: 't' }, quiet)
  assert.equal(r.mode, 'mesh')
  return r as Mesh
}

function meshVolume(r: Mesh): number {
  const { buffers: b, meta } = parseM0B<MeshMeta>(r.buffer)
  const n = b.nodes
  const P = (i: number) => [n[i * 3], n[i * 3 + 1], n[i * 3 + 2]]
  let total = 0
  for (const t of meta.types) {
    const c = b[t.buffer]
    for (let e = 0; e < t.count; e++) {
      const p = (k: number) => P(c[e * t.corners + k])
      if (t.corners === 4) total += Math.abs(tetVol([p(0), p(1), p(2), p(3)]))
      else if (t.corners === 6) for (const q of [[0, 1, 2, 3], [1, 2, 3, 4], [2, 3, 4, 5]]) total += Math.abs(tetVol(q.map(p)))
      else assert.fail(`unexpected element type ${t.ccx}`)
    }
  }
  return total
}

for (const order of [1, 2] as const) {
  test(`A01 body inflation (order ${order}): pyramids split, every element written, volume = body volume`, { skip: NO_CORPUS }, async () => {
    const r = await meshFile(A01, {
      global_settings: { element_order: order },
      inflation_controls: [{ scope: 'body', entities: [{ dim: 3, tag: 1 }], first_layer_thickness: 0.2, growth_rate: 1.2, num_layers: 5 }],
    })
    const counts = r.summary.element_counts
    assert.ok(!Object.keys(counts).some((k) => k.startsWith('PYR')), JSON.stringify(counts))
    assert.ok('C3D6' in counts || 'C3D15' in counts)
    // gmsh-wasm 5.0 closes these layers without pyramids (native gmsh 4.15 makes ~100); when it does, they are split
    if (r.summary.warnings.some((w) => w.includes('split into two tetrahedra'))) assert.ok(counts.C3D4 > 0 || counts.C3D10 > 0)
    assert.ok(!r.inp.join('').includes('PYR'))
    assert.ok(Math.abs(meshVolume(r) - 1e6) / 1e6 < 1e-6, `volume ${meshVolume(r)}`)
  })
}

test('F01 with Frontal: an empty volume fails the job instead of a shell-only success', { skip: NO_CORPUS }, async () => {
  await assert.rejects(meshFile(F01, { global_settings: { algorithm_3d: 'frontal' } }), /Volume meshing failed: Volume 1 produced no elements/)
})

for (const order of [1, 2] as const) {
  test(`splitPyramidsInModel (order ${order}): a pyramid in the gmsh model becomes two tets`, async () => {
    const { gmsh } = await newGmsh()
    gmsh.initialize()
    gmsh.option.setNumber('General.Terminal', 0)
    gmsh.model.add('pyr')
    const v = gmsh.model.addDiscreteEntity(3, -1, [])
    // two pyramids sharing the base (apexes above and below), plus one tet that must be left alone
    gmsh.model.mesh.addNodes(3, v, [1, 2, 3, 4, 5, 6, 7], [-1, -1, 0, 1, -1, 0, 1, 1, 0, -1, 1, 0, 0, 0, 1, 0, 0, -1, 3, 3, 3])
    gmsh.model.mesh.addElementsByType(v, 7, [1, 2], [1, 2, 3, 4, 5, 1, 4, 3, 2, 6])
    gmsh.model.mesh.addElementsByType(v, 4, [3], [2, 3, 5, 7])
    if (order === 2) gmsh.model.mesh.setOrder(2)
    const warnings: string[] = []
    assert.equal(splitPyramidsInModel(gmsh, order, warnings, quiet), 2)
    assert.ok(warnings[0].startsWith('2 pyramid element(s)'))
    const els = gmsh.model.mesh.getElements(3, -1)
    const tetType = order === 2 ? 11 : 4
    assert.deepEqual(els.elementTypes, [tetType])
    assert.equal(els.elementTags[0].length, 5)
    const vols = gmsh.model.mesh.getElementQualities(els.elementTags[0], 'volume').elementsQuality
    const pyr = vols.slice(0, vols.length).reduce((a, b) => a + b, 0)
    assert.ok(vols.every((x) => x > 0), `volumes ${vols}`)
    assert.ok(Math.abs(pyr - (2 * 4) / 3 - tetVol([[1, -1, 0], [1, 1, 0], [0, 0, 1], [3, 3, 3]])) < 1e-9, `total ${pyr}`)
    gmsh.finalize()
  })
}
