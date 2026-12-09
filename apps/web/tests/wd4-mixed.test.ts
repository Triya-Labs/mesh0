/** Wave D PR-D4: shells beside solids in the page. A job with some bodies set to "Shell" is a mixed job (the solids stay
 * solids, tied to the shells); a failed volume mesh of thin bodies is offered shells for them instead of the wrap. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { isMixedJob, isShellJob, shellJobNote, shellOfferOnFailure, tieText, withShells } from '../src/lib/shell.ts'
import type { BodyInfo, GeometryTopology, JobDiagnostics } from '../src/lib/types.ts'

const ref = (tag: number) => ({ dim: 3 as const, tag })
const sheet = (tag: number) => ({ tag, name: `Sheet ${tag}`, thin_wall: { class: 'sheet', shell: { offered: true, status: 'shell' } } }) as unknown as BodyInfo
const solid = (tag: number) => ({ tag, name: `Block ${tag}`, thin_wall: { class: 'solid', shell: { offered: false, status: 'refused' } } }) as unknown as BodyInfo
const topo = (...bodies: BodyInfo[]) => ({ bodies }) as unknown as GeometryTopology

test('a shell beside solids is a mixed job', () => {
  const one = { body_methods: [{ method: 'shell' as const, bodies: [ref(1)] }], bodies: [] }
  assert.equal(isMixedJob(one, topo(sheet(1), solid(2))), true)
  assert.equal(isShellJob(one, topo(sheet(1), solid(2))), false)
  assert.equal(shellJobNote(one, topo(sheet(1), solid(2))), null)
  // every meshed body a shell: a shell job, not a mixed one
  assert.equal(isMixedJob(one, topo(sheet(1))), false)
  assert.equal(isMixedJob({ ...one, bodies: [1] }, topo(sheet(1), solid(2))), false)
  // "Shell" on a body without a mid-surface: neither, and the note says so
  const bad = { body_methods: [{ method: 'shell' as const, bodies: [ref(2)] }], bodies: [] }
  assert.equal(isMixedJob(bad, topo(sheet(1), solid(2))), false)
  assert.match(shellJobNote(bad, topo(sheet(1), solid(2)))!, /"Block 2" has no mid-surface/)
  assert.equal(isMixedJob(one, null), false)
})

test('the shell offer on a failed volume mesh', () => {
  const d = { shell: { offered: true, reason: 'volume_mesh_failed', bodies: [1, 3], text: "Mesh the thin bodies as shells: 'Sheet 1', 'Sheet 3' are thin-walled" } } as unknown as JobDiagnostics
  assert.deepEqual(shellOfferOnFailure(d, false)?.bodies, [1, 3])
  assert.equal(shellOfferOnFailure(d, true), null)                 // the frozen browser engine has no shells
  assert.equal(shellOfferOnFailure({} as JobDiagnostics, false), null)
  assert.equal(shellOfferOnFailure(null, false), null)
  // accepting it sets those bodies to "Shell" and keeps the other choices
  const before = [{ id: 'x', method: 'shell' as const, bodies: [ref(5)] }]
  const after = withShells({ body_methods: before }, [ref(1), ref(3)])
  assert.deepEqual(after.flatMap((c) => c.bodies.map((e) => e.tag)).sort(), [1, 3, 5])
  assert.equal(after.every((c) => c.method === 'shell'), true)
})
test('a mixed job says how many contacts are tied', () => {
  const row = (tied: boolean) => ({ shell: 1, shell_name: 'plate', other: 2, other_name: 'frame', kind: 'edge_to_solid', faces: [3], tied, tie: tied ? 'TIE1' : null, reason: tied ? null : 'x' })
  assert.equal(tieText({ mixed: true, interfaces: [row(true), row(true), row(false)] }), ' · 2 ties, 1 contact not tied')
  assert.equal(tieText({ mixed: true, interfaces: [] }), ' · 0 ties')
  assert.equal(tieText({}), '')
})
