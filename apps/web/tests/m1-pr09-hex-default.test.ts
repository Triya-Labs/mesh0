/** PR-09 (F-3, C-2, C-1) in the TypeScript engine, against worker/elements.py and worker/quality.py: linear subdivision
 * hexes default to C3D8 (C3D8I only when asked for, with a warning) and hex quality is the min corner scaled Jacobian. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { HEX_CORNER_STENCIL, LINEAR_HEX_DEFAULT_WARNING, LINEAR_HEX_INCOMPATIBLE_WARNING, hexFormulationWarning, solverType, type HexFormulation } from '../src/engine/elements.ts'
import { runMesh, type MeshOutput } from '../src/engine/mesh.ts'
import { hexCornerScaledJacobian } from '../src/engine/quality.ts'
import { withDefaults, type MeshSettingsInput } from '../src/engine/settings.ts'
import { PYTHON_SKIP, newGmsh, python, quiet, runPythonWorker, SAMPLES } from './helpers.ts'
import { join } from 'node:path'
import { readFileSync } from 'node:fs'

type Mesh = Extract<MeshOutput, { mode: 'mesh' }>
const CUBE = [[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]]
const sj = (pts: number[][]) => hexCornerScaledJacobian(Int32Array.from([0, 1, 2, 3, 4, 5, 6, 7]), 8, Float64Array.from(pts.flat()))[0]

test('default linear hex is C3D8, C3D8I only when asked for', () => {
  assert.equal(solverType('C3D8'), 'C3D8')
  assert.equal(solverType('C3D8', 'incompatible'), 'C3D8I')
  assert.equal(solverType('C3D20'), 'C3D20R')
  assert.equal(hexFormulationWarning(['C3D8'], 'default'), LINEAR_HEX_DEFAULT_WARNING)
  assert.equal(hexFormulationWarning(['C3D8'], 'incompatible'), LINEAR_HEX_INCOMPATIBLE_WARNING)
  assert.equal(hexFormulationWarning(['C3D8'], 'full'), null)
  assert.equal(hexFormulationWarning(['C3D20'], 'default'), null)
})

test('formulation names and warnings match the Python twin', { skip: PYTHON_SKIP }, () => {
  const cases: [string[], HexFormulation][] = []
  for (const types of [['C3D8'], ['C3D8', 'C3D6'], ['C3D20'], ['C3D10']]) for (const f of ['default', 'full', 'reduced', 'incompatible'] as HexFormulation[]) cases.push([types, f])
  const theirs = python('import json,sys\nfrom mesh0_mesher.worker.elements import hex_formulation_warning, solver_type\n'
    + 'print(json.dumps([[hex_formulation_warning(t, f), solver_type(t[0], f)] for t, f in json.load(sys.stdin)]))', cases) as [string | null, string][]
  assert.deepEqual(cases.map(([t, f]) => [hexFormulationWarning(t, f), solverType(t[0], f)]), theirs)
  assert.deepEqual(HEX_CORNER_STENCIL, python('import json\nfrom mesh0_mesher.worker.elements import HEX_CORNER_STENCIL\nprint(json.dumps(HEX_CORNER_STENCIL))', null))
})

test('corner scaled Jacobian of simple shapes', () => {
  assert.ok(Math.abs(sj(CUBE) - 1) < 1e-12)
  assert.ok(Math.abs(sj(CUBE.map(([x, y, z]) => [3 * x, 0.5 * y, 7 * z])) - 1) < 1e-12)
  assert.ok(Math.abs(sj(CUBE.map(([x, y, z]) => [x + z, y, z])) - Math.SQRT1_2) < 1e-12)
  const flat = CUBE.map((p) => [...p]); flat[6] = [...flat[2]]
  assert.equal(sj(flat), 0)
  const inv = [4, 5, 6, 7, 0, 1, 2, 3].map((i) => CUBE[i])
  assert.ok(Math.abs(sj(inv) + 1) < 1e-12)
})

test('corner scaled Jacobian matches the Python twin on random hexes', { skip: PYTHON_SKIP }, () => {
  let seed = 7
  const rnd = () => ((seed = (seed * 1103515245 + 12345) % 2 ** 31) / 2 ** 31 - 0.5) * 0.8
  const coords: number[] = []
  for (let e = 0; e < 200; e++) for (const p of CUBE) coords.push(p[0] + rnd(), p[1] + rnd(), p[2] + rnd())
  const corners = Int32Array.from({ length: 200 * 8 }, (_, i) => i)
  const ours = Array.from(hexCornerScaledJacobian(corners, 8, Float64Array.from(coords)))
  const theirs = python('import json,sys\nimport numpy as np\nfrom mesh0_mesher.worker.quality import hex_corner_scaled_jacobian\n'
    + 'c=np.array(json.load(sys.stdin)).reshape(-1,3)\nprint(json.dumps(hex_corner_scaled_jacobian(np.arange(len(c)).reshape(-1,8), c).tolist()))', coords) as number[]
  assert.equal(ours.length, theirs.length)
  ours.forEach((v, i) => assert.ok(Math.abs(v - theirs[i]) < 1e-12, `${i}: ${v} != ${theirs[i]}`))
  assert.ok(ours.some((v) => v < 0) && ours.some((v) => v > 0.5)) // the sample covers folded and good hexes
})

async function mesh(settings: MeshSettingsInput): Promise<Mesh> {
  const { gmsh } = await newGmsh()
  const s = withDefaults(settings)
  s.global_settings.threads = 1
  const source = new Uint8Array(readFileSync(join(SAMPLES, 'bracket.step')))
  return runMesh(gmsh, { filename: 'bracket.step', source, settings: s, mode: 'mesh', bodyNames: { 1: 'Main' }, meshName: 't' }, quiet) as Mesh
}

type Stat = { name: string; min: number; max: number; std?: number }
const jacobian = (q: Stat[]) => { const j = q.find((m) => m.name === 'jacobian')!; return { ...j, std: j.std ?? 0 } }

test('bracket: default linear hex is C3D8 with a varying Jacobian, same as the Python worker', { skip: PYTHON_SKIP }, async () => {
  const global = { element_type: 'hexahedral' as const, element_order: 1 as const, fineness: 0.2, threads: 1 }
  const r = await mesh({ global_settings: global })
  assert.deepEqual(Object.keys(r.summary.element_counts), ['C3D8'])
  assert.ok(r.summary.warnings.includes(LINEAR_HEX_DEFAULT_WARNING))
  const j = jacobian(r.summary.quality)
  assert.ok(j.std > 0.01 && j.min > 0 && j.min < 0.2327 && j.max > 0.2327, JSON.stringify(j))
  const py = runPythonWorker('mesh_worker', { source_path: join(SAMPLES, 'bracket.step'), filename: 'bracket.step', settings: { global_settings: global }, mode: 'mesh', body_names: { 1: 'Main' }, mesh_name: 't' })
  const ps = (py.result as { summary: { element_counts: Record<string, number>; warnings: string[]; quality: Stat[] } }).summary
  assert.deepEqual(Object.keys(ps.element_counts), ['C3D8'])
  assert.ok(ps.warnings.includes(LINEAR_HEX_DEFAULT_WARNING))
  const pj = jacobian(ps.quality)
  // the two engines mesh with the same gmsh settings; allow small differences from gmsh builds
  assert.ok(Math.abs(pj.max - j.max) < 0.05 && Math.abs(pj.std - j.std) < 0.05, `${JSON.stringify(pj)} vs ${JSON.stringify(j)}`)
})

test('bracket: explicit incompatible writes C3D8I with a warning', async () => {
  const r = await mesh({ global_settings: { element_type: 'hexahedral', element_order: 1, fineness: 0.2, hex_formulation: 'incompatible' } })
  assert.deepEqual(Object.keys(r.summary.element_counts), ['C3D8I'])
  assert.ok(r.summary.warnings.includes(LINEAR_HEX_INCOMPATIBLE_WARNING))
})
