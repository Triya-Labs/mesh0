/** In-browser job manager: one engine Web Worker per job, live log + progress, cancellation and a time limit
 * (the twin of services/mesher/mesh0_mesher/jobs.py). */
import { diagnose } from '../engine/diagnostics.ts'
import type { EngineMessage, EngineRequest, EngineResult } from '../engine/protocol.ts'
import type { Job, JobLogLine } from '../lib/types.ts'

export const JOB_TIMEOUT_S = 1800
const MAX_LOG = 4000

const GMSH_LINE = /^(Info|Warning|Error|Debug)\s*:\s*(.*)$/
const PCT = /\[\s*(\d+)%\]/
// gmsh phases -> [progress start, progress end]; the engine's own events take over after meshing
const PHASES: [string, number, number, string][] = [
  ['Meshing 1D', 10, 14, 'Meshing edges'],
  ['Meshing 2D', 14, 26, 'Meshing surfaces'],
  ['Meshing 3D', 26, 56, 'Meshing volume'],
  ['Optimizing mesh', 56, 62, 'Optimizing'],
  ['Meshing order 2', 62, 68, 'Adding mid-side nodes'],
  ['Subdividing', 60, 66, 'Subdividing into hexahedra'],
  ['Optimizing high order', 66, 72, 'Optimizing curved elements'],
]
const phaseKey = (k: string) => k.toLowerCase().replace(/ /g, '_')
const PHASE_KEYS = new Set(PHASES.map(([k]) => phaseKey(k)))
const LEVEL: Record<string, JobLogLine['level']> = { Info: 'info', Warning: 'warning', Error: 'error', Debug: 'debug' }

export function newId(prefix: string): string {
  return `${prefix}_${crypto.randomUUID().replace(/-/g, '').slice(0, 10)}`
}
export const utcnow = () => new Date().toISOString()

type Listener = (job: Job) => void
/** Publishes a finished job (store writes). Runs for every outcome, like the service's on_done callbacks; `status` is
 * the outcome, while `job.status` still reads 'running' so nobody sees the final state before the results exist. */
type Done = (job: Job, result: EngineResult | null, status: Job['status']) => Promise<void> | void

/** Creates the engine worker; tests replace it. */
export let createWorker = (): Worker => new Worker(new URL('../engine/worker.ts', import.meta.url), { type: 'module', name: 'mesh0-engine' })
export function setWorkerFactory(f: () => Worker) { createWorker = f }

class JobManager {
  private jobs = new Map<string, Job>()
  private workers = new Map<string, Worker>()
  private listeners = new Map<string, Set<Listener>>()
  private t0 = new Map<string, number>()
  private dones = new Map<string, Done>()
  private releases = new Map<string, () => void>()
  private timers = new Map<string, ReturnType<typeof setTimeout>>()

  create(job: Job): Job {
    this.jobs.set(job.id, job)
    return job
  }

  newJob(projectId: string, kind: Job['kind'], cores = 1): Job {
    return this.create({
      id: newId('job'), project_id: projectId, kind, status: 'queued', progress: 0, phase: 'queued', message: '', created_at: utcnow(), started_at: null,
      finished_at: null, wall_seconds: 0, cpu_cores: cores, estimate_credits: null, cost_credits: null, result: null, error: null, log: [],
    })
  }

  get(id: string): Job | undefined { return this.jobs.get(id) }

  running(projectId: string, kind?: Job['kind']): Job[] {
    return [...this.jobs.values()].filter((j) => j.project_id === projectId && (j.status === 'queued' || j.status === 'running') && (!kind || j.kind === kind))
  }

  list(projectId?: string): Job[] {
    return [...this.jobs.values()].filter((j) => !projectId || j.project_id === projectId).sort((a, b) => b.created_at.localeCompare(a.created_at))
  }

  /** Run `req` in a fresh worker. `done` publishes the result (store writes) before listeners see the final state. */
  start(job: Job, req: EngineRequest, done?: Done, transfer: Transferable[] = []): Job {
    const w = createWorker()
    this.workers.set(job.id, w)
    if (done) this.dones.set(job.id, done)
    // a Web Lock held while the job runs tells other tabs it is alive (see localApi.recoverInterrupted)
    void navigator.locks?.request(jobLockName(job.id), () => new Promise<void>((r) => this.releases.set(job.id, r))).catch(() => undefined)
    this.t0.set(job.id, performance.now())
    Object.assign(job, { status: 'running', started_at: utcnow(), phase: 'starting', message: 'Starting worker' })
    this.bump(job)
    this.timers.set(job.id, setTimeout(() => this.finish(job, 'failed', null, done, `Job exceeded the ${JOB_TIMEOUT_S}s time limit`, 'Timed out'), JOB_TIMEOUT_S * 1000))
    w.onmessage = ({ data }: MessageEvent<EngineMessage>) => {
      if (job.status !== 'running') return
      if (data.type === 'progress') {
        job.progress = Math.max(job.progress, data.progress)
        job.phase = data.phase
        job.message = data.message || job.message
        if (data.message) this.log(job, data.message)
      } else if (data.type === 'log') {
        this.log(job, data.text, data.level)
      } else if (data.type === 'gmsh') {
        this.gmshLine(job, data.line)
      } else if (data.type === 'result') {
        void this.finish(job, 'succeeded', data.result, done)
        return
      } else if (data.type === 'error') {
        for (const l of (data.stack ?? '').split('\n').slice(-12)) if (l.trim()) this.log(job, l, 'debug')
        void this.finish(job, 'failed', null, done, data.error)
        return
      }
      this.bump(job)
    }
    w.onerror = (ev) => {
      ev.preventDefault()
      void this.finish(job, 'failed', null, done, ev.message || 'The mesher crashed (out of memory?)')
    }
    w.postMessage(req, transfer)
    return job
  }

