/** PR-03 (F-27, C-3): a mesh with missing elements is never a success (twin of
 * services/mesher/tests/test_m1_pr03_missing_elements.py).
 * - A volume that produced no elements fails the job instead of falling back to a surface-only "success".
 * - Pyramids from body inflation layers are split into tets (4 around a tied base-centre node when linear, 2 with a tied
 *   diagonal mid-node when quadratic); a deck that would still skip a type fails. */
import assert from 'node:assert/strict'
import { existsSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import { test } from 'node:test'
import { bilinearCentreEquation, diagonalRotation, faceCentreEquation, splitPyramidsCentre, unsupportedTypes } from '../src/engine/elements.ts'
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

test('splitPyramidsCentre: four positive tets around the base centre, volume preserved', () => {
  const coords = [[-1, -1, 0], [1, -1, 0], [1, 1, 0], [-1, 1, 0], [0, 0, 1], [0, 0, 0]]
  const t = splitPyramidsCentre([0, 1, 2, 3, 4], [5])
  assert.equal(t.length, 16)
  let total = 0
  for (let i = 0; i < 4; i++) {
    const v = tetVol(t.slice(i * 4, i * 4 + 4).map((n) => coords[n]))
    assert.ok(v > 0)
    total += v
  }
  assert.ok(Math.abs(total - 4 / 3) < 1e-12)
})

test('diagonalRotation: through the smallest id; back-to-back pyramids cut the same diagonal', () => {
  for (const perm of permutations([0, 1, 2, 3])) {
    const r = diagonalRotation([...perm, 9])
    assert.ok([perm[r], perm[r + 2]].includes(Math.min(...perm)))
  }
  const a = [5, 9, 2, 7, 11], b = [5, 7, 2, 9, 12]
  const ra = diagonalRotation(a), rb = diagonalRotation(b)
  assert.deepEqual([a[ra], a[ra + 2]].sort(), [2, 5])
  assert.deepEqual([b[rb], b[rb + 2]].sort(), [2, 5])
})

test('centre equations: a constant field satisfies them', () => {
  for (const eq of [bilinearCentreEquation(99, [1, 2, 3, 4]), faceCentreEquation(99, [1, 2, 3, 4], [5, 6, 7, 8])]) {
    assert.deepEqual(eq[0], [99, 1])
    assert.equal(eq.reduce((a, [, c]) => a + c, 0), 0)
  }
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
    if (r.summary.warnings.some((w) => w.includes('*EQUATION'))) assert.ok(r.inp.join('').includes('*EQUATION'))
    assert.ok(!r.inp.join('').includes('PYR'))
    assert.ok(Math.abs(meshVolume(r) - 1e6) / 1e6 < 1e-6, `volume ${meshVolume(r)}`)
  })
}

test('F01 with Frontal: an empty volume fails the job instead of a shell-only success', { skip: NO_CORPUS }, async () => {
  await assert.rejects(meshFile(F01, { global_settings: { algorithm_3d: 'frontal' } }), /Volume meshing failed: Volume 1 produced no elements/)
})

