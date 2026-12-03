/** Spawn a Python oracle (`python3 -m tests.agentic.oracles.<name>` from the repo root, lane 1B): one JSON object on
 * stdin, one on stdout. A missing module, a crash, bad JSON or a timeout come back as status 'error' (the harness
 * could not decide), never as pass or fail. */
import { spawn } from 'node:child_process'
import { ROOT } from './paths.ts'

export interface OracleCheck { name: string; status: 'pass' | 'fail' | 'skip'; expected?: unknown; actual?: unknown; detail?: string }
export interface OracleResult {
  oracle: string
  status: 'pass' | 'fail' | 'skip' | 'error'
  checks: OracleCheck[]
  /** for status 'error': what went wrong (stderr tail, exit code, timeout) */
  error?: string
  seconds?: number
  [k: string]: unknown
}

export const ORACLES = ['locate', 'geometry', 'inp_validate', 'ccx_check', 'mesh_metrics', 'parity'] as const
export type OracleName = (typeof ORACLES)[number] | (string & {})

export function runOracle(name: OracleName, input: unknown, opts: { timeoutMs?: number; python?: string } = {}): Promise<OracleResult> {
  const timeoutMs = opts.timeoutMs ?? 120_000
  const t0 = performance.now()
  return new Promise((done) => {
    const child = spawn(opts.python ?? process.env.MESH0_QA_PYTHON ?? 'python3', ['-m', `tests.agentic.oracles.${name}`], { cwd: ROOT, stdio: ['pipe', 'pipe', 'pipe'], detached: true })
    let out = ''
    let err = ''
    let timedOut = false
    const kill = () => { try { process.kill(-child.pid!, 'SIGKILL') } catch { child.kill('SIGKILL') } }
    const timer = setTimeout(() => { timedOut = true; kill() }, timeoutMs)
    child.stdout.on('data', (b: Buffer) => { out += b })
    child.stderr.on('data', (b: Buffer) => { err = (err + b).slice(-8000) })
    const fail = (error: string): OracleResult => ({ oracle: String(name), status: 'error', checks: [], error, seconds: (performance.now() - t0) / 1000 })
    child.on('error', (e) => { clearTimeout(timer); done(fail(`spawn failed: ${e.message}`)) })
    child.on('close', (code, signal) => {
      clearTimeout(timer)
      const seconds = (performance.now() - t0) / 1000
      if (timedOut) return done(fail(`timed out after ${timeoutMs} ms\n${err}`))
      if (code !== 0 && !out.trim()) return done(fail(`exit ${code ?? signal}\n${err}`))
      try {
        const r = JSON.parse(out.replace(/\bNaN\b/g, 'null')) as OracleResult
        if (!r || typeof r !== 'object' || !['pass', 'fail', 'skip'].includes(r.status)) return done(fail(`unexpected output: ${out.slice(0, 2000)}`))
        done({ ...r, checks: r.checks ?? [], seconds })
      } catch {
        done(fail(`stdout is not one JSON object (exit ${code ?? signal}): ${out.slice(0, 2000)}\n${err}`))
      }
    })
    child.stdin.on('error', () => { /* the child exited before reading; reported on close */ })
    child.stdin.end(JSON.stringify(input))
  })
}
