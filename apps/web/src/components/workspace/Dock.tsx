import { clsx } from 'clsx'
import { AlertTriangle, ChevronDown, ChevronUp, Crosshair, Terminal, BarChart3, Gauge, ListChecks } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { isLocal } from '../../lib/api'
import { cssGradient } from '../../lib/colormap'
import { fmtCredits, fmtDuration, fmtInt, fmtNum } from '../../lib/format'
import { activeJob, useWorkspace, type DockTab } from '../../store/workspace'
import { Badge, EmptyState, Histogram, ProgressBar } from '../ui'
import { gapsOf, interfacesOf } from '../../lib/interfaces'
import { InterferenceIssues } from './Interfaces'
import { binRange, metricFor, VERDICT_LABEL, VERDICT_TONE, verdictText } from '../../lib/gates'
import type { MeshGates, QualityMetric } from '../../lib/types'
import { DiagnosticsCard } from './Diagnostics'
import { RepairReportCard } from './RepairReport'
import { bodyHexLine, bodyHexWhy, tetByChoice } from '../../lib/hexMesh'
import { bodyShellLine } from '../../lib/shell'

export function Dock() {
  const open = useWorkspace((s) => s.dockOpen)
  const tab = useWorkspace((s) => s.dockTab)
  const setDock = useWorkspace((s) => s.setDock)
  const small = useWorkspace((s) => (s.topology?.small_features.length ?? 0) + interfacesOf(s.topology).filter((i) => i.kind === 'overlap').length + gapsOf(s.topology).length)
  const tabs: { id: DockTab; label: string; icon: React.ReactNode; badge?: number }[] = [
    { id: 'log', label: 'Log', icon: <Terminal size={12} /> },
    { id: 'statistics', label: 'Statistics', icon: <BarChart3 size={12} /> },
    { id: 'quality', label: 'Quality', icon: <Gauge size={12} /> },
    { id: 'issues', label: 'Issues', icon: <ListChecks size={12} />, badge: small },
  ]
  return (
    <div className={clsx('shrink-0 border-t border-line-1 bg-bg-2 flex flex-col transition-[height]', open ? 'h-[var(--dock-height)]' : 'h-8')}>
      <div className="h-8 flex items-center px-2 gap-1 border-b border-line-1 shrink-0">
        {tabs.map((t) => (
          <button key={t.id} data-testid={`dock-tab-${t.id}`} className={clsx('tab flex items-center gap-1.5', open && tab === t.id && 'active')} onClick={() => setDock(open && tab === t.id ? false : true, t.id)}>
            {t.icon}{t.label}{t.badge ? <Badge tone="warning">{t.badge}</Badge> : null}
          </button>
        ))}
        <div className="flex-1" />
        <button className="icon-btn" onClick={() => setDock(!open)}>{open ? <ChevronDown size={14} /> : <ChevronUp size={14} />}</button>
      </div>
      {open && (
        <div className="flex-1 min-h-0 overflow-hidden">
          {tab === 'log' && <LogTab />}
          {tab === 'statistics' && <StatsTab />}
          {tab === 'quality' && <QualityTab />}
          {tab === 'issues' && <IssuesTab />}
        </div>
      )}
    </div>
  )
}

