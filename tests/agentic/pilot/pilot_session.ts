/** One pilot model end to end in the real UI on server mode (called by run_pilot.py, one process per model so a
 * crash or a time cap never takes the other models down):
 *   node tests/agentic/pilot/pilot_session.ts --file x.step --id x --out <dir> [--try-hex --try-shell --try-inflation]
 *        [--import-budget-s 600] [--mesh-budget-s 600] [--stress-budget-s 300] [--recipe]
 *
 * --recipe (Wave A gate run): after the import the automatic preparation recipe is applied through the service, the way
 * the workspace's Defeature panel and its "Suppress" suggestion do it: the automatic "Text and logos" defeature step,
 * geometry rebuilt, then the virtual-topology suggestion of the rebuilt part accepted (merge_faces + collapse_edges at
 * the suggested limit, rounded up to three digits), geometry rebuilt again. The row records what each step did.
 *
 * A fresh FastAPI + Vite dev (VITE_BACKEND=server) + Chromium (ui_lib openUi('server')). Import through the harness
 * Driver, mesh with the workspace's own Generate button (C3D10, fineness 0.5), export the deck, then the optional stress
 * modes through the Driver. Writes <out>/raw/<id>.json, <out>/decks/<id>.inp (+ .summary.json) and
 * <out>/screenshots/<id>_0{1,2,3}_*.png. Nothing here throws past main(): every stage records its own failure.
 *
 * Screenshots: standard isometric view, camera direction reached and still (setView / waitCameraStill), two
 * requestAnimationFrame ticks, then a pixel check of the canvas; a uniform (blank) canvas is retaken up to 4 times. */
import { mkdirSync, readFileSync, readdirSync, statSync, writeFileSync } from 'node:fs'
import { basename, resolve } from 'node:path'
import { parseArgs } from 'node:util'
import type { Page } from 'playwright'
import { fileFromPath, type DriverJob, type GeometryTopology, type MeshSettings, type MeshSummary } from '../harness/index.ts'
import { IDLE, cadDisplay, camera, decodePng, openQualityTab, openUi, setView, store, tid, waitCameraStill, waitCanvas, waitStore, type UiSession } from '../suites/ui/ui_lib.ts'

// the pilot reports what a beta user gets: its service keeps the product's own per-part cap, not the audit's ceiling
// (harness/servers.ts auditPartCap; an explicit MESH0_MAX_TETS_PER_PART still wins)
process.env.MESH0_QA_PRODUCT_CAP ??= '1'

const { values: args } = parseArgs({
  options: {
    file: { type: 'string' }, id: { type: 'string' }, out: { type: 'string' },
    recipe: { type: 'boolean', default: false },
    'try-hex': { type: 'boolean', default: false }, 'try-shell': { type: 'boolean', default: false }, 'try-inflation': { type: 'boolean', default: false },
    'import-budget-s': { type: 'string', default: '600' }, 'mesh-budget-s': { type: 'string', default: '600' }, 'stress-budget-s': { type: 'string', default: '300' },
  },
})
if (!args.file || !args.out) { console.error('usage: pilot_session.ts --file <step> --out <dir> [--id <name>]'); process.exit(2) }
const FILE = resolve(args.file)
const ID = args.id ?? basename(FILE).replace(/\.(step|stp)$/i, '')
const OUT = resolve(args.out)
const SHOTS = resolve(OUT, 'screenshots'), DECKS = resolve(OUT, 'decks'), RAW = resolve(OUT, 'raw')
for (const d of [SHOTS, DECKS, RAW]) mkdirSync(d, { recursive: true })
const S = (k: string) => Number(args[k as keyof typeof args]) * 1000

/** Everything the report needs for one model (pilot_results.json row). */
const R: Record<string, unknown> & { notes: string[] } = { id: ID, file: FILE, bytes: statSync(FILE).size, started_at: new Date().toISOString(), notes: [] }
const flush = () => writeFileSync(resolve(RAW, `${ID}.json`), JSON.stringify(R, null, 2))
const t = () => performance.now() / 1000
const err = (e: unknown) => String((e as Error)?.message ?? e).slice(0, 2000)

