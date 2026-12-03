import type { MeshGates, MeshSummary, QualityMetric } from './types'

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

export const VERDICT_TONE = { pass: 'success', warn: 'warning', fail: 'danger' } as const
export const VERDICT_LABEL = { pass: 'Pass', warn: 'Warn', fail: 'Fail' } as const

export function verdictText(g: MeshGates): string {
  if (g.verdict === 'pass') return 'All quality gates pass'
  if (g.verdict === 'fail') return `${g.failed_elements.toLocaleString()} element${g.failed_elements === 1 ? '' : 's'} fail a gate: fix before solving`
  return `${g.warned_elements.toLocaleString()} element${g.warned_elements === 1 ? '' : 's'} need review`
}