function LogTab() {
  const jobs = useWorkspace((s) => s.jobs)
  const active = useWorkspace(activeJob)
  const [jobId, setJobId] = useState<string | null>(null)
  const list = Object.values(jobs).filter((j) => j.kind !== 'estimate').sort((a, b) => b.created_at.localeCompare(a.created_at))
  const job = (jobId && jobs[jobId]) || active || list[0] || null
  const ref = useRef<HTMLDivElement>(null)
  const [follow, setFollow] = useState(true)
  useEffect(() => { if (follow && ref.current) ref.current.scrollTop = ref.current.scrollHeight }, [job?.log.length, follow])
  if (!job) return <EmptyState title="No jobs yet">Geometry processing and meshing logs appear here in real time.</EmptyState>
  const lines = job.log.slice(-600)
  return (
    <div className="flex h-full">
      <div className="w-48 border-r border-line-1 overflow-y-auto shrink-0">
        {list.map((j) => (
          <button key={j.id} className={clsx('w-full text-left px-3 py-1.5 border-b border-line-1 hover:bg-bg-3', j.id === job.id && 'bg-bg-3')} onClick={() => setJobId(j.id)}>
            <div className="flex items-center justify-between text-[12px]"><span className="capitalize font-medium">{j.kind}</span><StatusDot status={j.status} /></div>
            <div className="text-[10.5px] text-fg-4 truncate">{j.status === 'running' ? `${Math.round(j.progress)}% · ${j.message}` : `${j.status} · ${fmtDuration(j.wall_seconds)}`}</div>
          </button>
        ))}
      </div>
      <div className="flex-1 flex flex-col min-w-0">
        {(job.status === 'running' || job.status === 'queued') && <div className="px-3 pt-2"><ProgressBar value={job.progress} /></div>}
        <DiagnosticsCard job={job} />
        <div ref={ref} className="flex-1 overflow-y-auto px-3 py-2 mono text-[11px] leading-[1.55]" onScroll={(e) => { const el = e.currentTarget; setFollow(el.scrollHeight - el.scrollTop - el.clientHeight < 24) }}>
          {lines.map((l, i) => (
            <div key={i} className={clsx('whitespace-pre-wrap break-words', l.level === 'error' && 'text-danger', l.level === 'warning' && 'text-warning', l.level === 'debug' && 'text-fg-4', l.level === 'info' && 'text-fg-2')}>
              <span className="text-fg-4 select-none">{new Date(l.t * 1000).toLocaleTimeString([], { hour12: false })} </span>{l.text}
            </div>
          ))}
          {job.error && <div className="text-danger mt-1">✖ {job.error}</div>}
        </div>
      </div>
    </div>
  )
}

function StatusDot({ status }: { status: string }) {
  const c = { running: 'bg-accent pulse-dot', queued: 'bg-fg-4', succeeded: 'bg-success', failed: 'bg-danger', cancelled: 'bg-warning' }[status] ?? 'bg-fg-4'
  return <span className={clsx('inline-block size-2 rounded-full', c)} />
}

