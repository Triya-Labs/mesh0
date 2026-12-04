/** PR-15 in the TypeScript engine, against worker/quality.py and native gmsh:
 * M1-N4 (D8) hex volume from the 8 corners (Grandy 1997 closed form) equals gmsh's "volume" on straight-sided linear and
 * quadratic hexes, and the Python twin gives the same values; F-24/F-31 the user's .msh is re-encoded from the wasm32
 * binary master as ASCII MSH 4.1, which 64-bit gmsh reads. */
import assert from 'node:assert/strict'
import { writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { test } from 'node:test'
import { exportMesh, runMesh, type MeshOutput } from '../src/engine/mesh.ts'
import { hexVolume } from '../src/engine/quality.ts'
import { withDefaults } from '../src/engine/settings.ts'
import { PYTHON_SKIP, hasPython, newGmsh, python, quiet, sample, tmp } from './helpers.ts'

type Mesh = Extract<MeshOutput, { mode: 'mesh' }>
const CUBE = [[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]]
// gmsh hex20 edge nodes 8..19 and hex27 face nodes 20..25 (+ centre 26), by the corners they sit between
const HEX20_EDGES = [[0, 1], [0, 3], [0, 4], [1, 2], [1, 5], [2, 3], [2, 6], [3, 7], [4, 5], [4, 7], [5, 6], [6, 7]]
const HEX27_FACES = [[0, 3, 2, 1], [0, 1, 5, 4], [0, 4, 7, 3], [1, 2, 6, 5], [2, 3, 7, 6], [4, 5, 6, 7]]
const mean = (pts: number[][]) => [0, 1, 2].map((k) => pts.reduce((s, p) => s + p[k], 0) / pts.length)

/** The Python test's shapes (cube, box, sheared, frustum, one warped corner, four random skewed hexes) when the service
 * is importable; otherwise a local set with the same kinds of shapes. */
function shapes(): number[][][] {
  if (hasPython()) {
    return python('import json,sys\nsys.path.insert(0, "tests")\nfrom test_m2_pr15_hex_volume import shapes\nprint(json.dumps([s.tolist() for s in shapes()]))', null) as number[][][]
  }
  const warped = CUBE.map((p) => [...p]); warped[6] = [1.3, 0.8, 1.25]
  const trap = CUBE.map(([x, y, z]) => (z ? [x * 0.5 + 0.25, y * 0.5 + 0.25, z] : [x, y, z]))
  const skew = CUBE.map(([x, y, z], i) => [2 * x + 0.07 * Math.sin(3 * i), y + 0.09 * Math.cos(5 * i), 1.5 * z + 0.05 * Math.sin(7 * i + 1)])
  return [CUBE, CUBE.map(([x, y, z]) => [3 * x, 0.5 * y, 7 * z]), CUBE.map(([x, y, z]) => [x + z, y + 0.4 * z, z]), trap, warped, skew]
}

function straightNodes(c: number[][], type: number): number[][] {
  if (type === 5) return c
  const out = [...c, ...HEX20_EDGES.map(([a, b]) => mean([c[a], c[b]]))]
  if (type === 12) out.push(...HEX27_FACES.map((f) => mean(f.map((i) => c[i]))), mean(c))
  return out
}

const volumeOf = (hexes: number[][][]) => hexVolume(Int32Array.from(hexes.flatMap((_, e) => [0, 1, 2, 3, 4, 5, 6, 7].map((k) => e * 8 + k))), 8, Float64Array.from(hexes.flat(2)))

for (const type of [5, 17, 12]) {
  test(`hex volume from the corners equals gmsh's volume (gmsh type ${type})`, async () => {
    const hexes = shapes()
    const { gmsh } = await newGmsh()
    gmsh.initialize()
    try {
      gmsh.model.add('hex')
      const tag = gmsh.model.addDiscreteEntity(3)
      const nodes = hexes.flatMap((c) => straightNodes(c, type))
      gmsh.model.mesh.addNodes(3, tag, nodes.map((_, i) => i + 1), nodes.flat())
      const etags = hexes.map((_, i) => i + 1)
      gmsh.model.mesh.addElementsByType(tag, type, etags, nodes.map((_, i) => i + 1))
      const theirs = Array.from(gmsh.model.mesh.getElementQualities(etags, 'volume').elementsQuality)
      const ours = volumeOf(hexes)
      for (let e = 0; e < hexes.length; e++) {
        assert.ok(ours[e] > 0, `hex ${e} volume ${ours[e]}`)
        assert.ok(Math.abs(ours[e] - theirs[e]) <= 1e-9 * Math.abs(theirs[e]), `hex ${e}: ${ours[e]} vs gmsh ${theirs[e]}`)
      }
    } finally {
      gmsh.finalize()
    }
  })
}

test('hex volume is signed and exact on the unit cube', () => {
  assert.ok(Math.abs(volumeOf([CUBE])[0] - 1) < 1e-15)
  assert.ok(Math.abs(volumeOf([[...CUBE.slice(4), ...CUBE.slice(0, 4)]])[0] + 1) < 1e-15) // top and bottom swapped
  assert.equal(hexVolume(new Int32Array(0), 8, Float64Array.from(CUBE.flat())).length, 0)
})

test('hex volume matches the Python twin', { skip: PYTHON_SKIP }, () => {
  const hexes = shapes()
  const theirs = python('import json,sys\nimport numpy as np\nfrom mesh0_mesher.worker.quality import hex_volume\n'
    + 'h = np.array(json.load(sys.stdin), float)\nprint(json.dumps(hex_volume(np.arange(len(h) * 8).reshape(-1, 8), h.reshape(-1, 3)).tolist()))', hexes) as number[]
  const ours = volumeOf(hexes)
  theirs.forEach((v, e) => assert.ok(Math.abs(ours[e] - v) <= 1e-12 * Math.abs(v), `hex ${e}: ${ours[e]} vs ${v}`))
})

async function bracketMesh(): Promise<Mesh> {
  const { gmsh } = await newGmsh()
  const s = withDefaults({ global_settings: { fineness: 0.2, deterministic: true } })
  s.global_settings.threads = 1
  const r = runMesh(gmsh, { filename: 'bracket.step', source: sample('bracket.step'), settings: s, mode: 'mesh', bodyNames: { 1: 'Main' }, meshName: 't' }, quiet)
  assert.equal(r.mode, 'mesh')
  return r as Mesh
}

const header = (b: Uint8Array) => new TextDecoder().decode(b.subarray(0, 64)).split('\n').slice(0, 2).join('\n')

test('the .msh download is ASCII MSH 4.1 re-encoded from the binary master; 64-bit gmsh reads it', async () => {
  const r = await bracketMesh()
  assert.ok(r.msh)
  assert.equal(header(r.msh), '$MeshFormat\n4.1 1 4') // wasm32 binary master: internal only
  const { gmsh } = await newGmsh()
  const msh = exportMesh(gmsh, r.msh, 'msh')
  // ASCII (file-type 0): the size_t field in the header is informative only; no record depends on it
  assert.match(header(msh), /^\$MeshFormat\n4\.1 0 \d$/)
  const text = new TextDecoder().decode(msh)
  for (const k of ['$Entities', '$Nodes', '$Elements', '$PhysicalNames']) assert.ok(text.includes(k), k)
  if (!hasPython()) return
  const file = join(tmp('mesh0-pr15-'), 'mesh.msh')
  writeFileSync(file, msh)
  const native = python('import json,sys\nimport gmsh\ngmsh.initialize()\ngmsh.option.setNumber("General.Terminal", 0)\n'
    + 'gmsh.open(json.load(sys.stdin))\nt, e, _ = gmsh.model.mesh.getElements(3)\nn = gmsh.model.mesh.getNodes()[0]\n'
    + 'print(json.dumps({"nodes": len(n), "elements": int(sum(len(x) for x in e)), "physicals": len(gmsh.model.getPhysicalGroups())}))', file) as { nodes: number; elements: number; physicals: number }
  assert.equal(native.elements, r.summary.element_counts.C3D10 ?? Object.values(r.summary.element_counts).reduce((a, b) => a + b, 0))
  assert.ok(native.nodes >= r.summary.num_nodes)
  // and it round-trips through the derived formats unchanged: vtk from the master still works
  const { gmsh: g2 } = await newGmsh()
  assert.ok(new TextDecoder().decode(exportMesh(g2, r.msh, 'vtk').subarray(0, 32)).startsWith('# vtk'))
})
