import { AlertTriangle, Calculator, Hexagon, Loader2, Square } from 'lucide-react'
import { useEffect, useMemo } from 'react'
import { meshStaleness } from '../../lib/meshStatus'
import { solverType } from '../../engine/elements'
import { isLocal } from '../../lib/api'
import { estimateHexLine, isSwept, sweptSolverType } from '../../lib/hexMesh'
import { isMixedJob, isShellJob, shellSolverTypes } from '../../lib/shell'
import { fmtCredits, fmtDuration, fmtInt, fmtUsd } from '../../lib/format'
import { activeJob, operationsPending, useWorkspace } from '../../store/workspace'
import { ProgressBar, Tooltip } from '../ui'
import { WrapOnNote } from './WrapBanner'
import { useReducer, useState } from 'react'

/** Transparent-cost "Generate" card: estimate before you pay, live meter while it runs (local mode: free, on this device). */
export function GenerateCard() {
  const topology = useWorkspace((s) => s.topology)
  const estimate = useWorkspace((s) => s.estimate)
  const estimateStale = useWorkspace((s) => s.estimateStale)
  const estimateJobId = useWorkspace((s) => s.estimateJobId)
  const estimating = useWorkspace((s) => (s.estimateJobId ? ['queued', 'running'].includes(s.jobs[s.estimateJobId]?.status ?? '') : false))
  const job = useWorkspace(activeJob)
  const gs = useWorkspace((s) => s.settings.global_settings)
  const { runEstimate, generateMesh, cancelJob } = useWorkspace.getState()
  const pricing = useWorkspace((s) => s.pricing)
  const balance = useWorkspace((s) => s.account?.balance_credits ?? null)
  const running = !!job && job.kind === 'mesh' && (job.status === 'running' || job.status === 'queued')
  const ready = !!topology
  const overBalance = !!estimate && balance != null && estimate.credits > balance
  const activeMesh = useWorkspace((s) => s.meshes.find((m) => m.id === s.activeMeshId))
  const currentHash = useWorkspace((s) => s.project?.geometry?.hash)
  const settings = useWorkspace((s) => s.settings)
  const stale = useMemo(() => (activeMesh ? meshStaleness(activeMesh, currentHash, settings) : null), [activeMesh, currentHash, settings])
  const canGenerate = ready && !estimate?.too_large && !overBalance
  const shellJob = !isLocal && isShellJob(settings, topology)      // every meshed body is set to "Shell" (PR-D3)
  const mixedJob = !isLocal && isMixedJob(settings, topology)      // shells beside solids (PR-D4)
  const rebuilding = useWorkspace((s) => s.project?.geometry?.status === 'processing' || operationsPending(s))

  // auto-estimate once the geometry is ready or settings changed (debounced)
  useEffect(() => {
    // not while the geometry is being rebuilt or waits for its operations to be applied: the estimate would be of the old geometry
    if (!ready || !estimateStale || estimating || running || rebuilding) return
    const t = setTimeout(() => void runEstimate(), 1200)
    return () => clearTimeout(t)
  }, [ready, estimateStale, estimating, running, rebuilding, runEstimate, estimateJobId])

  return (
    <div className="border-t border-line-1 bg-bg-2 p-3 flex flex-col gap-2.5">
      <div className="flex items-center justify-between">
        <span className="section-title flex items-center gap-1.5"><Calculator size={12} /> {isLocal ? 'Estimate' : 'Cost estimate'}</span>
        <button className="btn-ghost btn-sm" disabled={!ready || estimating} onClick={() => runEstimate()}>{estimating ? <Loader2 size={12} className="spin" /> : null} {estimateStale ? 'Re-estimate' : 'Refresh'}</button>
      </div>
      <div className={`grid grid-cols-4 gap-2 transition-opacity ${estimateStale && !estimating ? 'opacity-60' : ''}`}>
        <Cell label="Elements" value={estimate ? `~${fmtInt(estimate.elements)}` : '–'} />
        <Cell label="Nodes" value={estimate ? `~${fmtInt(estimate.nodes)}` : '–'} />
        <Cell label="Time" value={estimate ? `~${fmtDuration(estimate.seconds)}` : '–'} sub={estimate ? (isLocal ? 'this device' : `${estimate.cores} cores`) : ''} />
        {isLocal
          ? <Cell label="Cost" value={estimate ? 'Free' : '–'} sub={estimate ? `~${estimate.breakdown.memory_gb} GB RAM` : ''} accent />
          : <Cell label="Cost" value={estimate ? fmtCredits(estimate.credits) : '–'} sub={estimate ? fmtUsd(estimate.usd) : ''} accent />}
      </div>
      {stale?.outOfDate && !running && (
        <div className="flex items-start gap-1.5 text-[11.5px] text-warning" data-testid="active-mesh-stale" title={stale.reasons.join('\n')}>
          <AlertTriangle size={12} className="shrink-0 mt-0.5" /><span>The mesh shown ({activeMesh?.name}) is out of date: {stale.reasons.map((r) => r.charAt(0).toLowerCase() + r.slice(1)).join('; ')}. Generate again to update it.</span>
        </div>
      )}
      <WrapOnNote />
      {!isLocal && estimateHexLine(estimate, fmtInt) && <div className="text-[11px] text-fg-3" data-testid="estimate-hex" data-swept={estimate?.hex?.swept_bodies ?? 0} data-tets={estimate?.hex?.tet_bodies ?? 0}>Hex: {estimateHexLine(estimate, fmtInt)}</div>}
      {estimate?.warnings.map((w, i) => <div key={i} className="text-[11px] text-warning">{w}</div>)}
      {overBalance && <div className="text-[11px] text-danger">Estimated cost exceeds your balance of {fmtCredits(balance)}.</div>}
      {estimate && isLocal && <div className="text-[10.5px] text-fg-4">gmsh and OpenCASCADE run in this browser (WebAssembly): free, private, works offline.</div>}
      {estimate && !isLocal && (
        <Tooltip label={`rate ${estimate.breakdown.rate_credits_per_core_second} cr / core·s · generation ${estimate.breakdown.generation}s · 2nd order ${estimate.breakdown.second_order}s · export ${estimate.breakdown.export}s`}>
          <div className="text-[10.5px] text-fg-4 cursor-help">Billed on actual wall-clock × cores. Estimate is an upper-ish bound; you pay the metered time.</div>
        </Tooltip>
      )}
      {running ? (
        <div className="flex flex-col gap-1.5">
          <div className="flex items-center justify-between text-[12px]"><span className="text-fg-2">{job.message || job.phase}</span><span className="mono text-fg-3">{Math.round(job.progress)}%</span></div>
          <ProgressBar value={job.progress} />
          <div className="flex items-center justify-between text-[11px] text-fg-4"><span>{isLocal ? <>on this device · <Elapsed startedAt={job.started_at} /></> : <>{job.cpu_cores} cores · <LiveMeter startedAt={job.started_at} cores={job.cpu_cores} rate={pricing?.mesh_credits_per_core_second ?? 12 / 3600} min={pricing?.mesh_min_credits ?? 1} /></>}</span>
            <button className="btn-danger btn-sm" onClick={() => cancelJob(job.id)}><Square size={10} /> Cancel</button></div>
        </div>
      ) : (
        <button className="btn-primary w-full h-9 text-[13px]" data-testid="generate-mesh" disabled={!canGenerate} onClick={() => generateMesh()}>
          <Hexagon size={14} /> Generate mesh
          <span className="ml-1 text-[11px] opacity-80 font-normal" data-testid="generate-element">{shellJob ? shellSolverTypes(gs.element_order, gs.shell_formulation).quad : (gs.element_type === 'tetrahedral' ? (gs.element_order === 2 ? 'C3D10' : 'C3D4') : gs.element_type === 'hexahedral' ? (isSwept(gs, isLocal) ? sweptSolverType(gs.element_order, gs.hex_formulation) : solverType(gs.element_order === 2 ? 'C3D20' : 'C3D8', gs.hex_formulation ?? 'default')) : 'shell') + (mixedJob ? ` + ${shellSolverTypes(gs.element_order, gs.shell_formulation).quad}` : '')}</span>
        </button>
      )}
    </div>
  )
}

