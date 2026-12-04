/** The meshing service's REST API, implemented in the browser: projects, geometry, mesh jobs, exports and the account
 * live in IndexedDB; gmsh runs as WebAssembly in a Web Worker per job (twin of services/mesher/mesh0_mesher/routers). */
import type { EngineRequest, EngineResult } from '../engine/protocol.ts'
import { detectFormat, SUPPORTED } from '../engine/geometryIo.ts'
import { EXPORTS } from '../engine/mesh.ts'
import { bodyNames, geometryHash, remapSettings } from '../engine/remap.ts'
import { healingWithDefaults, withDefaults } from '../engine/settings.ts'
import type { Api, BackendMode, Health } from '../lib/api'
import { ApiError } from '../lib/apiError'
import type { Account, GeometryState, GeometryTopology, HealingSettings, Job, LedgerEntry, Measurement, MeshSettings, MeshSummary, Project, ProjectDisplay, Sample } from '../lib/types'
import { db, update, upsert } from './db'
import { jobLockName, manager, newId, utcnow } from './jobs'
import { browserMeshSettings } from './browserMesh'
import { estimate as priceEstimate, MAX_ELEMENTS, rates } from './pricing'

const MAX_UPLOAD_MB = 200
const BASE = import.meta.env.BASE_URL
const GMSH_VERSION = '5.0.0 (WebAssembly)'

const SAMPLES: Record<string, Omit<Sample, 'id' | 'size_bytes'>> = {
  bracket: { name: 'Bracket', file: 'bracket.step', description: 'Plate with bolt holes, boss and fillet', difficulty: 'easy' },
  flange: { name: 'Pipe flange', file: 'flange.step', description: 'Thin-wall flange with a bolt circle: curvature capture', difficulty: 'medium' },
  housing: { name: 'Housing assembly', file: 'housing.step', description: 'Two bodies sharing a contact face: conformal multi-body mesh', difficulty: 'medium' },
  tiny_features: { name: 'Small features', file: 'tiny_features.step', description: 'Sliver faces, short edges and a 0.8 mm hole: small-feature detection', difficulty: 'hard' },
  interference: { name: 'Overlaps and gaps', file: 'interference.step', description: 'Unfused blocks that overlap, touch and nearly touch: interface detection', difficulty: 'medium' },
  thin_plate: { name: 'Thin plate', file: 'thin_plate.step', description: '2 mm sheet with a hole and a slot: proximity capture', difficulty: 'medium' },
}

// ---- storage layout -------------------------------------------------------------------------------
const K = {
  project: (pid: string) => `project/${pid}`,
  mesh: (pid: string, mid: string) => `mesh/${pid}/${mid}`,
  meshes: (pid: string) => `mesh/${pid}/`,
  account: 'account',
  geo: (pid: string, name: 'source' | 'topology' | 'tess') => `blob/${pid}/geometry/${name}`,
  meshFile: (pid: string, mid: string, name: string) => `blob/${pid}/meshes/${mid}/${name}`,
  projectBlobs: (pid: string) => `blob/${pid}/`,
}

function notFound(what: string): never {
  throw new ApiError(404, `${what} not found`)
}

async function getProject(pid: string): Promise<Project> {
  return (await db.get<Project>('docs', K.project(pid))) ?? notFound('Project')
}

async function saveProject(p: Project): Promise<Project> {
  p.updated_at = utcnow()
  await db.put('docs', K.project(p.id), p)
  return p
}

async function updateProject(pid: string, mutate: (p: Project) => void): Promise<Project | undefined> {
  return update<Project>(K.project(pid), (p) => { mutate(p); p.updated_at = utcnow() })
}