// ---- peak RSS of the gmsh worker processes of this API (Linux /proc; VmHWM is the kernel's own high-water mark) ----
class RssProbe {
  peakKb = 0
  private timer: NodeJS.Timeout | null = null
  private dataDir: string
  private module: string
  constructor(dataDir: string, module: string) { this.dataDir = dataDir; this.module = module }
  start() { this.peakKb = 0; this.timer = setInterval(() => this.sample(), 200); return this }
  stop() { this.sample(); if (this.timer) clearInterval(this.timer); this.timer = null; return this.peakKb ? Math.round(this.peakKb / 1024) : null }
  private sample() {
    let pids: string[] = []
    try { pids = readdirSync('/proc').filter((p) => /^\d+$/.test(p)) } catch { return }
    for (const pid of pids) {
      try {
        const cmd = readFileSync(`/proc/${pid}/cmdline`, 'utf8')
        if (!cmd.includes(this.module) || !cmd.includes(this.dataDir)) continue
        const m = /VmHWM:\s+(\d+) kB/.exec(readFileSync(`/proc/${pid}/status`, 'utf8'))
        if (m) this.peakKb = Math.max(this.peakKb, Number(m[1]))
      } catch { /* exited between listing and reading */ }
    }
  }
}

const BODY_COLOURS = 200
const PALETTE = ['#4e79a7', '#f28e2b', '#e15759', '#76b7b2', '#59a14f', '#edc948', '#b07aa1', '#ff9da7', '#9c755f', '#bab0ac', '#86bcb6', '#d37295']

// ---- screenshots ---------------------------------------------------------------------------------------------
const ISO_FORWARD = (() => { const d = [1, -1.15, 0.75], n = Math.hypot(...d); return d.map((x) => -x / n) })()

async function frames(page: Page) {
  await page.evaluate(() => new Promise<void>((r) => requestAnimationFrame(() => requestAnimationFrame(() => r()))))
}

/** Isometric view (lib/views.ts 'home'), shaded + edges, camera direction reached and still. */
async function isoView(page: Page) {
  await setView(page, 'home')
  const t0 = Date.now()
  while (Date.now() - t0 < 10_000) {
    const c = await camera(page)
    if (c.direction.every((x, i) => Math.abs(x - ISO_FORWARD[i]) < 2e-3)) break
    await page.waitForTimeout(100)
  }
  const views = page.getByRole('button', { name: 'Views', exact: true })
  if ((await views.getAttribute('aria-expanded')) !== 'true') await views.click()
  await page.locator('[data-render-mode="shaded_edges"]').click()
  if ((await views.getAttribute('aria-expanded')) === 'true') await views.click()
  await page.mouse.move(2, 2) // no hover highlight in the shot
  await waitCameraStill(page)
}

/** Share of sampled canvas pixels that differ from the most common colour (0 = a uniform, blank canvas). */
function canvasVariety(png: Buffer, box: { x: number; y: number; width: number; height: number }): number {
  const px = decodePng(png)
  const counts = new Map<string, number>()
  let n = 0
  for (let i = 1; i < 48; i++) for (let j = 1; j < 48; j++) {
    const x = Math.min(px.width - 1, box.x + (box.width * i) / 48), y = Math.min(px.height - 1, box.y + (box.height * j) / 48)
    const c = px.at(x, y).map((v) => v >> 3).join(',')
    counts.set(c, (counts.get(c) ?? 0) + 1)
    n++
  }
  return 1 - Math.max(...counts.values()) / n
}

