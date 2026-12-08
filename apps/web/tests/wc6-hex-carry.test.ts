/** Wave C PR-C6: what the app says about the swept bodies this PR adds. The graded source method has its name, a body
 * swept within a recipe step's deviation says so with both numbers, a swept body with many times the hexahedra of its
 * tetrahedral estimate names its thin levels, and rows from before PR-C6 say nothing new. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { bodyHexLine, bodyHexWhy, DENSE_SWEEP_TIMES, denseSweepLine, recipeDeviationLine, rungLabel } from '../src/lib/hexMesh.ts'
import type { MeshBodyRow } from '../src/lib/types.ts'

const swept: MeshBodyRow = { tag: 1, name: 'Body 1', elements: 2673, method: 'sweep', class: 'one_to_one', source_rung: 'graded_quad', layers: 11,
  scaled_jacobian: { min: 0.804, median: 0.996 } }

test('the graded source method is named in the body line', () => {
  assert.equal(rungLabel('graded_quad'), 'graded quads')
  assert.equal(bodyHexLine(swept), 'swept · graded quads · 11 layers · scaled Jacobian min 0.80, median 0.99')
})

test('a body swept within a recipe step says the deviation used and what it got', () => {
  const row: MeshBodyRow = { ...swept, recipe_deviation: 0.003999999894, cad_deviation: 0.004, cad_tolerance: 0.0040044 }
  assert.equal(recipeDeviationLine(row), "Swept within the recipe step's deviation 0.004: nodes up to 0.004 from the CAD.")
  assert.ok(bodyHexWhy(row).includes("recipe step's deviation 0.004"))
  assert.equal(recipeDeviationLine({ recipe_deviation: 0.004 }), "Swept within the recipe step's deviation 0.004.")
})

test('a swept body many times its tetrahedral estimate names its thin levels', () => {
  const row: MeshBodyRow = { ...swept, class: 'stacked', elements: 50842, tet_estimate: { elements: 2965, size: 2.7756, times: 17.15 },
    thin_levels: [{ interval: 2, of: 2, thickness: 0.02, layers: 1, from: 39.98, to: 40 }] }
  assert.equal(denseSweepLine(row), 'About 17 times the 2965 tetrahedra estimated at size 2.78: level 2 of 2 (0.02 thick).')
  assert.ok(bodyHexWhy(row).includes('About 17 times'))
  // under the limit nothing is said, with or without the estimate
  assert.equal(denseSweepLine({ ...row, tet_estimate: { elements: 2965, size: 2.78, times: DENSE_SWEEP_TIMES - 0.1 } }), '')
  assert.equal(denseSweepLine({ ...row, tet_estimate: { elements: 2965, size: 2.78, times: 17 }, thin_levels: [] }), 'About 17 times the 2965 tetrahedra estimated at size 2.78.')
})

test('rows from before PR-C6 say nothing new', () => {
  assert.equal(recipeDeviationLine(swept), '')
  assert.equal(denseSweepLine(swept), '')
  assert.equal(bodyHexWhy(swept), '')
})
