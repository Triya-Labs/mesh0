/** PR-04 (F-6, F-7) in the TypeScript engine, against worker/geometry_io.py and jobs.py: an IGES with an invalid units
 * flag is rejected with a message (or read in the source unit the user sets) instead of trapping the WASM kernel; an import with no shapes is a clear
 * error; surface-only IGES is sewn with a tolerance ladder and the tolerance is reported; a WASM trap gets a readable
 * message. */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { test } from 'node:test'
import { runGeometry } from '../src/engine/geometry.ts'
import { NO_GEOMETRY, crashMessage, igesParams, igesUnits, sewLadder } from '../src/engine/geometryIo.ts'
import { withDefaults } from '../src/engine/settings.ts'
import type { GeometryTopology, HealingSettings } from '../src/lib/types.ts'
import { PYTHON_SKIP, ROOT, diff, newGmsh, python, quiet, runPythonWorker } from './helpers.ts'

const CORPUS = join(ROOT, 'tests/corpus')
const F05 = join(CORPUS, 'F/F05_corrupt_inputs.badunits.iges')
const D01 = join(CORPUS, 'D/D01_bar_format_parity.iges')
const D04 = join(CORPUS, 'D/D04_open_shell_box.step')
const bytes = (p: string) => new Uint8Array(readFileSync(p))
const latin1 = (b: Uint8Array) => new TextDecoder('latin1').decode(b)
const nameOf = (p: string) => p.split('/').pop()!

async function topology(filename: string, source: Uint8Array, healing: Partial<HealingSettings> = {}): Promise<GeometryTopology> {
  const { gmsh } = await newGmsh()
  return runGeometry(gmsh, { filename, source, healing: withDefaults({ healing }).healing }, quiet).topology
}

/** F05 with another units flag / name in its global section, padded so the 72-column records keep their layout. */
function withUnits(flag: string, name: string): Uint8Array {
  const s = latin1(bytes(F05)).replace(',99,5HBOGUS,', `,${`${flag},${name}`.padEnd(10)},`)
  return Uint8Array.from(s, (c) => c.charCodeAt(0))
}

test('global-section parameters, Hollerith strings and custom delimiters', () => {
  assert.deepEqual(igesParams(',,31HOpen CASCADE IGES processor 7.8,2Ha,,1.,;')!.map((p) => p[0]), ['', '', 'Open CASCADE IGES processor 7.8', 'a,', '1.', ''])
  assert.deepEqual(igesParams('1H//1H#/3Hx/y/7/2HMM#')!.map((p) => p[0]), ['/', '#', 'x/y', '7', 'MM'])
  assert.equal(igesParams(',,99Habc;'), null)
})

test('valid units are left alone; invalid ones are rewritten as mm', () => {
  assert.deepEqual(igesUnits(bytes(D01)), { fixed: null, unit: 'mm', problem: null })
  for (const [flag, name, unit] of [['1', '4HINCH', 'in'], ['3', '4HINCH', 'in'], ['3', '2HCM', 'cm'], ['6', '1HM', 'm'], ['', '', 'in']]) {
    assert.equal(igesUnits(withUnits(flag, name)).unit, unit, `${flag} ${name}`)
  }
  for (const [flag, name] of [['99', '5HBOGUS'], ['3', '6HPARSEC'], ['0', '2HMM'], ['x', '']]) {
    const r = igesUnits(withUnits(flag, name))
    assert.ok(r.fixed && r.unit === null && r.problem?.startsWith(`units flag ${flag}`))
    assert.deepEqual(igesUnits(r.fixed), { fixed: null, unit: 'mm', problem: null })
    const lines = latin1(r.fixed).split('\n').filter(Boolean)
    assert.ok(lines.every((l) => l.length === 80))
    const keep = latin1(bytes(F05)).split('\n').filter((l) => 'DP'.includes(l[72] ?? 'x'))
    assert.deepEqual(lines.filter((l) => 'DP'.includes(l[72])), keep)
  }
})