function StatsTab() {
  const m = useWorkspace((s) => s.meshes.find((x) => x.id === s.activeMeshId))
  if (!m) return <EmptyState title="No mesh selected">Generate a mesh or pick one from the outline to see its statistics.</EmptyState>
  const totalBody = m.per_body.reduce((a, b) => a + b.elements, 0) || 1
  return (
    <div className="h-full overflow-y-auto p-3 grid grid-cols-3 gap-4 text-[12.5px]">
      <div>
        <div className="section-title mb-2">Counts</div>
        <Line k="Elements" v={fmtInt(m.num_elements)} />
        <Line k="Nodes" v={fmtInt(m.num_nodes)} />
        {!!m.dof && <Line k="Degrees of freedom" v={fmtInt(m.dof)} />}
        {Object.entries(m.element_counts).map(([k, v]) => <Line key={k} k={<span className="mono">{k}</span>} v={fmtInt(v)} />)}
        <Line k="Skin triangles" v={fmtInt(m.skin_triangles)} />
        <Line k="gmsh time" v={fmtDuration(m.mesh_seconds)} />
      </div>
      <div>
        <div className="section-title mb-2">Per body</div>
        {m.per_body.map((b) => (
          <div key={b.tag} className="mb-1.5">
            <div className="flex justify-between"><span className="text-fg-2 truncate">{b.name}</span><span className="mono">{fmtInt(b.elements)}</span></div>
            <div className="h-1 rounded bg-bg-5 overflow-hidden"><div className="h-full bg-violet" style={{ width: `${(b.elements / totalBody) * 100}%` }} /></div>
            {!isLocal && bodyHexLine(b) && <div className={clsx('text-[11px] mt-0.5', b.method === 'tet' && !tetByChoice(b) ? 'text-warning' : 'text-fg-4')} data-testid="body-hex" data-body={b.tag} data-method={b.method} data-chosen={b.method_chosen ?? ''} data-rung={b.source_rung ?? ''} title={bodyHexWhy(b)}>{bodyHexLine(b)}{b.method === 'tet' && !tetByChoice(b) && b.reason?.text ? `: ${b.reason.text}` : ''}</div>}
            {!isLocal && bodyShellLine(b, fmtNum) && <div className="text-[11px] mt-0.5 text-fg-4" data-testid="body-shell-row" data-body={b.tag} data-thickness={b.thickness ?? ''} data-mass-delta={b.mass_delta_percent ?? ''}>{bodyShellLine(b, fmtNum)}</div>}
          </div>
        ))}
        {!m.per_body.length && <div className="text-fg-4">surface mesh</div>}
      </div>
      <div>
        <div className="section-title mb-2">Run</div>
        <Line k="Wall time" v={fmtDuration(m.wall_seconds)} />
        {isLocal ? <Line k="Ran on" v="this device (free)" /> : <>
          <Line k="Cores" v={m.cpu_cores} />
          <Line k="Cost" v={fmtCredits(m.cost_credits)} />
          <Line k="Metered" v={fmtCredits(m.metered_credits ?? m.cost_credits)} />
          {m.metered_credits != null && m.cost_credits > m.metered_credits && <Line k="Minimum per job" v="applied" />}
        </>}
        <Line k="Elements / s" v={fmtInt(m.num_elements / Math.max(0.1, m.wall_seconds))} />
        <Line k="Exports" v={m.exports.join(', ')} />
      </div>
    </div>
  )
}

function Line({ k, v }: { k: React.ReactNode; v: React.ReactNode }) {
  return <div className="flex justify-between gap-2 py-[2px] border-b border-line-1/60"><span className="text-fg-3">{k}</span><span className="mono text-fg-1">{v}</span></div>
}

