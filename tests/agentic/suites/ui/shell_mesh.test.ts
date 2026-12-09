/** Wave D PR-D3, UI lane (always the FastAPI backend): "Shell" per body. The body panel of a thin-walled part offers
 * a shell mesh with the wall table and the mass of the shell against the solid; the choice is saved with the project;
 * a mesh job then meshes the mid-surface with shell elements and the mesh panel says so. A solid part is offered
 * nothing.
 *
 * Oracle: the manifest. J01 is the sheet-metal enclosure of tier J: `truth.midsurface` has its wall (1.5), the faces
 * and the area of its mid-surface (closed form, written by the corpus generator) and the mass delta (0). The mesh the
 * API serves must be S8R with a few S6, at least 90 % quadrilaterals, with one shell section at the wall of the
 * truth. A06 is a solid block: no "Shell" in its body panel. The page is read through its test ids. */
import { after, test } from 'node:test'
import { entry, withBrowserLock } from '../../harness/index.ts'
import { ImportFailed, blockedRows, loadCorpus, openUi, row, shot, store, tid, uiResults, waitStore, type Loaded, type UiSession } from './ui_lib.ts'

let s = null as unknown as UiSession
let release: (() => void) | null = null
async function init() {
  if (s) return
  await new Promise<void>((ok) => { void withBrowserLock(() => new Promise<void>((r) => { release = r; ok() })) })
  s = await openUi('server')
}
const T = (name: string, fn: () => Promise<void>) => test(name, async () => { await init(); await fn() })
after(async () => { await s?.close(); release?.(); uiResults().flush() })

const clean = (t: string | null) => (t ?? '').replace(/\s+/g, ' ').trim()

interface Truth { thickness: number; faces: number; free_edges: number; area: number; mass_delta_percent: number }
interface Summary {
  num_elements: number
  num_nodes: number
  dof: number
  element_counts: Record<string, number>
  warnings: string[]
  gates?: { verdict: string }
  per_body: { tag: number; method?: string; thickness?: number; mass_delta_percent?: number }[]
  shell?: { quad_fraction: number; material: string; bodies: { thickness: number; mass_delta_percent: number; faces: number; sections: { thickness: number; elements: number; nodal: boolean }[] }[] }
}

async function generate(): Promise<{ status: string; error: string | null; mesh: string | null }> {
  const n0 = await store<number>(s.page, `(s) => Object.values(s.jobs).filter((j) => j.kind === 'mesh').length`)
  await s.page.locator(tid('generate-mesh')).click()
  return waitStore(s.page, `(s, m, n0) => {
    const mesh = Object.values(s.jobs).filter((j) => j.kind === 'mesh')
    if (mesh.length <= n0) return null
    const last = s.activeJobId ? s.jobs[s.activeJobId] : null
    if (Object.values(s.jobs).some((j) => j.status === 'running' || j.status === 'queued') || !last || last.kind !== 'mesh') return null
    if (last.status === 'succeeded' && (!s.meshBuffers || s.activeMeshId !== (last.result && last.result.mesh_id))) return null
    return { status: last.status, error: last.error || null, mesh: s.activeMeshId }
  }`, n0, 120_000, 400)
}

