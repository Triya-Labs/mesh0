export const fmtInt = (n: number | null | undefined) => (n == null || !Number.isFinite(n) ? '–' : Math.round(n).toLocaleString('en-US'))

export function fmtNum(n: number | null | undefined, digits = 3): string {
  if (n == null || !Number.isFinite(n)) return '–'
  const a = Math.abs(n)
  if (a === 0) return '0'
  if (a >= 1e6 || a < 1e-3) return n.toExponential(Math.max(1, digits - 1))
  return Number(n.toPrecision(digits + (a >= 100 ? 1 : 0))).toString()
}

export function fmtCompact(n: number | null | undefined): string {
  if (n == null || !Number.isFinite(n)) return '–'
  if (Math.abs(n) >= 1e6) return `${(n / 1e6).toFixed(n % 1e6 === 0 ? 0 : 2)}M`
  if (Math.abs(n) >= 1e3) return `${(n / 1e3).toFixed(n % 1e3 === 0 ? 0 : 1)}k`
  return Math.round(n).toString()
}

export function fmtDuration(s: number | null | undefined): string {
  if (s == null || !Number.isFinite(s)) return '–'
  if (s < 1) return `${Math.round(s * 1000)} ms`
  if (s < 60) return `${s.toFixed(s < 10 ? 1 : 0)} s`
  const m = Math.floor(s / 60)
  const r = Math.round(s - m * 60)
  if (m < 60) return `${m}m ${r.toString().padStart(2, '0')}s`
  const h = Math.floor(m / 60)
  return `${h}h ${(m % 60).toString().padStart(2, '0')}m`
}

export const fmtCredits = (c: number | null | undefined) => (c == null ? '–' : `${c >= 100 ? Math.round(c).toLocaleString('en-US') : c.toFixed(c < 1 ? 3 : 2)} cr`)
export const fmtUsd = (u: number | null | undefined) => (u == null ? '–' : u < 0.01 ? `$${u.toFixed(4)}` : `$${u.toFixed(2)}`)

export function fmtBytes(b: number | null | undefined): string {
  if (b == null) return '–'
  if (b < 1024) return `${b} B`
  if (b < 1024 ** 2) return `${(b / 1024).toFixed(1)} KB`
  if (b < 1024 ** 3) return `${(b / 1024 ** 2).toFixed(1)} MB`
  return `${(b / 1024 ** 3).toFixed(2)} GB`
}

export function timeAgo(iso: string): string {
  const d = (Date.now() - new Date(iso).getTime()) / 1000
  if (d < 60) return 'just now'
  if (d < 3600) return `${Math.floor(d / 60)} min ago`
  if (d < 86400) return `${Math.floor(d / 3600)} h ago`
  return `${Math.floor(d / 86400)} d ago`
}

export const ENTITY_LABEL: Record<number, string> = { 0: 'Vertex', 1: 'Edge', 2: 'Face', 3: 'Body' }
export const ENTITY_PLURAL: Record<number, string> = { 0: 'vertices', 1: 'edges', 2: 'faces', 3: 'bodies' }
