import { unmeshedVerdictText } from './containment.ts'
import type { MeshGates, MeshSummary, QualityMetric } from './types.ts'

/** Pseudo metric for colouring by gate verdict: the q_gate buffer holds 1 pass, 0.5 warn, 0 fail. */
export const GATE_METRIC: QualityMetric = {
  name: 'gate', label: 'Quality gate (pass / warn / fail)', min: 0, max: 1, mean: 1, range_min: 0, range_max: 1,
  counts: [], threshold: 0.5, below_threshold: 0, higher_is_better: true,
}

/** The metric a colour-by name refers to, including the gate pseudo metric. */
export function metricFor(m: Pick<MeshSummary, 'quality' | 'gates'> | undefined, name: string | null | undefined): QualityMetric | undefined {
  if (!m || !name) return undefined
  if (name === 'gate') return m.gates ? GATE_METRIC : undefined
  return m.quality.find((q) => q.name === name)
}

/** Histogram bin i as an isolation range. Values outside the histogram range are clipped into the edge bins, so those extend to infinity. */
export function binRange(q: Pick<QualityMetric, 'range_min' | 'range_max' | 'counts'>, i: number): [number, number] {
  const n = q.counts.length, w = (q.range_max - q.range_min) / n
  return [i === 0 ? -Infinity : q.range_min + i * w, i === n - 1 ? Infinity : q.range_min + (i + 1) * w]
}

/** Whether an element value falls in an isolation range: half-open [lo, hi), except an infinite hi. */
export function inRange(v: number, lo: number, hi: number): boolean {
  return v >= lo && (v < hi || hi === Infinity)
}

export const VERDICT_TONE = { pass: 'success', warn: 'warning', fail: 'danger' } as const
export const VERDICT_LABEL = { pass: 'Pass', warn: 'Warn', fail: 'Fail' } as const

export function verdictText(g: MeshGates): string {
  if (g.verdict === 'pass') {
    if (!g.warned_elements) return 'All quality gates pass'
    // below the relative WARN threshold (PR-10): still listed, but too few to need review
    const pct = (g.warn_fraction ?? 0) * 100
    return `${g.warned_elements.toLocaleString()} element${g.warned_elements === 1 ? '' : 's'} warn, below the ${pct.toLocaleString()} % review threshold`
  }
  if (g.verdict === 'fail') {
    // a body the meshing engine failed on (server, PR-C7) fails the verdict whatever the elements say
    const unmeshed = unmeshedVerdictText(g)
    if (unmeshed) return unmeshed
    return `${g.failed_elements.toLocaleString()} element${g.failed_elements === 1 ? '' : 's'} fail a gate: fix before solving`
  }
  return `${g.warned_elements.toLocaleString()} element${g.warned_elements === 1 ? '' : 's'} need review`
}
