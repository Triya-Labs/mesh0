/** PR-05 (F-18, F-19, F-42, N-1, N-2) in the TypeScript engine, against worker/mesh_worker.py: a compound across a
 * sharp edge is skipped with a warning, a tangent compound meshes without its internal edge (straight mid-side nodes
 * when quadratic), and no deck carries a node that no element uses (virtual-topology and prism-layer leftovers). */
import assert from 'node:assert/strict'
import { existsSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import { test } from 'node:test'
import { initGmsh } from '../src/engine/geometryIo.ts'
import { VT_MAX_ANGLE, compactNodes, compoundCrease, dissolvedEntities, runMesh, type MeshOutput } from '../src/engine/mesh.ts'
import { withDefaults, type MeshSettingsInput } from '../src/engine/settings.ts'
import { PYTHON_SKIP, ROOT, newGmsh, python, quiet, runPythonWorker } from './helpers.ts'

type Mesh = Extract<MeshOutput, { mode: 'mesh' }>
const CORPUS = join(ROOT, 'tests/corpus')
const B05 = join(CORPUS, 'B/B05_selection_fixture.step')
const A06 = join(CORPUS, 'A/A06_cantilever_200x20x20.step')
const NO_CORPUS = existsSync(B05) && existsSync(A06) ? false : 'QA corpus not present'
// B05 face tags (OCC import): 6 side_ymin (plane), 3 fillet_x0 (cylinder, tangent to 6 along curve 31), 5 bottom (90°)
const SIDE = 6, FILLET = 3, BOTTOM = 5, INTERNAL = 31

let gmshHandle: Awaited<ReturnType<typeof newGmsh>>['gmsh'] | null = null
function mesh(path: string, settings: MeshSettingsInput): Mesh {
  const name = path.split('/').pop()!
  return runMesh(gmshHandle!, { filename: name, source: new Uint8Array(readFileSync(path)), settings: withDefaults(settings), mode: 'mesh', bodyNames: {}, meshName: 'pr05' }, quiet) as Mesh
}

/** Nodes of the *NODE block no element row references; element rows wrap after id + 15 nodes (a row ending in ','). */
function deckUnusedNodes(deck: string): number {
  const nodes = new Set<number>(), used = new Set<number>()
  let section: 'node' | 'element' | null = null
  let cont = false
  for (const line of deck.split('\n')) {
    if (line.startsWith('*')) {
      const head = line.toUpperCase().split(',')[0].trim()
      section = head === '*NODE' ? 'node' : head === '*ELEMENT' ? 'element' : null
      cont = false
      continue
    }
    const vals = line.split(',').map((v) => v.trim()).filter(Boolean)
    if (!vals.length) continue
    if (section === 'node') nodes.add(parseInt(vals[0], 10))
    else if (section === 'element') {
      const ids = vals.map((v) => parseInt(v, 10))
      for (const n of cont ? ids : ids.slice(1)) used.add(n)
      cont = line.trimEnd().endsWith(',')
    }
  }
  let free = 0
  for (const n of nodes) if (!used.has(n)) free++
  return free
}

/** Deck nodes strictly inside the segment a-b (0.5 from either end, 1e-4 off the line). */
function deckNodesOnSegment(deck: string, a: number[], b: number[]): number {
  const ab = [b[0] - a[0], b[1] - a[1], b[2] - a[2]]
  const L = Math.hypot(ab[0], ab[1], ab[2])
  let count = 0
  const block = deck.split('*NODE, NSET=NALL\n')[1].split('*')[0]
  for (const line of block.split('\n')) {
    const v = line.split(',').map(Number)
    if (v.length < 4) continue
    const p = [v[1] - a[0], v[2] - a[1], v[3] - a[2]]
    const t = Math.min(1, Math.max(0, (p[0] * ab[0] + p[1] * ab[1] + p[2] * ab[2]) / (L * L)))
    const d = Math.hypot(p[0] - t * ab[0], p[1] - t * ab[1], p[2] - t * ab[2])
    if (d <= 1e-4 && t * L > 0.5 && t * L < L - 0.5) count++
  }
  return count
}

const rule = (m: Mesh, id: string) => m.summary.gates.rules.find((r) => r.id === id)!.count

test('compactNodes drops unused nodes and composes the lookup table', () => {
  const coords = Float64Array.from({ length: 18 }, (_, i) => i)
  const lut = Int32Array.from([-1, 0, 1, 2, 3, 4, 5, -1])
  const a = Int32Array.from([0, 2, 4]), b = Int32Array.from([4, 5, 2])
  const r = compactNodes(coords, lut, [a, b])
  assert.deepEqual([...r.coords], [0, 1, 2, 6, 7, 8, 12, 13, 14, 15, 16, 17])
  assert.deepEqual([...a], [0, 1, 2])
  assert.deepEqual([...b], [2, 3, 1])
  assert.deepEqual([...r.lut], [-1, 0, -1, 1, -1, 2, 3, -1])
  const c = Int32Array.from([0, 1, 2, 3])
  const same = compactNodes(r.coords, r.lut, [c])
  assert.equal(same.coords, r.coords)
  assert.equal(same.lut, r.lut)
})

test('compoundCrease and dissolvedEntities on B05, same as the Python worker', { skip: NO_CORPUS }, async () => {
  const { gmsh } = await newGmsh()
  initGmsh(gmsh)
  gmsh.model.add('b05')
  gmsh.FS.writeFile('/b05.step', new Uint8Array(readFileSync(B05)))
  gmsh.model.occ.importShapes('/b05.step')
  gmsh.model.occ.synchronize()
  assert.equal(gmsh.model.getType(2, SIDE).entityType, 'Plane')
  assert.equal(gmsh.model.getType(2, FILLET).entityType, 'Cylinder')
  const tangent = compoundCrease(gmsh, 2, [SIDE, FILLET])
  const square = compoundCrease(gmsh, 2, [SIDE, BOTTOM])
  assert.ok(tangent.connected && tangent.angle < 1)
  assert.ok(square.connected && Math.abs(square.angle - 90) < 1e-6 && square.angle > VT_MAX_ANGLE)
  assert.deepEqual(dissolvedEntities(gmsh, [[2, [SIDE, FILLET]]]), [[1, INTERNAL]])
  gmsh.finalize()
  if (PYTHON_SKIP) return
  const py = python(`
import json, sys, gmsh
from mesh0_mesher.worker.geometry_io import init_gmsh
from mesh0_mesher.worker.mesh_worker import compound_crease, _dissolved_entities
a = json.load(sys.stdin)
init_gmsh(1); gmsh.model.add("b05"); gmsh.model.occ.importShapes(a["path"]); gmsh.model.occ.synchronize()
out = {"tangent": compound_crease(2, [6, 3]), "square": compound_crease(2, [6, 5]), "dissolved": _dissolved_entities([(2, [6, 3])])}
gmsh.finalize(); print(json.dumps(out))`, { path: B05 }) as { tangent: [number, boolean]; square: [number, boolean]; dissolved: number[][] }
  assert.ok(Math.abs(py.tangent[0] - tangent.angle) < 1e-6 && py.tangent[1] === tangent.connected)
  assert.ok(Math.abs(py.square[0] - square.angle) < 1e-6 && py.square[1] === square.connected)
  assert.deepEqual(py.dissolved, [[1, INTERNAL]])
})

test('B05 tangent compound: no internal edge, no free node, same warnings as the Python worker', { skip: NO_CORPUS }, async () => {
  gmshHandle = (await newGmsh()).gmsh
  const edge = await (async () => {
    const { gmsh } = await newGmsh()
    initGmsh(gmsh)
    gmsh.model.add('ref')
    gmsh.FS.writeFile('/ref.step', new Uint8Array(readFileSync(B05)))
    gmsh.model.occ.importShapes('/ref.step')
    gmsh.model.occ.synchronize()
    const bounds = gmsh.model.getParametrizationBounds(1, INTERNAL)
    const out = [[...gmsh.model.getValue(1, INTERNAL, bounds.min).coord], [...gmsh.model.getValue(1, INTERNAL, bounds.max).coord]]
    gmsh.finalize()
    return out
  })()
  for (const order of [1, 2] as const) {
    const settings: MeshSettingsInput = {
      global_settings: { element_order: order, threads: 1 },
      virtual_topology: [{ id: 'vt_1', name: 'side + fillet', dim: 2, tags: [SIDE, FILLET] }],
      named_selections: [{ id: 'ns_1', name: 'SIDE', entities: [{ dim: 2, tag: SIDE }] }],
    } as MeshSettingsInput
    const m = mesh(B05, settings)
    const deck = m.inp.join('')
    assert.equal(rule(m, 'free_nodes'), 0)
    assert.equal(rule(m, 'duplicate_nodes'), 0)
    assert.equal(deckUnusedNodes(deck), 0)
    assert.equal(deckNodesOnSegment(deck, edge[0], edge[1]), 0, `order ${order}: nodes left on the dissolved edge`)
    assert.ok(deck.includes('*NSET, NSET=SIDE\n') && deck.includes('*SURFACE, NAME=SIDE, TYPE=ELEMENT\n'))
    assert.ok(!m.summary.warnings.some((w) => w.includes('ignored')), JSON.stringify(m.summary.warnings))
    assert.equal(m.summary.warnings.some((w) => w.includes('straight mid-side nodes')), order === 2)
    if (PYTHON_SKIP) continue
    const py = runPythonWorker('mesh_worker', { source_path: B05, filename: 'B05_selection_fixture.step', settings, mode: 'mesh' })
    const ps = py.result.summary as Mesh['summary']
    assert.deepEqual(ps.warnings, m.summary.warnings)
    assert.equal(ps.gates.rules.find((r) => r.id === 'free_nodes')!.count, 0)
    const pdeck = readFileSync(join(py.out, 'mesh.inp'), 'utf8')
    assert.equal(deckUnusedNodes(pdeck), 0)
    assert.equal(deckNodesOnSegment(pdeck, edge[0], edge[1]), 0)
  }
})

test('B05 perpendicular compound is skipped with the same warning as the Python worker', { skip: NO_CORPUS }, async () => {
  gmshHandle = (await newGmsh()).gmsh
  const settings = { global_settings: { threads: 1 }, virtual_topology: [{ id: 'vt_2', name: 'side + bottom', dim: 2, tags: [SIDE, BOTTOM] }] } as MeshSettingsInput
  const m = mesh(B05, settings)
  const w = m.summary.warnings.filter((x) => x.startsWith("Virtual topology 'side + bottom' ignored"))
  assert.equal(w.length, 1)
  assert.ok(w[0].includes('90°'))
  assert.equal(rule(m, 'free_nodes'), 0)
  if (PYTHON_SKIP) return
  const py = runPythonWorker('mesh_worker', { source_path: B05, filename: 'B05_selection_fixture.step', settings, mode: 'mesh' })
  assert.deepEqual((py.result.summary as Mesh['summary']).warnings.filter((x) => x.startsWith('Virtual topology')), w)
})

test('A06 body prism layers: no free or duplicate node in the deck', { skip: NO_CORPUS }, async () => {
  gmshHandle = (await newGmsh()).gmsh
  const m = mesh(A06, {
    global_settings: { element_order: 2, threads: 1 },
    inflation_controls: [{ scope: 'body', entities: [{ dim: 3, tag: 1 }], first_layer_thickness: 0.2, growth_rate: 1.2, num_layers: 3, method: 'prism_layers' }],
  } as MeshSettingsInput)
  assert.equal(rule(m, 'free_nodes'), 0)
  assert.equal(rule(m, 'duplicate_nodes'), 0)
  assert.equal(deckUnusedNodes(m.inp.join('')), 0)
})
