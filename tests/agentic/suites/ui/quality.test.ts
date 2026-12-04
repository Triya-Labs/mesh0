/** Lane 2D, quality and project panels in the UI (server backend by default, MESH0_QA_MODES=pwa for the frozen local
 * engine; Vite dev): histogram bin click isolation on A01,
 * out-of-date marks for a settings change (A01) and a geometry replace (E01), the failure diagnostics card with
 * Locate and every retry option on F01, the mass panel against analytic masses (A01–A03, steel and aluminium) and
 * the physics preset buttons on A06. */
import { after, test } from 'node:test'
import { corpusFile, entry, withBrowserLock } from '../../harness/index.ts'
import {
  ImportFailed, blockedRows, clearSelection, loadCorpus, openUi, pickFace, row, selected, shot, sorted, store, uiResults, waitCameraStill,
  type Loaded, type UiSession, openQualityTab, waitStore, IDLE, tid,
} from './ui_lib.ts'

let s = null as unknown as UiSession
let release: (() => void) | null = null
/** Session setup on first use (a --grep that matches nothing here starts no browser). */
async function init() {
  if (s) return
  await new Promise<void>((ok) => { void withBrowserLock(() => new Promise<void>((r) => { release = r; ok() })) })
  s = await openUi()
  s.page.on('dialog', (d) => { void d.accept() }) // Replace geometry asks confirm()
}
const T = (name: string, fn: () => Promise<void>) => test(name, async () => { await init(); await fn() })
after(async () => { await s?.close(); release?.(); uiResults().flush() })

async function load(id: string, metas: { id: string; feature: string; geometry: string }[], format?: string): Promise<Loaded | null> {
  try { return await loadCorpus(s, id, { format }) } catch (e) { if (e instanceof ImportFailed) { await blockedRows(metas, e); return null } throw e }
}

/** Click "Generate mesh" and wait until the job ends; returns the job status. */
async function generate(budgetMs = 120_000): Promise<{ status: string; error: string | null; seconds: number }> {
  const t0 = Date.now()
  const n0 = await store<number>(s.page, `(s) => Object.values(s.jobs).filter((j) => j.kind === 'mesh').length`)
  await s.page.locator(tid('generate-mesh')).click()
  return waitMeshJob(n0, budgetMs, t0)
}
async function waitMeshJob(n0: number, budgetMs: number, t0 = Date.now()) {
  const v = await waitStore<{ status: string; error: string | null }>(s.page, `(s, m, n0) => {
    const mesh = Object.values(s.jobs).filter((j) => j.kind === 'mesh')
    if (mesh.length <= n0) return null
    const last = s.activeJobId ? s.jobs[s.activeJobId] : null
    if (!(${IDLE}) || !last || last.kind !== 'mesh') return null
    if (last.status === 'succeeded' && (!s.meshBuffers || s.activeMeshId !== (last.result && last.result.mesh_id))) return null
    return { status: last.status, error: last.error || null }
  }`, n0, budgetMs, 400)
  await waitCameraStill(s.page)
  return { ...v, seconds: (Date.now() - t0) / 1000 }
}

// ---- histogram ----------------------------------------------------------------------------------------

interface Q { name: string; label: string; counts: number[]; range_min: number; range_max: number }

