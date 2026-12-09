/** Wave D PR-D3: "Shell" per body (server). What the body panel offers from the import's wall report, how the choice
 * is stored in settings.body_methods, when a job with it makes a shell mesh, what a shell mesh says in the mesh panel
 * and the statistics, that the choice makes a mesh out of date, and the triangles the viewer draws for the wall
 * thickness. Reports and meshes from before Wave D show nothing. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { meshStaleness } from '../src/lib/meshStatus.ts'
import { bodyShellLine, isShellJob, massDeltaText, meshShellLine, shellBodies, shellChoiceOf, shellJobNote, shellOffer, shellSolverTypes, wallRows, withShellChoice } from '../src/lib/shell.ts'
import { shellSlab } from '../src/lib/shellSlab.ts'
import { DEFAULT_SETTINGS } from '../src/lib/types.ts'
import type { BodyInfo, EntityRef, GeometryTopology, MeshSettings, MeshShell, MeshSummary, ThinWallInfo } from '../src/lib/types.ts'

const offer: NonNullable<ThinWallInfo['shell']> = {
  offered: true, status: 'shell', face_count: 4, free_edges: 15, junction_edges: 8, area: 13245.4292, thickness: 3,
  thickness_table: [{ thickness: 3, faces: 4, area: 13245.4292 }], volume: 38821.6, shell_volume: 39736.3, mass_delta_percent: 2.353,
  faces: [{ index: 1, type: 'plane', thickness: 3, area: 5874.7, origin_faces: [3, 5] }],
}
const sheet = (tag: number, name = `Body ${tag}`): BodyInfo => ({ tag, name, thin_wall: { class: 'sheet', analysed: true, shell: offer } } as unknown as BodyInfo)
const solid = (tag: number): BodyInfo => ({ tag, name: `Block ${tag}`, thin_wall: { class: 'solid', analysed: true, shell: { offered: false, status: 'refused', reason: { code: 'no_wall_pair', faces: [], count: 0 } } } } as unknown as BodyInfo)
const topo = (...bodies: BodyInfo[]) => ({ bodies } as unknown as GeometryTopology)
const ref = (tag: number): EntityRef => ({ dim: 3, tag })

test('the choice is offered only where the import built a mid-surface', () => {
  assert.equal(shellOffer(sheet(1)), offer)
  assert.equal(shellOffer(solid(1)), null)
  assert.equal(shellOffer({} as BodyInfo), null)                      // a report from before Wave D, or the in-browser engine
  assert.equal(shellOffer({ thin_wall: { class: 'sheet', analysed: true, shell: { offered: false, status: 'refused' } } } as unknown as BodyInfo), null)
  assert.equal(shellOffer(null), null)
})

test('the choice is stored in body_methods and read back; the later entry counts', () => {
  const s0: Pick<MeshSettings, 'body_methods'> = {}
  assert.equal(shellChoiceOf(s0, 1), 'solid')
  const one = withShellChoice(s0, 1, ref(1))
  assert.deepEqual(one, [{ id: 'bdm_shell', name: 'Shell', enabled: true, method: 'shell', bodies: [{ dim: 3, tag: 1 }] }])
  const two = withShellChoice({ body_methods: one }, 2, ref(2))
  assert.deepEqual(two.map((c) => c.bodies.map((e) => e.tag)), [[1, 2]])
  assert.equal(shellChoiceOf({ body_methods: two }, 2), 'shell')
  assert.deepEqual(shellBodies({ body_methods: two }), [1, 2])
  const back = withShellChoice({ body_methods: two }, 1, null)
  assert.deepEqual(shellBodies({ body_methods: back }), [2])
  assert.deepEqual(withShellChoice({ body_methods: back }, 2, null), [])                       // an entry without bodies is dropped
  // an entry switched off does not count, and a later "solid" entry wins
  assert.equal(shellChoiceOf({ body_methods: [{ method: 'shell', enabled: false, bodies: [ref(1)] }] }, 1), 'solid')
  assert.deepEqual(shellBodies({ body_methods: [{ method: 'shell', bodies: [ref(1), ref(2)] }, { method: 'solid', bodies: [ref(2)] }] }), [1])
  // choosing twice does not list the body twice
  assert.deepEqual(withShellChoice({ body_methods: one }, 1, ref(1))[0].bodies, [{ dim: 3, tag: 1 }])
})

test('a job makes a shell mesh only when every body it meshes is a shell', () => {
  const both = { body_methods: [{ method: 'shell' as const, bodies: [ref(1), ref(2)] }], bodies: [] }
  assert.equal(shellJobNote(both, topo(sheet(1), sheet(2))), null)
  assert.equal(isShellJob(both, topo(sheet(1), sheet(2))), true)
  const one = { body_methods: [{ method: 'shell' as const, bodies: [ref(1)] }], bodies: [] }
  // a shell beside a solid (PR-D4): no note, a mixed job, not a shell-only job
  assert.equal(shellJobNote(one, topo(sheet(1), solid(2))), null)
  assert.equal(isShellJob(one, topo(sheet(1), solid(2))), false)
  // the solid body left out of the mesh: a shell job
  assert.equal(isShellJob({ ...one, bodies: [1] }, topo(sheet(1), solid(2))), true)
  // "Shell" kept on a body that has no mid-surface (after a geometry change): the job stays solid
  assert.match(shellJobNote({ body_methods: [{ method: 'shell', bodies: [ref(2)] }], bodies: [2] }, topo(sheet(1), solid(2)))!, /"Block 2" has no mid-surface/)
  assert.equal(shellJobNote({ bodies: [] }, topo(sheet(1))), null)
  assert.equal(isShellJob({ bodies: [] }, topo(sheet(1))), false)
  assert.equal(isShellJob(both, null), false)
})

test('the wall table, the mass delta and the element names', () => {
  assert.deepEqual(wallRows(offer), [{ thickness: 3, faces: 4, area: 13245.4292 }])
  assert.deepEqual(wallRows({ ...offer, thickness_table: undefined, faces: [{ index: 1, type: 'plane', thickness: 2, area: 10, origin_faces: [] }, { index: 2, type: 'plane', thickness: 1, area: 5, origin_faces: [] },
    { index: 3, type: 'plane', thickness: 2, area: 1, origin_faces: [] }] }), [{ thickness: 1, faces: 1, area: 5 }, { thickness: 2, faces: 2, area: 11 }])
  assert.equal(massDeltaText(2.353), '+2.35 %')
  assert.equal(massDeltaText(-0.0045), '−0.0045 %')
  assert.equal(massDeltaText(-5e-14), '0 %')
  assert.equal(massDeltaText(null), '–')
  assert.deepEqual(shellSolverTypes(2, undefined), { quad: 'S8R', tri: 'S6' })
  assert.deepEqual(shellSolverTypes(2, 'full'), { quad: 'S8', tri: 'S6' })
  assert.deepEqual(shellSolverTypes(1, 'default'), { quad: 'S4', tri: 'S3' })
  assert.deepEqual(shellSolverTypes(1, 'reduced'), { quad: 'S4R', tri: 'S3' })
})

const shell: MeshShell = {
  bodies: [{ tag: 1, name: 'Body 1', elements: 1157, quads: 1149, quad_fraction: 1149 / 1157, thickness: 1.5, faces: 6, area: 28977.36, volume: 43466.04, shell_volume: 43466.04,
    mass_delta_percent: 0, free_edges: 6, junction_edges: 0, sections: [{ elset: 'SHELL_Body 1_T1', thickness: 1.5, faces: 6, elements: 1157, area: 28977.36, nodal: false }] }],
  elements: 1157, quads: 1149, triangles: 8, quad_fraction: 1149 / 1157, rules: { requested: 'frontal_delaunay', method: 'mapped_then_frontal_quads', mapped_faces: 3, curved_faces: 0, recombination: 'blossom' },
  normals: { patches: 1, faces_reversed: 0, conflicts: 0, rule: '' }, material: 'MESH0_SHELL_MATERIAL', formulation: 'default', selections: [], nodal_thickness_nodes: 0,
}

test('what a shell mesh says in the mesh panel and in the statistics', () => {
  const num = (v: number) => String(Number(v.toPrecision(4)))
  assert.deepEqual(meshShellLine({ shell }, num), { value: '99.3 % quads', sub: 'wall 1.5 · mass 0 %' })
  const tapered = { ...shell, quad_fraction: 1, bodies: [{ ...shell.bodies[0], shell_volume: 44000, sections: [{ ...shell.bodies[0].sections[0], nodal: true, thickness_min: 1, thickness_max: 2 }] }, shell.bodies[0]] }
  assert.deepEqual(meshShellLine({ shell: tapered }, num), { value: '100 % quads', sub: 'wall 1 to 2, 1.5 · mass +0.61 % · 2 bodies' })
  assert.equal(meshShellLine({ shell: null }, num), null)
  assert.equal(meshShellLine({}, num), null)                                                    // every mesh from before Wave D
  assert.equal(bodyShellLine({ method: 'shell', thickness: 3, mass_delta_percent: 2.353, quad_fraction: 0.9913 }, num), 'shell on the mid-surface, wall 3, 99.1 % quads, mass +2.35 %')
  assert.equal(bodyShellLine({ method: 'sweep' }, num), null)
  assert.equal(bodyShellLine({}, num), null)
})

test('choosing "Shell" for a body makes the mesh out of date, and says why', () => {
  const made = { ...DEFAULT_SETTINGS }
  const m = { geometry_hash: 'h', settings: made } as unknown as MeshSummary
  assert.equal(meshStaleness(m, 'h', made).outOfDate, false)
  const now = { ...made, body_methods: withShellChoice(made, 1, ref(1)) }
  const st = meshStaleness(m, 'h', now)
  assert.equal(st.outOfDate, true)
  assert.deepEqual(st.reasons, ['The bodies meshed as shells changed'])
  // settings saved before Wave D (no body_methods, no shell_formulation) equal the defaults
  const old = { ...made, global_settings: { ...made.global_settings } }
  delete (old as Partial<MeshSettings>).body_methods
  delete old.global_settings.shell_formulation
  assert.equal(meshStaleness({ ...m, settings: old } as MeshSummary, 'h', { ...made, global_settings: { ...made.global_settings, shell_formulation: 'default' } }).outOfDate, false)
  assert.equal(meshStaleness(m, 'h', { ...made, global_settings: { ...made.global_settings, shell_formulation: 'full' } }).outOfDate, true)
})

test('the thickness the viewer draws: both sides of every element and a rim on the free edges', () => {
  // a unit square in the plane z = 0 as two triangles of one quadrilateral, wall 0.2
  const nodes = [0, 0, 0, 1, 0, 0, 1, 1, 0, 0, 1, 0]
  const tris = [0, 1, 2, 0, 2, 3]
  const slab = shellSlab(nodes, tris, [0, 0], [0.2])
  // 2 triangles x 2 sides + 4 free edges x 2 rim triangles; the diagonal is not a free edge
  assert.equal(slab.length, (4 + 8) * 9)
  const z = Array.from(slab).filter((_, i) => i % 3 === 2)
  assert.ok(z.every((v) => Math.abs(Math.abs(v) - 0.1) < 1e-6))
  assert.equal(z.filter((v) => v > 0).length, z.filter((v) => v < 0).length)
  const xy = Array.from(slab).filter((_, i) => i % 3 !== 2)
  assert.ok(xy.every((v) => v === 0 || v === 1))
  // elements without a thickness (0xffffffff: no element; a solid mesh) draw nothing
  assert.equal(shellSlab(nodes, tris, [0xffffffff, 0xffffffff], [0.2]).length, 0)
  assert.equal(shellSlab(nodes, tris, [0, 0], [0]).length, 0)
  // two elements of different thickness: each side at its own half thickness
  const two = shellSlab(nodes, tris, [0, 1], [0.2, 0.4])
  const heights = [...new Set(Array.from(two).filter((_, i) => i % 3 === 2).map((v) => Math.abs(Number(v.toFixed(6)))))].sort()
  assert.deepEqual(heights, [0.1, 0.2])
})
