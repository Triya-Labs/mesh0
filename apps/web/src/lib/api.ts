/** Typed client for the mesh0 mesher: the meshing service over HTTP (VITE_BACKEND=server) or, by default, the
 * in-browser backend (src/local) that runs gmsh/OpenCASCADE as WebAssembly with the same API surface. */
import { localApi } from '../local/localApi'
import { ApiError } from './apiError'
import type { Account, DefeatureKind, DefeaturePreview, EntityRef, Estimate, GeometryTopology, HealingSettings, Job, Measurement, MeshSettings, MeshSummary, PricingRates, Project, Sample } from './types'

export { ApiError }
export type BackendMode = 'local' | 'server'
export interface Health { status: string; gmsh: string; cpus: number; max_threads: number; mode?: BackendMode }

export const API_BASE: string = (import.meta.env.VITE_API_BASE as string | undefined) ?? ''


async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(API_BASE + path, { headers: { Accept: 'application/json', ...(init?.body instanceof FormData ? {} : { 'Content-Type': 'application/json' }), ...init?.headers }, ...init })
  if (!res.ok) {
    let detail: unknown = await res.text()
    try { detail = JSON.parse(detail as string) } catch { /* plain text */ }
    throw new ApiError(res.status, (detail as { detail?: unknown })?.detail ?? detail)
  }
  if (res.status === 204) return undefined as T
  return (await res.json()) as T
}