T('ui/quality/histogram/A01', async () => {
  const metas = [{ id: 'ui/quality/histogram/A01', feature: 'ui.histogram', geometry: 'A01' }, { id: 'ui/quality/stale-settings/A01', feature: 'ui.stale', geometry: 'A01' }]
  const L = await load('A01', metas)
  if (!L) return
  await row(s, metas[0], async () => {
    const g = await generate()
    if (g.status !== 'succeeded') return { status: 'fail', expected: 'A01 meshes', actual: g, notes: 'blocked_by: mesh failed' }
    await openQualityTab(s.page)
    const qs = await store<Q[]>(s.page, `(s) => s.meshes.find((m) => m.id === s.activeMeshId).quality`)
    const results: Record<string, unknown>[] = []
    let ok = true
    const evidence: string[] = []
    for (const q of qs) {
      const nonEmpty = q.counts.map((c, i) => [c, i]).filter(([c]) => c > 0).map(([, i]) => i)
      if (!nonEmpty.length) continue
      const fullest = q.counts.indexOf(Math.max(...q.counts))
      const bins = [...new Set([fullest, nonEmpty[0], nonEmpty[nonEmpty.length - 1]])]
      const card = s.page.locator(tid('quality-metric-card', { metric: q.name }))
      for (const i of bins) {
        const bin = card.locator(tid('hist-bin', { bin: i }))
        const domCount = Number(await bin.getAttribute('data-count'))
        await bin.click()
        await s.page.waitForTimeout(150)
        const r = await store<{ iso: { metric: string; lo: number | string; hi: number | string; label: string } | null; count: number; total: number; mode: string }>(s.page, `(s) => {
          const iso = s.display.isolate
          const buf = iso ? s.meshBuffers.buffers['q_' + iso.metric] : null
          let count = 0
          if (buf) for (let e = 0; e < buf.length; e++) { const v = buf[e]; if (v >= iso.lo && (v < iso.hi || iso.hi === Infinity)) count++ }
          return { iso, count, total: buf ? buf.length : -1, mode: s.display.mode }
        }`)
        const chip = await s.page.locator(tid('isolate-label')).innerText().catch(() => '')
        const labelCount = Number(/· ([\d,]+) elements/.exec(chip)?.[1]?.replace(/,/g, '') ?? NaN)
        const pass = !!r.iso && r.iso.metric === q.name && r.count === q.counts[i] && labelCount === q.counts[i] && domCount === q.counts[i] && r.mode === 'mesh'
        ok &&= pass
        results.push({ metric: q.name, bin: i, bin_count: q.counts[i], dom_count: domCount, recount_in_range: r.count, label_count: labelCount, range: r.iso && [r.iso.lo, r.iso.hi], chip: chip.slice(0, 120), pass })
        if (i === fullest) evidence.push(await shot(s.page, `A01-histogram-${q.name}-bin${i}`))
        // click again: isolation off
        await bin.click()
      }
    }
    const off = await store<unknown>(s.page, `(s) => s.display.isolate`)
    ok &&= off === null
    return { status: ok ? 'pass' : 'fail', expected: 'for each metric and bin clicked: elements with values in the bin range (recounted from the mesh buffer) = bin count (summary and data-count) = count in the isolate chip label; second click clears', actual: { bins: results, isolate_after_second_click: off }, evidence, metrics: { metrics_checked: qs.length } }
  })

  // ---- out-of-date marks: settings change and revert, then remesh --------------------------------------
  await row(s, metas[1], async () => {
    const stale = () => s.page.locator('[data-testid="active-mesh-stale"]').count()
    const steps: Record<string, unknown> = { after_mesh: await stale() }
    await s.page.locator(tid('outline-global-settings')).click()
    const g0 = await store<Record<string, unknown>>(s.page, `(s) => s.settings.global_settings`)
    await s.page.locator(tid('preset-cfd-grade')).click()
    await s.page.waitForTimeout(300)
    steps.after_cfd_preset = await stale()
    steps.reason = await s.page.locator('[data-testid="active-mesh-stale"]').getAttribute('title').catch(() => null)
    const ev = [await shot(s.page, 'A01-stale-after-settings-change')]
    // back to the settings the mesh was made with (Mechanical if it equals them)
    await s.page.locator(tid('outline-global-settings')).click()
    await s.page.locator(tid('preset-mechanical')).click()
    await s.page.waitForTimeout(300)
    const g1 = await store<Record<string, unknown>>(s.page, `(s) => s.settings.global_settings`)
    const reverted = JSON.stringify(g0) === JSON.stringify(g1)
    steps.after_revert = await stale()
    steps.reverted_exactly = reverted
    await s.page.locator(tid('preset-cfd-grade')).click()
    const g = await generate()
    steps.after_remesh = await stale()
    steps.remesh = g.status
    ev.push(await shot(s.page, 'A01-stale-cleared-after-remesh'))
    // put the defaults back for later tests
    await s.page.locator(tid('outline-global-settings')).click()
    await s.page.locator(tid('preset-mechanical')).click()
    const ok = steps.after_mesh === 0 && steps.after_cfd_preset === 1 && /Global mesh settings changed/.test(String(steps.reason)) && (!reverted || steps.after_revert === 0) && steps.after_remesh === 0
    return { status: ok ? 'pass' : 'fail', expected: { after_mesh: 0, after_cfd_preset: 1, reason: 'Global mesh settings changed', after_revert: reverted ? 0 : 'n/a', after_remesh: 0 }, actual: steps, evidence: ev }
  })
})

