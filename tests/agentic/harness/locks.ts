/** Cross-process locks under tests/agentic/.locks/: an O_EXCL file holding the owner's pid. A lock whose owner process
 * is gone is broken and taken over, so a killed run never wedges the next one. */
import { closeSync, mkdirSync, openSync, readFileSync, rmSync, writeSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { LOCKS } from './paths.ts'

export type Release = () => void

function alive(pid: number): boolean {
  try { process.kill(pid, 0); return true } catch (e) { return (e as NodeJS.ErrnoException).code === 'EPERM' }
}

/** Try once; returns a release function, or null when another live process holds it. */
export function tryAcquire(path: string): Release | null {
  mkdirSync(dirname(path), { recursive: true })
  for (let attempt = 0; attempt < 3; attempt++) {
    try {
      const fd = openSync(path, 'wx')
      writeSync(fd, JSON.stringify({ pid: process.pid, at: new Date().toISOString(), argv: process.argv.slice(1) }))
      closeSync(fd)
      let released = false
      return () => { if (!released) { released = true; rmSync(path, { force: true }) } }
    } catch (e) {
      if ((e as NodeJS.ErrnoException).code !== 'EEXIST') throw e
      let owner = 0
      try { owner = JSON.parse(readFileSync(path, 'utf8')).pid } catch { return null /* being written right now */ }
      if (owner && !alive(owner)) { rmSync(path, { force: true }); continue }
      return null
    }
  }
  return null
}

/** Wait for the lock (polling), up to timeoutMs. */
export async function acquire(path: string, timeoutMs = 60 * 60_000): Promise<Release> {
  const deadline = Date.now() + timeoutMs
  for (;;) {
    const r = tryAcquire(path)
    if (r) return r
    if (Date.now() > deadline) throw new Error(`lock ${path} not acquired within ${timeoutMs} ms`)
    await new Promise((ok) => setTimeout(ok, 250))
  }
}

/** One of `slots` numbered locks named `<name>.<i>.lock`: a counting semaphore across processes. */
export async function acquireSlot(name: string, slots: number, timeoutMs = 60 * 60_000): Promise<Release> {
  const deadline = Date.now() + timeoutMs
  for (;;) {
    for (let i = 0; i < slots; i++) {
      const r = tryAcquire(resolve(LOCKS, `${name}.${i}.lock`))
      if (r) return r
    }
    if (Date.now() > deadline) throw new Error(`no free ${name} slot (of ${slots}) within ${timeoutMs} ms`)
    await new Promise((ok) => setTimeout(ok, 250))
  }
}

export async function withLock<T>(path: string, fn: () => Promise<T>, timeoutMs?: number): Promise<T> {
  const release = await acquire(path, timeoutMs)
  try { return await fn() } finally { release() }
}

/** Server lanes run at most this many gmsh jobs at once (EXECUTION_PLAN §6), so timings stay meaningful. */
export const SERVER_JOB_SLOTS = Number(process.env.MESH0_QA_SERVER_SLOTS ?? 2)
