/** Boot and tear down the targets the audit drives, each on its own free port:
 *  - the FastAPI service (uvicorn) with a throwaway MESH0_DATA_DIR,
 *  - Vite dev of the web app (local in-browser backend, or VITE_BACKEND=server proxied to a service),
 *  - `vite preview` of a production PWA build (service worker included).
 * Every child runs in its own process group and is killed on stop(), on test-process exit and on SIGINT/SIGTERM. */
import { spawn, spawnSync, type ChildProcess } from 'node:child_process'
import { createWriteStream, existsSync, mkdirSync, mkdtempSync, readdirSync, rmSync, statSync } from 'node:fs'
import { createServer } from 'node:net'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { CACHE, HARNESS, MESHER, WEB, viteBin } from './paths.ts'

export interface Target {
  name: string
  url: string
  port: number
  /** last lines of the child's stdout/stderr (also written to `logFile`) */
  logs(): string
  logFile: string
  stop(): Promise<void>
}

export interface ApiTarget extends Target { dataDir: string }

// ---- process bookkeeping ---------------------------------------------------------------------------
const live = new Set<ChildProcess>()

function killGroup(child: ChildProcess, signal: NodeJS.Signals = 'SIGKILL'): void {
  if (child.exitCode !== null || child.signalCode !== null || !child.pid) return
  try { process.kill(-child.pid, signal) } catch { try { child.kill(signal) } catch { /* gone */ } }
}

let hooked = false
function hookExit(): void {
  if (hooked) return
  hooked = true
  process.on('exit', () => { for (const c of live) killGroup(c) })
  for (const sig of ['SIGINT', 'SIGTERM'] as const) {
    process.once(sig, () => { for (const c of live) killGroup(c); process.exit(130) })
  }
}

/** A free TCP port on 127.0.0.1 (the OS picks it; the socket is closed before the child binds it). */
export function freePort(): Promise<number> {
  return new Promise((ok, fail) => {
    const s = createServer()
    s.unref()
    s.on('error', fail)
    s.listen(0, '127.0.0.1', () => {
      const port = (s.address() as { port: number }).port
      s.close(() => ok(port))
    })
  })
}

async function probe(url: string, accept: (status: number) => boolean): Promise<boolean> {
  try {
    const r = await fetch(url, { signal: AbortSignal.timeout(2000) })
    await r.arrayBuffer().catch(() => undefined)
    return accept(r.status)
  } catch {
    return false
  }
}

interface SpawnOpts { name: string; cmd: string; args: string[]; cwd: string; env?: Record<string, string>; port: number; readyUrl: string; timeoutMs?: number; cleanup?: () => void }

async function launch(o: SpawnOpts): Promise<Target> {
  hookExit()
  const logDir = resolve(CACHE, 'logs')
  mkdirSync(logDir, { recursive: true })
  const logFile = join(logDir, `${o.name}-${o.port}.log`)
  const file = createWriteStream(logFile)
  let tail = ''
  const child = spawn(o.cmd, o.args, { cwd: o.cwd, env: { ...process.env, ...o.env }, detached: true, stdio: ['ignore', 'pipe', 'pipe'] })
  live.add(child)
  const collect = (b: Buffer) => { file.write(b); tail = (tail + b.toString()).slice(-20_000) }
  child.stdout!.on('data', collect)
  child.stderr!.on('data', collect)
  const exited = new Promise<void>((r) => child.once('exit', () => { live.delete(child); r() }))

  let stopped = false
  const stop = async () => {
    if (stopped) return
    stopped = true
    killGroup(child, 'SIGTERM')
    const t = setTimeout(() => killGroup(child, 'SIGKILL'), 3000)
    await exited
    clearTimeout(t)
    file.end()
    o.cleanup?.()
  }
  const target: Target = { name: o.name, url: `http://127.0.0.1:${o.port}`, port: o.port, logs: () => tail, logFile, stop }

  const deadline = Date.now() + (o.timeoutMs ?? 60_000)
  while (Date.now() < deadline) {
    if (child.exitCode !== null || child.signalCode !== null) {
      await stop()
      throw new Error(`${o.name} exited (${child.exitCode ?? child.signalCode}) before it was ready:\n${tail.slice(-4000)}`)
    }
    if (await probe(o.readyUrl, (s) => s < 500)) return target
    await new Promise((r) => setTimeout(r, 250))
  }
  await stop()
  throw new Error(`${o.name} was not ready at ${o.readyUrl} within ${o.timeoutMs ?? 60_000} ms:\n${tail.slice(-4000)}`)
}

// ---- targets ------------------------------------------------------------------------------------------

/** Per-part cap of the services the audit starts: the cap's hard ceiling (worker/part_cap.py TETS_PER_PART_CEILING),
 * not the beta default of 500,000 (Shubham, 2026-12-06). The corpus oracles mesh single bodies with up to ~835 k
 * tetrahedra (F03 at fineness 0.5, B02 with proximity on); at the beta default those rows stop at the cap and test
 * nothing. No audit row may need more than the ceiling: the product can never run it.
 * An explicit MESH0_MAX_TETS_PER_PART wins. MESH0_QA_PRODUCT_CAP=1 leaves the service at its own default: the pilot
 * (tests/agentic/pilot) sets it, because it reports what a beta user gets. */