T('ui/quality/stale-replace/E01', async () => {
  const meta = { id: 'ui/quality/stale-replace/E01', feature: 'ui.stale', geometry: 'E01' }
  const L = await load('E01', [meta], 'step_v1')
  if (!L) return
  await row(s, meta, async () => {
    const stale = () => s.page.locator('[data-testid="active-mesh-stale"]').count()
    const g = await generate()
    const steps: Record<string, unknown> = { mesh_v1: g.status, after_mesh: await stale() }
    // Replace geometry from the Geometry inspector (file input behind the upload icon; confirm() accepted)
    await clearSelection(s.page)
    // the file row in the outline opens the Geometry inspector with the Replace button
    await s.page.locator(tid('outline-geometry-file')).click()
    const v2 = corpusFile(entry('E01'), 'step_v2')
    await s.page.locator(tid('replace-geometry-input')).setInputFiles({ name: 'E01_bracket_hole_moved.v2.step', mimeType: 'application/octet-stream', buffer: Buffer.from(v2.bytes) })
    await s.page.waitForTimeout(1000)
    await waitStore(s.page, `(s) => s.project && s.project.geometry && s.project.geometry.status === 'ready' && !!s.topology && ${IDLE}`, null, 120_000)
    await s.page.waitForTimeout(500)
    // Replace closes the open mesh (store uploadGeometry), so the Generate card has no active mesh to flag
    steps.active_mesh_after_replace = await store<string | null>(s.page, `(s) => s.activeMeshId`)
    steps.after_replace = await stale()
    steps.mapping_dialog = await s.page.getByRole('dialog').count()
    const ev = [await shot(s.page, 'E01-stale-after-replace')]
    if (steps.mapping_dialog) await s.page.keyboard.press('Escape')
    // the old mesh's own inspector also says so
    const mid = await store<string>(s.page, `(s) => s.activeMeshId`)
    const oldRow = s.page.locator(tid('mesh-row')).first()
    await oldRow.click().catch(() => undefined)
    steps.inspector_mark = await s.page.locator('[data-testid="mesh-out-of-date"]').count()
    steps.reason = steps.inspector_mark ? await s.page.locator('[data-testid="mesh-out-of-date"]').innerText() : null
    // the outline row of the old mesh carries the warning dot too
    steps.outline_flag = await oldRow.getAttribute('data-out-of-date')
    const g2 = await generate()
    steps.remesh = g2.status
    steps.after_remesh = await stale()
    ev.push(await shot(s.page, 'E01-stale-cleared'))
    const ok = steps.after_mesh === 0 && steps.inspector_mark === 1 && /Geometry changed/.test(String(steps.reason)) && steps.after_remesh === 0
    return { status: ok ? 'pass' : 'fail', expected: { after_mesh: 0, old_mesh_inspector_mark: 1, reason: 'Geometry changed …', after_remesh: 0 }, actual: { ...steps, old_mesh: mid }, evidence: ev }
  })
})

// ---- diagnostics and retries (F01) ---------------------------------------------------------------------

