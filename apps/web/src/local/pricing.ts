/** Pricing in local mode: meshing runs on the user's device, so nothing is charged. The duration model is the
 * service's (pricing.py) on one browser thread, scaled by the measured WASM overhead (spikes/gmsh-wasm). */
import type { Estimate, PricingRates } from '../lib/types.ts'

const JOB_SECONDS_PER_ELEMENT: Record<number, number> = { 1: 11e-6, 2: 40e-6 }
const GEN_FACTOR: Record<string, number> = { hxt: 1.0, delaunay: 1.6, frontal: 2.5 }
const WASM_FACTOR = 1.3
/** wasm32 caps the module at 4 GB; beyond this the job would run out of memory in most browsers. */
export const MAX_ELEMENTS = 2_500_000

export function predictSeconds(elements: number, algorithm3d: string, order: number, elementType: string) {
  const cores = 1
  const base = 2.5 // worker + module start, geometry import and healing (measured: ~2 s on the samples)
  const perEl = JOB_SECONDS_PER_ELEMENT[order] ?? 11e-6
  const gen = elements * perEl * 0.25 * (GEN_FACTOR[algorithm3d] ?? 1) * (4 / cores) ** 0.8 * WASM_FACTOR
  const post = elements * perEl * 0.75 * (4 / cores) ** 0.3 * WASM_FACTOR
  const hexes = elementType === 'hexahedral' ? elements / 150_000 : 0
  return { seconds: round1(base + gen + post + hexes), breakdown: { startup: base, generation: round1(gen), quality_skin_export: round1(post), hex_subdivision: round1(hexes) } }
}

export function estimate(elements: number, nodes: number, surfaceElements: number, algorithm3d: string, order: number, elementType: string, warnings: string[] = []): Estimate {
  const pred = predictSeconds(elements, algorithm3d, order, elementType)
  const tooLarge = elements > MAX_ELEMENTS
  const w = [...warnings]
  if (tooLarge) w.push(`Estimated ${elements.toLocaleString('en-US')} elements exceeds the ${MAX_ELEMENTS.toLocaleString('en-US')} element limit of in-browser meshing.`)
  else if (elements > 1_000_000) w.push('Large mesh for a browser: expect several GB of memory and minutes of meshing. Consider coarsening the global size.')
  return {
    elements, nodes, surface_elements: surfaceElements, seconds: pred.seconds, cores: 1, credits: 0, usd: 0,
    // measured peak memory is ~2.5x the native worker's (JS copies of gmsh's arrays)
    breakdown: { ...pred.breakdown, rate_credits_per_core_second: 0, memory_gb: Math.round((0.25 + (elements * (order === 1 ? 2.5 : 4)) / 1e6) * 100) / 100 },
    warnings: w, too_large: tooLarge,
  }
}

export function rates(): PricingRates {
  return {
    credit_usd: 0.01, mesh_credits_per_core_second: 0, mesh_credits_per_core_hour: 0, mesh_usd_per_core_hour: 0, mesh_min_credits: 0,
    storage_credits_per_gb_month: 0, free_credits_per_month: 0,
    implemented: { meshing: true, storage: false, free_credits: false },
    formula: 'credits = 0 — meshing runs on this device',
    billing_charter: [
      'gmsh and OpenCASCADE run inside your browser (WebAssembly); geometry never leaves this device.',
      'Local meshing is free: there is no meter, so nothing is billed.',
      'Projects and meshes are stored in this browser and work offline.',
      'Every job still records its wall-clock time so runs stay comparable.',
    ],
    examples: [[100_000, '100k elements'], [1_000_000, '1M elements'], [2_000_000, '2M elements']].map(([n, label]) => {
      const e = estimate(n as number, Math.trunc((n as number) * 1.4), 0, 'hxt', 2, 'tetrahedral')
      return { label: label as string, seconds: e.seconds, credits: 0, usd: 0 }
    }),
  }
}

function round1(x: number): number {
  return Math.round(x * 10) / 10
}
