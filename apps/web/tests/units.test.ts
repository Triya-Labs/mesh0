/** Units and scale on import (STEP declared unit, source-unit override, model unit, extra scale), in the TypeScript
 * engine and against the Python worker. */
import assert from 'node:assert/strict'
import { readFileSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { test } from 'node:test'
import { runGeometry } from '../src/engine/geometry.ts'
import { resolveScale } from '../src/engine/geometryIo.ts'
import { runMesh, type MeshOutput } from '../src/engine/mesh.ts'
import { healingWithDefaults, withDefaults } from '../src/engine/settings.ts'
import type { HealingSettings } from '../src/lib/types.ts'
import { PYTHON_SKIP, diff, newGmsh, quiet, runPythonWorker, sample, tmp } from './helpers.ts'

/** bracket.step with its header declaring metres instead of millimetres (same numbers). */
function metresBracket(): Uint8Array {
  const text = new TextDecoder('latin1').decode(sample('bracket.step'))
  assert.ok(text.includes('SI_UNIT(.MILLI.,.METRE.)'))
  const out = text.replace('SI_UNIT(.MILLI.,.METRE.)', 'SI_UNIT($,.METRE.)')
  return Uint8Array.from(out, (c) => c.charCodeAt(0))
}

const CASES: [string, Partial<HealingSettings>, number, string, number][] = [
  ['declared metres are converted to mm', {}, 120000, 'mm', 1],
  ['model unit metres', { target_unit: 'm' }, 120, 'm', 0.001],
  ['file unit override (modelled in mm, declared m)', { source_unit: 'mm' }, 120, 'mm', 0.001],
  ['extra scale factor', { scale_factor: 0.5 }, 60000, 'mm', 0.5],
]

test('resolveScale', () => {
  const h = (p: Partial<HealingSettings>) => healingWithDefaults(p)
  assert.equal(resolveScale('.step', 'm', h({})).scale, 1)
  assert.equal(resolveScale('.step', null, h({ source_unit: 'in' })).scale, 25.4)
  assert.equal(resolveScale('.stl', null, h({ source_unit: 'm', target_unit: 'm' })).scale, 1)
  assert.equal(resolveScale('.brep', null, h({ source_unit: 'cm' })).scale, 10)
  assert.equal(resolveScale('.step', 'in', h({ target_unit: 'm' })).scale, 0.001)
})

for (const [label, healing, x, units, scale] of CASES) {
  test(`units: ${label}`, async () => {
    const { gmsh } = await newGmsh()
    const t = runGeometry(gmsh, { filename: 'bracket_m.step', source: metresBracket(), healing: healingWithDefaults(healing) }, quiet).topology
    assert.equal(t.source_units, 'm')
    assert.equal(t.units, units)
    assert.ok(Math.abs((t.scale_applied ?? 1) - scale) < 1e-12)
    assert.ok(Math.abs(t.bbox[3] - t.bbox[0] - x) / x < 1e-6, `x extent ${t.bbox[3] - t.bbox[0]}`)
    assert.equal(t.bodies[0].inertia?.length, 9)
    assert.ok((t.bodies[0].inertia?.[0] ?? 0) > 0)
  })

  test(`units: ${label} - identical to the Python worker`, { skip: PYTHON_SKIP }, async () => {
    const { gmsh } = await newGmsh()
    const source = metresBracket()
    const ours = runGeometry(gmsh, { filename: 'bracket_m.step', source, healing: healingWithDefaults(healing) }, quiet).topology
    const path = join(tmp(), 'bracket_m.step')
    writeFileSync(path, source)
    const py = runPythonWorker('geometry_worker', { source_path: path, filename: 'bracket_m.step', healing })
    const theirs = JSON.parse(readFileSync(join(py.out, 'topology.json'), 'utf8'))
    assert.equal(diff(ours, theirs, 1e-7), null)
  })
}

test('deck states the unit system and carries model-unit coordinates', async () => {
  const { gmsh } = await newGmsh()
  const s = withDefaults({ healing: { target_unit: 'm' }, global_settings: { element_order: 1, fineness: 0.1 } })
  s.global_settings.threads = 1
  const r = runMesh(gmsh, { filename: 'bracket_m.step', source: metresBracket(), settings: s, mode: 'mesh', bodyNames: {}, meshName: 't' }, quiet) as Extract<MeshOutput, { mode: 'mesh' }>
  const deck = r.inp.join('')
  assert.ok(deck.includes('** Units: m (length). Consistent set: m, N, Pa, kg, s'))
  const nodes = deck.split('*NODE')[1].split('\n*')[0].trim().split('\n').slice(1)
  const xs = nodes.map((l) => Number(l.split(',')[1]))
  assert.ok(Math.abs(Math.max(...xs) - 120) < 0.12, `max x ${Math.max(...xs)}`)
})