test('units check, rewrite and sew ladder identical to the Python worker', { skip: PYTHON_SKIP }, () => {
  const cases = [['99', '5HBOGUS'], ['3', '6HPARSEC'], ['3', '2HCM'], ['', ''], ['x', '']]
  const inputs = [...cases.map(([f, n]) => latin1(withUnits(f, n))), latin1(bytes(D01))]
  const theirs = python(`
import json, sys
from mesh0_mesher.worker.geometry_io import iges_units, sew_ladder
data = json.load(sys.stdin)
out = []
for s in data["files"]:
    fixed, unit, problem = iges_units(s.encode("latin-1"))
    out.append([fixed.decode("latin-1") if fixed is not None else None, unit, problem])
json.dump({"units": out, "ladders": [sew_ladder(b, d) for b, d in data["ladders"]]}, sys.stdout)
`, { files: inputs, ladders: [[1e-8, 202], [1e-3, 202], [1e-8, 1e-3]] }) as { units: unknown[]; ladders: number[][] }
  const ours = inputs.map((s) => {
    const r = igesUnits(Uint8Array.from(s, (c) => c.charCodeAt(0)))
    return [r.fixed ? latin1(r.fixed) : null, r.unit, r.problem]
  })
  assert.deepEqual(ours, theirs.units)
  assert.equal(diff([sewLadder(1e-8, 202), sewLadder(1e-3, 202), sewLadder(1e-8, 1e-3)], theirs.ladders, 1e-12), null)
})

test('F05: the bad-units IGES is rejected with a message', async () => {
  await assert.rejects(topology(nameOf(F05), bytes(F05)), (e: Error) => e.message.includes("declares an invalid length unit (units flag 99 ('BOGUS'))") && e.message.includes('Set the source unit'))
})

test('F05: with a source unit set, the bad-units IGES is read in that unit', async () => {
  for (const [unit, volume] of [['mm', 1000], ['in', 1000 * 25.4 ** 3]] as const) {
    const t = await topology(nameOf(F05), bytes(F05), { source_unit: unit })
    assert.equal(t.bodies.length, 1)
    assert.ok(Math.abs(t.bodies[0].volume - volume) / volume < 1e-6, `${unit}: ${t.bodies[0].volume}`)
    assert.ok(t.warnings.some((w) => w.includes(`were read as ${unit}, the source unit you set`)))
  }
})

test('D01: the trimmed-surface IGES is sewn into one solid of 78,429.2 mm³', async () => {
  const t = await topology(nameOf(D01), bytes(D01))
  assert.equal(t.bodies.length, 1)
  assert.ok(Math.abs(t.bodies[0].volume - 78429.2) / 78429.2 < 1e-5, String(t.bodies[0].volume))
  assert.ok(t.warnings.some((w) => w.startsWith('Surfaces were sewn into solid bodies during healing (sewing tolerance ')))
})

test('an import with no shapes is a clear error', async () => {
  const step = "ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION((''),'2;1');\nFILE_NAME('e','2020',(''),(''),'','','');\n"
    + "FILE_SCHEMA(('AUTOMOTIVE_DESIGN'));\nENDSEC;\nDATA;\n#1=CARTESIAN_POINT('',(0.,0.,0.));\nENDSEC;\nEND-ISO-10303-21;\n"
  await assert.rejects(topology('empty.step', new TextEncoder().encode(step)), (e: Error) => e.message === NO_GEOMETRY)
})

test('a WASM trap is reported as a kernel crash', () => {
  assert.match(crashMessage('geometry', new WebAssembly.RuntimeError('null function or function signature mismatch'))!, /^The geometry kernel crashed while reading the file\./)
  assert.match(crashMessage('mesh', new WebAssembly.RuntimeError('unreachable'))!, /^The meshing engine crashed\./)
  assert.equal(crashMessage('geometry', new Error('Unsupported geometry format')), null)
})

test('D04: an open box that never closes keeps the faces the healing tolerance left', async () => {
  const t = await topology(nameOf(D04), bytes(D04))
  assert.deepEqual([t.bodies.length, t.stats.faces, t.stats.edges, t.stats.vertices], [0, 5, 13, 9])
  assert.ok(t.warnings.some((w) => w.startsWith('Surfaces could not be sewn into a closed solid')))
})

test('F05 (source unit in), D01 IGES and D04 topologies identical to the Python worker', { skip: PYTHON_SKIP }, async () => {
  const cases: [string, Partial<HealingSettings>][] = [[F05, { source_unit: 'in' }], [D01, {}], [D04, {}]]
  for (const [path, healing] of cases) {
    const ours = await topology(nameOf(path), bytes(path), healing)
    const py = runPythonWorker('geometry_worker', { source_path: path, filename: nameOf(path), healing })
    const theirs = JSON.parse(readFileSync(join(py.out, 'topology.json'), 'utf8'))
    assert.equal(diff(ours, theirs, 1e-7), null, nameOf(path))
  }
})