T('ui/server/shell/J01', async () => {
  const metas = [
    { id: 'ui/server/shell/J01/offer', feature: 'ui.shell_body', geometry: 'J01' },
    { id: 'ui/server/shell/J01/mesh', feature: 'ui.shell_mesh', geometry: 'J01' },
    { id: 'ui/server/shell/J01/back_to_solid', feature: 'ui.shell_body', geometry: 'J01' },
  ]
  let L: Loaded
  try { L = await loadCorpus(s, 'J01') } catch (e) { if (e instanceof ImportFailed) { await blockedRows(metas, e); return } throw e }
  const page = s.page
  const truth = (entry('J01').truth as unknown as { midsurface: { bodies: Truth[] } }).midsurface.bodies[0]
  const body = L.topo.bodies[0].tag
  const panel = page.locator(tid('body-shell'))
  const chosen = () => store<{ method: string; enabled?: boolean; bodies: number[] }[]>(page, `(s) => (s.settings.body_methods ?? []).map((c) => ({ method: c.method, enabled: c.enabled, bodies: c.bodies.map((e) => e.tag) }))`)

  // the offer: the wall table and the mass delta of the manifest, the body still a solid; then "Shell" is chosen and saved
  await row(s, metas[0], async () => {
    await page.locator(tid('outline-body', { 'body-tag': body })).click()
    await panel.waitFor({ state: 'visible', timeout: 10_000 })
    const before = { value: await panel.getAttribute('data-value'), thickness: Number(await panel.getAttribute('data-thickness')), faces: Number(await panel.getAttribute('data-faces')),
      mass_delta: Number(await panel.getAttribute('data-mass-delta')) }
    const walls = page.locator(tid('body-shell-wall'))
    const table = []
    for (let k = 0; k < await walls.count(); k++) table.push({ thickness: Number(await walls.nth(k).getAttribute('data-thickness')), faces: Number(await walls.nth(k).getAttribute('data-faces')), area: Number(await walls.nth(k).getAttribute('data-area')), text: clean(await walls.nth(k).textContent()) })
    const mass = clean(await page.locator(tid('body-shell-mass-delta')).textContent())
    const edges = clean(await page.locator(tid('body-shell-edges')).textContent())
    const ev1 = await shot(page, 'server-J01-shell-offer')
    await page.locator(tid('body-shell-method')).getByRole('button', { name: 'Shell' }).click()
    await page.locator(tid('body-shell-method', { value: 'shell' })).waitFor({ state: 'visible', timeout: 5_000 })
    await waitStore(page, `(s) => !s.settingsDirty`)
    const saved = (await s.driver.getSettings(L.pid) as unknown as { body_methods?: { method: string; bodies: { tag: number }[] }[] }).body_methods ?? []
    const note = await page.locator(tid('body-shell-note')).count()
    const chip = clean(await page.locator(tid('generate-element')).textContent())      // the Generate card names the shell element
    const expected = { before: { value: 'solid', thickness: truth.thickness, faces: truth.faces, mass_delta: truth.mass_delta_percent },
      table: [{ thickness: truth.thickness, faces: truth.faces, area: truth.area }], mass_says: 'of the solid', edges_says: `${truth.faces} faces · ${truth.free_edges} free edges`,
      saved: [{ method: 'shell', bodies: [body] }], note: 0, generate_card: 'S8R' }
    const ok = before.value === 'solid' && before.thickness === truth.thickness && before.faces === truth.faces && Math.abs(before.mass_delta - truth.mass_delta_percent) < 1e-6
      && table.length === 1 && table[0].thickness === truth.thickness && table[0].faces === truth.faces && Math.abs(table[0].area - truth.area) / truth.area < 1e-6
      && mass.includes('of the solid') && edges.includes(expected.edges_says)
      && saved.length === 1 && saved[0].method === 'shell' && saved[0].bodies.map((b) => b.tag).join() === String(body) && note === 0 && chip === 'S8R'
      && JSON.stringify(await chosen()) === JSON.stringify([{ method: 'shell', enabled: true, bodies: [body] }])
    return { status: ok ? 'pass' : 'fail', expected, actual: { before, table, mass, edges, saved, note, generate_card: chip }, evidence: [ev1, await shot(page, 'server-J01-shell-chosen')] }
  })

  // the mesh: shell elements on the mid-surface, the wall in the section, the tile of the mesh panel and the statistics row
  await row(s, metas[1], async () => {
    const job = await generate()
    if (job.status !== 'succeeded' || !job.mesh) return { status: 'fail', expected: { mesh_job: 'succeeded' }, actual: job }
    const m = await s.driver.mesh(L.pid, job.mesh) as unknown as Summary
    const tile = page.locator(tid('mesh-shell'))
    await tile.waitFor({ state: 'visible', timeout: 10_000 })
    const shown = { quad_fraction: Number(await tile.getAttribute('data-quad-fraction')), thickness: Number(await tile.getAttribute('data-thickness')),
      mass_delta: Number(await tile.getAttribute('data-mass-delta')), text: clean(await tile.textContent()),
      thickness_drawn: await page.locator(tid('mesh-shell-thickness')).getAttribute('data-on') }
    const ev1 = await shot(page, 'server-J01-shell-mesh')
    const st = await store<{ open: boolean; tab: string }>(page, `(s) => ({ open: s.dockOpen, tab: s.dockTab })`)
    if (!(st.open && st.tab === 'statistics')) await page.locator(tid('dock-tab-statistics')).click()
    const line = page.locator(tid('body-shell-row', { body }))
    await line.waitFor({ state: 'visible', timeout: 10_000 })
    const stat = clean(await line.textContent())
    const buffers = await store<{ dim: number; thickness: number[] }>(page, `(s) => ({ dim: s.meshBuffers.meta.dim, thickness: Array.from(new Set(Array.from(s.meshBuffers.buffers.elemThickness ?? []))) })`)
    const sh = m.shell
    const quads = m.element_counts.S8R ?? 0
    const expected = { element_types: ['S6', 'S8R'], quads_at_least: 0.9, sections: [{ thickness: truth.thickness, nodal: false }], mass_delta: truth.mass_delta_percent,
      dof: '6 per node', tile_says: ['% quads', `wall ${truth.thickness}`], statistics_says: ['shell on the mid-surface', `wall ${truth.thickness}`], viewer: { dim: 2, thickness: [truth.thickness], drawn: 'true' } }
    const ok = !!sh && Object.keys(m.element_counts).every((t) => expected.element_types.includes(t)) && quads / m.num_elements >= 0.9 && Math.abs(sh.quad_fraction - quads / m.num_elements) < 1e-9
      && sh.bodies.length === 1 && sh.bodies[0].sections.length === 1 && sh.bodies[0].sections[0].thickness === truth.thickness && !sh.bodies[0].sections[0].nodal
      && sh.bodies[0].sections[0].elements === m.num_elements && sh.bodies[0].faces === truth.faces && Math.abs(sh.bodies[0].mass_delta_percent - truth.mass_delta_percent) < 1e-6
      && m.per_body[0].method === 'shell' && m.dof === 6 * m.num_nodes && ['pass', 'warn'].includes(String(m.gates?.verdict).toLowerCase())
      && !m.warnings.some((w) => w.includes('"Shell"'))
      && Math.abs(shown.quad_fraction - sh.quad_fraction) < 1e-9 && shown.thickness === truth.thickness && expected.tile_says.every((w) => shown.text.includes(w)) && shown.thickness_drawn === 'true'
      && expected.statistics_says.every((w) => stat.includes(w)) && buffers.dim === 2 && buffers.thickness.join() === String(truth.thickness)
    return { status: ok ? 'pass' : 'fail', expected, actual: { element_counts: m.element_counts, shell: sh ? { quad_fraction: sh.quad_fraction, material: sh.material, bodies: sh.bodies } : null, dof: m.dof, nodes: m.num_nodes,
      verdict: m.gates?.verdict, warnings: m.warnings, mesh_panel: shown, statistics: stat, viewer: buffers }, metrics: { elements: m.num_elements }, evidence: [ev1, await shot(page, 'server-J01-shell-statistics')] }
  })

  // back to a solid: the entry leaves the settings, and the mesh is marked out of date for that reason
  await row(s, metas[2], async () => {
    await page.locator(tid('outline-body', { 'body-tag': body })).click()
    await panel.waitFor({ state: 'visible', timeout: 10_000 })
    await page.locator(tid('body-shell-method')).getByRole('button', { name: 'Solid' }).click()
    await page.locator(tid('body-shell-method', { value: 'solid' })).waitFor({ state: 'visible', timeout: 5_000 })
    await waitStore(page, `(s) => !s.settingsDirty`)
    const saved = (await s.driver.getSettings(L.pid) as unknown as { body_methods?: unknown[] }).body_methods ?? []
    const stale = await store<string[]>(page, `(s) => { const m = s.meshes.find((x) => x.id === s.activeMeshId); return m ? [JSON.stringify(m.settings.body_methods.map((c) => c.method)), JSON.stringify((s.settings.body_methods ?? []).map((c) => c.method))] : [] }`)
    const ok = saved.length === 0 && stale.join('|') === '["shell"]|[]'
    return { status: ok ? 'pass' : 'fail', expected: { saved: [], mesh_was_made_with: ['shell'], settings_now: [] }, actual: { saved, stale }, evidence: [await shot(page, 'server-J01-shell-back-to-solid')] }
  })
})

T('ui/server/shell/A06', async () => {
  const meta = { id: 'ui/server/shell/A06', feature: 'ui.shell_body', geometry: 'A06' }
  let L: Loaded
  try { L = await loadCorpus(s, 'A06') } catch (e) { if (e instanceof ImportFailed) { await blockedRows([meta], e); return } throw e }
  await row(s, meta, async () => {
    const body = L.topo.bodies[0]
    await s.page.locator(tid('outline-body', { 'body-tag': body.tag })).click()
    await s.page.locator(tid('body-mesh-method')).waitFor({ state: 'visible', timeout: 10_000 })     // the body panel is open
    const shown = await s.page.locator(tid('body-shell')).count()
    const report = (body as unknown as { thin_wall?: { class: string; shell?: { offered: boolean } } }).thin_wall
    const ok = shown === 0 && report?.class === 'solid' && report.shell?.offered === false
    return { status: ok ? 'pass' : 'fail', expected: { shell_choice_shown: 0, class: 'solid', offered: false }, actual: { shell_choice_shown: shown, class: report?.class, offered: report?.shell?.offered },
      evidence: [await shot(s.page, 'server-A06-no-shell-offer')] }
  })
})
