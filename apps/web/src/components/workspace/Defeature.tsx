import { AlertTriangle, CheckCircle2, Crosshair, Eraser, Loader2, Search, Trash2 } from 'lucide-react'
import { useMemo, useState } from 'react'
import { isLocal, serverApi } from '../../lib/api'
import { fmtDuration, fmtInt, fmtNum } from '../../lib/format'
import type { DefeatureCandidate, DefeatureFace, DefeatureKind, DefeatureOperation, DefeaturePreview, DefeatureReport, Fingerprint } from '../../lib/types'
import { uid } from '../../lib/types'
import { fingerprintOf } from '../../engine/remap'
import { useWorkspace } from '../../store/workspace'
import { Badge, Collapsible, NumberField, Row } from '../ui'

export const DEFEATURE_KINDS: DefeatureKind[] = ['holes', 'fillets', 'chamfers', 'text']
export const DEFEATURE_LABEL: Record<DefeatureKind | 'faces', string> = { holes: 'Holes', fillets: 'Fillets', chamfers: 'Chamfers', text: 'Text and logos', faces: 'Picked faces' }
const SIZE_HINT: Record<DefeatureKind, string> = {
  holes: 'Largest hole diameter to remove', fillets: 'Largest fillet radius to remove',
  chamfers: 'Largest chamfer width to remove', text: 'Largest face of an engraved or embossed mark, measured as the square root of its area',
}
const STEP_STATUS: Record<string, { label: string; tone: 'success' | 'warning' | 'danger' | 'neutral' }> = {
  applied: { label: 'Applied', tone: 'success' },
  partly_applied: { label: 'Partly applied', tone: 'warning' },
  not_found: { label: 'Nothing found', tone: 'neutral' },
  failed: { label: 'Failed', tone: 'danger' },
  skipped: { label: 'Skipped', tone: 'neutral' },
  unsupported: { label: 'Needs STEP or BREP', tone: 'danger' },
}
const ENGINE_LABEL: Record<string, string> = { ocp: 'OpenCASCADE', gmsh: 'gmsh' }

type KindState = Record<DefeatureKind, { on: boolean; limit: number | null }>

const near = (a: Fingerprint, b: Fingerprint, diag: number) =>
  a.centroid?.length === 3 && b.centroid?.length === 3 && Math.hypot(a.centroid[0] - b.centroid[0], a.centroid[1] - b.centroid[1], a.centroid[2] - b.centroid[2]) <= 1e-6 * diag
  && Math.abs((a.size || 0) - (b.size || 0)) <= 1e-6 * Math.max(Math.abs(a.size || 0), Math.abs(b.size || 0), 1e-300)

/** Signed percentage with enough digits to show a change of a few parts per million. */
export function fmtPercent(p: number | null | undefined): string {
  if (p == null || !Number.isFinite(p)) return '–'
  if (p === 0) return '0 %'
  const a = Math.abs(p)
  return `${p > 0 ? '+' : '−'}${a >= 0.01 ? a.toFixed(4) : a.toExponential(2)} %`
}

/** Automated defeaturing (server, OCP kernel): choose kinds and limits, look at what would go, apply, read the
 * volume / mass change. Steps are saved with the mesh settings and replayed in every import. */