function QualityTab() {
  const m = useWorkspace((s) => s.meshes.find((x) => x.id === s.activeMeshId))
  const metric = useWorkspace((s) => s.display.qualityMetric)
  const isolate = useWorkspace((s) => s.display.isolate)
  const { setDisplay, focus } = useWorkspace.getState()
  const pickBin = (q: QualityMetric, i: number) => {
    const [lo, hi] = binRange(q, i)
    if (isolate?.metric === q.name && isolate.lo === lo && isolate.hi === hi) { setDisplay({ isolate: null }); return }
    const fmt = (v: number) => fmtNum(v, 2)
    const range = lo === -Infinity ? `< ${fmt(hi)}` : hi === Infinity ? `≥ ${fmt(lo)}` : `${fmt(lo)}–${fmt(hi)}`
    setDisplay({ qualityMetric: q.name, mode: 'mesh', isolate: { metric: q.name, lo, hi, label: `${q.label} ${range} · ${fmtInt(q.counts[i])} elements` } })
  }
  const [hoverBin, setHoverBin] = useState<{ name: string; i: number } | null>(null)
  if (!m) return <EmptyState title="No mesh selected">Quality histograms (SICN, aspect ratio, skewness, Jacobian) appear here after meshing.</EmptyState>
  return (
    <div className="h-full overflow-y-auto p-3 flex gap-4">
      <div className="grid grid-cols-[repeat(auto-fill,minmax(150px,1fr))] content-start gap-3 flex-1 min-w-0">
        {m.quality.map((q) => {
          const active = metric === q.name
          const binW = (q.range_max - q.range_min) / q.counts.length
          const hb = hoverBin?.name === q.name ? hoverBin.i : null
          return (
            <button key={q.name} data-testid="quality-metric-card" data-metric={q.name} className={clsx('text-left rounded-lg border p-2.5 flex flex-col gap-1 transition-colors min-w-0', active ? 'border-accent/50 bg-accent-soft/40' : 'border-line-1 bg-bg-1 hover:border-line-3')} onClick={() => setDisplay({ qualityMetric: active ? null : q.name })}>
              <div className="flex items-start justify-between gap-1">
                <span className="text-[11.5px] font-medium leading-tight">{q.label}</span>
                {q.below_threshold > 0 ? <Badge tone="danger">{fmtInt(q.below_threshold)}</Badge> : <Badge tone="success">ok</Badge>}
              </div>
              <Histogram counts={q.counts} rangeMin={q.range_min} rangeMax={q.range_max} threshold={q.threshold} higherIsBetter={q.higher_is_better} height={56} metric={q.name} onHover={(i) => setHoverBin(i == null ? null : { name: q.name, i })}
                onPick={(i) => pickBin(q, i)} picked={isolate?.metric === q.name ? q.counts.findIndex((_, i) => { const [lo, hi] = binRange(q, i); return lo === isolate.lo && hi === isolate.hi }) : null} />
              <div className="flex justify-between text-[10px] text-fg-4 mono"><span>{q.range_min}</span>{hb != null ? <span className="text-fg-2">{fmtNum(q.range_min + hb * binW, 2)}–{fmtNum(q.range_min + (hb + 1) * binW, 2)}: {fmtInt(q.counts[hb])}</span> : <span>{q.higher_is_better ? '↑ better' : '↓ better'}</span>}<span>{q.range_max}</span></div>
              <div className="grid grid-cols-3 text-[10.5px] mono text-fg-3"><span>min {fmtNum(q.min, 2)}</span><span className="text-center">mean {fmtNum(q.mean, 2)}</span><span className="text-right">max {fmtNum(q.max, 2)}</span></div>
              {(q.std != null || q.tail != null) && <div className="grid grid-cols-2 text-[10.5px] mono text-fg-4"><span>σ {fmtNum(q.std ?? 0, 3)}</span>{q.tail != null && <span className="text-right" title={q.higher_is_better ? '0.1st percentile: the worst 0.1% of elements are below this' : '99.9th percentile: the worst 0.1% of elements are above this'}>{q.higher_is_better ? 'p0.1' : 'p99.9'} {fmtNum(q.tail, 2)}</span>}</div>}
              <div className="text-[10px] text-fg-4">threshold {q.higher_is_better ? '≥' : '≤'} {q.threshold} · {fmtNum(100 - (q.below_threshold / Math.max(1, m.num_elements)) * 100, 3)}% pass</div>
              {q.bands && <div className="flex h-1.5 rounded overflow-hidden mt-0.5" title={q.bands.map((b) => `${b.label}: ${fmtInt(b.count)}`).join(' · ')}>{q.bands.map((b, i) => <div key={b.label} style={{ width: `${(b.count / Math.max(1, m.num_elements)) * 100}%`, background: ['#2dd4bf', '#34d399', '#fbbf24', '#f97316', '#f87171'][i] }} />)}</div>}
            </button>
          )
        })}
      </div>
      <div className="w-64 shrink-0 flex flex-col gap-2">
        <RepairReportCard m={m} />
        {m.gates && <GatesCard gates={m.gates} active={metric === 'gate'} onShow={() => setDisplay({ qualityMetric: metric === 'gate' ? null : 'gate' })}
          isolated={isolate?.metric === 'gate'} onIsolate={() => setDisplay(isolate?.metric === 'gate' ? { isolate: null } : { qualityMetric: 'gate', mode: 'mesh', isolate: { metric: 'gate', lo: -Infinity, hi: 0.75, label: `Elements failing or warning a gate · ${fmtInt(m.gates!.failed_elements + m.gates!.warned_elements)}` } })} />}
        {metric && (
          <div className="rounded-md border border-line-1 bg-bg-1 p-2">
            <div className="text-[11px] text-fg-3 mb-1">Color scale · {metricFor(m, metric)?.label}</div>
            <div className="h-2 rounded" style={{ background: cssGradient('quality') }} />
            <div className="flex justify-between text-[10px] text-fg-4 mono mt-0.5"><span>worst</span><span>best</span></div>
          </div>
        )}
        <div className="section-title">Worst elements <span className="text-fg-4 normal-case font-normal tracking-normal">· .inp id · SICN</span></div>
        <div className="flex-1 overflow-y-auto rounded-md border border-line-1 bg-bg-1">
          {m.worst_elements.slice(0, 25).map((w, i) => (
            <div key={w.index} className="flex items-center gap-2 px-2 py-1 text-[11px] border-b border-line-1/60 hover:bg-bg-3">
              <span className="text-fg-4 w-4">{i + 1}</span>
              <span className="mono flex-1">{w.type} #{w.id ?? w.index + 1}</span>
              <span className={clsx('mono', w.sicn < 0.1 ? 'text-danger' : 'text-warning')}>{fmtNum(w.sicn, 2)}</span>
              <button className="icon-btn size-5" title="Zoom to element" onClick={() => { const c = w.centroid; const r = Math.max(1e-3, (m.bbox[3] - m.bbox[0]) * 0.03); focus([c[0] - r, c[1] - r, c[2] - r, c[0] + r, c[1] + r, c[2] + r]); setDisplay({ showWorst: true }) }}><Crosshair size={11} /></button>
            </div>
          ))}
        </div>
      </div>
    </div>
  )
}