async function capture(page: Page, name: string): Promise<{ path: string; bytes: number; variety: number; attempts: number } | null> {
  const path = resolve(SHOTS, `${ID}_${name}.png`)
  for (let attempt = 1; attempt <= 4; attempt++) {
    await waitCameraStill(page)
    await frames(page)
    const box = await page.locator('canvas').first().boundingBox()
    const buf = await page.screenshot({ path })
    const variety = box ? canvasVariety(buf, box) : 0
    if (variety >= 0.01) return { path, bytes: buf.length, variety: Number(variety.toFixed(4)), attempts: attempt }
    R.notes.push(`${name}: canvas looked blank (variety ${variety.toFixed(4)}), retaken`)
    await page.waitForTimeout(750 * attempt)
  }
  return { path, bytes: statSync(path).size, variety: 0, attempts: 4 }
}

// ---- metrics ---------------------------------------------------------------------------------------------------
function importMetrics(topo: GeometryTopology) {
  const byKind: Record<string, number> = {}
  for (const f of topo.small_features ?? []) byKind[f.kind] = (byKind[f.kind] ?? 0) + 1
  const inter = topo.interfaces ?? []
  return {
    units: topo.units, source_units: topo.source_units ?? null, scale_applied: topo.scale_applied ?? 1,
    bbox: topo.bbox, diagonal: topo.diagonal,
    bodies: topo.bodies.length, faces: topo.faces.length, edges: topo.edges.length, vertices: topo.vertices.length,
    body_names: topo.bodies.map((b) => b.name).filter(Boolean).slice(0, 50),
    named_body_count: topo.bodies.filter((b) => b.name && !/^(body|solid|volume)[ _-]?\d*$/i.test(b.name)).length,
    ns_tags: (topo.cad_named_selections ?? []).map((s) => ({ name: s.name, dim: s.dim, count: s.tags.length })),
    small_features: { total: (topo.small_features ?? []).length, by_kind: byKind },
    interfaces: { contact: inter.filter((i) => i.kind === 'contact').length, overlap: inter.filter((i) => i.kind === 'overlap').length, tied: inter.filter((i) => i.tied).length },
    gaps: { count: (topo.gaps ?? []).length, tolerance: topo.healing_applied?.gap_tolerance ?? null, min_distance: (topo.gaps ?? []).reduce((m, g) => Math.min(m, g.distance), Infinity) },
    warnings: topo.warnings ?? [],
    volume_total: topo.bodies.reduce((a, b) => a + (b.volume ?? 0), 0),
    stats: topo.stats,
    suggested: topo.suggested,
  }
}

function worst(m: MeshSummary) {
  const q = Object.fromEntries((m.quality ?? []).map((x) => [x.name, x]))
  const lo = (k: string) => (q[k] ? q[k].min : null), hi = (k: string) => (q[k] ? q[k].max : null)
  return { element_quality: lo('element_quality'), sicn: lo('sicn'), gamma: lo('gamma'), jacobian: lo('jacobian'), aspect: hi('aspect'), min_angle: lo('min_angle'), max_angle: hi('max_angle'), skewness: hi('skewness') }
}

/** what the hex job says about itself (PR-B5): totals, then one slim row per body for report.py to grade */
function hexSummary(m: MeshSummary) {
  const h = m.hex
  if (!h) return null
  return {
    method: h.method, bodies: h.bodies ?? null, swept_bodies: h.swept_bodies ?? null, tet_bodies: h.tet_bodies ?? null,
    hex_fraction: h.hex_fraction ?? null, source_rungs: h.source_rungs ?? [], ties: h.ties ?? 0,
    meshed_swept_bodies: h.meshed_swept_bodies ?? null,
  }
}

function hexBodies(m: MeshSummary) {
  return (m.per_body ?? []).map((b) => ({
    tag: b.tag, name: b.name, elements: b.elements, method: b.method ?? null, mesh_of: b.mesh_of ?? null,
    source_rung: b.source_rung ?? null, layers: b.layers ?? null, scaled_jacobian: b.scaled_jacobian ?? null,
    straightened: b.straightened ?? 0, reason: b.reason ? { code: b.reason.code, text: b.reason.text } : null,
  }))
}