function Cell({ label, value, sub, accent }: { label: string; value: string; sub?: string; accent?: boolean }) {
  return (
    <div className="flex flex-col min-w-0">
      <span className="text-[10px] uppercase tracking-[0.06em] text-fg-4 font-semibold">{label}</span>
      <span className={`mono text-[13px] truncate ${accent ? 'text-accent' : 'text-fg-1'}`}>{value}</span>
      {sub && <span className="text-[10.5px] text-fg-4 truncate">{sub}</span>}
    </div>
  )
}

function Elapsed({ startedAt }: { startedAt: string | null }) {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => { const t = setInterval(() => setNow(Date.now()), 500); return () => clearInterval(t) }, [])
  const s = startedAt ? (now - new Date(startedAt).getTime()) / 1000 : 0
  return <span className="mono">{fmtDuration(Math.max(0, s))}</span>
}

function LiveMeter({ startedAt, cores, rate, min }: { startedAt: string | null; cores: number; rate: number; min: number }) {
  const [, force] = useReducer((x: number) => x + 1, 0)
  useEffect(() => { const t = setInterval(force, 500); return () => clearInterval(t) }, [force])
  const s = startedAt ? (Date.now() - new Date(startedAt).getTime()) / 1000 : 0
  const metered = s * cores * rate
  return <span className="mono" title={`metered ${metered.toFixed(3)} cr; minimum ${min} cr applies`}>{fmtDuration(Math.max(0, s))} · {fmtCredits(Math.max(min, metered))}</span>
}