export function DefeaturePanel() {
  const projectId = useWorkspace((s) => s.projectId)
  const topology = useWorkspace((s) => s.topology)
  const steps = useWorkspace((s) => s.settings.defeature_steps)
  const selected = useWorkspace((s) => s.selected)
  const busy = useWorkspace((s) => s.project?.geometry?.status === 'processing')
  const { applyDefeature, setSelected, setSelectionMode, focus, toast } = useWorkspace.getState()

  const saved = useMemo(() => steps ?? [], [steps])
  const [kinds, setKinds] = useState<KindState>(() => {
    const rule = (k: DefeatureKind) => saved.find((s) => s.feature === k)
    const any = saved.some((s) => s.feature !== 'faces')
    return Object.fromEntries(DEFEATURE_KINDS.map((k) => [k, { on: any ? !!rule(k)?.enabled : true, limit: rule(k)?.max_size ?? null }])) as KindState
  })
  const [picked, setPicked] = useState<DefeatureOperation[]>(() => saved.filter((s) => s.feature === 'faces'))
  const [preview, setPreview] = useState<DefeaturePreview | null>(null)
  const [excluded, setExcluded] = useState<Set<string>>(new Set())
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [dirty, setDirty] = useState(false)

  if (isLocal) return <div className="text-[12.5px] text-fg-3">Defeaturing runs on the meshing service. It is not available in the in-browser engine.</div>
  if (!topology || !projectId) return <div className="text-[12.5px] text-fg-3">Import a STEP or BREP file first.</div>

  const units = topology.units
  const diag = topology.diagonal || 1
  const scale = topology.scale_applied ?? 1
  const cad = ['.step', '.stp', '.brep', '.brp'].includes(topology.format.toLowerCase())
  const report = topology.defeature ?? null
  const autoSize = preview?.auto_size ?? report?.auto_size ?? (topology.healing_applied.small_feature_fraction ?? 0.004) * diag
  const selectedFaces = selected.filter((e) => e.dim === 2)

  const setKind = (k: DefeatureKind, p: Partial<KindState[DefeatureKind]>) => { setKinds((s) => ({ ...s, [k]: { ...s[k], ...p } })); setDirty(true) }

  const find = async () => {
    const limits = Object.fromEntries(DEFEATURE_KINDS.filter((k) => kinds[k].on).map((k) => [k, kinds[k].limit]))
    setLoading(true); setError(null)
    try {
      const res = await serverApi.defeaturePreview(projectId, limits)
      // features the saved steps keep stay unticked
      const kept = saved.filter((s) => s.feature !== 'faces').flatMap((s) => s.faces.map((f) => f.fingerprint))
      setExcluded(new Set(res.features.filter((c) => c.faces.some((f) => kept.some((x) => near(x, f.fingerprint, res.diagonal || diag)))).map((c) => c.id)))
      setPreview(res)
    } catch (e) {
      setPreview(null); setError((e as Error).message)
    } finally {
      setLoading(false)
    }
  }

  const locate = (c: DefeatureCandidate) => {
    const tags = c.faces.map((f) => f.tag).filter((t): t is number => t != null)
    if (tags.length) { setSelectionMode('face'); setSelected(tags.map((t) => ({ dim: 2 as const, tag: t }))) }
    const b = c.bbox, pad = Math.max(b[3] - b[0], b[4] - b[1], b[5] - b[2], c.size) * 1.5
    focus([b[0] - pad, b[1] - pad, b[2] - pad, b[3] + pad, b[4] + pad, b[5] + pad])
  }
  const toggle = (id: string) => { setExcluded((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n }); setDirty(true) }

  const addPicked = () => {
    const faces: DefeatureFace[] = selectedFaces.flatMap((e) => { const fp = fingerprintOf(topology, 2, e.tag); return fp ? [{ tag: e.tag, fingerprint: fp }] : [] })
    if (!faces.length) return
    setPicked((p) => [...p, { id: uid('df'), name: `Picked faces ${p.length + 1}`, kind: 'defeature', enabled: true, feature: 'faces', max_size: null, faces, engine: 'auto', max_volume_change_percent: 0.5, scale, outdated: false }])
    setDirty(true)
  }

  const build = (): DefeatureOperation[] => {
    const rules = DEFEATURE_KINDS.filter((k) => kinds[k].on).map((k): DefeatureOperation => {
      const old = saved.find((s) => s.feature === k)
      // features unticked in the list are kept; without a list the step keeps what it kept before
      const keep = preview ? preview.features.filter((c) => c.kind === k && excluded.has(c.id)).flatMap((c) => c.faces.map((f) => ({ fingerprint: f.fingerprint, adjacency: f.adjacency }))) : old?.faces ?? []
      return { id: old?.id ?? uid('df'), name: DEFEATURE_LABEL[k], kind: 'defeature', enabled: true, feature: k, max_size: kinds[k].limit, faces: keep, engine: old?.engine ?? 'auto', max_volume_change_percent: old?.max_volume_change_percent ?? 0.5, scale, outdated: false }
    })
    return [...rules, ...picked]
  }
  const apply = async () => { setDirty(false); await applyDefeature(build()) }
  const clear = async () => {
    setPicked([]); setPreview(null); setExcluded(new Set()); setDirty(false)
    await applyDefeature([])
  }

  const candidates = preview?.features ?? []
  const chosen = candidates.filter((c) => !excluded.has(c.id))
  const estimate = chosen.reduce((a, c) => a + Math.abs(c.volume_estimate || 0), 0)
  const anyOn = DEFEATURE_KINDS.some((k) => kinds[k].on)

  return (
    <div data-testid="defeature-panel">
      <div className="flex items-start gap-2 pb-3 border-b border-line-1 mb-3">
        <span className="mt-0.5 text-accent"><Eraser size={15} /></span>
        <div className="flex-1 min-w-0">
          <div className="text-[13.5px] font-semibold truncate">Defeature</div>
          <div className="text-[11.5px] text-fg-3 truncate">Remove small holes, fillets, chamfers and text before meshing</div>
        </div>
        {saved.length > 0 && <button className="icon-btn hover:text-danger" title="Remove all defeature steps and rebuild the geometry" data-testid="defeature-clear" disabled={busy} onClick={() => void clear()}><Trash2 size={13} /></button>}
      </div>

      {!cad && (
        <div className="flex items-start gap-2 p-2.5 mb-3 rounded-md bg-warning-soft border border-warning/30 text-[12px]"><AlertTriangle size={14} className="text-warning shrink-0 mt-0.5" />
          <span>Defeaturing needs a STEP or BREP file. This geometry is {topology.format.toUpperCase().replace('.', '')}.</span></div>
      )}

      <div className="flex flex-col gap-1.5">
        <div className="section-title">What to remove</div>
        {DEFEATURE_KINDS.map((k) => (
          <div key={k} className="grid grid-cols-[1fr_112px] items-center gap-2" data-testid={`defeature-kind-${k}`}>
            <label className="flex items-center gap-2 text-[12.5px] text-fg-2 select-none" title={SIZE_HINT[k]}>
              <input type="checkbox" checked={kinds[k].on} onChange={(e) => setKind(k, { on: e.target.checked })} data-testid={`defeature-kind-${k}-on`} />
              {DEFEATURE_LABEL[k]}
              {preview?.counts[k] != null && kinds[k].on && <span className="text-fg-4 text-[11px] mono">{preview.counts[k]}</span>}
            </label>
            <NumberField value={kinds[k].limit} unit={units} min={0} disabled={!kinds[k].on} placeholder={`auto ${fmtNum(autoSize, 3)}`}
              onChange={(v) => setKind(k, { limit: v > 0 ? v : null })} onClear={() => setKind(k, { limit: null })} />
          </div>
        ))}
        <div className="text-[11.5px] text-fg-4">Size limit per kind: hole diameter, fillet radius, chamfer width, face size of a mark (square root of the face area). Empty means automatic ({fmtNum(autoSize, 3)} {units}, the small-feature fraction of the model diagonal).</div>
        <button className="btn-secondary w-full mt-1" data-testid="defeature-find" disabled={!cad || !anyOn || loading || busy} onClick={() => void find()}>
          {loading ? <><Loader2 size={13} className="animate-spin" /> Looking for features…</> : <><Search size={13} /> Find features</>}
        </button>
        {error && <div className="text-[11.5px] text-danger" data-testid="defeature-error">{error}</div>}
      </div>

      {preview && (
        <div className="mt-3" data-testid="defeature-candidates" data-count={candidates.length}>
          <div className="flex items-center justify-between">
            <div className="section-title">Candidates</div>
            <span className="text-[11px] text-fg-4">{chosen.length} of {candidates.length} to remove · about {fmtNum(estimate, 3)} {units}³</span>
          </div>
          {candidates.length === 0 && <div className="text-[12px] text-fg-3 py-2">No feature under these limits. Nothing would be removed.</div>}
          <div className="max-h-64 overflow-y-auto mt-1 border border-line-1 rounded-md divide-y divide-line-1">
            {candidates.map((c) => (
              <div key={c.id} className="flex items-center gap-2 px-2 py-1 text-[12px] hover:bg-bg-3" data-testid="defeature-candidate" data-kind={c.kind} data-id={c.id}>
                <input type="checkbox" checked={!excluded.has(c.id)} onChange={() => toggle(c.id)} title="Remove this feature" aria-label={`Remove ${c.id}`} />
                <button className="flex-1 min-w-0 text-left truncate hover:text-accent" title="Show in the viewport" onClick={() => locate(c)}>
                  {DEFEATURE_LABEL[c.kind]} · {c.size_label} {fmtNum(c.size, 3)} {units}
                </button>
                <span className="text-fg-4 text-[10.5px] mono">{c.faces.length} f</span>
                {!c.in_geometry && <Badge tone="neutral">removed</Badge>}
                <button className="icon-btn size-5" title="Zoom to feature" onClick={() => locate(c)}><Crosshair size={11} /></button>
              </div>
            ))}
          </div>
        </div>
      )}

      <div className="mt-3 flex flex-col gap-1.5">
        <div className="section-title">Picked faces</div>
        {picked.map((s) => (
          <div key={s.id} className="flex items-center gap-2 text-[12px]" data-testid="defeature-picked">
            <span className="flex-1 truncate">{s.name}{s.outdated ? ' (outdated)' : ''}</span>
            <span className="text-fg-4 text-[10.5px] mono">{s.faces.length} faces</span>
            <button className="icon-btn size-5 hover:text-danger" title="Drop this step" onClick={() => { setPicked((p) => p.filter((x) => x.id !== s.id)); setDirty(true) }}><Trash2 size={11} /></button>
          </div>
        ))}
        <button className="btn-secondary btn-sm w-full" data-testid="defeature-add-picked" disabled={!cad || selectedFaces.length === 0} onClick={addPicked}
          title="Add a step that removes exactly the faces selected in the viewport">
          Remove selected faces{selectedFaces.length ? ` (${selectedFaces.length})` : ''}
        </button>
      </div>

      <button className="btn-primary w-full mt-3" data-testid="defeature-apply" disabled={!cad || busy || !dirty} onClick={() => void apply().catch((e) => toast({ kind: 'error', title: 'Defeaturing failed', detail: (e as Error).message }))}>
        {busy ? 'Rebuilding geometry…' : dirty ? 'Apply and rebuild geometry' : saved.length ? 'Up to date' : 'Nothing to apply'}
      </button>
      <div className="text-[11.5px] text-fg-4 mt-1.5">Each feature is removed on its own and checked; one that cannot be removed cleanly is left in place and listed below. The steps are replayed after every import, re-heal and Replace.</div>

      {report && <DefeatureReportView report={report} units={units} />}
    </div>
  )
}