T('ui/quality/diagnostics/F01', async () => {
  const meta = { id: 'ui/quality/diagnostics/F01', feature: 'ui.diagnostics', geometry: 'F01' }
  const L = await load('F01', [meta])
  if (!L) return
  let retryLabels: string[] = []
  await row(s, meta, async () => {
    const g = await generate()
    const card = s.page.locator('[data-testid="diagnostics-card"]')
    await card.waitFor({ timeout: 10_000 }).catch(() => undefined)
    const visible = await card.count()
    const text = visible ? (await card.innerText()).slice(0, 600) : ''
    const diag = await store<{ category: string; entities: { dim: number; tag: number }[] } | null>(s.page, `(s) => { const j = s.activeJobId && s.jobs[s.activeJobId]; return j && j.result && j.result.diagnostics || null }`)
    await card.locator(tid('diagnostics-locate')).click().catch(() => undefined)
    await s.page.waitForTimeout(300)
    await waitCameraStill(s.page)
    const sel = await selected(s.page)
    const mode = await store<string>(s.page, `(s) => s.selectionMode`)
    const ev = [await shot(s.page, 'F01-diagnostics-locate')]
    await card.locator(tid('diagnostics-retry')).click().catch(() => undefined)
    retryLabels = await s.page.locator(`${tid('retry-option')} ${tid('retry-option-label')}`).allInnerTexts().catch(() => [])
    ev.push(await shot(s.page, 'F01-diagnostics-retry-menu'))
    await s.page.keyboard.press('Escape')
    const bottom = L.tag('bottom')
    const faces = (diag?.entities ?? []).filter((e) => e.dim === 2).map((e) => e.tag)
    const ok = g.status === 'failed' && visible === 1 && faces.includes(bottom) && mode === 'face' && sorted(sel.map((e) => e.tag)).join() === sorted(faces).join() && retryLabels.length >= 4
    return {
      status: ok ? 'pass' : 'fail',
      expected: { mesh: 'failed', card: 1, diagnostics_faces_include: bottom, locate_selects_failing_faces: sorted(faces), retry_options: '>= 4' },
      actual: { mesh: g.status, error: g.error, card: visible, card_text: text, diagnostics: diag, locate: { mode, selected: sel.map((e) => e.tag) }, retry_options: retryLabels.map((x) => x.split('\n')[0]) },
      evidence: ev,
    }
  })

  // every retry option from a fresh F01 project: the promised setting change, then a new job
  const labels = retryLabels.map((x) => x.split('\n')[0]).filter(Boolean)
  for (const label of labels.length ? labels : ['Retry with HXT', 'Retry with Frontal', 'Coarsen the failing faces', 'Raise the defeature threshold', 'Retry with stronger healing']) {
    const key = label.replace(/[^a-z0-9]+/gi, '-').toLowerCase().replace(/-+$/, '')
    const m = { id: `ui/quality/retry-${key}/F01`, feature: 'mesh.failure_retry', geometry: 'F01' }
    const L2 = await load('F01', [m])
    if (!L2) continue
    await row(s, m, async () => {
      const g = await generate()
      if (g.status !== 'failed') return { status: 'fail', expected: 'F01 fails first', actual: g }
      const before = await store<{ g: Record<string, unknown>; h: Record<string, unknown>; sizing: number }>(s.page, `(s) => ({ g: s.settings.global_settings, h: s.settings.healing, sizing: s.settings.sizing_controls.length })`)
      const diag = await store<{ entities: { dim: number; tag: number }[] }>(s.page, `(s) => s.jobs[s.activeJobId].result.diagnostics`)
      // the size the card's sizing retries start from (Diagnostics.tsx: estimate hmax, else the suggested max size)
      const cardSize = await store<number | null>(s.page, `(s) => (s.estimate && s.estimate.hmax) || (s.topology && s.topology.suggested && s.topology.suggested.max_size) || null`)
      const jobs0 = await store<number>(s.page, `(s) => Object.keys(s.jobs).length`)
      const n0 = await store<number>(s.page, `(s) => Object.values(s.jobs).filter((j) => j.kind === 'mesh').length`)
      const card = s.page.locator('[data-testid="diagnostics-card"]')
      await card.locator(tid('diagnostics-retry')).click()
      const item = s.page.locator(tid('retry-option')).filter({ has: s.page.locator(tid('retry-option-label')).getByText(label, { exact: true }) }).first()
      const disabled = await item.isDisabled()
      if (disabled) return { status: 'skip', expected: label, actual: 'option disabled for this failure', notes: 'disabled in the menu (e.g. hex only, or nothing to raise)' }
      await item.click()
      // geometry-rebuilding retries run a geometry job, then mesh
      const res = await waitMeshJob(n0, 180_000)
      const afterS = await store<{ g: Record<string, unknown>; h: Record<string, unknown>; sizing: { name: string; entities: { tag: number }[]; element_size: number; growth_rate: number }[] }>(s.page, `(s) => ({ g: s.settings.global_settings, h: s.settings.healing, sizing: s.settings.sizing_controls })`)
      const jobs1 = await store<number>(s.page, `(s) => Object.keys(s.jobs).length`)
      let promised = false
      let expected: unknown
      const algo = /Retry with (Delaunay|HXT|Frontal)/.exec(label)?.[1]
      if (algo) { expected = { algorithm_3d: algo.toLowerCase() }; promised = afterS.g.algorithm_3d === algo.toLowerCase() }
      else if (/Coarsen/.test(label)) {
        const faces = sorted(diag.entities.filter((e) => e.dim === 2).map((e) => e.tag))
        const c = afterS.sizing[afterS.sizing.length - 1]
        expected = { new_face_sizing_on: faces }
        promised = afterS.sizing.length === before.sizing + 1 && !!c && sorted(c.entities.map((e) => e.tag)).join() === faces.join()
      } else if (/Refine/.test(label)) {
        // PR-12 (D2) replacement for the defeature retry: a face sizing at the card's size / 10 (3 significant digits),
        // growth 1.2, on exactly the diagnosed faces; the new job must end with a mesh or with diagnostics again
        const faces = sorted(diag.entities.filter((e) => e.dim === 2).map((e) => e.tag))
        const size = cardSize ? Number((cardSize / 10).toPrecision(3)) : null
        const c = afterS.sizing[afterS.sizing.length - 1]
        const again = res.status === 'failed'
          ? await store<{ entities?: unknown[] } | null>(s.page, `(s) => (s.jobs[s.activeJobId].result || {}).diagnostics || null`)
          : null
        expected = { new_face_sizing_on: faces, element_size: size, growth_rate: 1.2, retried_mesh: 'succeeded, or failed with diagnostics' }
        promised = afterS.sizing.length === before.sizing + 1 && !!c && sorted(c.entities.map((e) => e.tag)).join() === faces.join()
          && size !== null && c.element_size === size && c.growth_rate === 1.2
          && (res.status === 'succeeded' || (again !== null && (again.entities?.length ?? 0) > 0))
      } else if (/defeature/.test(label)) {
        const f0 = before.h.small_feature_fraction as number
        expected = { small_feature_fraction: Math.min(0.1, f0 * 2.5) }
        promised = Math.abs((afterS.h.small_feature_fraction as number) - Math.min(0.1, f0 * 2.5)) < 1e-12
      } else if (/healing/.test(label)) {
        expected = { healing: 'every step on (or tolerance x10 when already on)' }
        const h = afterS.h
        promised = !!(h.enabled && h.fix_degenerated && h.fix_small_edges && h.fix_small_faces && h.sew_faces && h.make_solids) && JSON.stringify(h) !== JSON.stringify(before.h)
      }
      const ev = [await shot(s.page, `F01-retry-${key}`)]
      return {
        status: promised && jobs1 > jobs0 ? 'pass' : 'fail',
        expected: { setting: expected, new_job: true },
        actual: { setting_after: { algorithm_3d: afterS.g.algorithm_3d, small_feature_fraction: afterS.h.small_feature_fraction, healing: afterS.h, sizing: afterS.sizing.map((c) => ({ name: c.name, entities: c.entities.map((e) => e.tag), element_size: c.element_size })) }, jobs_before: jobs0, jobs_after: jobs1, retried_mesh: res },
        evidence: ev,
        notes: `retried mesh ${res.status}${res.error ? `: ${res.error.slice(0, 200)}` : ''}`,
      }
    })
  }
})

