/** Result rows of a lane (README "Result rows"): docs/qa-audit/raw/<lane>.json. Rows are merged by id, so a partial
 * re-run (--grep) updates its rows and keeps the others; the file is rewritten atomically after every row. */
import { spawnSync } from 'node:child_process'
import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs'
import { relative, resolve } from 'node:path'
import { TimeoutError } from './budget.ts'
import { RAW, ROOT, WEB } from './paths.ts'
import { auditPartCap } from './servers.ts'

export type RowStatus = 'pass' | 'fail' | 'skip' | 'timeout' | 'flaky' | 'known_gap' | 'error'
export type RowMode = 'server' | 'pwa' | 'pwa-offline' | 'ui'

export interface ResultRow {
  id: string
  feature: string
  geometry: string
  mode: RowMode
  status: RowStatus
  expected: unknown
  actual: unknown
  metrics: Record<string, number | string | null>
  evidence: string[]
  command: string
  notes: string
}

export interface LaneResults {
  lane: string
  commit: string
  started: string
  finished: string
  env: Record<string, string | null>
  rows: ResultRow[]
}

function sh(cmd: string, args: string[], cwd = ROOT): string | null {
  const r = spawnSync(cmd, args, { cwd, encoding: 'utf8', timeout: 20_000 })
  return r.status === 0 ? (r.stdout || r.stderr).trim() : null
}

let envCache: Record<string, string | null> | null = null
/** Versions the results depend on: native gmsh, gmsh-wasm, ccx, node, python, chromium (Playwright). */
export function environment(): Record<string, string | null> {
  if (envCache) return envCache
  let wasm: string | null = null
  try { wasm = /GMSH_VERSION = '([^']+)'/.exec(readFileSync(resolve(WEB, 'src/local/localApi.ts'), 'utf8'))?.[1] ?? null } catch { /* moved */ }
  let pkg: string | null = null
  try { pkg = JSON.parse(readFileSync(resolve(WEB, 'node_modules/@loumalouomega/gmsh-wasm/package.json'), 'utf8')).version } catch { /* not installed */ }
  let ccx: string | null = null
  const r = spawnSync('ccx', ['-v'], { encoding: 'utf8', timeout: 10_000 })
  if (!r.error) ccx = /Version\s+([\d.]+)/i.exec(r.stdout + r.stderr)?.[1] ?? 'present'
  let chromium: string | null = null
  try { chromium = JSON.parse(readFileSync(resolve(WEB, 'node_modules/playwright-core/browsers.json'), 'utf8')).browsers.find((b: { name: string }) => b.name === 'chromium')?.browserVersion ?? null } catch { /* layout changed */ }
  envCache = {
    gmsh_py: sh('python3', ['-c', 'import gmsh; print(gmsh.__version__)']),
    gmsh_wasm: wasm,
    gmsh_wasm_pkg: pkg,
    ccx,
    node: process.version,
    python: sh('python3', ['-c', 'import platform; print(platform.python_version())']),
    playwright_chromium: chromium,
    // the per-part cap of the services this run starts (servers.ts auditPartCap); null = the service's own default
    max_tets_per_part: auditPartCap(),
  }
  return envCache
}

export function commit(): string {
  return sh('git', ['rev-parse', 'HEAD']) ?? 'unknown'
}

export interface Results {
  lane: string
  path: string
  add(row: ResultRow): ResultRow
  rows(): ResultRow[]
  flush(): void
}

/** Open (or create) the lane's results file. `dir` defaults to docs/qa-audit/raw. */
export function laneResults(lane: string, opts: { dir?: string } = {}): Results {
  const dir = opts.dir ?? RAW
  const path = resolve(dir, `${lane}.json`)
  let data: LaneResults = { lane, commit: commit(), started: new Date().toISOString(), finished: '', env: environment(), rows: [] }
  if (existsSync(path)) {
    try {
      const old = JSON.parse(readFileSync(path, 'utf8')) as LaneResults
      if (old.lane === lane && Array.isArray(old.rows)) data.rows = old.rows
    } catch { /* corrupt: start over */ }
  }
  const flush = () => {
    mkdirSync(dir, { recursive: true })
    data = { ...data, finished: new Date().toISOString(), rows: [...data.rows].sort((a, b) => a.id.localeCompare(b.id)) }
    const tmp = `${path}.${process.pid}.tmp`
    writeFileSync(tmp, JSON.stringify(data, null, 2) + '\n')
    renameSync(tmp, path)
  }
  return {
    lane,
    path,
    add(row) {
      const clean = { ...row, evidence: row.evidence.map((e) => (e.startsWith('/') ? relative(ROOT, e) : e)) }
      const i = data.rows.findIndex((r) => r.id === row.id)
      if (i >= 0) data.rows[i] = clean
      else data.rows.push(clean)
      flush()
      return clean
    },
    rows: () => data.rows,
    flush,
  }
}

export interface Outcome {
  status: Exclude<RowStatus, 'flaky' | 'error' | 'timeout'> | 'timeout'
  expected?: unknown
  actual?: unknown
  metrics?: ResultRow['metrics']
  evidence?: string[]
  notes?: string
}

export interface RowMeta { id: string; feature: string; geometry: string; mode: RowMode; command?: string }

/** Run one check and record it. A thrown TimeoutError is `timeout`; any other throw is `error` (harness problem),
 * retried once: a pass on the retry is recorded as `flaky` with both attempts in notes. */
export async function runRow(results: Results, meta: RowMeta, fn: (attempt: number) => Promise<Outcome>, opts: { onError?: (e: unknown, attempt: number) => Promise<string[]> } = {}): Promise<ResultRow> {
  const command = meta.command ?? `tests/agentic/run.sh ${results.lane} --grep ${JSON.stringify(meta.id)}`
  const attempts: string[] = []
  let evidence: string[] = []
  for (let attempt = 1; attempt <= 2; attempt++) {
    const t0 = performance.now()
    try {
      const o = await fn(attempt)
      const seconds = (performance.now() - t0) / 1000
      const status: RowStatus = attempt === 2 && o.status === 'pass' ? 'flaky' : o.status
      const notes = [...attempts, o.notes ?? ''].filter(Boolean).join('\n')
      return results.add({ ...meta, command, status, expected: o.expected ?? null, actual: o.actual ?? null, metrics: { seconds, ...o.metrics }, evidence: [...evidence, ...(o.evidence ?? [])], notes })
    } catch (e) {
      const seconds = (performance.now() - t0) / 1000
      if (opts.onError) evidence = [...evidence, ...(await opts.onError(e, attempt).catch(() => []))]
      if (e instanceof TimeoutError) {
        return results.add({ ...meta, command, status: 'timeout', expected: null, actual: null, metrics: { seconds }, evidence, notes: [...attempts, e.message].join('\n') })
      }
      attempts.push(`attempt ${attempt}: error: ${(e as Error)?.stack ?? String(e)}`.slice(0, 4000))
      if (attempt === 2) return results.add({ ...meta, command, status: 'error', expected: null, actual: null, metrics: { seconds }, evidence, notes: attempts.join('\n') })
    }
  }
  throw new Error('unreachable')
}