for (const [order, incomplete] of [[1, false], [2, false], [2, true]] as const) {
  test(`splitPyramidsInModel (order ${order}${incomplete ? ', incomplete' : ''}): positive tets, volume kept, prism tie`, async () => {
    const { gmsh } = await newGmsh()
    gmsh.initialize()
    gmsh.option.setNumber('General.Terminal', 0)
    gmsh.model.add('pyr')
    const v = gmsh.model.addDiscreteEntity(3, -1, [])
    // two pyramids back to back on the base 1-2-3-4, a tet, and a prism whose quad face is a third pyramid's base
    const xyz: Record<number, number[]> = { 1: [-1, -1, 0], 2: [1, -1, 0], 3: [1, 1, 0], 4: [-1, 1, 0], 5: [0, 0, 1], 6: [0, 0, -1], 7: [3, 3, 3],
      11: [5, -1, 0], 12: [5, 1, 0], 13: [7, 1, 0], 14: [7, -1, 0], 15: [6, 0, 1], 16: [6, -1, -1], 17: [6, 1, -1] }
    gmsh.model.mesh.addNodes(3, v, Object.keys(xyz).map(Number), Object.values(xyz).flat())
    gmsh.model.mesh.addElementsByType(v, 7, [1, 2, 3], [1, 2, 3, 4, 5, 1, 4, 3, 2, 6, 11, 14, 13, 12, 15])
    gmsh.model.mesh.addElementsByType(v, 4, [4], [2, 3, 5, 7])
    gmsh.model.mesh.addElementsByType(v, 6, [5], [11, 16, 14, 12, 17, 13])
    if (order === 2) {
      gmsh.option.setNumber('Mesh.SecondOrderIncomplete', incomplete ? 1 : 0)
      gmsh.model.mesh.setOrder(2)
    }
    const volume = () => gmsh.model.mesh.getElements(3, -1).elementTags.reduce((a, t) => a + gmsh.model.mesh.getElementQualities(Array.from(t), 'volume').elementsQuality.reduce((x, y) => x + y, 0), 0)
    const before = volume()
    const warnings: string[] = []
    const { count, equations } = splitPyramidsInModel(gmsh, order, warnings, quiet)
    assert.equal(count, 3)
    assert.ok(warnings[0].startsWith('3 pyramid element(s)'))
    const els = gmsh.model.mesh.getElements(3, -1)
    const tet = order === 2 ? 11 : 4
    assert.deepEqual([...els.elementTypes].sort((a, b) => a - b), [tet, order === 1 ? 6 : incomplete ? 18 : 13].sort((a, b) => a - b))
    const k = els.elementTypes.indexOf(tet)
    assert.equal(els.elementTags[k].length, order === 2 ? 7 : 13)
    assert.ok(gmsh.model.mesh.getElementQualities(Array.from(els.elementTags[k]), 'volume').elementsQuality.every((x) => x > 0))
    assert.ok(Math.abs(volume() - before) < 1e-9 * before)
    const { nodeTags, coord } = gmsh.model.mesh.getNodes(-1, -1, false, false)
    const pos = new Map<number, number[]>()
    nodeTags.forEach((t, i) => pos.set(t, [coord[3 * i], coord[3 * i + 1], coord[3 * i + 2]]))
    if (order === 2) {
      const nd = els.nodeTags[k]
      const edges = [[0, 1], [1, 2], [0, 2], [0, 3], [2, 3], [1, 3]] // gmsh tet10 mid-node order
      for (let e = 0; e * 10 < nd.length; e++) {
        edges.forEach(([i, j], m) => {
          const a = pos.get(nd[e * 10 + i])!, b = pos.get(nd[e * 10 + j])!, c = pos.get(nd[e * 10 + 4 + m])!
          for (let d = 0; d < 3; d++) assert.ok(Math.abs(c[d] - (a[d] + b[d]) / 2) < 1e-12)
        })
      }
      assert.equal(equations.length, 1) // only the pyramid sitting on the prism
      const [[dep, c], ...rest] = equations[0]
      assert.equal(c, 1)
      assert.deepEqual(rest.filter(([, w]) => w === 0.25).map(([n]) => pos.get(n)!.slice(0, 2).join(',')).sort(), ['5,-1', '5,1', '7,-1', '7,1'])
      assert.ok(Math.abs(equations[0].reduce((a, [, w]) => a + w, 0)) < 1e-12)
      assert.deepEqual(pos.get(dep), [6, 0, 0])
    } else {
      assert.equal(equations.length, 1)
      const [[dep, c], ...rest] = equations[0]
      assert.equal(c, 1)
      assert.deepEqual(rest.map(([n]) => n).sort((x, y) => x - y), [11, 12, 13, 14])
      assert.ok(rest.every(([, w]) => w === -0.25))
      assert.deepEqual(pos.get(dep), [6, 0, 0])
      assert.equal(nodeTags.length, 14 + 2) // one centre node per base: the back-to-back pair shares theirs
    }
    gmsh.finalize()
  })
}