function meshMetrics(m: MeshSummary) {
  return {
    mesh_id: m.id, elements: m.num_elements, nodes: m.num_nodes, dof: m.dof ?? 3 * m.num_nodes, element_counts: m.element_counts,
    verdict: m.gates?.verdict ?? null, failed_elements: m.gates?.failed_elements ?? null, warned_elements: m.gates?.warned_elements ?? null,
    gate_rules: (m.gates?.rules ?? []).filter((r) => r.count > 0 && r.level !== 'info').map((r) => ({ id: r.id, level: r.level, count: r.count })),
    worst: worst(m), below_threshold: Object.fromEntries((m.quality ?? []).map((x) => [x.name, x.below_threshold])),
    warnings: m.warnings ?? [], retries: m.retries ?? [], mesh_seconds: m.mesh_seconds ?? null, job_wall_seconds: m.wall_seconds,
    algorithm_3d_used: m.algorithm_3d_used ?? null, threads_used: m.threads_used ?? null, gmsh_version: m.gmsh_version ?? null,
  }
}

const logLines = (j: DriverJob | null, levels = ['warning', 'error']) => (j?.log ?? []).filter((l) => levels.includes(l.level)).map((l) => l.text).slice(-40)

/** Three significant digits, rounded up: what the workspace stores when a suggestion is accepted (lib/virtualTopology.ts). */
function roundLimitUp(v: number): number {
  const p = 10 ** (Math.floor(Math.log10(v)) - 2)
  return Number((Math.ceil(v / p - 1e-9) * p).toPrecision(3))
}

type Loose = Record<string, any> // report fields newer than the harness types (defeature, virtual_topology, operations)

/** The automatic preparation recipe through the service (see the header). Returns the topology to go on with. */
async function applyRecipe(s: UiSession, pid: string, topo: GeometryTopology, budgetMs: number): Promise<GeometryTopology> {
  const rec: Loose = { steps: [], volume_before: (topo.stats as Loose)?.volume ?? null, faces_before: topo.faces.length }
  R.recipe = rec
  const rebuild = async (label: string) => {
    const t0 = t()
    const st = await s.driver.getSettings(pid)
    const j = await s.driver.waitJob((await s.driver.reprocessGeometry(pid, st.healing)).id, budgetMs)
    if (j.status !== 'succeeded') throw new Error(`${label}: geometry rebuild ${j.status}: ${j.error ?? ''}`)
    return { topo: (await s.driver.topology(pid)) as Loose, seconds: +(t() - t0).toFixed(1) }
  }
  // 1. text and logos (max_size null = automatic: healing.small_feature_fraction x the model diagonal)
  let st = (await s.driver.getSettings(pid)) as Loose
  st.defeature_steps = [{ id: 'df_text', name: 'Text and logos', kind: 'defeature', enabled: true, feature: 'text', max_size: null, faces: [] }]
  await s.driver.putSettings(pid, st as MeshSettings)
  let r = await rebuild('defeature')
  const d = r.topo.defeature ?? {}
  rec.steps.push({ kind: 'defeature', feature: 'text', seconds: r.seconds, valid: d.valid ?? null, engines: d.engines ?? null, ...(d.totals ?? {}) })
  // 2. the virtual-topology suggestion of the rebuilt part
  const sug = r.topo.suggested?.virtual_topology
  if (sug) {
    const limit = roundLimitUp(sug.limit), scale = r.topo.scale_applied ?? 1
    st = (await s.driver.getSettings(pid)) as Loose
    st.operations = [...(st.operations ?? []), { id: 'op_recipe_faces', kind: 'merge_faces', max_width: limit, scale }, { id: 'op_recipe_edges', kind: 'collapse_edges', max_length: limit, scale }]
    await s.driver.putSettings(pid, st as MeshSettings)
    r = await rebuild('virtual topology')
    const vt = r.topo.virtual_topology ?? {}
    rec.steps.push({ kind: 'virtual_topology', limit, seconds: r.seconds, engine: vt.engine ?? null, strip_faces: vt.strip_faces ?? null, short_edges: vt.short_edges ?? null,
      max_deviation: vt.max_deviation ?? null, volume_delta_percent: vt.volume_delta_percent ?? null,
      operations: (r.topo.operations ?? []).map((o: Loose) => ({ id: o.id, kind: o.kind, status: o.status })) })
  } else rec.steps.push({ kind: 'virtual_topology', skipped: 'the rebuilt part has no virtual-topology suggestion' })
  rec.volume_after = (r.topo.stats as Loose)?.volume ?? null
  rec.faces_after = r.topo.faces.length
  rec.volume_delta_percent = rec.volume_before ? +(((rec.volume_after / rec.volume_before) - 1) * 100).toFixed(5) : null
  return r.topo as GeometryTopology
}