/** Spec 4.3 gates: FAIL blocks a solver run, WARN needs review. Failed and warned elements are ELSETs in the .inp deck. */
function GatesCard({ gates, active, onShow, isolated, onIsolate }: { gates: MeshGates; active: boolean; onShow: () => void; isolated: boolean; onIsolate: () => void }) {
  const hit = gates.rules.filter((r) => r.count > 0)
  return (
    <div className={clsx('rounded-md border p-2 flex flex-col gap-1.5', gates.verdict === 'fail' ? 'border-danger/40 bg-danger-soft/30' : gates.verdict === 'warn' ? 'border-warning/40 bg-warning-soft/30' : 'border-line-1 bg-bg-1')}>
      <div className="flex items-center justify-between gap-2">
        <span className="text-[11.5px] font-medium">Quality gates</span>
        <Badge tone={VERDICT_TONE[gates.verdict]}>{VERDICT_LABEL[gates.verdict]}</Badge>
      </div>
      <div className="text-[11px] text-fg-3">{verdictText(gates)}</div>
      <div className="flex flex-col">
        {(hit.length ? hit : gates.rules).map((r) => (
          <div key={r.id} className="flex items-center justify-between gap-2 text-[11px] py-[1px]">
            <span className={clsx('truncate', r.count ? 'text-fg-2' : 'text-fg-4')}>{r.label}</span>
            <span className={clsx('mono shrink-0', !r.count ? 'text-fg-4' : r.level === 'fail' ? 'text-danger' : r.level === 'info' ? 'text-fg-3' : 'text-warning')}>{r.count ? `${fmtInt(r.count)} ${r.unit === 'nodes' ? 'nodes' : r.unit === 'bodies' ? 'bodies' : 'el'}` : 'ok'}</span>
          </div>
        ))}
      </div>
      {gates.failed_elements + gates.warned_elements > 0 && <div className="text-[10px] text-fg-4">Exported decks carry ELSET {gates.failed_elements ? 'QUALITY_FAIL' : ''}{gates.failed_elements && gates.warned_elements ? ' and ' : ''}{gates.warned_elements ? 'QUALITY_WARN' : ''}.</div>}
      <div className="flex gap-1.5">
        <button className={clsx('btn-sm flex-1', active ? 'btn-primary' : 'btn-secondary')} onClick={onShow}>{active ? 'Hide gate colours' : 'Show in viewport'}</button>
        {gates.failed_elements + gates.warned_elements > 0 && <button className={clsx('btn-sm flex-1', isolated ? 'btn-primary' : 'btn-secondary')} onClick={onIsolate}>{isolated ? 'Show all' : 'Isolate flagged'}</button>}
      </div>
    </div>
  )
}