/** Twin of the service's ProjectDisplay validation (models.py): #rrggbb colours, opacity in [0, 1], body references only. */
function projectDisplay(d: ProjectDisplay): ProjectDisplay {
  const body_styles = (d.body_styles ?? []).map((e) => {
    if (!e?.entity || !Number.isInteger(e.entity.tag) || e.entity.dim !== 3) throw new ApiError(422, 'body_styles: entity must be a body reference')
    if (e.color != null && !/^#[0-9a-fA-F]{6}$/.test(e.color)) throw new ApiError(422, `body_styles: invalid colour '${e.color}'`)
    const opacity = e.opacity ?? 1
    if (!(typeof opacity === 'number' && opacity >= 0 && opacity <= 1)) throw new ApiError(422, 'body_styles: opacity must be between 0 and 1')
    return { entity: { dim: 3 as const, tag: e.entity.tag, fingerprint: e.entity.fingerprint ?? null }, color: e.color ?? null, opacity, scale: e.scale ?? null }
  })
  return { body_styles }
}

function blankProject(name: string, description = ''): Project {
  const now = utcnow()
  return { id: newId('prj'), name, description, created_at: now, updated_at: now, geometry: null, mesh_settings: withDefaults(), mesh_ids: [], credits_spent: 0, tags: [], display: { body_styles: [] } }
}

async function getAccount(): Promise<Pick<Account, 'name' | 'plan' | 'balance_credits' | 'ledger'>> {
  return (await db.get('docs', K.account)) ?? { name: 'This device', plan: 'Local · free', balance_credits: 0, ledger: [] }
}

async function record(entry: Omit<LedgerEntry, 'id' | 'at'>): Promise<void> {
  // read-modify-write in one transaction: two jobs finishing together must not lose an entry
  await upsert<Awaited<ReturnType<typeof getAccount>>>(K.account, await getAccount(), (acc) => {
    acc.ledger = [{ id: newId('txn'), at: utcnow(), ...entry }, ...acc.ledger].slice(0, 500)
  })
}

let persistAsked = false
/** Ask the browser not to evict our IndexedDB data under storage pressure (best effort). */
function persistStorage() {
  if (persistAsked) return
  persistAsked = true
  void navigator.storage?.persist?.().catch(() => undefined)
}

async function sampleBytes(file: string): Promise<Uint8Array> {
  const res = await fetch(`${BASE}samples/${file}`)
  if (!res.ok) throw new ApiError(404, `Sample ${file} not found`)
  return new Uint8Array(await res.arrayBuffer())
}

async function sourceBytes(pid: string): Promise<Uint8Array> {
  const b = await db.get<ArrayBuffer>('blobs', K.geo(pid, 'source'))
  if (!b) throw new ApiError(404, 'Source geometry missing')
  return new Uint8Array(b)
}

// ---- geometry -------------------------------------------------------------------------------------
async function ingestGeometry(p: Project, bytes: Uint8Array, filename: string, healing: HealingSettings, reason: 'replace' | 'reheal' = 'replace'): Promise<Job> {
  let fmt: string
  try { fmt = detectFormat(filename) } catch (e) { throw new ApiError(400, (e as Error).message) }
  for (const old of manager.running(p.id, 'geometry')) manager.cancel(old.id) // a newer upload supersedes a running import
  // the topology the current references were made against, to re-attach them once the new geometry is ready
  const oldTopo = (await db.get<GeometryTopology>('blobs', K.geo(p.id, 'topology'))) ?? null
  const previousFilename = p.geometry?.filename ?? ''
  const operations = p.mesh_settings.operations ?? []
  const hash = await geometryHash(bytes, healing, operations)
  const job = manager.newJob(p.id, 'geometry', 1)
  // mark the geometry as processing first: from here on no mesh or estimate can start on the outputs deleted below
  await updateProject(p.id, (proj) => {
    proj.geometry = { filename, format: fmt, size_bytes: bytes.byteLength, uploaded_at: utcnow(), status: 'processing', job_id: job.id, error: null, stats: {} }
    proj.mesh_settings.healing = healing
  })
  await Promise.all((['topology', 'tess'] as const).map((n) => db.del('blobs', K.geo(p.id, n))))
  await db.put('blobs', K.geo(p.id, 'source'), bytes.slice().buffer)
  const req: EngineRequest = { kind: 'geometry', filename, source: bytes, healing, operations }
  manager.start(job, req, async (j, result, status) => {
    const cur = await db.get<Project>('docs', K.project(p.id))
    if (!cur?.geometry || cur.geometry.job_id !== j.id) return // superseded by a newer upload or deleted
    if (status === 'succeeded' && result?.kind === 'geometry') {
      await db.put('blobs', K.geo(p.id, 'topology'), result.output.topology)
      await db.put('blobs', K.geo(p.id, 'tess'), result.output.tessellation)
      j.result = { stats: result.output.stats, units: result.output.units, seconds: result.seconds, triangles: result.output.triangles }
    }
    const newTopo = status === 'succeeded' && result?.kind === 'geometry' ? result.output.topology as GeometryTopology : null
    await updateProject(p.id, (proj) => {
      if (!proj.geometry || proj.geometry.job_id !== j.id) return
      if (status === 'succeeded' && result) {
        proj.geometry.status = 'ready'
        proj.geometry.stats = (j.result?.stats ?? {}) as GeometryState['stats']
        proj.geometry.error = null
        proj.geometry.hash = hash
        if (newTopo) {
          // match every control's entity references against the new topology (engine/remap.ts) and record the report
          const { settings, report } = remapSettings(withDefaults(proj.mesh_settings), oldTopo, newTopo)
          proj.mesh_settings = settings
          proj.geometry.mapping = oldTopo
            ? { job_id: j.id, reason, previous_filename: previousFilename, filename: proj.geometry.filename, created_at: utcnow(), ...report }
            : null
        }
      } else {
        proj.geometry.status = 'failed'
        proj.geometry.error = j.error ?? (status === 'cancelled' ? 'Geometry processing was cancelled' : 'Geometry processing failed')
      }
    })
  })
  return job
}

async function topologyOf(pid: string): Promise<GeometryTopology> {
  const p = await getProject(pid)
  const t = await db.get<GeometryTopology>('blobs', K.geo(pid, 'topology'))
  if (!p.geometry || p.geometry.status !== 'ready' || !t) throw new ApiError(404, 'Topology not available yet')
  return t
}

async function readyProject(pid: string): Promise<Project> {
  const p = await getProject(pid)
  if (!p.geometry || p.geometry.status !== 'ready') throw new ApiError(409, 'Geometry is not ready')
  return p
}

async function meshRequest(p: Project, settings: MeshSettings, kind: 'mesh' | 'estimate', name: string): Promise<{ req: EngineRequest; settings: MeshSettings; warnings: string[] }> {
  const topo = await topologyOf(p.id)
  // one thread, and Delaunay instead of HXT: HXT's wasm trap kills the browser tab (see browserMesh.ts)
  const { settings: s, warnings } = browserMeshSettings(settings)
  return {
    req: {
      kind, filename: p.geometry!.filename, source: await sourceBytes(p.id), settings: s, meshName: name, units: topo.units ?? 'mm',
      bodyNames: bodyNames(topo, settings),
    },
    settings: s,
    warnings,
  }
}

/** Say in the job log why the browser meshes with other settings than the user picked. */
function logWarnings(job: Job, warnings: string[]) {
  for (const text of warnings) job.log.push({ t: Date.now() / 1000, level: 'warning', text })
}

// last estimate per project: used to enforce the element limit on mesh requests
const lastEstimate = new Map<string, { elements: number; settings: string }>()

// ---- the API ---------------------------------------------------------------------------------------
export const localApi: Api = {
  mode: 'local' as BackendMode,
  health: async (): Promise<Health> => ({ status: 'ok', gmsh: GMSH_VERSION, cpus: navigator.hardwareConcurrency || 1, max_threads: 1, mode: 'local' }),
  samples: async () => {
    const out: Sample[] = []
    for (const [id, s] of Object.entries(SAMPLES)) out.push({ id, ...s, size_bytes: 0 })
    return out
  },
  formats: async () => ({ supported: SUPPORTED, preferred: '.step', max_upload_mb: MAX_UPLOAD_MB }),
  pricing: async () => rates(),
  account: async () => {
    const acc = await getAccount()
    const projects = await db.list<Project>('docs', 'project/')
    let storage = 0
    try { storage = (await navigator.storage?.estimate?.())?.usage ?? 0 } catch { /* unsupported */ }
    return { ...acc, storage_bytes: storage, projects: projects.length, pricing: rates() }
  },

  projects: async () => (await db.list<Project>('docs', 'project/')).sort((a, b) => b.updated_at.localeCompare(a.updated_at)),
  project: (id) => getProject(id),
  createProject: async (body) => {
    persistStorage()
    const p = await saveProject(blankProject(body.name.trim() || 'Untitled project', body.description ?? ''))
    if (body.sample) {
      const s = SAMPLES[body.sample] ?? (() => { throw new ApiError(400, `Unknown sample '${body.sample}'`) })()
      await ingestGeometry(p, await sampleBytes(s.file), s.file, withDefaults().healing)
    }
    return getProject(p.id)
  },
  updateProject: async (id, body) => {
    await getProject(id)
    return (await updateProject(id, (p) => {
      if (body.name != null) p.name = body.name.trim()
      if (body.description != null) p.description = body.description.trim()
      if (body.tags != null) p.tags = body.tags
      if (body.display != null) p.display = projectDisplay(body.display) // replaced as a whole, validated as the service does
    }))!
  },
  deleteProject: async (id) => {
    await getProject(id)
    manager.forget(id) // running workers are stopped first
    await db.del('docs', K.project(id))
    await db.delPrefix('docs', K.meshes(id))
    await db.delPrefix('blobs', K.projectBlobs(id))
  },

  uploadGeometry: async (id, file) => {
    const p = await getProject(id)
    if (file.size > MAX_UPLOAD_MB << 20) throw new ApiError(413, `File larger than ${MAX_UPLOAD_MB} MB`)
    try { detectFormat(file.name) } catch (e) { throw new ApiError(400, (e as Error).message) }
    persistStorage()
    return ingestGeometry(p, new Uint8Array(await file.arrayBuffer()), file.name || 'geometry.step', p.mesh_settings.healing)
  },
  loadSample: async (id, sample) => {
    const p = await getProject(id)
    const s = SAMPLES[sample] ?? (() => { throw new ApiError(400, `Unknown sample '${sample}'`) })()
    return ingestGeometry(p, await sampleBytes(s.file), s.file, p.mesh_settings.healing)
  },
  reprocessGeometry: async (id, healing) => {
    const p = await getProject(id)
    if (!p.geometry) throw new ApiError(400, 'No geometry uploaded')
    return ingestGeometry(p, await sourceBytes(id), p.geometry.filename, healingWithDefaults(healing), 'reheal')
  },
  topology: (id) => topologyOf(id),
  tessellation: async (id) => {
    const p = await getProject(id)
    const t = await db.get<ArrayBuffer>('blobs', K.geo(id, 'tess'))
    if (!p.geometry || p.geometry.status !== 'ready' || !t) throw new ApiError(404, 'Tessellation not available yet')
    return t
  },

  measure: async (id, a, b) => {
    const p = await readyProject(id)
    const topo = await topologyOf(id)
    const source = await sourceBytes(id)
    // an internal job like exports: filtered out of jobs() and dropped when it settles
    const job = manager.newJob(id, 'export' as Job['kind'], 1)
    try {
      return await new Promise<Measurement>((resolve, reject) => {
        manager.start(job, { kind: 'measure', filename: p.geometry!.filename, source, healing: healingWithDefaults(topo.healing_applied), a, b, operations: p.mesh_settings.operations ?? [] }, (j, result, status) => {
          if (status === 'succeeded' && result?.kind === 'measure') resolve(result.measurement)
          else reject(new ApiError(status === 'failed' && /No entity/.test(j.error ?? '') ? 400 : 500, `Measurement ${status === 'cancelled' ? 'was cancelled' : 'failed'}${j.error ? `: ${j.error}` : ''}`))
        })
      })
    } finally {
      manager.drop(job.id)
    }
  },

  getSettings: async (id) => (await getProject(id)).mesh_settings,
  putSettings: async (id, s) => {
    await getProject(id)
    return (await updateProject(id, (p) => { p.mesh_settings = s }))!.mesh_settings
  },

  estimate: async (id, settings) => {
    const p = await readyProject(id)
    for (const old of manager.running(id, 'estimate')) manager.cancel(old.id) // a newer estimate supersedes a running one
    const { req, settings: run, warnings } = await meshRequest(p, settings, 'estimate', 'estimate') // before the job exists: a failure here leaves no zombie job
    const job = manager.newJob(id, 'estimate', 1)
    logWarnings(job, warnings)
    const gs = run.global_settings // the settings that actually run
    manager.start(job, req, (j, result, status) => {
      if (status !== 'succeeded' || result?.kind !== 'estimate') return
      const est = result.estimate
      const e = { ...priceEstimate(est.elements, est.nodes, est.surface_elements, gs.algorithm_3d, gs.element_order, gs.element_type, [...warnings, ...result.warnings]), hmax: est.hmax, hmin: est.hmin }
      j.result = { estimate: e }
      j.estimate_credits = 0
      lastEstimate.set(id, { elements: e.elements, settings: JSON.stringify(settings) })
    })
    return job
  },
  createMesh: async (id, name, settings) => {
    const p = await readyProject(id)
    if (settings) await updateProject(id, (proj) => { proj.mesh_settings = settings })
    if (manager.running(id, 'mesh').length) throw new ApiError(409, 'A mesh job is already running for this project')
    const last = lastEstimate.get(id)
    if (last && last.settings === JSON.stringify(settings) && last.elements > MAX_ELEMENTS) {
      throw new ApiError(409, `Estimated ${last.elements.toLocaleString('en-US')} elements exceeds the ${MAX_ELEMENTS.toLocaleString('en-US')} element limit`)
    }
    const mid = newId('msh')
    const meshName = name || `Mesh ${p.mesh_ids.length + 1}`
    const { req, warnings } = await meshRequest(p, settings, 'mesh', meshName) // before the job exists: a failure here leaves no zombie job
    const geometryHash = p.geometry?.hash ?? null // the geometry this mesh is made from
    const job = manager.newJob(id, 'mesh', 1)
    logWarnings(job, warnings)
    manager.start(job, req, async (j, result: EngineResult | null, status) => {
      if (status !== 'succeeded' || result?.kind !== 'mesh') return
      if (!(await db.get('docs', K.project(id)))) return // project deleted meanwhile
      const s = { ...result.summary, warnings: [...warnings, ...result.summary.warnings] }
      // Blobs, not ArrayBuffers: Chromium stores a Blob out of line, but refuses an ArrayBuffer value over 127 MiB, which
      // the viewer buffer passes near 1.9 M elements (F-41). Readers accept both (meshes stored before PR-15).
      await db.put('blobs', K.meshFile(id, mid, M0B), new Blob([result.buffer]))
      await db.put('blobs', K.meshFile(id, mid, EXPORTS.inp), result.inp)
      if (result.msh) await db.put('blobs', K.meshFile(id, mid, MSH_MASTER), new Blob([result.msh as BlobPart]))
      const summary: MeshSummary = {
        id: mid, project_id: id, name: meshName, created_at: utcnow(), settings,
        num_nodes: s.num_nodes, num_elements: s.num_elements, element_counts: s.element_counts, per_body: s.per_body, quality: s.quality, gates: s.gates, dof: s.dof,
        worst_elements: s.worst_elements, wall_seconds: j.wall_seconds, cpu_cores: j.cpu_cores, cost_credits: 0, exports: s.exports, warnings: s.warnings,
        bbox: s.bbox, skin_triangles: s.skin_triangles, mesh_seconds: s.mesh_seconds, metered_credits: 0, geometry_hash: geometryHash,
        deterministic: s.deterministic, threads_used: s.threads_used, algorithm_3d_used: s.algorithm_3d_used, gmsh_version: s.gmsh_version, retries: s.retries,
      }
      await db.put('docs', K.mesh(id, mid), summary)
      if (!(await updateProject(id, (proj) => { proj.mesh_ids.push(mid) }))) {
        // the project was deleted while the results were being written: do not leave orphaned blobs behind
        await db.delPrefix('blobs', `blob/${id}/meshes/${mid}/`)
        await db.del('docs', K.mesh(id, mid))
        return
      }
      await record({ project_id: id, job_id: j.id, kind: 'mesh', credits: 0, description: `Mesh '${meshName}' - ${s.num_elements.toLocaleString('en-US')} elements · on this device`,
        detail: { wall_seconds: j.wall_seconds, cores: j.cpu_cores, rate: 0, metered_credits: 0, minimum_applied: false, mesh_id: mid } })
      j.cost_credits = 0
      // like the service, the job result carries the summary without the worst-element list (it is in the mesh document)
      j.result = { mesh_id: mid, summary: Object.fromEntries(Object.entries(s).filter(([k]) => k !== 'worst_elements')), credits: 0 }
    })
    return job
  },
  meshes: async (id) => {
    await getProject(id)
    return (await db.list<MeshSummary>('docs', K.meshes(id))).sort((a, b) => b.created_at.localeCompare(a.created_at))
  },
  mesh: async (id, mid) => (await db.get<MeshSummary>('docs', K.mesh(id, mid))) ?? notFound('Mesh'),
  renameMesh: async (id, mid, name) => (await update<MeshSummary>(K.mesh(id, mid), (m) => { m.name = String(name) })) ?? notFound('Mesh'),
  deleteMesh: async (id, mid) => {
    await db.del('docs', K.mesh(id, mid))
    await db.delPrefix('blobs', `blob/${id}/meshes/${mid}/`)
    await updateProject(id, (p) => { p.mesh_ids = p.mesh_ids.filter((m) => m !== mid) })
  },
  meshBuffer: async (id, mid, onProgress) => {
    const stored = await db.get<Blob | ArrayBuffer>('blobs', K.meshFile(id, mid, M0B))
    if (!stored) throw new ApiError(404, 'Mesh buffer not found')
    const b = await bytesOf(stored)
    onProgress?.(b.byteLength, b.byteLength)
    return b
  },
  exportUrl: () => '',
  async download(id, mid, fmt) {
    const s = await localApi.mesh(id, mid)
    const blob = await exportBlob(id, mid, fmt)
    const stem = s.name.replace(/[^A-Za-z0-9_-]/g, '_') || 'mesh'
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `${stem}.${fmt}`
    a.click()
    setTimeout(() => URL.revokeObjectURL(url), 60_000)
  },

  jobs: async (projectId) => manager.list(projectId).filter((j) => (j.kind as string) !== 'export').map((j) => ({ ...j, log: j.log.slice(-5) })),
  job: async (jobId, since = 0) => {
    const j = manager.get(jobId) ?? notFound('Job')
    return { ...j, log: j.log.slice(since), log_offset: since, log_total: j.log.length }
  },
  cancelJob: async (jobId) => manager.cancel(jobId) ?? notFound('Job'),

  watchJob(jobId, onUpdate, onEnd) {
    let seen = 0
    let closed = false
    const emit = (j: Job) => {
      if (closed) return
      // a fresh object per update: the store and React compare by reference
      const snapshot = { ...j, log: j.log.slice() }
      const fresh = j.log.slice(seen)
      seen = j.log.length
      onUpdate(snapshot, fresh)
      if (j.status === 'succeeded' || j.status === 'failed' || j.status === 'cancelled') { closed = true; unsub(); onEnd?.(snapshot) }
    }
    const unsub = manager.watch(jobId, emit)
    const j = manager.get(jobId)
    if (j) queueMicrotask(() => emit(j))
    return () => { closed = true; unsub() }
  },
}

const M0B = 'mesh.m0b'
/** The binary .msh written by gmsh-wasm: internal only (its MSH 4.1 header records the wasm32 sizeof(size_t) = 4, which
 * 64-bit gmsh refuses), and the source of every derived download, the user's .msh included (F-24/F-31). */
const MSH_MASTER = 'master.msh'
/** Downloads made from the master on first request, then cached under their own names. */
const DERIVED = new Set(['msh', 'vtk', 'unv', 'bdf'])

/** A stored value as bytes: Blobs since PR-15, ArrayBuffers before. */
export async function bytesOf(v: Blob | ArrayBuffer): Promise<ArrayBuffer> {
  return v instanceof Blob ? v.arrayBuffer() : v
}

/** Meshes stored before PR-15 keep the binary master under the user's `.msh` name: move it to the internal key, so the
 * download is re-encoded like a new mesh's. */
async function migrateLegacyMaster(pid: string, mid: string): Promise<void> {
  if (await db.get('blobs', K.meshFile(pid, mid, MSH_MASTER))) return
  const legacy = await db.get<Blob | ArrayBuffer>('blobs', K.meshFile(pid, mid, EXPORTS.msh))
  if (!legacy) return
  await db.put('blobs', K.meshFile(pid, mid, MSH_MASTER), legacy instanceof Blob ? legacy : new Blob([legacy]))
  await db.del('blobs', K.meshFile(pid, mid, EXPORTS.msh))
}

/** The stored export, or a derived one (msh/vtk/unv/bdf come from the binary .msh master on first request and are
 * cached; the .msh download is ASCII MSH 4.1, readable by 64-bit gmsh). */
async function exportBlob(pid: string, mid: string, fmt: string): Promise<Blob> {
  if (!(fmt in EXPORTS)) throw new ApiError(400, `Unknown format ${fmt}. Available: ${Object.keys(EXPORTS).join(', ')}`)
  const key = K.meshFile(pid, mid, EXPORTS[fmt as keyof typeof EXPORTS])
  if (DERIVED.has(fmt)) await migrateLegacyMaster(pid, mid)
  const cached = await db.get<Blob | ArrayBuffer>('blobs', key)
  if (cached) return cached instanceof Blob ? cached : new Blob([cached])
  if (!DERIVED.has(fmt)) throw new ApiError(404, 'Export not found')
  const master = await db.get<Blob | ArrayBuffer>('blobs', K.meshFile(pid, mid, MSH_MASTER))
  if (!master) throw new ApiError(404, 'Export not found')
  const msh = new Uint8Array(await bytesOf(master))
  // an internal job: filtered out of jobs() and dropped when it settles (success, failure or cancellation)
  const job = manager.newJob(pid, 'export' as Job['kind'], 1)
  let data: Uint8Array
  try {
    data = await new Promise<Uint8Array>((resolve, reject) => {
      manager.start(job, { kind: 'export', msh, format: fmt as Exclude<keyof typeof EXPORTS, 'inp'> }, (j, result, status) => {
        if (status === 'succeeded' && result?.kind === 'export') resolve(result.data)
        else reject(new ApiError(500, `Export ${fmt} ${status === 'cancelled' ? 'was cancelled' : 'failed'}${j.error ? `: ${j.error}` : ''}`))
      })
    })
  } finally {
    manager.drop(job.id)
  }
  const blob = new Blob([data as BlobPart])
  await db.put('blobs', key, blob)
  return blob
}

/** Jobs that were running when the page was closed can never finish: mark them so the UI recovers (main.py lifespan). */
export async function recoverInterrupted(): Promise<void> {
  let alive = new Set<string>()
  if (navigator.locks?.query) {
    // jobs running in other tabs hold a Web Lock (local/jobs.ts); without the Locks API we cannot tell, so do nothing
    alive = new Set(((await navigator.locks.query()).held ?? []).map((l) => l.name ?? ''))
  } else return
  for (const p of await db.list<Project>('docs', 'project/')) {
    const jid = p.geometry?.job_id ?? ''
    if (p.geometry?.status === 'processing' && !manager.get(jid) && !alive.has(jobLockName(jid))) {
      await updateProject(p.id, (proj) => {
        if (proj.geometry?.status === 'processing' && proj.geometry.job_id === jid) {
          proj.geometry.status = 'failed'
          proj.geometry.error = 'The page was closed while the geometry was being processed. Re-import it.'
        }
      })
    }
  }
}