  cancel(id: string): Job | undefined {
    const job = this.jobs.get(id)
    if (!job) return undefined
    if (job.status === 'queued' || job.status === 'running') {
      this.log(job, 'Job cancelled', 'warning')
      void this.finish(job, 'cancelled', null, this.dones.get(id), null, 'Cancelled')
    }
    return job
  }

  drop(id: string): void {
    this.jobs.delete(id)
    this.listeners.delete(id)
    this.dones.delete(id)
  }

  forget(projectId: string): void {
    for (const j of this.list(projectId)) {
      this.cancel(j.id)
      this.jobs.delete(j.id)
    }
  }

  /** Subscribe to every change of a job; returns an unsubscribe function. */
  watch(id: string, fn: Listener): () => void {
    const set = this.listeners.get(id) ?? new Set()
    set.add(fn)
    this.listeners.set(id, set)
    return () => set.delete(fn)
  }

  private async finish(job: Job, status: Job['status'], result: EngineResult | null, done?: Done, error: string | null = null, message?: string) {
    if ((job.status !== 'running' && job.status !== 'queued') || this.finalizing.has(job.id)) return
    // neither listeners nor get()/list() may see the final status before `done` has published the results
    this.finalizing.add(job.id)
    this.dones.delete(job.id)
    clearTimeout(this.timers.get(job.id))
    this.timers.delete(job.id)
    clearTimeout(this.pending.get(job.id))
    this.pending.delete(job.id)
    // terminating the worker is the only way to be sure gmsh's global state (and its memory) is gone
    this.workers.get(job.id)?.terminate()
    this.workers.delete(job.id)
    job.wall_seconds = Math.round((performance.now() - (this.t0.get(job.id) ?? performance.now()))) / 1000
    job.finished_at = utcnow()
    if (error) { job.error = scrubPaths(error); job.message = message ?? 'Failed'; this.log(job, job.error, 'error') }
    else if (message) job.message = message
    // a failed mesh: say which entities failed and what to try, from gmsh's log
    if (status === 'failed' && job.kind === 'mesh') job.result = { ...(job.result ?? {}), diagnostics: diagnose(job.error, job.log) }
    let final = status
    if (done) {
      try {
        await done(job, result, status)
      } catch (e) {
        final = 'failed'
        job.error = `Post-processing failed: ${(e as Error).message}`
        this.log(job, job.error, 'error')
      }
    }
    job.status = final
    if (final === 'succeeded') { job.progress = 100; job.phase = 'done' }
    this.releases.get(job.id)?.()
    this.releases.delete(job.id)
    this.finalizing.delete(job.id)
    this.bump(job)
  }

  private log(job: Job, text: string, level: JobLogLine['level'] = 'info') {
    job.log.push({ t: Date.now() / 1000, level, text: scrubPaths(text) })
    if (job.log.length > MAX_LOG) job.log.splice(0, job.log.length - MAX_LOG)
  }

  private gmshLine(job: Job, line: string) {
    const m = GMSH_LINE.exec(line)
    if (!m) { this.log(job, line, 'debug'); return }
    const text = scrubPaths(m[2])
    this.log(job, text, LEVEL[m[1]])
    const hit = PHASES.find(([key, , hi]) => text.startsWith(key) && job.progress < hi)
    if (hit) {
      const [key, lo, hi, label] = hit
      const pm = PCT.exec(text)
      job.progress = Math.max(job.progress, lo + (hi - lo) * (pm ? Number(pm[1]) / 100 : 0))
      job.phase = phaseKey(key)
      job.message = label
    } else {
      const pm = PCT.exec(text)
      if (pm && PHASE_KEYS.has(job.phase)) {
        const p = PHASES.find(([key]) => phaseKey(key) === job.phase)!
        job.progress = Math.max(job.progress, p[1] + (p[2] - p[1]) * Number(pm[1]) / 100)
      }
    }
    if (text.startsWith('Done meshing 3D')) job.progress = Math.max(job.progress, 56)
    if (text.startsWith('Done meshing order 2')) job.progress = Math.max(job.progress, 68)
  }

  private pending = new Map<string, ReturnType<typeof setTimeout>>()
  private finalizing = new Set<string>()

  /** Notify listeners. gmsh logs hundreds of lines per job; re-rendering on each one would congest the main thread,
   * so running jobs notify at most every 100 ms and final states immediately. */
  private bump(job: Job) {
    job.version = (job.version ?? 0) + 1
    if (this.finalizing.has(job.id)) return
    const running = job.status === 'running' || job.status === 'queued'
    if (running && this.pending.has(job.id)) return
    const notify = () => {
      this.pending.delete(job.id)
      for (const fn of this.listeners.get(job.id) ?? []) fn(job)
    }
    if (!running) {
      clearTimeout(this.pending.get(job.id))
      notify()
    } else {
      this.pending.set(job.id, setTimeout(notify, 100))
    }
  }
}

export const jobLockName = (id: string) => `mesh0-job-${id}`

/** Never show in-worker file paths in user-facing logs: keep the basename only. */
export function scrubPaths(text: string): string {
  return text.replace(/(?<![\w])\/(?:[\w.-]+\/)+([\w.-]+)/g, '$1')
}

export const manager = new JobManager()
