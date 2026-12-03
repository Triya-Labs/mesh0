/** Time budgets: a geometry or mesh job gets 30 s on the server and 60 s in the browser unless the manifest entry
 * says otherwise (`budget_s`), and a step that overruns is cancelled and reported as `timeout`, never left hanging. */
import type { Mode } from './drivers.ts'

export const DEFAULT_BUDGET_MS = { server: 30_000, browser: 60_000 } as const

/** Multiplier for slow machines: MESH0_QA_BUDGET_SCALE=2 doubles every budget. */
export function budgetScale(): number {
  const s = Number(process.env.MESH0_QA_BUDGET_SCALE ?? 1)
  return Number.isFinite(s) && s > 0 ? s : 1
}

/** Budget in ms for a mode, from a manifest entry's `budget_s: { server, browser }` when present. */
export function budgetFor(mode: Mode | 'pwa-offline' | 'ui', entry?: { budget_s?: { server?: number; browser?: number } } | null): number {
  const side = mode === 'server' ? 'server' : 'browser'
  const s = entry?.budget_s?.[side]
  return Math.round((s != null ? s * 1000 : DEFAULT_BUDGET_MS[side]) * budgetScale())
}

export class TimeoutError extends Error {
  readonly ms: number
  constructor(what: string, ms: number) {
    super(`${what} exceeded its ${ms} ms budget`)
    this.name = 'TimeoutError'
    this.ms = ms
  }
}

/** Resolve with `work`, or call `onTimeout` (e.g. cancel the job) and reject with TimeoutError after `ms`. */
export async function withDeadline<T>(what: string, ms: number, work: Promise<T>, onTimeout?: () => unknown): Promise<T> {
  let timer: ReturnType<typeof setTimeout> | undefined
  const timeout = new Promise<never>((_, reject) => {
    timer = setTimeout(async () => {
      try { await onTimeout?.() } catch { /* best effort */ }
      reject(new TimeoutError(what, ms))
    }, ms)
  })
  try {
    return await Promise.race([work, timeout])
  } finally {
    clearTimeout(timer)
  }
}

/** Wall-clock of an async step, in seconds. */
export async function timed<T>(fn: () => Promise<T>): Promise<{ value: T; seconds: number }> {
  const t0 = performance.now()
  const value = await fn()
  return { value, seconds: (performance.now() - t0) / 1000 }
}
