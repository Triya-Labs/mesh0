/** Wave D PR-D6: the connection manager's side of the page (server). What "Idealise selected" writes into
 * `settings.connections` (one choice per size class, the preload rule shown next to it), what the interface table
 * lists and writes, when a mesh counts as out of date, and the line of a mesh made with connections. Settings without
 * an entry (saved before PR-D6, or by the in-browser engine) read as nothing idealised. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { acceptedBolts, bodiesLeftOut, choiceKey, connectionsActive, connectionsKey, connectionsOf, defaultPreload, interfaceRows, meshConnectionsLine, sizeClass, withFriction, withIdealised, withInterface, withPreload, withoutIdealised } from '../src/lib/connections.ts'
import { meshStaleness } from '../src/lib/meshStatus.ts'
import type { ConnectionReport, EntityRef, FastenerGroup, FastenerReport, GeometryTopology, Interface, MeshSettings, MeshSummary } from '../src/lib/types.ts'

const group = (over: Partial<FastenerGroup>): FastenerGroup => ({
  id: 1, kind: 'bolt_nut', joint: true, label: 'Hex_bolt_M10x40: Flange_A + Flange_B', bolt: 3, washers: [5, 6], washers_head: [5], nut: 7, insert: null,
  clamped: [1, 2], threaded: null, loose: [], bodies: [3, 5, 6, 7], axis: { point: [56, 0, -14], direction: [0, 0, 1] }, shank_radius: 5, shank_length: 40,
  head_radius: 9.2376, grip_length: 24, gap: 0, countersunk: false, drive: true, preselected: true, bearing: [],
  evidence: { name: '', shape: '', context: '' }, ...over,
})
const g1 = group({})
const g2 = group({ id: 2, bolt: 4, bodies: [4, 8, 9, 10] })
const stud = group({ id: 3, kind: 'stud_nut', bolt: 11, washers: [], nut: 12, bodies: [11, 12] })
const m3 = group({ id: 4, kind: 'screw', bolt: 13, shank_radius: 1.5, washers: [], nut: null, bodies: [13] })
const seated = group({ id: 5, kind: 'seated_screw', joint: false, bolt: 14, shank_radius: 1.5, washers: [], nut: null, clamped: [], bodies: [14] })
const report = { status: 'done', groups: [g1, g2, stud, m3, seated], candidates: [] } as unknown as FastenerReport
const ref = (tag: number): EntityRef => ({ dim: 3, tag })
const iface = (over: Partial<Interface>): Interface => ({ id: 'contact-1-2', kind: 'contact', body_a: 1, body_b: 2, face_tags: [270], area: 100, volume: 0, overlap_bodies: [], ...over })
const none = {} as Pick<MeshSettings, 'connections'>

test('settings without an entry read as nothing idealised', () => {
  assert.deepEqual(connectionsOf(none), { fasteners: [], interfaces: [], interface_default: 'as_imported', friction: 0 })
  assert.equal(connectionsActive(none), false)
  assert.equal(connectionsActive({ connections: { fasteners: [], interfaces: [] } }), false)
  assert.equal(acceptedBolts(none).size, 0)
  assert.equal(JSON.stringify(connectionsKey(none)), JSON.stringify(connectionsKey({ connections: { fasteners: [], interfaces: [], interface_default: 'as_imported', friction: 0.3 } })))
})

test('the preload rule is 75 % of the proof load of class 8.8, to three figures', () => {
  assert.equal(defaultPreload(10, 'mm'), 25200)      // 0.75 x 580 MPa x 58.0 mm2 = 25,230 N
  assert.equal(defaultPreload(0.010, 'm'), 25200)
  assert.equal(defaultPreload(3, 'mm'), 2190)        // 0.75 x 580 x 5.03
  assert.equal(defaultPreload(20, 'mm'), 110000)     // 0.75 x 600 x 245 = 110,250
  assert.ok(defaultPreload(9, 'mm') > defaultPreload(8, 'mm') && defaultPreload(9, 'mm') < defaultPreload(10, 'mm'))
  assert.equal(sizeClass(g1, 'mm'), 'M10')
  assert.equal(sizeClass({ shank_radius: 0.0015 }, 'm'), 'M3')
  assert.equal(sizeClass({ shank_radius: 2.1 }, 'mm'), 'M4.2')
})

test('Idealise selected: one choice per size class and kind, nothing twice, and the way back', () => {
  const a = withIdealised(none, [g1, g2, stud, m3, seated], 'mm', ref)
  assert.deepEqual(a.fasteners.map((f) => [f.id, f.name, f.bolts.map((b) => b.tag), f.preload]), [
    ['fst_M10_bolt_nut', 'M10 bolts', [3, 4], null], ['fst_M10_stud_nut', 'M10 studs', [11], null],
    ['fst_M3_screw', 'M3 screws', [13], null], ['fst_M3_seated_screw', 'M3 screws that hold nothing', [14], null]])
  assert.equal(choiceKey(g1, 'mm'), 'fst_M10_bolt_nut')
  const s = { connections: a }
  assert.equal(connectionsActive(s), true)
  assert.deepEqual([...acceptedBolts(s).keys()], [3, 4, 11, 13, 14])
  assert.deepEqual(withIdealised(s, [g1, g2], 'mm', ref), a)                       // already accepted: unchanged
  assert.deepEqual([...bodiesLeftOut(s, report)].sort((x, y) => x - y), [3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14])
  const p = withPreload(s, 'fst_M10_bolt_nut', 30000)
  assert.equal(p.fasteners[0].preload, 30000)
  assert.equal(withPreload({ connections: p }, 'fst_M10_bolt_nut', null).fasteners[0].preload, null)
  const b = withoutIdealised({ connections: p }, [3])
  assert.deepEqual(b.fasteners[0].bolts.map((x) => x.tag), [4])
  assert.equal(b.fasteners[0].preload, 30000)
  assert.deepEqual(withoutIdealised({ connections: b }, [4, 11, 13, 14]).fasteners, [])
  // a later bolt of the same size joins the choice that exists, and keeps its preload
  assert.deepEqual(withIdealised({ connections: b }, [g1], 'mm', ref).fasteners[0].bolts.map((x) => x.tag), [4, 3])
})

test('the interface table: pairs that keep their own faces have a choice, shared nodes have none', () => {
  const topo = { fasteners: report, interfaces: [iface({}), iface({ id: 'contact-1-5', body_b: 5 }),
    iface({ id: 'contact-1-20', body_b: 20, tied: true, faces_a: [3], faces_b: [40], face_tags: [3, 40] }),
    iface({ id: 'contact-2-21', body_a: 2, body_b: 21, faces_a: [8], faces_b: [44], face_tags: [8, 44] }),
    iface({ id: 'overlap-1-9', kind: 'overlap', body_b: 9 })] } as unknown as GeometryTopology
  const rows = interfaceRows(topo, none)
  assert.deepEqual(rows.map((r) => [r.id, r.separate, r.imported, r.kind, r.chosen]), [
    ['contact-1-2', false, 'none', 'none', false], ['contact-1-5', false, 'none', 'none', false],
    ['contact-1-20', true, 'tie', 'tie', false], ['contact-2-21', true, 'none', 'none', false]])
  // an accepted fastener takes its bodies out: their pairs are no interfaces of the deck
  const idealised = { connections: withIdealised(none, [g1], 'mm', ref) }
  assert.deepEqual(interfaceRows(topo, idealised).map((r) => r.id), ['contact-1-2', 'contact-1-20', 'contact-2-21'])
  const c = withInterface(none, rows[2], 'contact', ref, 'A ↔ B')
  assert.deepEqual(c.interfaces, [{ id: 'ifc_1_20', name: 'A ↔ B', enabled: true, body_a: { dim: 3, tag: 1 }, body_b: { dim: 3, tag: 20 }, kind: 'contact', friction: null }])
  const withC = { connections: withFriction({ connections: c }, 0.2) }
  const again = interfaceRows(topo, withC)[2]
  assert.deepEqual([again.kind, again.chosen, again.friction], ['contact', true, 0.2])
  assert.equal(connectionsActive(withC), true)
  // choosing what the deck writes anyway removes the choice
  assert.deepEqual(withInterface(withC, rows[2], 'tie', ref).interfaces, [])
  assert.deepEqual(withInterface(none, rows[3], 'none', ref).interfaces, [])
  assert.equal(withInterface(none, rows[3], 'tie', ref).interfaces[0].kind, 'tie')
  // "contact everywhere": every pair with its own faces, never the shared ones
  const all = { connections: { fasteners: [], interfaces: [], interface_default: 'contact' as const, friction: 0.1 } }
  assert.deepEqual(interfaceRows(topo, all).map((r) => [r.kind, r.friction]), [['none', null], ['none', null], ['contact', 0.1], ['contact', 0.1]])
})

test('a mesh is out of date when the connections change, and only then', () => {
  const base = { global_settings: {}, healing: {}, sizing_controls: [], inflation_controls: [], refinement_regions: [], named_selections: [], virtual_topology: [], bodies: [] } as unknown as MeshSettings
  const mesh = { geometry_hash: 'h', settings: base } as unknown as MeshSummary
  assert.equal(meshStaleness(mesh, 'h', base).outOfDate, false)
  assert.equal(meshStaleness(mesh, 'h', { ...base, connections: { fasteners: [], interfaces: [] } }).outOfDate, false)
  const a = withIdealised(none, [g1], 'mm', ref)
  const st = meshStaleness(mesh, 'h', { ...base, connections: a })
  assert.equal(st.outOfDate, true)
  assert.deepEqual(st.reasons, ['Connections changed (idealised fasteners, preloads or interfaces)'])
  const made = { geometry_hash: 'h', settings: { ...base, connections: a } } as unknown as MeshSummary
  assert.equal(meshStaleness(made, 'h', { ...base, connections: a }).outOfDate, false)
  assert.equal(meshStaleness(made, 'h', { ...base, connections: withPreload({ connections: a }, 'fst_M10_bolt_nut', 20000) }).outOfDate, true)
  assert.equal(meshStaleness(made, 'h', { ...base, connections: withFriction({ connections: a }, 0.3) }).outOfDate, false)   // no contact: friction is not used
})

test('the line of a mesh made with connections', () => {
  const fmt = (n: number) => n.toLocaleString('en-US')
  const summary = { bolts: 9, couplings: 18, pretension_nodes: 9, bodies_left_out: 34, left_out_only: 0, contact_pairs: 1, ties: 0, preload_total: 226800, removed_volume: 55817.4, not_idealised: 0 }
  const r = { summary, units: 'mm' } as unknown as ConnectionReport
  assert.equal(meshConnectionsLine({ connections: r }, fmt), '9 beam bolts (226,800 N preload in total) · 34 fastener bodies left out (55,817 mm³) · 1 contact pair')
  assert.equal(meshConnectionsLine({ connections: { ...r, summary: { ...summary, bolts: 1, bodies_left_out: 1, contact_pairs: 0, ties: 2, not_idealised: 1, preload_total: 2190, removed_volume: 12 } } }, fmt),
    '1 beam bolt (2,190 N preload in total) · 1 fastener body left out (12 mm³) · 2 ties · 1 not idealised')
  assert.equal(meshConnectionsLine({ connections: null }, fmt), null)
  assert.equal(meshConnectionsLine({}, fmt), null)
})