function IssuesTab() {
  const topology = useWorkspace((s) => s.topology)
  const m = useWorkspace((s) => s.meshes.find((x) => x.id === s.activeMeshId))
  const { select, focus, setSelectionMode, hover, inspect } = useWorkspace.getState()
  const small = topology?.small_features ?? []
  const warnings = [...(topology?.warnings ?? []), ...(m?.warnings ?? [])]
  const interference = interfacesOf(topology).some((i) => i.kind === 'overlap') || gapsOf(topology).length > 0
  if (!small.length && !warnings.length && !interference) return <EmptyState title="No issues detected">Small edges, sliver faces, tiny bodies, overlapping or nearly touching bodies and meshing warnings are listed here.</EmptyState>
  const kinds: Record<string, string> = { short_edge: 'Short edge', small_face: 'Small face', sliver_face: 'Sliver face', tiny_body: 'Tiny body' }
  return (
    <div className="h-full overflow-y-auto p-3 flex gap-4">
      <div className="flex-1 min-w-0">
        {topology && <InterferenceIssues topology={topology} />}
        <div className="flex items-center justify-between mb-2">
          <span className="section-title">Small features · {small.length}</span>
          <button className="btn-ghost btn-sm" onClick={() => inspect({ kind: 'healing' })}>Adjust defeaturing</button>
        </div>
        <div className="rounded-md border border-line-1 bg-bg-1 divide-y divide-line-1/60">
          {small.map((f, i) => (
            <div key={i} className="flex items-center gap-2 px-2 py-1.5 text-[12px] hover:bg-bg-3 group" onMouseEnter={() => hover({ dim: f.dim as 0 | 1 | 2 | 3, tag: f.tag })} onMouseLeave={() => hover(null)}>
              <AlertTriangle size={12} className="text-warning shrink-0" />
              <span className="font-medium w-24 shrink-0">{kinds[f.kind]}</span>
              <span className="mono text-fg-3 w-20 shrink-0">{['Vertex', 'Edge', 'Face', 'Body'][f.dim]} {f.tag}</span>
              <span className="mono text-fg-3 w-28 shrink-0">{fmtNum(f.value, 3)} <span className="text-fg-4">/ {fmtNum(f.threshold, 2)}</span></span>
              <span className="text-fg-4 truncate flex-1">{f.hint}</span>
              <button className="btn-ghost btn-sm opacity-0 group-hover:opacity-100" onClick={() => {
                setSelectionMode(f.dim === 1 ? 'edge' : f.dim === 3 ? 'body' : 'face'); select({ dim: f.dim as 0 | 1 | 2 | 3, tag: f.tag })
                const bb = f.dim === 2 ? topology?.faces.find((x) => x.tag === f.tag)?.bbox : f.dim === 3 ? topology?.bodies.find((x) => x.tag === f.tag)?.bbox : null
                if (bb) focus(bb)
              }}><Crosshair size={11} /> Locate</button>
            </div>
          ))}
        </div>
      </div>
      {warnings.length > 0 && (
        <div className="w-80 shrink-0">
          <div className="section-title mb-2">Warnings</div>
          <div className="flex flex-col gap-1">{warnings.map((w, i) => <div key={i} className="text-[11.5px] text-warning bg-warning-soft border border-warning/20 rounded-md p-2">{w}</div>)}</div>
        </div>
      )}
    </div>
  )
}