/** The delta report of the last import: volume / mass / area change, what was removed by which engine, what was not and why. */
export function DefeatureReportView({ report, units }: { report: DefeatureReport; units: string }) {
  const t = report.totals
  const problems = report.features.filter((f) => f.status === 'failed' || f.status === 'skipped')
  return (
    <div className="mt-4" data-testid="defeature-report" data-valid={report.valid ? 'true' : 'false'} data-removed={t?.features_removed ?? 0}>
      <div className="section-title mb-1.5">Change report</div>
      {t ? (
        <>
          <div className={`flex items-center gap-2 p-2.5 mb-2 rounded-md text-[12px] border ${report.valid ? 'bg-success-soft border-success/30' : 'bg-danger-soft border-danger/30'}`}>
            {report.valid ? <CheckCircle2 size={14} className="text-success shrink-0" /> : <AlertTriangle size={14} className="text-danger shrink-0" />}
            <span>
              <b>{fmtInt(t.features_removed)} of {fmtInt(t.features_found)}</b> features removed, volume <b data-testid="defeature-volume-delta" data-value={t.volume_delta_percent}>{fmtPercent(t.volume_delta_percent)}</b>.
              {!report.valid && ' The result did not pass the geometry check.'}
            </span>
          </div>
          <Row label="Volume before" value={`${fmtNum(t.volume_before, 7)} ${units}³`} testId="defeature-volume-before" dataValue={t.volume_before} />
          <Row label="Volume after" value={`${fmtNum(t.volume_after, 7)} ${units}³`} testId="defeature-volume-after" dataValue={t.volume_after} />
          <Row label="Volume change" value={`${fmtNum(t.volume_delta, 5)} ${units}³ (${fmtPercent(t.volume_delta_percent)})`} />
          <Row label="Mass change" value={`${fmtPercent(t.mass_delta_percent)} at uniform density`} testId="defeature-mass-delta" dataValue={t.mass_delta_percent} />
          <Row label="Surface area change" value={`${fmtNum(t.area_delta, 5)} ${units}² (${fmtPercent(t.area_delta_percent)})`} />
          <Row label="Centre of mass shift" value={`${fmtNum(t.centroid_shift, 4)} ${units}`} />
          <Row label="Faces" value={`${fmtInt(t.faces_before)} → ${fmtInt(t.faces_after)}`} testId="defeature-faces" dataValue={t.faces_after} />
          <Row label="Engine" value={report.engines.length ? report.engines.map((e) => ENGINE_LABEL[e] ?? e).join(', ') : '–'} testId="defeature-engine" dataValue={report.engines.join(',')} />
          {report.seconds != null && <Row label="Time" value={report.cached ? `${fmtDuration(report.seconds)} (reused)` : fmtDuration(report.seconds)} />}
          {(t.features_excluded > 0 || t.features_failed > 0 || t.features_skipped > 0) && (
            <Row label="Left in place" value={[t.features_excluded ? `${t.features_excluded} kept by you` : '', t.features_failed ? `${t.features_failed} failed` : '', t.features_skipped ? `${t.features_skipped} skipped` : ''].filter(Boolean).join(' · ')} />
          )}
          {report.budget_exhausted && <div className="text-[11.5px] text-warning mt-1">The time budget ran out before every feature was tried. The features not reached are listed as skipped.</div>}
        </>
      ) : (
        <div className="flex items-start gap-2 p-2.5 mb-2 rounded-md bg-warning-soft border border-warning/30 text-[12px]"><AlertTriangle size={14} className="text-warning shrink-0 mt-0.5" />
          <span>The defeature steps did not run. Nothing was removed.</span></div>
      )}
      <div className="mt-2 flex flex-col gap-1">
        {report.steps.map((s) => {
          const st = STEP_STATUS[s.status] ?? { label: s.status, tone: 'neutral' as const }
          return (
            <div key={s.id} className="text-[12px]" data-testid="defeature-step" data-status={s.status}>
              <div className="flex items-center gap-2"><span className="flex-1 truncate">{s.name}</span><Badge tone={st.tone}>{st.label}</Badge></div>
              {s.message && <div className="text-[11.5px] text-fg-4">{s.message}</div>}
            </div>
          )
        })}
      </div>
      {problems.length > 0 && (
        <Collapsible title={`Not removed (${problems.length})`} defaultOpen className="mt-2">
          <div className="flex flex-col gap-1" data-testid="defeature-problems">
            {problems.slice(0, 100).map((f) => (
              <div key={f.id + f.step} className="text-[11.5px]">
                <span className="text-fg-2">{DEFEATURE_LABEL[f.kind]} · {f.size_label} {fmtNum(f.size, 3)} {units}</span>
                <span className="text-warning"> {f.reason || f.status}</span>
              </div>
            ))}
            {problems.length > 100 && <div className="text-[11.5px] text-fg-4">and {problems.length - 100} more</div>}
          </div>
        </Collapsible>
      )}
    </div>
  )
}