export const AUDIT_TETS_PER_PART = 1_000_000
export function auditPartCap(): string | null {
  if (process.env.MESH0_MAX_TETS_PER_PART) return process.env.MESH0_MAX_TETS_PER_PART
  return process.env.MESH0_QA_PRODUCT_CAP === '1' ? null : String(AUDIT_TETS_PER_PART)
}

/** The FastAPI service on a free port with an empty data directory (removed on stop unless keepData). */
export async function startApi(opts: { dataDir?: string; keepData?: boolean; env?: Record<string, string> } = {}): Promise<ApiTarget> {
  const port = await freePort()
  const dataDir = opts.dataDir ?? mkdtempSync(join(tmpdir(), 'mesh0-qa-data-'))
  const t = await launch({
    name: 'api', port, cwd: MESHER,
    cmd: process.env.MESH0_QA_PYTHON ?? 'python3',
    args: ['-m', 'uvicorn', 'mesh0_mesher.main:app', '--host', '127.0.0.1', '--port', String(port), '--workers', '1', '--log-level', 'warning'],
    // MESH0_WEB_DIST at a missing path: the API never serves a stale apps/web/dist
    env: { MESH0_DATA_DIR: dataDir, MESH0_WEB_DIST: join(dataDir, 'no-web-dist'), ...(auditPartCap() ? { MESH0_MAX_TETS_PER_PART: auditPartCap()! } : {}), ...opts.env },
    readyUrl: `http://127.0.0.1:${port}/api/health`,
    cleanup: () => { if (!opts.keepData && !opts.dataDir) rmSync(dataDir, { recursive: true, force: true }) },
  })
  return { ...t, dataDir }
}

/** Vite dev server of apps/web. backend 'local' = in-browser gmsh-wasm (default build); 'server' = remoteApi, /api
 * proxied to `apiUrl`. */
export async function startViteDev(opts: { backend?: 'local' | 'server'; apiUrl?: string } = {}): Promise<Target> {
  const port = await freePort()
  const backend = opts.backend ?? 'local'
  if (backend === 'server' && !opts.apiUrl) throw new Error('startViteDev: backend "server" needs apiUrl')
  return launch({
    name: `vite-dev-${backend}`, port, cwd: WEB,
    cmd: process.execPath, args: [viteBin(), '--port', String(port), '--strictPort', '--host', '127.0.0.1', '--clearScreen', 'false'],
    env: { ...(backend === 'server' ? { VITE_BACKEND: 'server', MESH0_API: opts.apiUrl! } : {}) },
    readyUrl: `http://127.0.0.1:${port}/`,
    timeoutMs: 90_000,
  })
}

const BUILD_INPUTS = ['src', 'public', 'index.html', 'vite.config.ts', 'package-lock.json']
function newestMtime(p: string): number {
  if (!existsSync(p)) return 0
  const s = statSync(p)
  if (!s.isDirectory()) return s.mtimeMs
  return readdirSync(p).reduce((m, f) => Math.max(m, newestMtime(join(p, f))), s.mtimeMs)
}

/** The PWA production build used by previews: apps/web built by Vite into harness/.cache/dist-pwa (never touching
 * apps/web/dist), plus one inline module in index.html that exposes the app's own `api` as `window.__mesh0QA.api`,
 * so a driver can call it in the built app. Rebuilt when any input is newer than the last build. */
export function ensurePwaBuild(opts: { force?: boolean } = {}): string {
  const outDir = resolve(CACHE, 'dist-pwa')
  const stamp = join(outDir, 'index.html')
  const inputs = Math.max(...BUILD_INPUTS.map((f) => newestMtime(resolve(WEB, f))), newestMtime(resolve(MESHER, 'samples')), newestMtime(resolve(HARNESS, 'build_pwa.ts')))
  if (!opts.force && existsSync(stamp) && statSync(stamp).mtimeMs >= inputs) return outDir
  const r = spawnSync(process.execPath, [resolve(HARNESS, 'build_pwa.ts'), outDir], { cwd: WEB, encoding: 'utf8', timeout: 600_000, maxBuffer: 1 << 26 })
  if (r.status !== 0) throw new Error(`PWA build failed (${r.status ?? r.signal}):\n${(r.stdout + r.stderr).slice(-4000)}`)
  return outDir
}

/** `vite preview` of the PWA build (see ensurePwaBuild), cross-origin isolated like production. */
export async function startPreview(opts: { outDir?: string } = {}): Promise<Target> {
  const outDir = opts.outDir ?? ensurePwaBuild()
  const port = await freePort()
  return launch({
    name: 'vite-preview', port, cwd: WEB,
    cmd: process.execPath, args: [viteBin(), 'preview', '--outDir', outDir, '--port', String(port), '--strictPort', '--host', '127.0.0.1'],
    readyUrl: `http://127.0.0.1:${port}/`,
  })
}

/** Run fn with targets that are always stopped afterwards, whatever fn does. */
export async function withTargets<T>(targets: Promise<Target>[], fn: (t: Target[]) => Promise<T>): Promise<T> {
  const settled = await Promise.allSettled(targets)
  const up = settled.flatMap((s) => (s.status === 'fulfilled' ? [s.value] : []))
  try {
    const failed = settled.find((s) => s.status === 'rejected') as PromiseRejectedResult | undefined
    if (failed) throw failed.reason
    return await fn(up)
  } finally {
    await Promise.all(up.map((t) => t.stop()))
  }
}

/** Number of harness-started children still alive (smoke tests assert teardown leaves none). */
export function liveChildren(): number {
  return live.size
}
