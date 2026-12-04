/** PR-01 (F-5, F-11, F-12): the declared STEP length unit is read from GLOBAL_UNIT_ASSIGNED_CONTEXT, and a source_unit
 * override is applied on top of OpenCASCADE's own conversion exactly once. Twin of test_m1_pr01_step_units.py. */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { test } from 'node:test'
import { runGeometry } from '../src/engine/geometry.ts'
import { detectStepUnits, parseStepLengthUnit, resolveScale, unitWarnings } from '../src/engine/geometryIo.ts'
import { healingWithDefaults } from '../src/engine/settings.ts'
import type { HealingSettings } from '../src/lib/types.ts'
import { PYTHON_SKIP, ROOT, diff, newGmsh, python, quiet, runPythonWorker } from './helpers.ts'

const corpus = (p: string) => new Uint8Array(readFileSync(join(ROOT, 'tests/corpus', p)))
const D02 = 'D/D02_cube_in_inches.step'

function step(units: string, ctx = '#346,#347,#348', extra = ''): string {
  return `ISO-10303-21;
HEADER;
FILE_DESCRIPTION(('SI_UNIT(.MILLI.,.METRE.) in a string; #9 = x;'),'2;1');
ENDSEC;
DATA;
#10 = PRODUCT('cube','cube','',(#8));
#345 = ( GEOMETRIC_REPRESENTATION_CONTEXT(3)
GLOBAL_UNCERTAINTY_ASSIGNED_CONTEXT((#349)) GLOBAL_UNIT_ASSIGNED_CONTEXT
((${ctx})) REPRESENTATION_CONTEXT('Context #1',
  '3D Context with UNIT and UNCERTAINTY') );
${units}
#347 = ( NAMED_UNIT(*) PLANE_ANGLE_UNIT() SI_UNIT($,.RADIAN.) );
#348 = ( NAMED_UNIT(*) SI_UNIT($,.STERADIAN.) SOLID_ANGLE_UNIT() );
${extra}
ENDSEC;
END-ISO-10303-21;
`
}

const INCH = `#346 = ( CONVERSION_BASED_UNIT('INCH',#351) LENGTH_UNIT() NAMED_UNIT(#353) );
#351 = LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(25.4),#352);
#352 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );`

const CASES: [string, string, number][] = [
  ['inch (MILLI base unit listed after)', INCH, 25.4],
  ['millimetre', '#346 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );', 1],
  ['metre', '#346 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT($,.METRE.) );', 1000],
  ['centimetre', '#346 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.CENTI.,.METRE.) );', 10],
  ['micrometre', '#346 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MICRO.,.METRE.) );', 1e-3],
  ['foot', INCH.replace("'INCH'", "'FOOT'").replace('25.4', '304.8'), 304.8],
  ['unnamed conversion unit (0.5 in) via its measure', `#346 = ( CONVERSION_BASED_UNIT('HALF_INCH',#351) LENGTH_UNIT() NAMED_UNIT(#353) );
#351 = LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(5.D-1),#352);
#352 = ( CONVERSION_BASED_UNIT('INCH',#354) LENGTH_UNIT() NAMED_UNIT(#353) );
#354 = LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(25.4),#355);
#355 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );`, 12.7],
]

const near = (a: number | null, b: number) => a !== null && Math.abs(a - b) <= 1e-9 * Math.abs(b)

for (const [label, units, mm] of CASES) {
  test(`STEP length unit: ${label}`, () => assert.ok(near(parseStepLengthUnit(step(units)), mm), String(parseStepLengthUnit(step(units)))))
}

test('STEP length unit: context order and other unit instances do not matter', () => {
  assert.ok(near(parseStepLengthUnit(step(INCH, '#347,#348,#346')), 25.4))
  assert.ok(near(parseStepLengthUnit(step(INCH, undefined, '#900 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );')), 25.4))
  assert.ok(near(parseStepLengthUnit(step(INCH).replace('GLOBAL_UNIT_ASSIGNED_CONTEXT', 'SOME_OTHER_CONTEXT')), 25.4))
  assert.equal(parseStepLengthUnit("ISO-10303-21;\nDATA;\n#1 = CARTESIAN_POINT('',(0.,0.,0.));\nENDSEC;"), null)
})