function defaultSettings(s: MeshSettings): MeshSettings {
  return { ...s, global_settings: { ...s.global_settings, element_type: 'tetrahedral', element_order: 2, fineness: 0.5, size_mode: 'auto', max_size: null, min_size: null } }
}

// ---- stages ----------------------------------------------------------------------------------------------------
async function main() {
  let s: UiSession | null = null
  try {
    const t0 = t()
    s = await openUi('server')
    R.startup_seconds = +(t() - t0).toFixed(2)
    const api = s.api!
    const page = s.page
    const consoleErrors = () => s!.watcher.errors().map((e) => `${e.kind}: ${e.text}`.slice(0, 300))

    // 1. import
    const p = await s.driver.createProject(`pilot ${ID}`)
    const ti = t()
    const ij = await s.driver.importGeometry(p.id, fileFromPath(FILE), S('import-budget-s'))
    const imp: Record<string, unknown> = { status: ij.status, wall_seconds: +(t() - ti).toFixed(2), job_wall_seconds: ij.wall_seconds, error: ij.error ?? null, log_warnings: logLines(ij) }
    R.import = imp
    flush()
    let topo: GeometryTopology | null = null
    if (ij.status === 'succeeded') {
      topo = await s.driver.topology(p.id)
      Object.assign(imp, importMetrics(topo))
      if (args.recipe) {
        try { topo = await applyRecipe(s, p.id, topo, S('import-budget-s')) } catch (e) { (R.recipe as Loose).error = err(e); R.notes.push(`recipe: ${err(e)}`) }
        flush()
      }
      // the pilot's default mesh: C3D10 (quadratic tets), fineness 0.5, automatic sizes; set before the page loads it
      await s.driver.putSettings(p.id, defaultSettings(await s.driver.getSettings(p.id)))
    }
    flush()

    // 2. workspace + input screenshot
    await page.goto(`${s.target.url}/p/${p.id}`, { waitUntil: 'load' })
    const shots: Record<string, unknown> = {}
    R.screenshots = shots
    if (topo) {
      try {
        const tw = t()
        await waitStore(page, `(s) => !!s.topology && !!s.tessellation && !s.geometryLoading`, null, S('import-budget-s'))
        await waitCanvas(page)
        imp.ui_load_seconds = +(t() - tw).toFixed(2)
        await cadDisplay(page)
        const left = await store<boolean>(page, `(s) => s.leftOpen`)
        if (!left) R.notes.push('outline panel was closed at load')
        await isoView(page)
        shots.input = await capture(page, '01_input')
      } catch (e) { R.notes.push(`input screenshot: ${err(e)}`) }
    } else {
      await page.waitForTimeout(1500)
      shots.input = await capture(page, '01_input').catch((e) => (R.notes.push(`input screenshot: ${err(e)}`), null))
    }
    flush()

    // 3. default mesh through the Generate button
    if (topo) {
      const mesh: Record<string, unknown> = { settings: 'tetrahedral, order 2 (C3D10), fineness 0.5, automatic sizes' }
      R.mesh = mesh
      const probe = new RssProbe(api.dataDir, 'mesh0_mesher.worker.mesh_worker').start()
      const tm = t()
      let job: DriverJob | null = null
      try {
        // a large assembly's display (krc_actuator: 2.8 M triangles) keeps headless software rendering busy for minutes:
        // give the click the import budget instead of Playwright's 30 s
        await page.locator(tid('generate-mesh')).click({ timeout: S('import-budget-s') })
        const jid = await waitStore<string>(page, `(s) => { const j = s.activeJobId && s.jobs[s.activeJobId]; return j && j.kind === 'mesh' ? j.id : null }`, null, 60_000, 100)
        job = await s.driver.waitJob(jid, S('mesh-budget-s'))
      } catch (e) { mesh.error = err(e) }
      mesh.peak_rss_mb = probe.stop()
      mesh.wall_seconds = +(t() - tm).toFixed(2)
      mesh.status = job?.status ?? 'error'
      mesh.log_warnings = logLines(job)
      if (job && job.status !== 'succeeded') {
        mesh.error = job.error ?? mesh.error ?? null
        mesh.diagnostics = (job.result as { diagnostics?: unknown } | null)?.diagnostics ?? null
        mesh.retries = logLines(job, ['info', 'warning']).filter((l) => /retr/i.test(l))
      }
      flush()
      const mid = job?.status === 'succeeded' ? (job.result as { mesh_id?: string } | null)?.mesh_id : null
      if (mid) {
        const sum = await s.driver.mesh(p.id, mid)
        Object.assign(mesh, meshMetrics(sum))
        writeFileSync(resolve(DECKS, `${ID}.summary.json`), JSON.stringify(sum))
        try {
          const deck = await s.driver.exportText(p.id, mid, 'inp')
          writeFileSync(resolve(DECKS, `${ID}.inp`), deck)
          mesh.deck = resolve(DECKS, `${ID}.inp`)
          mesh.deck_bytes = Buffer.byteLength(deck)
        } catch (e) { mesh.deck_error = err(e) }
        flush()
        try {
          await waitStore(page, `(s) => !!s.meshBuffers && ${IDLE}`, null, S('mesh-budget-s'))
          await openQualityTab(page)
          await isoView(page)
          shots.output = await capture(page, '02_output')
          // 3b. notable: isolate the worst histogram bin of the worst metric (warn / fail), or body colours (assembly)
          const verdict = mesh.verdict as string | null
          if (verdict === 'warn' || verdict === 'fail') {
            const q = [...(sum.quality ?? [])].sort((a, b) => b.below_threshold - a.below_threshold)[0]
            if (q && q.below_threshold > 0) {
              const nz = q.counts.map((c, i) => (c > 0 ? i : -1)).filter((i) => i >= 0)
              const bin = q.higher_is_better ? nz[0] : nz[nz.length - 1]
              const card = page.locator(tid('quality-metric-card', { metric: q.name }))
              await card.locator(tid('hist-bin', { bin })).click()
              await page.waitForTimeout(200)
              shots.extra = { ...(await capture(page, '03_quality_or_contact')), kind: `isolated worst ${q.name} bin ${bin} (${q.counts[bin]} elements)` }
              await card.locator(tid('hist-bin', { bin })).click()
            }
          } else if (topo.bodies.length > 1) {
            // assembly: the CAD model with a distinct display colour per body (the app's own body-colour action, as the
            // Inspector's colour swatch calls it; display only). Largest bodies first, at most BODY_COLOURS of them.
            await cadDisplay(page)
            const tags = [...topo.bodies].sort((a, b) => b.volume - a.volume).slice(0, BODY_COLOURS).map((b) => b.tag)
            await page.evaluate(async ({ tags, palette }) => {
              const src = '/src/store/workspace.ts'
              const { useWorkspace } = await import(/* @vite-ignore */ src)
              tags.forEach((tag: number, i: number) => useWorkspace.getState().setBodyStyle(tag, { color: palette[i % palette.length] }))
            }, { tags, palette: PALETTE })
            await isoView(page)
            shots.extra = { ...(await capture(page, '03_quality_or_contact')), kind: `${topo.bodies.length} bodies in distinct colours${topo.bodies.length > BODY_COLOURS ? ` (largest ${BODY_COLOURS} coloured)` : ''}` }
          }
        } catch (e) { R.notes.push(`output screenshot: ${err(e)}`) }
      } else {
        // failure: the diagnostics card with the failing entities located in the viewport
        try {
          await waitStore(page, `(s) => ${IDLE}`, null, 30_000)
          const card = page.locator(tid('diagnostics-card')).first()
          await card.waitFor({ timeout: 15_000 }).catch(() => undefined)
          // Locate is rendered but disabled when the failure names no entity (knight, Wave 2): click it only when it
          // is enabled, with a short timeout, and take the screenshot whatever happens
          const locate = page.locator(tid('diagnostics-locate')).first()
          const canLocate = await locate.isVisible().catch(() => false) && await locate.isEnabled().catch(() => false)
          if (canLocate) {
            await locate.click({ timeout: 3_000 }).then(() => page.waitForTimeout(300)).catch((e) => { R.notes.push(`locate: ${err(e)}`) })
          }
          mesh.diagnostics_card = await card.isVisible().catch(() => false)
        } catch (e) { R.notes.push(`failure screenshot: ${err(e)}`) }
        try { shots.output = await capture(page, '02_output') } catch (e) { R.notes.push(`failure screenshot: ${err(e)}`) }
      }
      flush()

      // 4. optional stress modes (Driver, never abort the run)
      const stress: Record<string, unknown>[] = []
      R.stress = stress
      const modes: [string, (m: MeshSettings) => MeshSettings][] = []
      if (args['try-hex']) modes.push(['hex', (m) => ({ ...m, global_settings: { ...m.global_settings, element_type: 'hexahedral' } })])
      if (args['try-shell']) modes.push(['shell', (m) => ({ ...m, global_settings: { ...m.global_settings, element_type: 'surface_tri', element_order: 1 } })])
      if (args['try-inflation']) modes.push(['inflation', (m) => ({
        ...m,
        inflation_controls: [{
          id: 'pilot-inflation', name: 'pilot inflation (all bodies)', enabled: true, scope: 'body',
          entities: topo!.bodies.map((b) => ({ dim: 3 as const, tag: b.tag })),
          first_layer_thickness: +(Math.max(topo!.suggested.min_size, topo!.diagonal * 1e-3) * 0.5).toPrecision(3), growth_rate: 1.2, num_layers: 3, method: 'prism_layers',
        }],
      })])
      for (const [mode, patch] of modes) {
        const row: Record<string, unknown> = { mode }
        stress.push(row)
        const pr = new RssProbe(api.dataDir, 'mesh0_mesher.worker.mesh_worker').start()
        const ts = t()
        try {
          const base = defaultSettings(await s.driver.getSettings(p.id))
          const r = await s.driver.meshAndWait(p.id, `pilot ${mode}`, patch(base), S('stress-budget-s'))
          row.status = r.job.status
          row.error = r.job.error ?? null
          row.diagnostics = (r.job.result as { diagnostics?: { message?: string; category?: string } } | null)?.diagnostics ?? null
          if (r.mesh) Object.assign(row, { elements: r.mesh.num_elements, element_counts: r.mesh.element_counts, verdict: r.mesh.gates?.verdict ?? null, worst: worst(r.mesh), warnings: r.mesh.warnings ?? [] })
          // hex is graded per body (PR-B5): which bodies were swept, from which source, how good, and why not
          if (r.mesh && mode === 'hex') Object.assign(row, { hex: hexSummary(r.mesh), hex_bodies: hexBodies(r.mesh) })
        } catch (e) { row.status = 'error'; row.error = err(e) }
        row.peak_rss_mb = pr.stop()
        row.wall_seconds = +(t() - ts).toFixed(2)
        flush()
      }
    }
    R.ui = { console_errors: consoleErrors().slice(0, 30) }
    R.finished_at = new Date().toISOString()
    R.complete = true
  } catch (e) {
    R.fatal = err(e)
  } finally {
    flush()
    await s?.close().catch(() => undefined)
  }
}

await main()
process.exit(0)