// ---- mass panel ---------------------------------------------------------------------------------------

for (const id of ['A01', 'A02', 'A03']) {
  T(`ui/mass/${id}`, async () => {
    const metas = ['steel', 'aluminium'].map((m) => ({ id: `ui/mass/${m}/${id}`, feature: 'mass', geometry: id }))
    const L = await load(id, metas)
    if (!L) return
    const truth = L.entry.truth as { mass_kg: Record<string, number>; inertia_unit_density: number[][] }
    for (const [i, mat] of ['steel', 'aluminium'].entries()) {
      await row(s, metas[i], async () => {
        await s.page.keyboard.press('1')
        await clearSelection(s.page)
        await pickFace(s, L, L.topo.faces[0].tag, { dim: 3, body: L.tag('body') })
        const panel = s.page.locator(tid('mass-panel'))
        await panel.locator(tid('mass-material')).selectOption(mat)
        await s.page.waitForTimeout(100)
        const txt = await panel.innerText()
        // values from the rows' data-value (model units: t and t·mm² for mm); the printed kg must agree to 5 digits
        const massT = Number(await panel.locator(tid('mass-mass')).getAttribute('data-value'))
        const kg = L.topo.units === 'mm' ? massT * 1000 : massT
        const printedKg = Number(/\(([\d.eE+-]+) kg\)/.exec(txt)?.[1] ?? NaN)
        const diag = JSON.parse((await panel.locator(tid('mass-inertia-diag')).getAttribute('data-value')) ?? '[]') as number[]
        const rho = (mat === 'steel' ? 7850 : 2700) * 1e-12
        const I = truth.inertia_unit_density
        const wantI = [I[0][0], I[1][1], I[2][2]].map((v) => v * rho)
        const relI = diag.map((v, k) => Math.abs(v - wantI[k]) / wantI[k])
        const rel = Math.abs(kg - truth.mass_kg[mat]) / truth.mass_kg[mat]
        const stored = await s.page.evaluate(() => localStorage.getItem('mesh0.density'))
        // the panel prints 5 significant digits (mass) and 4 (inertia)
        const printedOk = Math.abs(printedKg - kg) <= 5e-5 * Math.abs(kg)
        const ok = rel < 1e-4 && relI.length === 3 && relI.every((r) => r < 1e-3) && printedOk
        return {
          status: ok ? 'pass' : 'fail',
          expected: { mass_kg: truth.mass_kg[mat], Ixx_Iyy_Izz_t_mm2: wantI, tolerance: { mass_rel: 1e-4, inertia_rel: 1e-3 } },
          actual: { mass_kg: kg, printed_kg: printedKg, Ixx_Iyy_Izz: diag, rel_mass: rel, rel_inertia: relI, panel_text: txt.slice(0, 300), localStorage: stored },
          evidence: [await shot(s.page, `${id}-mass-${mat}`)],
        }
      })
    }
  })
}