test('STEP length unit: corpus files', () => {
  assert.equal(detectStepUnits(corpus(D02)), 'in') // F-5: was 'mm'
  assert.equal(detectStepUnits(corpus('D/D03_cube_in_metres.step')), 'm')
  assert.equal(detectStepUnits(corpus('A/A01_cube_100.step')), 'mm')
})

test('STEP length unit: identical to the Python parser', { skip: PYTHON_SKIP }, () => {
  const texts = [...CASES.map(([, u]) => step(u)), new TextDecoder('latin1').decode(corpus(D02))]
  const theirs = python('import sys, json\nfrom mesh0_mesher.worker.geometry_io import parse_step_length_unit\n'
    + 'print(json.dumps([parse_step_length_unit(t) for t in json.load(sys.stdin)]))', texts) as (number | null)[]
  texts.forEach((t, i) => assert.equal(diff(parseStepLengthUnit(t), theirs[i], 1e-12), null))
})

const h = (p: Partial<HealingSettings>) => healingWithDefaults(p)

test('resolveScale: inch file is converted once', () => {
  assert.equal(resolveScale('.step', 'in', h({})).scale, 1)
  assert.equal(resolveScale('.step', 'in', h({ source_unit: 'in' })).scale, 1)
  assert.ok(near(resolveScale('.step', 'in', h({ source_unit: 'mm' })).scale, 1 / 25.4))
})

test('unitWarnings', () => {
  assert.deepEqual(unitWarnings('.step', 'in', h({})), [])
  assert.deepEqual(unitWarnings('.step', 'in', h({ source_unit: 'in' })), [])
  assert.deepEqual(unitWarnings('.stl', null, h({ source_unit: 'in' })), [])
  const w = unitWarnings('.step', 'in', h({ source_unit: 'mm' }))
  assert.equal(w.length, 1)
  assert.ok(w[0].includes('undoes that in conversion') && w[0].includes('0.0393701'), w[0])
  assert.ok(unitWarnings('.step', 'mm', h({ source_unit: 'in' }))[0].includes('rescales the model by 25.4'))
  assert.ok(unitWarnings('.step', 'other', h({}))[0].includes('does not recognise'))
})

const IMPORTS: [Partial<HealingSettings>, number, number][] = [
  [{}, 101.6, 1],
  [{ source_unit: 'in' }, 101.6, 1], // F-12: was 2580.64 mm
  [{ source_unit: 'mm' }, 4, 1 / 25.4], // F-11: was 101.6 mm
]

for (const [healing, edge, scale] of IMPORTS) {
  const label = JSON.stringify(healing)
  test(`D02 import ${label}`, async () => {
    const { gmsh } = await newGmsh()
    const t = runGeometry(gmsh, { filename: 'D02.step', source: corpus(D02), healing: h(healing) }, quiet).topology
    assert.equal(t.source_units, 'in')
    assert.ok(near(t.scale_applied ?? NaN, scale), String(t.scale_applied))
    assert.ok(Math.abs(t.bbox[3] - t.bbox[0] - edge) <= 1e-6 * edge, `edge ${t.bbox[3] - t.bbox[0]}`)
    assert.equal(t.warnings.some((w) => w.includes('undoes that in conversion')), healing.source_unit === 'mm')
  })

  test(`D02 import ${label} - identical to the Python worker`, { skip: PYTHON_SKIP }, async () => {
    const { gmsh } = await newGmsh()
    const ours = runGeometry(gmsh, { filename: 'D02_cube_in_inches.step', source: corpus(D02), healing: h(healing) }, quiet).topology
    const py = runPythonWorker('geometry_worker', { source_path: join(ROOT, 'tests/corpus', D02), filename: 'D02_cube_in_inches.step', healing })
    const theirs = JSON.parse(readFileSync(join(py.out, 'topology.json'), 'utf8'))
    assert.equal(diff(ours, theirs, 1e-7), null)
  })
}
