/** Test helpers: gmsh-wasm in Node and the Python reference workers of services/mesher. */
import initialize from '@loumalouomega/gmsh-wasm'
import { execFileSync, spawnSync } from 'node:child_process'
import { mkdtempSync, readFileSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import type { Gmsh } from '../src/engine/gmsh.ts'

export const ROOT = resolve(import.meta.dirname, '../../..')
export const MESHER = join(ROOT, 'services/mesher')
export const SAMPLES = join(MESHER, 'samples')

export function sample(name: string): Uint8Array {
  return new Uint8Array(readFileSync(join(SAMPLES, name)))
}

/** A fresh gmsh-wasm module (one per job, like the browser workers); gmsh's terminal output is collected. */
export async function newGmsh(): Promise<{ gmsh: Gmsh; lines: string[] }> {
  const lines: string[] = []
  const gmsh = (await initialize({ print: (l: string) => lines.push(l), printErr: (l: string) => lines.push(l) })) as Gmsh
  return { gmsh, lines }
}

export const quiet = { progress() {}, log() {} }

export function tmp(prefix = 'mesh0-'): string {
  return mkdtempSync(join(tmpdir(), prefix))
}

let pythonOk: boolean | null = null
/** True when the Python service and native gmsh are importable. */
export function hasPython(): boolean {
  if (pythonOk === null) {
    const r = spawnSync('python3', ['-c', 'import gmsh, numpy, pydantic'], { cwd: MESHER })
    pythonOk = r.status === 0
  }
  return pythonOk
}
/** Python <-> TypeScript parity tests: the browser engine is frozen at a2251b8 (src/engine/README.md) while the server
 * moves on, so they run only on request (MESH0_WASM_PARITY=1) and when Python is available. */
export const PYTHON_SKIP = process.env.MESH0_WASM_PARITY !== '1'
  ? 'browser engine frozen at a2251b8: Python parity runs only with MESH0_WASM_PARITY=1'
  : hasPython() ? false : 'python3 with gmsh/numpy/pydantic is not available'

/** Run a native worker (mesh0_mesher.worker.<module>) and return its result event and output directory. */
export function runPythonWorker(module: string, payload: Record<string, unknown>): { result: Record<string, unknown>; out: string; events: Record<string, unknown>[] } {
  const job = tmp('mesh0-py-')
  const out = join(job, 'out')
  writeFileSync(join(job, 'input.json'), JSON.stringify({ ...payload, out_dir: out }))
  const r = spawnSync('python3', ['-m', `mesh0_mesher.worker.${module}`, job], { cwd: MESHER, encoding: 'utf8', maxBuffer: 1 << 28 })
  const events = r.stdout.split('\n').filter((l) => l.startsWith('{')).map((l) => JSON.parse(l.replace(/\bNaN\b/g, 'null')))
  if (r.status !== 0) throw new Error(`python worker failed: ${JSON.stringify(events.filter((e) => e.event === 'error'))}\n${r.stderr.slice(-2000)}`)
  const result = events.find((e) => e.event === 'result')
  return { result, out, events }
}

/** Run a Python snippet with the service package importable; stdin/stdout are JSON. */
export function python(code: string, input: unknown): unknown {
  const out = execFileSync('python3', ['-c', code], { cwd: MESHER, input: JSON.stringify(input), encoding: 'utf8', maxBuffer: 1 << 28 })
  return JSON.parse(out)
}

export function maxOf(a: ArrayLike<number>): number {
  let m = -Infinity
  for (let i = 0; i < a.length; i++) if (a[i] > m) m = a[i]
  return m
}

/** Recursive equality with a relative tolerance on numbers. Returns the first difference path, or null. */
export function diff(a: unknown, b: unknown, rel = 1e-9, path = '$'): string | null {
  if (typeof a === 'number' && typeof b === 'number') {
    return Math.abs(a - b) <= rel * Math.max(1, Math.abs(a), Math.abs(b)) ? null : `${path}: ${a} != ${b}`
  }
  if (Array.isArray(a) && Array.isArray(b)) {
    if (a.length !== b.length) return `${path}: length ${a.length} != ${b.length}`
    for (let i = 0; i < a.length; i++) {
      const d = diff(a[i], b[i], rel, `${path}[${i}]`)
      if (d) return d
    }
    return null
  }
  if (a && b && typeof a === 'object' && typeof b === 'object') {
    const ka = Object.keys(a).sort(), kb = Object.keys(b).sort()
    if (ka.join() !== kb.join()) return `${path}: keys ${ka.join(',')} != ${kb.join(',')}`
    for (const k of ka) {
      const d = diff((a as Record<string, unknown>)[k], (b as Record<string, unknown>)[k], rel, `${path}.${k}`)
      if (d) return d
    }
    return null
  }
  return a === b ? null : `${path}: ${JSON.stringify(a)} != ${JSON.stringify(b)}`
}