export const remoteApi = {
  mode: 'server' as BackendMode,
  health: () => request<Health>('/api/health'),
  samples: () => request<Sample[]>('/api/samples'),
  formats: () => request<{ supported: string[]; preferred: string; max_upload_mb: number }>('/api/formats'),
  pricing: () => request<PricingRates>('/api/pricing'),
  account: () => request<Account>('/api/account'),

  projects: () => request<Project[]>('/api/projects'),
  project: (id: string) => request<Project>(`/api/projects/${id}`),
  createProject: (body: { name: string; description?: string; sample?: string | null }) => request<Project>('/api/projects', { method: 'POST', body: JSON.stringify(body) }),
  updateProject: (id: string, body: Partial<Pick<Project, 'name' | 'description' | 'tags' | 'display'>>) => request<Project>(`/api/projects/${id}`, { method: 'PATCH', body: JSON.stringify(body) }),
  deleteProject: (id: string) => request<void>(`/api/projects/${id}`, { method: 'DELETE' }),

  uploadGeometry: (id: string, file: File) => {
    const fd = new FormData()
    fd.append('file', file)
    return request<Job>(`/api/projects/${id}/geometry`, { method: 'POST', body: fd })
  },
  loadSample: (id: string, sample: string) => request<Job>(`/api/projects/${id}/geometry/sample/${sample}`, { method: 'POST' }),
  reprocessGeometry: (id: string, healing: HealingSettings) => request<Job>(`/api/projects/${id}/geometry/reprocess`, { method: 'POST', body: JSON.stringify(healing) }),
  topology: (id: string) => request<GeometryTopology>(`/api/projects/${id}/geometry/topology`),
  tessellation: async (id: string) => {
    const res = await fetch(`${API_BASE}/api/projects/${id}/geometry/tessellation`)
    if (!res.ok) throw new ApiError(res.status, await res.text())
    return res.arrayBuffer()
  },

  /** Minimum distance (and angle) between two entities of the processed geometry. */
  measure: (id: string, a: EntityRef, b: EntityRef) => request<Measurement>(`/api/projects/${id}/geometry/measure`, { method: 'POST', body: JSON.stringify({ a, b }) }),

  getSettings: (id: string) => request<MeshSettings>(`/api/projects/${id}/mesh-settings`),
  putSettings: (id: string, s: MeshSettings) => request<MeshSettings>(`/api/projects/${id}/mesh-settings`, { method: 'PUT', body: JSON.stringify(s) }),

  estimate: (id: string, settings: MeshSettings) => request<Job>(`/api/projects/${id}/estimate`, { method: 'POST', body: JSON.stringify({ settings }) }),
  createMesh: (id: string, name: string, settings: MeshSettings) => request<Job>(`/api/projects/${id}/meshes`, { method: 'POST', body: JSON.stringify({ name, settings }) }),
  meshes: (id: string) => request<MeshSummary[]>(`/api/projects/${id}/meshes`),
  mesh: (id: string, mid: string) => request<MeshSummary>(`/api/projects/${id}/meshes/${mid}`),
  renameMesh: (id: string, mid: string, name: string) => request<MeshSummary>(`/api/projects/${id}/meshes/${mid}`, { method: 'PATCH', body: JSON.stringify({ name }) }),
  deleteMesh: (id: string, mid: string) => request<void>(`/api/projects/${id}/meshes/${mid}`, { method: 'DELETE' }),
  meshBuffer: async (id: string, mid: string, onProgress?: (loaded: number, total: number) => void) => {
    const res = await fetch(`${API_BASE}/api/projects/${id}/meshes/${mid}/buffer`)
    if (!res.ok) throw new ApiError(res.status, await res.text())
    const total = Number(res.headers.get('content-length') ?? 0)
    if (!res.body || !onProgress) return res.arrayBuffer()
    const reader = res.body.getReader()
    const chunks: Uint8Array[] = []
    let loaded = 0
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      chunks.push(value)
      loaded += value.byteLength
      onProgress(loaded, total)
    }
    const out = new Uint8Array(loaded)
    let off = 0
    for (const c of chunks) { out.set(c, off); off += c.byteLength }
    return out.buffer
  },
  exportUrl: (id: string, mid: string, fmt: string) => `${API_BASE}/api/projects/${id}/meshes/${mid}/export/${fmt}`,
  /** Save an export (.inp, .msh, ...) to the user's disk. */
  async download(id: string, mid: string, fmt: string): Promise<void> {
    const a = document.createElement('a')
    a.href = remoteApi.exportUrl(id, mid, fmt)
    a.download = ''
    a.click()
  },

  jobs: (projectId?: string) => request<Job[]>(`/api/jobs${projectId ? `?project_id=${projectId}` : ''}`),
  job: (jobId: string, since = 0) => request<Job & { log_total: number; log_offset: number }>(`/api/jobs/${jobId}?since=${since}`),
  cancelJob: (jobId: string) => request<Job>(`/api/jobs/${jobId}/cancel`, { method: 'POST' }),

  /** Subscribe to a job over SSE; falls back to polling if EventSource fails. Returns an unsubscribe function. */
  watchJob(jobId: string, onUpdate: (job: Job, newLog: Job['log']) => void, onEnd?: (job: Job) => void): () => void {
    let closed = false
    let es: EventSource | null = null
    let pollTimer: ReturnType<typeof setTimeout> | null = null
    let last: Job | null = null
    const finish = (job: Job) => { if (!closed) { closed = true; es?.close(); if (pollTimer) clearTimeout(pollTimer); onEnd?.(job) } }
    const poll = async (since = 0) => {
      if (closed) return
      try {
        const j = await remoteApi.job(jobId, since)
        last = { ...j, log: [...(last?.log ?? []), ...j.log] }
        onUpdate(last, j.log)
        if (j.status === 'succeeded' || j.status === 'failed' || j.status === 'cancelled') return finish(last)
        pollTimer = setTimeout(() => poll(j.log_total), 700)
      } catch {
        pollTimer = setTimeout(() => poll(since), 1500)
      }
    }
    try {
      es = new EventSource(`${API_BASE}/api/jobs/${jobId}/events`)
      es.addEventListener('job', (ev) => {
        const j = JSON.parse((ev as MessageEvent).data) as Job
        last = { ...j, log: [...(last?.log ?? []), ...j.log] }
        onUpdate(last, j.log)
        if (j.status === 'succeeded' || j.status === 'failed' || j.status === 'cancelled') finish(last)
      })
      es.onerror = () => { if (!closed) { es?.close(); es = null; poll(last?.log.length ?? 0) } }
    } catch {
      poll()
    }
    return () => { closed = true; es?.close(); if (pollTimer) clearTimeout(pollTimer) }
  },
}

export type Api = typeof remoteApi

/** Calls only the meshing service answers (the in-browser backend has no OCP kernel): use behind `!isLocal`. */
export const serverApi = {
  /** The features the limits would remove (null = automatic size), without changing the geometry. */
  defeaturePreview: (id: string, limits: Partial<Record<DefeatureKind, number | null>>) =>
    request<DefeaturePreview>(`/api/projects/${id}/geometry/defeature/preview`, { method: 'POST', body: JSON.stringify({ limits }) }),
}

export const api: Api = import.meta.env.VITE_BACKEND === 'server' ? remoteApi : localApi
/** Meshing runs in this browser (WebAssembly): nothing is billed and data stays on the device. */
export const isLocal = api.mode === 'local'

export type { Estimate }