// ---- physics presets (A06) ----------------------------------------------------------------------------

/** The preset table as documented by the buttons' tooltips and docs/DECISIONS.md ("presets Mechanical / Nonlinear / CFD-grade"). */
const PRESETS: Record<string, Record<string, unknown>> = {
  'Mechanical': { element_type: 'tetrahedral', element_order: 2, growth_rate: 1.5, curvature_normal_angle: 36, curvature_auto: true, capture_curvature: true },
  'Nonlinear': { element_type: 'tetrahedral', element_order: 2, growth_rate: 1.5, curvature_normal_angle: 60, curvature_auto: false, capture_curvature: true },
  'CFD-grade': { element_type: 'tetrahedral', element_order: 1, growth_rate: 1.2, curvature_normal_angle: 18, curvature_auto: true, capture_curvature: true },
}

T('ui/presets/A06', async () => {
  const metas = Object.keys(PRESETS).map((p) => ({ id: `ui/presets/${p.toLowerCase()}/A06`, feature: 'ui.presets', geometry: 'A06' }))
  const L = await load('A06', metas)
  if (!L) return
  await s.page.locator(tid('outline-global-settings')).click()
  // start from hex, linear, growth 1.3, curvature off so every preset field must change
  await s.page.getByRole('button', { name: 'Hex', exact: true }).click().catch(() => undefined)
  for (const [i, [name, want]] of Object.entries(PRESETS).entries()) {
    await row(s, metas[i], async () => {
      const before = await store<Record<string, unknown>>(s.page, `(s) => s.settings.global_settings`)
      await s.page.locator(tid(`preset-${name.toLowerCase().replace(/[^a-z0-9]+/g, '-')}`)).click()
      await s.page.waitForTimeout(1200) // autosave
      const after = await store<Record<string, unknown>>(s.page, `(s) => s.settings.global_settings`)
      const saved = (await s.driver.getSettings(L.pid)).global_settings as unknown as Record<string, unknown>
      const set = Object.fromEntries(Object.keys(want).map((k) => [k, after[k]]))
      const others = Object.keys(after).filter((k) => !(k in want) && JSON.stringify(after[k]) !== JSON.stringify(before[k]))
      const savedOk = Object.entries(want).every(([k, v]) => saved[k] === v)
      const ok = JSON.stringify(set) === JSON.stringify(want) && others.length === 0 && savedOk
      return { status: ok ? 'pass' : 'fail', expected: { fields: want, other_fields_unchanged: true, saved: true }, actual: { fields: set, other_fields_changed: others, saved: Object.fromEntries(Object.keys(want).map((k) => [k, saved[k]])) }, evidence: [await shot(s.page, `A06-preset-${name}`)] }
    })
  }
})
