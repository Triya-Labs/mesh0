import { Download, Layers, Loader2, Ruler, Tag, Trash2, Crosshair, RefreshCw, Hexagon, AlertTriangle, Sparkles, Upload, Pencil, GitCompareArrows, Scissors, Eye, Plus, Boxes, Eraser } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import { api, isLocal } from '../../lib/api'
import { meshRepairLine } from '../../lib/repair'
import { MeshToSpec } from './RepairReport'
import { ENTITY_LABEL, ENTITY_PLURAL, fmtBytes, fmtCredits, fmtDuration, fmtInt, fmtNum, timeAgo } from '../../lib/format'
import type { BodyGroup, EntityRef, GlobalMeshSettings, HexFormulation, GeometryTopology, HealingSettings, InflationControl, LengthUnit, NamedSelection, RefinementRegion, SizingControl, SplitOperation } from '../../lib/types'
import { DEFAULT_HEALING, uid } from '../../lib/types'
import { fingerprintOf } from '../../engine/remap'
import { renamed, safeName } from '../../engine/inpWriter'
import { containmentLine, remeshedLines, unmeshedLines } from '../../lib/containment'
import { groupLabel, instanceOf, instancingOf, type InstanceGroup, isUnique, meshInstancingLine, meshSharing, withUnique } from '../../lib/instances'
import { meshStaleness } from '../../lib/meshStatus'
import { blockColor, blocksLine, blockWord, cutsState, partitionOf, partitionVolumeChange, sweepLine, sweepOf, sweepSummaryLine, sweepWhy, withRecordedCuts } from '../../lib/sweep'
import { type BodyMethod, bodyMethodHint, bodyMethodOf, hexMethodOf, isSwept, meshHexLine, SWEPT_FORMULATION_OPTIONS, sweptSolverType, withBodyMethod } from '../../lib/hexMesh'
import { displayBodyName, isBusy, operationsPending, useWorkspace } from '../../store/workspace'
import { sectionPlane, unit } from '../../lib/plane'
import { solverType } from '../../engine/elements'
import { Badge, Collapsible, Field, NumberField, Row, Segmented, Select, Slider, Stat, TextField, Toggle } from '../ui'
import { EntityList } from './EntityList'
import { selectionTotals } from '../../lib/scopedControls'
import { InterfacesSection, MeasurePanel } from './Interfaces'
import { ConnectionsSection } from './Connections'
import { meshConnectionsLine } from '../../lib/connections'
import { DefeaturePanel, fmtPercent } from './Defeature'
import { VirtualTopologyPanel, VirtualTopologySuggestion } from './VirtualTopology'
import { geometryOperations, isVirtualTopologyOp } from '../../lib/virtualTopology'
import { GATE_METRIC, VERDICT_LABEL, VERDICT_TONE } from '../../lib/gates'
import { WrapPanelNote } from './WrapBanner'
import { ShellBody } from './ShellBody'
import { meshShellLine, SHELL_FORMULATION_OPTIONS, shellBodies } from '../../lib/shell'

/** Settings saved without curvature_auto keep an angle other than the old 36° default (models._curvature_auto_default). */
const curvatureAuto = (gs: GlobalMeshSettings) => gs.curvature_auto ?? gs.curvature_normal_angle === 36

/** Mirror of services/mesher sizing.fineness_factor: 2^(1 − 2·fineness) with the automatic curvature angle, else 1. */
function finenessFactor(gs: GlobalMeshSettings): number {
  if (!curvatureAuto(gs) || (gs.size_mode === 'manual' && gs.max_size)) return 1
  return 2 ** (1 - 2 * Math.min(1, Math.max(0, gs.fineness)))
}

/** Mirror of services/mesher sizing.curvature_angle: the angle the server meshes with. */
function effectiveCurvatureAngle(gs: GlobalMeshSettings): number {
  if (!curvatureAuto(gs)) return gs.curvature_normal_angle
  return Math.min(90, Math.max(3, (gs.element_order === 1 ? 18 : 36) * finenessFactor(gs)))
}

/** Mirror of services/mesher sizing.resolve_sizes so the UI quotes the sizes the backend will use. */
export function effectiveSizes(gs: GlobalMeshSettings, diag: number, smallFeatureFraction?: number): { max: number; min: number } {
  let max: number, min: number
  if (gs.size_mode === 'manual' && gs.max_size) { max = gs.max_size; min = gs.min_size ?? gs.max_size / 10 } else {
    max = diag * Math.exp(Math.log(0.08) + gs.fineness * (Math.log(0.012) - Math.log(0.08)))
    min = (max / 20) * finenessFactor(gs)
  }
  // small-feature size floor (sizing.apply_global): min = max(min, threshold), never above max
  if (smallFeatureFraction !== undefined && gs.size_floor_from_defeature !== false) min = Math.max(min, Math.min(smallFeatureFraction * diag, max))
  return { max, min }
}

export function Inspector() {
  const inspector = useWorkspace((s) => s.inspector)
  const topology = useWorkspace((s) => s.topology)
  const settings = useWorkspace((s) => s.settings)
  switch (inspector.kind) {
    case 'project':
    case 'geometry':
      return <GeometryPanel />
    case 'body': {
      const b = topology?.bodies.find((x) => x.tag === inspector.tag)
      return b ? <BodyPanel tag={b.tag} /> : <GeometryPanel />
    }
    case 'entity':
      return <EntityPanel />
    case 'global':
      return <GlobalPanel />
    case 'healing':
      return <HealingPanel />
    case 'sizing': {
      const c = settings.sizing_controls.find((x) => x.id === inspector.id)
      return c ? <SizingPanel c={c} /> : <GlobalPanel />
    }
    case 'inflation': {
      const c = settings.inflation_controls.find((x) => x.id === inspector.id)
      return c ? <InflationPanel c={c} /> : <GlobalPanel />
    }
    case 'region': {
      const c = settings.refinement_regions.find((x) => x.id === inspector.id)
      return c ? <RegionPanel c={c} /> : <GlobalPanel />
    }
    case 'selection': {
      const c = settings.named_selections.find((x) => x.id === inspector.id)
      return c ? <SelectionPanel c={c} /> : <GlobalPanel />
    }
    case 'mesh':
      return <MeshPanel id={inspector.id} />
    case 'operation': {
      const op = geometryOperations(settings).find((x) => x.id === inspector.id)
      if (op && isVirtualTopologyOp(op)) return <VirtualTopologyPanel op={op} />
      return op ? <OperationPanel op={op} /> : <GeometryPanel />
    }
    case 'defeature':
      return <DefeaturePanel />
  }
}

function Header({ title, subtitle, icon, actions }: { title: string; subtitle?: string; icon?: React.ReactNode; actions?: React.ReactNode }) {
  return (
    <div className="flex items-start gap-2 pb-3 border-b border-line-1 mb-3">
      {icon && <span className="mt-0.5 text-accent">{icon}</span>}
      <div className="flex-1 min-w-0">
        <div className="text-[13.5px] font-semibold truncate">{title}</div>
        {subtitle && <div className="text-[11.5px] text-fg-3 truncate">{subtitle}</div>}
      </div>
      {actions}
    </div>
  )
}

function QuickActions({ dims }: { dims: number[] }) {
  const { addSizing, addInflation, addNamedSelection } = useWorkspace.getState()
  return (
    <div className="grid grid-cols-3 gap-1.5 mt-3">
      <button className="btn-secondary btn-sm" data-testid="quick-sizing" onClick={() => addSizing(dims.includes(3) ? 'body' : dims.includes(2) ? 'face' : dims.includes(1) ? 'edge' : 'vertex')}><Ruler size={12} /> Sizing</button>
      <button className="btn-secondary btn-sm" disabled={!dims.some((d) => d === 2 || d === 3)} onClick={() => addInflation()}><Layers size={12} /> Inflation</button>
      <button className="btn-secondary btn-sm" data-testid="quick-named-selection" onClick={() => addNamedSelection()}><Tag size={12} /> Selection</button>
    </div>
  )
}

function GeometryPanel() {
  const project = useWorkspace((s) => s.project)
  const topology = useWorkspace((s) => s.topology)
  const inspect = useWorkspace((s) => s.inspect)
  const setDock = useWorkspace((s) => s.setDock)
  if (!project) return null
  if (!topology) {
    return (
      <div>
        <Header title={project.name} subtitle={project.description || 'No description'} />
        <div className="text-[12.5px] text-fg-3">{project.geometry ? (project.geometry.status === 'processing' ? 'Geometry is being processed…' : project.geometry.error) : 'Upload a STEP, IGES, BREP or STL file to start.'}</div>
      </div>
    )
  }
  const bb = topology.bbox
  const dims = [bb[3] - bb[0], bb[4] - bb[1], bb[5] - bb[2]]
  return (
    <div>
      <Header title={topology.source_filename} subtitle={`${topology.format.toUpperCase().replace('.', '')} · ${fmtBytes(project.geometry?.size_bytes)} · ${topology.units}`} icon={<Hexagon size={15} />}
        actions={<span className="flex items-center gap-1"><ReplaceGeometryButton /><button className="icon-btn" title="Re-process with different healing settings" onClick={() => inspect({ kind: 'healing' })}><RefreshCw size={13} /></button></span>} />
      <div className="grid grid-cols-2 gap-x-3 gap-y-3 mb-3">
        <Stat label="Bodies" value={topology.stats.bodies} />
        <Stat label="Faces" value={topology.stats.faces} />
        <Stat label="Edges" value={topology.stats.edges} />
        <Stat label="Vertices" value={topology.stats.vertices} />
        <Stat label="Volume" value={fmtNum(topology.stats.volume as number, 4)} sub={`${topology.units}³`} />
        <Stat label="Surface area" value={fmtNum(topology.stats.area as number, 4)} sub={`${topology.units}²`} />
      </div>
      <Row label="Size (x × y × z)" value={`${fmtNum(dims[0])} × ${fmtNum(dims[1])} × ${fmtNum(dims[2])}`} />
      <Row label="Diagonal" value={fmtNum(topology.diagonal, 4)} />
      <Row label="Units" value={<button className="hover:text-accent underline decoration-dotted underline-offset-2" title="Change file unit, model unit or scale" onClick={() => inspect({ kind: 'healing' })}>{unitsSummary(topology)}</button>} />
      <Row label="Conformal assembly" value={topology.stats.fragmented ? 'yes (shared faces)' : topology.stats.bodies as number > 1 ? 'no' : '–'} />
      <InstancingRow topology={topology} />
      {!isLocal && sweepSummaryLine(topology) && <Row label="Hex sweep" testId="geometry-sweep" dataValue={topology.sweep?.sweepable ?? 0} value={<span title={topology.sweep?.reason ?? 'Bodies the sweep analyser finds a swept hex mesh for (a geometric verdict). The class of each body is in its panel and in the outline.'}>{sweepSummaryLine(topology)}</span>} />}
      {topology.small_features.length > 0 ? (
        <button className="mt-3 w-full flex items-center gap-2 p-2.5 rounded-md bg-warning-soft border border-warning/30 text-left hover:bg-warning/20" onClick={() => setDock(true, 'issues')}>
          <AlertTriangle size={14} className="text-warning shrink-0" />
          <span className="text-[12px]"><b>{topology.small_features.length} small features</b> detected (short edges, slivers). Review before meshing.</span>
        </button>
      ) : (
        <div className="mt-3 flex items-center gap-2 p-2.5 rounded-md bg-success-soft border border-success/30 text-[12px]"><Sparkles size={14} className="text-success" /> Clean topology: no small features below {(topology.healing_applied.small_feature_fraction * 100).toFixed(1)}% of the diagonal.</div>
      )}
      <VirtualTopologySuggestion />
      {topology.warnings.map((w, i) => <div key={i} className="mt-2 text-[11.5px] text-warning">{w}</div>)}
      {project.geometry?.mapping && <MappingSummary />}
      {!isLocal && topology.defeature?.totals && (
        <button className="mt-2 w-full flex items-center gap-2 p-2.5 rounded-md bg-bg-3 border border-line-1 text-left hover:bg-bg-4 text-[12px]" data-testid="geometry-defeature-summary" onClick={() => inspect({ kind: 'defeature' })}>
          <Eraser size={14} className="text-accent shrink-0" />
          <span><b>Defeatured:</b> {topology.defeature.totals.features_removed} features removed, volume {fmtPercent(topology.defeature.totals.volume_delta_percent)}.</span>
        </button>
      )}
      <InterfacesSection topology={topology} />
      <ConnectionsSection topology={topology} />
      <div className="mt-4">
        <div className="section-title mb-1.5">Suggested global sizing</div>
        <Row label="Max element size" value={`${fmtNum(topology.suggested.max_size)} ${topology.units}`} />
        <Row label="Min element size" value={`${fmtNum(topology.suggested.min_size)} ${topology.units}`} />
        <Row label="Curvature normal angle" value={`${topology.suggested.curvature_normal_angle}°`} />
        <button className="btn-secondary btn-sm mt-2 w-full" onClick={() => inspect({ kind: 'global' })}>Open mesh settings</button>
      </div>
    </div>
  )
}

/** The outcome of the last Replace / re-heal, with a link to the full report. */
function MappingSummary() {
  const m = useWorkspace((s) => s.project?.geometry?.mapping)
  const show = useWorkspace((s) => s.showMapping)
  if (!m) return null
  const lost = m.counts.unmatched + m.counts.ambiguous
  return (
    <button className={`mt-3 w-full flex items-center gap-2 p-2.5 rounded-md border text-left text-[12px] ${lost ? 'bg-warning-soft border-warning/30 hover:bg-warning/20' : 'bg-bg-1 border-line-1 hover:bg-bg-3'}`} onClick={() => show(m)}>
      <GitCompareArrows size={14} className={lost ? 'text-warning shrink-0' : 'text-fg-3 shrink-0'} />
      <span>Controls after the last {m.reason === 'reheal' ? 'rebuild' : 'replace'}: {m.counts.kept} kept, {m.counts.remapped} remapped{lost ? <b>, {lost} not matched</b> : ''}. View report</span>
    </button>
  )
}

/** Shown on a control whose references a geometry change could not all re-attach. */
function OutdatedBanner({ kind, id, unresolved }: { kind: 'sizing' | 'inflation' | 'selection'; id: string; unresolved?: EntityRef[] }) {
  const dismiss = useWorkspace((s) => s.dismissUnresolved)
  if (!unresolved?.length) return null
  return (
    <div className="flex flex-col gap-1.5 p-2.5 rounded-md bg-warning-soft border border-warning/30 text-[12px]">
      <div className="flex items-start gap-2">
        <AlertTriangle size={14} className="text-warning shrink-0 mt-0.5" />
        <span><b>Outdated.</b> {unresolved.length} {unresolved.length === 1 ? 'entity' : 'entities'} from the previous geometry could not be found ({unresolved.map((e) => `${ENTITY_LABEL[e.dim]} ${e.tag}`).slice(0, 6).join(', ')}{unresolved.length > 6 ? ', …' : ''}). Pick the replacements and add them, then dismiss.</span>
      </div>
      <button className="btn-secondary btn-sm self-end" onClick={() => dismiss(kind, id)}>Dismiss</button>
    </div>
  )
}

const OP_STATUS: Record<string, { label: string; tone: string }> = {
  applied: { label: 'Applied', tone: 'text-success' },
  remapped: { label: 'Applied (body found again)', tone: 'text-success' },
  missed: { label: 'The plane does not cut the body', tone: 'text-warning' },
  unmatched: { label: 'Body not found', tone: 'text-danger' },
  ambiguous: { label: 'Body ambiguous', tone: 'text-danger' },
  invalid: { label: 'Invalid plane', tone: 'text-danger' },
  failed: { label: 'Failed', tone: 'text-danger' },
  disabled: { label: 'Disabled', tone: 'text-fg-4' },
  unsupported: { label: 'Needs CAD input', tone: 'text-danger' },
}

/** A split by plane: body, plane (point + normal, or taken from the section plane), which side to keep. */
function OperationPanel({ op }: { op: SplitOperation }) {
  const topology = useWorkspace((s) => s.topology)
  const clip = useWorkspace((s) => s.display.clip)
  const pending = useWorkspace(operationsPending)
  const busy = useWorkspace((s) => s.project?.geometry?.status === 'processing')
  const bodyName = useWorkspace((s) => {
    const b = s.topology?.bodies.find((x) => x.tag === op.body.tag)
    return b ? displayBodyName(s, b.tag, b.name) : `Body ${op.body.tag}`
  })
  const { updateOperation, removeOperation, applyOperations, setClip } = useWorkspace.getState()
  const st = topology?.operations?.find((o) => o.id === op.id)
  const units = topology?.units ?? 'mm'
  // the point is stored at the scale the split was defined at; shown and edited in the current units
  const scale = topology?.scale_applied ?? 1
  const point = op.point.map((v) => v * (scale / (op.scale || 1)))
  const setVec = (key: 'point' | 'normal', i: number, v: number) => key === 'point'
    ? updateOperation(op.id, { point: point.map((x, k) => (k === i ? v : x)), scale })
    : updateOperation(op.id, { normal: op.normal.map((x, k) => (k === i ? v : x)) })
  const fromSection = () => {
    if (!topology) return
    const p = sectionPlane(clip.enabled ? clip : { ...clip, enabled: true }, topology.bbox)
    updateOperation(op.id, { point: p.point.map((v) => Number(v.toPrecision(6))), normal: p.normal, scale })
  }
  const preview = () => setClip({ enabled: true, axis: 'custom', point, normal: unit(op.normal) ?? [0, 0, 1], flip: false })
  return (
    <div>
      <Header title={op.name} subtitle={`Split · ${bodyName}`} icon={<Scissors size={15} />}
        actions={<button className="icon-btn hover:text-danger" title="Delete operation" onClick={() => removeOperation(op.id)}><Trash2 size={13} /></button>} />
      <div className="flex flex-col gap-3">
        {op.outdated && (
          <div className="flex items-start gap-2 p-2.5 rounded-md bg-warning-soft border border-warning/30 text-[12px]"><AlertTriangle size={14} className="text-warning shrink-0 mt-0.5" />
            <span><b>Outdated.</b> {st?.message || 'The body to split was not found in the current geometry.'}</span></div>
        )}
        {st && !op.outdated && <Row label="Status" value={<span className={OP_STATUS[st.status]?.tone}>{OP_STATUS[st.status]?.label ?? st.status}{st.pieces.length > 1 ? ` · bodies ${st.pieces.join(', ')}` : ''}</span>} />}
        <Field label="Name"><TextField value={op.name} onChange={(v) => updateOperation(op.id, { name: v })} /></Field>
        <Toggle checked={op.enabled} onChange={(v) => updateOperation(op.id, { enabled: v })} label="Enabled" />
        <Field label={`Point (${units})`}>
          <div className="grid grid-cols-3 gap-1">{[0, 1, 2].map((i) => <NumberField key={i} value={point[i]} onChange={(v) => setVec('point', i, v)} />)}</div>
        </Field>
        <Field label="Normal" hint="Direction of the positive side; it does not need to be unit length.">
          <div className="grid grid-cols-3 gap-1">{[0, 1, 2].map((i) => <NumberField key={i} value={op.normal[i]} onChange={(v) => setVec('normal', i, v)} />)}</div>
        </Field>
        <div className="grid grid-cols-2 gap-1.5">
          <button className="btn-secondary btn-sm" title="Take point and normal from the viewport's section plane" onClick={fromSection}><Scissors size={12} /> From section plane</button>
          <button className="btn-secondary btn-sm" title="Show this plane as the section plane" onClick={preview}><Eye size={12} /> Preview plane</button>
        </div>
        <Field label="Keep">
          <Segmented value={op.keep} onChange={(v) => updateOperation(op.id, { keep: v })} className="w-full"
            options={[{ value: 'both', label: 'Both sides' }, { value: 'negative', label: 'Behind', title: 'The side opposite the normal' }, { value: 'positive', label: 'In front', title: 'The side the normal points to' }]} />
        </Field>
        {!unit(op.normal) && <div className="text-[11.5px] text-danger">The normal must not be zero.</div>}
        <button className="btn-primary w-full" disabled={!pending || busy || !unit(op.normal)} onClick={() => void applyOperations()}>
          {busy ? 'Rebuilding geometry…' : pending ? 'Apply and rebuild geometry' : 'Up to date'}
        </button>
        <div className="text-[11.5px] text-fg-4">Operations are replayed in order after every import, re-heal and Replace. Controls on entities the cut changes are reported after the rebuild.</div>
      </div>
    </div>
  )
}

const UNIT_NAME: Record<string, string> = { mm: 'millimetres', cm: 'centimetres', m: 'metres', in: 'inches', ft: 'feet' }

/** "mm", "mm (file in m, converted)", "m (scaled ×0.001)" ... */
function unitsSummary(t: GeometryTopology): string {
  const scale = t.scale_applied ?? 1
  const parts: string[] = []
  if (t.source_units && t.source_units !== t.units && Math.abs(scale - 1) < 1e-12) parts.push(`file in ${t.source_units}, converted`)
  if (Math.abs(scale - 1) > 1e-12) parts.push(`scaled ×${fmtNum(scale, 6)}`)
  return parts.length ? `${t.units} (${parts.join(', ')})` : t.units
}

function ReplaceGeometryButton() {
  const upload = useWorkspace((s) => s.uploadGeometry)
  const ref = useRef<HTMLInputElement>(null)
  return (
    <>
      <input ref={ref} type="file" className="hidden" data-testid="replace-geometry-input" accept=".step,.stp,.iges,.igs,.brep,.brp,.stl,.obj" onChange={(e) => { const f = e.target.files?.[0]; if (f && confirm('Replace the geometry? Entity references in existing controls may change.')) void upload(f); e.target.value = '' }} />
      <button className="icon-btn" title="Replace geometry (upload a new file)" onClick={() => ref.current?.click()}><Upload size={13} /></button>
    </>
  )
}

function BodyPanel({ tag }: { tag: number }) {
  const topology = useWorkspace((s) => s.topology)!
  const b = topology.bodies.find((x) => x.tag === tag)!
  const focus = useWorkspace((s) => s.focus)
  const hidden = useWorkspace((s) => s.display.hiddenBodies.includes(tag))
  const toggleBodyHidden = useWorkspace((s) => s.toggleBodyHidden)
  const bodies = useWorkspace((s) => s.settings.bodies)
  const meshed = bodies.length === 0 || bodies.includes(tag)
  const setBodies = (on: boolean) => {
    const all = topology.bodies.map((x) => x.tag)
    const cur = bodies.length === 0 ? all : bodies
    const next = on ? [...new Set([...cur, tag])] : cur.filter((t) => t !== tag)
    useWorkspace.setState((s) => ({ settings: { ...s.settings, bodies: next.length === all.length ? [] : next }, settingsDirty: true, estimateStale: true }))
    void useWorkspace.getState().saveSettings()
  }
  const dims = [b.bbox[3] - b.bbox[0], b.bbox[4] - b.bbox[1], b.bbox[5] - b.bbox[2]]
  const name = useWorkspace((s) => displayBodyName(s, tag, b.name))
  const [renaming, setRenaming] = useState(false)
  const [draft, setDraft] = useState(name)
  const commit = () => { useWorkspace.getState().renameBody(tag, draft); setRenaming(false) }
  return (
    <div>
      <Header title={name} subtitle={name !== b.name ? `Body ${b.tag} · CAD name ${b.name}` : `Body ${b.tag}`} icon={<Hexagon size={15} />}
        actions={<span className="flex items-center gap-1">
          <button className="icon-btn" title="Rename body (F2)" onClick={() => { setDraft(name); setRenaming(true) }}><Pencil size={13} /></button>
          <button className="icon-btn" title="Zoom to body" onClick={() => focus(b.bbox)}><Crosshair size={13} /></button>
        </span>} />
      {renaming && <Field label="Body name" hint="Used in the outline and as the element set name in exports" className="mb-3"><TextField value={draft} onChange={setDraft} autoFocus onEnter={commit} onBlur={commit} /></Field>}
      <div className="grid grid-cols-2 gap-3 mb-3">
        <Stat label="Volume" value={fmtNum(b.volume, 4)} sub={`${topology.units}³`} />
        <Stat label="Area" value={fmtNum(b.area, 4)} sub={`${topology.units}²`} />
        <Stat label="Faces" value={b.face_tags.length} />
        <Stat label="Edges" value={b.edge_tags.length} />
      </div>
      <SolverName name={`BODY_${name}`} label={name} kind="*ELSET" />
      <Row label="Size" value={`${fmtNum(dims[0])} × ${fmtNum(dims[1])} × ${fmtNum(dims[2])}`} />
      <Row label="Centroid" value={b.centroid.map((v) => fmtNum(v)).join(', ')} />
      <MassProperties volume={b.volume} inertia={b.inertia} units={topology.units} />
      <InstanceRows tag={tag} />
      {!isLocal && <SweepRows tag={tag} />}
      {!isLocal && <BodyMeshMethod tag={tag} />}
      {!isLocal && <ShellBody tag={tag} />}
      <BodyDisplay tag={tag} />
      <div className="mt-3 flex flex-col gap-1">
        <Toggle checked={!hidden} onChange={() => toggleBodyHidden(tag)} label="Visible in viewport" />
        <Toggle checked={meshed} onChange={setBodies} label="Include in mesh" hint="Suppress bodies you do not want to mesh" />
      </div>
      <QuickActions dims={[3]} />
      <button className="btn-secondary btn-sm w-full mt-1.5" title="Split this body with a plane (the section plane when it is on)" onClick={() => useWorkspace.getState().addSplit(tag)}><Scissors size={12} /> Split body by plane</button>
    </div>
  )
}

/** Sweep class of a body (server, Wave B PR-B1): whether the sweep analyser finds a way to mesh it with swept
 * hexahedra, the faces involved, or the reason and the faces in the way. Nothing for reports made before PR-B1. */
function SweepRows({ tag }: { tag: number }) {
  const topology = useWorkspace((s) => s.topology)!
  const sweep = sweepOf(topology.bodies.find((x) => x.tag === tag))
  if (!sweep) return null
  const pick = (dim: 1 | 2, tags: number[]) => { const st = useWorkspace.getState(); st.setSelectionMode(dim === 2 ? 'face' : 'edge'); st.setSelected(tags.map((t) => ({ dim, tag: t }))) }
  const faces = (tags: number[], what: string, testId: string) => tags.length === 0 ? null
    : <button className="hover:text-accent underline decoration-dotted underline-offset-2" data-testid={testId} data-count={tags.length} title={`Select ${what}`} onClick={() => pick(2, tags)}>{fmtInt(tags.length)}</button>
  const sweepable = sweep.analysed && sweep.class !== 'none' && sweep.class !== 'blocks'
  const blocking = sweep.reason?.faces ?? []
  return (
    <div data-testid="body-sweep" data-class={sweep.class} data-analysed={sweep.analysed ? 'true' : 'false'} data-axis={sweep.axis_label ?? ''} data-reason={sweep.reason?.code ?? ''} className="mt-1">
      <Row label="Hex sweep" testId="body-sweep-line" value={<span title="What the sweep analyser finds in the geometry of this body. It is a geometric verdict: a swept mesh also needs a source face that meshes well with quadrilaterals.">{sweepLine(sweep)}</span>} />
      {sweepable && sweep.class !== 'revolve' && (
        <>
          <Row label="Source / target / side faces" value={<span className="flex items-center gap-1 justify-end">{faces(sweep.source_faces, 'the source faces', 'body-sweep-source') ?? '–'} / {faces(sweep.target_faces, 'the target faces', 'body-sweep-target') ?? '–'} / {faces(sweep.side_faces, 'the side faces', 'body-sweep-sides') ?? '–'}</span>} />
          {sweep.length != null && <Row label="Sweep length" value={`${fmtNum(sweep.length)} ${topology.units}`} />}
          {sweep.class === 'stacked' && <Row label="Cap levels" testId="body-sweep-levels" dataValue={sweep.cap_levels.length} value={sweep.cap_levels.length} />}
        </>
      )}
      {sweepable && sweep.class === 'revolve' && (
        <>
          <Row label="Turn" value={`${fmtNum(sweep.angle ?? 360)}°`} />
          <Row label="Turned faces" value={faces(sweep.side_faces, 'the turned faces', 'body-sweep-sides') ?? '–'} />
        </>
      )}
      {sweep.class === 'blocks' && <BlockRows tag={tag} />}
      {sweepable && sweep.linking_edges.length > 0 && <Row label={sweep.class === 'revolve' ? 'Circles about the axis' : 'Linking edges'} value={<button className="hover:text-accent underline decoration-dotted underline-offset-2" data-testid="body-sweep-linking" data-count={sweep.linking_edges.length} title="Select these edges" onClick={() => pick(1, sweep.linking_edges)}>{fmtInt(sweep.linking_edges.length)}</button>} />}
      <div className="text-[11.5px] text-fg-3 leading-snug mt-0.5" data-testid="body-sweep-why">{sweepWhy(sweep)}</div>
      {!sweepable && blocking.length > 0 && <button className="btn-secondary btn-sm mt-1.5" data-testid="body-sweep-blocking" data-count={sweep.reason?.count ?? blocking.length} title="Select the faces that stand in the way of a sweep" onClick={() => pick(2, blocking)}>Show {blocking.length === 1 ? 'the face' : `${fmtInt(blocking.length)} faces`} in the way</button>}
      {sweep.entities_listed === false && <div className="text-[11.5px] text-fg-4 leading-snug mt-0.5">The faces of this body could not be matched to the report, so they are not listed.</div>}
    </div>
  )
}

/** Repeated parts of an instanced import (server, large-assembly mode): how many distinct shapes the bodies have. */
function InstancingRow({ topology }: { topology: GeometryTopology }) {
  const inst = topology.instancing
  if (!inst?.enabled) return null
  const copies = inst.instanced_bodies - inst.repeated_prototypes
  return (
    <div data-testid="geometry-instancing" data-prototypes={inst.prototypes} data-bodies={inst.bodies}>
      <Row label="Distinct shapes" value={<span title={`${fmtInt(inst.repeated_prototypes)} shapes are used more than once (${fmtInt(copies)} bodies are copies). Each shape is read, checked and displayed once and placed where the file puts it; every copy is verified against the file.`}>{fmtInt(inst.prototypes)} for {fmtInt(inst.bodies)} bodies</span>} />
    </div>
  )
}

/** For a body that shares its shape with others (instanced import): the shape, how many bodies have it and which body
 * it is a copy of. Nothing for other bodies and for reports without instancing (plain import, in-browser engine). */
function InstanceRows({ tag }: { tag: number }) {
  const topology = useWorkspace((s) => s.topology)!
  const settings = useWorkspace((s) => s.settings)
  const info = useMemo(() => instanceOf(topology, tag), [topology, tag])
  if (!info) return null
  const { group, index, found } = info
  const isPrototype = group.prototype === tag
  const selectAll = () => { const st = useWorkspace.getState(); st.setSelectionMode('body'); st.setSelected(group.bodies.map((x) => ({ dim: 3, tag: x.tag }))) }
  const openPrototype = () => { const st = useWorkspace.getState(); st.setSelectionMode('body'); st.select({ dim: 3, tag: group.prototype }); st.inspect({ kind: 'body', tag: group.prototype }) }
  return (
    <div data-testid="body-instance" data-prototype={group.prototype} data-count={group.bodies.length}>
      <Row label="Repeated part" value={<button className="hover:text-accent underline decoration-dotted underline-offset-2" title="Select all bodies with this shape" onClick={selectAll}>{groupLabel(group)}</button>} />
      <Row label="This body" value={<span title={found}>{index + 1} of {group.bodies.length}</span>} />
      <Row label="Copy of" value={isPrototype
        ? <span title="The other bodies with this shape are placed copies of this one">this body (first of its shape)</span>
        : <button className="hover:text-accent underline decoration-dotted underline-offset-2" title={`Body ${group.prototype}: open it`} onClick={openPrototype}>{displayBodyName({ settings }, group.prototype, info.prototypeName)}</button>} />
      {!isLocal && <InstanceMesh tag={tag} group={group} />}
    </div>
  )
}

/** A body the analyser cut into sweepable blocks (server, Wave B PR-B4): the blocks and the cuts, a preview of them
 * in the viewport before any mesh, and "keep these cuts": the cuts go into settings.partitions (the Prep Recipe step
 * "partition"), so that hex jobs apply them instead of searching, also on changed geometry. */
function BlockRows({ tag }: { tag: number }) {
  const topology = useWorkspace((s) => s.topology)!
  const settings = useWorkspace((s) => s.settings)
  const shown = useWorkspace((s) => s.display.blockPreview === tag)
  const part = partitionOf(topology.bodies.find((x) => x.tag === tag))
  // the preview belongs to the open panel: it goes when the panel does
  useEffect(() => () => { if (useWorkspace.getState().display.blockPreview === tag) useWorkspace.getState().setDisplay({ blockPreview: null }) }, [tag])
  if (!part) return null
  const state = cutsState(settings, tag)
  const change = partitionVolumeChange(part)
  const pick = (tags: number[]) => { const st = useWorkspace.getState(); st.setSelectionMode('edge'); st.setSelected(tags.map((t) => ({ dim: 1, tag: t }))) }
  const edges = part.cuts.flatMap((c) => c.edges)
  const record = (on: boolean) => {
    useWorkspace.setState((s) => ({
      settings: { ...s.settings, partitions: withRecordedCuts(s.settings, tag, on ? part : null, (dim, t) => ({ dim, tag: t, fingerprint: fingerprintOf(topology, dim, t) })) },
      settingsDirty: true, estimateStale: true,
    }))
    void useWorkspace.getState().saveSettings()
  }
  return (
    <div data-testid="body-blocks" data-blocks={part.blocks.length} data-cuts={part.cuts.length} data-state={state} data-shown={shown ? 'true' : 'false'}>
      <div data-testid="body-blocks-line" data-value={blocksLine(part)} title="Each block is a prism or a stack of prisms. A hex job sweeps each and joins them on the cuts into one mesh.">
        {part.blocks.map((b, i) => (
          <Row key={i} label={<span className="flex items-center gap-1.5"><span className="inline-block size-2 rounded-sm" style={{ background: blockColor(i) }} />Block {i + 1}</span>} value={blockWord(b)} />
        ))}
      </div>
      <Row label="Cuts" value={<span className="flex items-center gap-1 justify-end">{fmtInt(part.cuts.length)}{edges.length > 0 && <> at <button className="hover:text-accent underline decoration-dotted underline-offset-2" data-testid="body-blocks-edges" data-count={edges.length} title="Select the inside-corner edges the cuts start from" onClick={() => pick(edges)}>{fmtInt(edges.length)} {edges.length === 1 ? 'edge' : 'edges'}</button></>}</span>} />
      <Row label="Volume kept" testId="body-blocks-volume" dataValue={Math.abs(change)} value={<span title={`The blocks add up to ${fmtNum(part.volume_after)} of the body's ${fmtNum(part.volume_before)} ${topology.units}³.`}>{Math.abs(change) < 1e-9 ? 'exact' : fmtPercent(change * 100)}</span>} />
      <div className="flex gap-1.5 mt-1.5">
        <button className="btn-secondary btn-sm flex-1" data-testid="body-blocks-preview" aria-pressed={shown} title="Draw the cut faces and the box of every block in the viewport" onClick={() => useWorkspace.getState().setDisplay({ blockPreview: shown ? null : tag })}><Eye size={12} /> {shown ? 'Hide blocks' : 'Show blocks'}</button>
        {state === 'recorded'
          ? <button className="btn-secondary btn-sm flex-1" data-testid="body-blocks-release" title="Remove the recorded cuts: hex jobs search for the cuts of this body again" onClick={() => record(false)}><Eraser size={12} /> Release cuts</button>
          : <button className="btn-secondary btn-sm flex-1" data-testid="body-blocks-apply" title="Record these cuts in the Prep Recipe: hex jobs apply them instead of searching, also on changed geometry" onClick={() => record(true)}><Scissors size={12} /> Keep these cuts</button>}
      </div>
      <div className="text-[11.5px] text-fg-4 leading-snug mt-1" data-testid="body-blocks-state">
        {state === 'recorded' ? 'These cuts are recorded in the Prep Recipe: hex jobs apply them.' : state === 'outdated' ? 'The recorded cuts no longer find their body: hex jobs search for cuts themselves. Keep these cuts to record them again.' : 'Hex jobs find these cuts by themselves. Keep them to record them in the Prep Recipe.'}
      </div>
    </div>
  )
}

/** The mesh method of one body (server, Wave B PR-B5): tetrahedra on this body of a hex job, or swept hexahedra on this
 * body of a tet job. Stored in settings.hex_methods and exported as a `hex_method` step of the Prep Recipe. */
function BodyMeshMethod({ tag }: { tag: number }) {
  const topology = useWorkspace((s) => s.topology)!
  const settings = useWorkspace((s) => s.settings)
  const gs = settings.global_settings
  if (gs.element_type !== 'tetrahedral' && gs.element_type !== 'hexahedral') return null
  const value = bodyMethodOf(settings, tag)
  const hexJob = gs.element_type === 'hexahedral'
  const set = (m: BodyMethod) => {
    useWorkspace.setState((s) => ({
      settings: { ...s.settings, hex_methods: withBodyMethod(s.settings, tag, m, m === 'default' ? null : { dim: 3, tag, fingerprint: fingerprintOf(topology, 3, tag) }) },
      settingsDirty: true, estimateStale: true,
    }))
    void useWorkspace.getState().saveSettings()
  }
  return (
    <Field label="Mesh method" hint={bodyMethodHint(value, gs)} className="mt-2">
      <div data-testid="body-mesh-method" data-value={value}>
        <Select value={value} onChange={set} options={[
          { value: 'default', label: hexJob ? 'As the mesh settings (swept hexahedra)' : 'As the mesh settings (tetrahedra)' },
          { value: 'auto', label: 'Swept hexahedra' },
          { value: 'tet', label: 'Tetrahedra' },
        ]} />
      </div>
    </Field>
  )
}

/** Instanced meshing of a body of a repeated part (server): whether it shares its mesh, and "make unique" / rejoin. */
function InstanceMesh({ tag, group }: { tag: number; group: InstanceGroup }) {
  const topology = useWorkspace((s) => s.topology)!
  const settings = useWorkspace((s) => s.settings)
  const sharing = meshSharing(settings, group, tag)
  const unique = isUnique(settings, tag)
  const off = instancingOf(settings).mode === 'off'
  const set = (on: boolean) => {
    useWorkspace.setState((s) => ({
      settings: { ...s.settings, instancing: withUnique(s.settings, tag, on ? { dim: 3, tag, fingerprint: fingerprintOf(topology, 3, tag) } : null) },
      settingsDirty: true, estimateStale: true,
    }))
    void useWorkspace.getState().saveSettings()
  }
  return (
    <div data-testid="body-instance-mesh" data-shared={sharing.shared} data-unique={unique}>
      <Row label="Mesh" value={<span title={sharing.hint}>{sharing.text}</span>} />
      {!off && <button className="btn-secondary btn-sm mt-1" data-testid="instance-make-unique" title={unique ? 'Mesh this body with the others of its shape again' : 'Mesh this body on its own: controls set on it then apply to it alone'} onClick={() => set(!unique)}>{unique ? 'Share the mesh again' : 'Make unique'}</button>}
    </div>
  )
}

/** Display colour and transparency of a body, plus isolate (viewport only; never sent to the mesher). */
function BodyDisplay({ tag }: { tag: number }) {
  const style = useWorkspace((s) => s.display.bodyStyles[tag])
  const { setBodyStyle, isolateBodies, showAllBodies } = useWorkspace.getState()
  const anyHidden = useWorkspace((s) => s.display.hiddenBodies.length > 0)
  const opacity = style?.opacity ?? 1
  return (
    <div className="mt-3 flex flex-col gap-2">
      <div className="field-label">Display</div>
      <div className="flex items-center gap-2">
        <input type="color" aria-label="Body colour" data-testid="body-colour" className="h-7 w-9 rounded border border-line-2 bg-bg-1 cursor-pointer" value={style?.color ?? '#9fb0c3'} onChange={(e) => setBodyStyle(tag, { color: e.target.value })} />
        <span className="text-[11.5px] text-fg-3 w-20">Transparency</span>
        <Slider className="flex-1" ariaLabel="Body transparency" testId="body-transparency" value={1 - opacity} onChange={(v) => setBodyStyle(tag, { opacity: 1 - v })} min={0} max={0.9} step={0.05} />
        <span className="mono text-[11px] text-fg-3 w-9 text-right" data-testid="body-transparency-value">{Math.round((1 - opacity) * 100)}%</span>
      </div>
      <div className="flex gap-1.5">
        <button className="btn-secondary btn-sm" title="Show only this body (I)" onClick={() => isolateBodies([tag])}>Isolate</button>
        <button className="btn-secondary btn-sm" disabled={!anyHidden} title="Show all bodies (Shift+A)" onClick={showAllBodies}>Show all</button>
        {style && <button className="btn-ghost btn-sm" title="Default colour, opaque" onClick={() => setBodyStyle(tag, { color: null, opacity: 1 })}>Reset look</button>}
      </div>
    </div>
  )
}

/** Density presets in kg/m³. */
const MATERIALS: { value: string; label: string; kgm3: number }[] = [
  { value: 'steel', label: 'Steel', kgm3: 7850 },
  { value: 'stainless', label: 'Stainless steel', kgm3: 8000 },
  { value: 'aluminium', label: 'Aluminium', kgm3: 2700 },
  { value: 'titanium', label: 'Titanium', kgm3: 4430 },
  { value: 'copper', label: 'Copper', kgm3: 8960 },
  { value: 'custom', label: 'Custom', kgm3: 7850 },
]

function readDensity(): { material: string; kgm3: number } {
  try {
    const raw = localStorage.getItem('mesh0.density')
    if (raw) return JSON.parse(raw)
  } catch { /* storage unavailable */ }
  return { material: 'steel', kgm3: 7850 }
}

/** Mass and inertia about the centroid, from the body's unit-density inertia and a density (a per-viewer preference). */
function MassProperties({ volume, inertia, units }: { volume: number; inertia?: number[]; units: string }) {
  const [d, setD] = useState(readDensity)
  const save = (next: { material: string; kgm3: number }) => {
    setD(next)
    try { localStorage.setItem('mesh0.density', JSON.stringify(next)) } catch { /* storage unavailable */ }
  }
  if (!(volume > 0)) return null
  // consistent sets: mm -> t/mm³, t, t·mm²; m -> kg/m³, kg, kg·m²
  const rho = units === 'mm' ? d.kgm3 * 1e-12 : d.kgm3
  const massUnit = units === 'mm' ? 't' : 'kg'
  const mass = volume * rho
  // drop floating-point noise (products of inertia of a symmetric part come back as ~1e-19)
  const big = inertia && inertia.length === 9 ? Math.max(...inertia.map(Math.abs)) : 0
  const I = inertia && inertia.length === 9 ? inertia.map((v) => (Math.abs(v) < big * 1e-9 ? 0 : v * rho)) : null
  return (
    <div className="mt-3" data-testid="mass-panel">
      <div className="section-title mb-1.5">Mass properties</div>
      <div className="grid grid-cols-2 gap-1.5 mb-1.5">
        <Select ariaLabel="Material" testId="mass-material" value={d.material} onChange={(m) => save({ material: m, kgm3: m === 'custom' ? d.kgm3 : MATERIALS.find((x) => x.value === m)!.kgm3 })} options={MATERIALS.map(({ value, label }) => ({ value, label }))} />
        <NumberField value={d.kgm3} onChange={(v) => save({ material: 'custom', kgm3: v })} unit="kg/m³" min={1} precision={5} />
      </div>
      <Row label="Mass" testId="mass-mass" dataValue={mass} value={`${fmtNum(mass, 5)} ${massUnit}${units === 'mm' ? ` (${fmtNum(mass * 1000, 5)} kg)` : ''}`} />
      {I && <Row label="Ixx · Iyy · Izz" testId="mass-inertia-diag" dataValue={JSON.stringify([I[0], I[4], I[8]])} value={[I[0], I[4], I[8]].map((v) => fmtNum(v, 4)).join('  ')} />}
      {I && <Row label="Ixy · Ixz · Iyz" testId="mass-inertia-offdiag" dataValue={JSON.stringify([I[1], I[2], I[5]])} value={[I[1], I[2], I[5]].map((v) => fmtNum(v, 4)).join('  ')} />}
      {I && <div className="text-[11px] text-fg-4 mt-1">Inertia about the centroid in {massUnit}·{units}², the deck&apos;s consistent unit set.</div>}
    </div>
  )
}

function EntityPanel() {
  const selected = useWorkspace((s) => s.selected)
  const topology = useWorkspace((s) => s.topology)
  const focus = useWorkspace((s) => s.focus)
  if (!topology || selected.length === 0) return <GeometryPanel />
  const last = selected[selected.length - 1]
  const byDim = [0, 1, 2, 3].map((d) => selected.filter((e) => e.dim === d).length)
  const summary = byDim.map((n, d) => (n ? `${n} ${n === 1 ? ENTITY_LABEL[d].toLowerCase() : ENTITY_PLURAL[d]}` : null)).filter(Boolean).join(', ')
  const face = last.dim === 2 ? topology.faces.find((f) => f.tag === last.tag) : null
  const edge = last.dim === 1 ? topology.edges.find((f) => f.tag === last.tag) : null
  const vert = last.dim === 0 ? topology.vertices.find((f) => f.tag === last.tag) : null
  const totalArea = selected.filter((e) => e.dim === 2).reduce((a, e) => a + (topology.faces.find((f) => f.tag === e.tag)?.area ?? 0), 0)
  const totalLen = selected.filter((e) => e.dim === 1).reduce((a, e) => a + (topology.edges.find((f) => f.tag === e.tag)?.length ?? 0), 0)
  return (
    <div>
      <Header title={selected.length > 1 ? 'Selection' : `${ENTITY_LABEL[last.dim]} ${last.tag}`} subtitle={summary} icon={<Tag size={15} />}
        actions={face ? <button className="icon-btn" title="Zoom to face" onClick={() => focus(face.bbox)}><Crosshair size={13} /></button> : null} />
      {face && (
        <>
          <Row label="Surface type" value={face.type} />
          <Row label="Area" value={`${fmtNum(face.area, 4)} ${topology.units}²`} />
          <Row label="Bounding edges" value={face.edge_tags.length} />
          <Row label="Body" value={face.body_tags.map((t) => displayBodyName(useWorkspace.getState(), t, topology.bodies.find((b) => b.tag === t)?.name ?? String(t))).join(', ') || '–'} />
        </>
      )}
      {edge && (
        <>
          <Row label="Curve type" value={edge.type} />
          <Row label="Length" value={`${fmtNum(edge.length, 4)} ${topology.units}`} />
          <Row label="Adjacent faces" value={edge.face_tags.join(', ')} />
        </>
      )}
      {vert && <Row label="Position" value={vert.xyz.map((v) => fmtNum(v)).join(', ')} />}
      {selected.length > 1 && (
        <>
          {totalArea > 0 && <Row label="Total area" value={`${fmtNum(totalArea, 4)} ${topology.units}²`} />}
          {totalLen > 0 && <Row label="Total length" value={`${fmtNum(totalLen, 4)} ${topology.units}`} />}
        </>
      )}
      {selected.length === 2 && <MeasurePanel a={selected[0]} b={selected[1]} units={topology.units} />}
      <SelectionTools hasFace={byDim[2] > 0} hasEdge={byDim[1] > 0} />
      <div className="mt-3 text-[11.5px] text-fg-4">Shift-click to extend the selection{selected.length === 1 ? ' (select two entities to measure between them)' : ''}. Create a control from it:</div>
      <QuickActions dims={[...new Set(selected.map((e) => e.dim))]} />
    </div>
  )
}

/** Expand / invert actions for the current selection (lib/selectionTools.ts). */
function SelectionTools({ hasFace, hasEdge }: { hasFace: boolean; hasEdge: boolean }) {
  const { expandSelection, invertSelection } = useWorkspace.getState()
  return (
    <div className="mt-3">
      <div className="text-[11.5px] text-fg-4 mb-1">Expand selection</div>
      <div className="flex flex-wrap gap-1.5">
        <button className="btn-secondary btn-sm" disabled={!hasFace} title="Add faces that meet the selected faces tangentially (within 1°), repeatedly" data-testid="select-tangent" onClick={() => expandSelection('tangent')}>Tangent chain</button>
        <button className="btn-secondary btn-sm" disabled={!hasFace} title="Add cylinders, cones, spheres or tori with the same radius" data-testid="select-same-radius" onClick={() => expandSelection('radius')}>Same radius</button>
        <button className="btn-secondary btn-sm" disabled={!hasFace && !hasEdge} title="Add faces with the same area or edges with the same length (within 0.5%)" data-testid="select-same-size" onClick={() => expandSelection('size')}>{hasFace ? 'Same area' : 'Same length'}</button>
        <button className="btn-secondary btn-sm" title="Select every visible entity of the current mode that is not selected" data-testid="select-invert" onClick={() => invertSelection()}>Invert</button>
      </div>
    </div>
  )
}

const ELEMENT_TYPES: { value: GlobalMeshSettings['element_type']; label: string; title: string }[] = [
  { value: 'tetrahedral', label: 'Tet', title: 'Tetrahedral (C3D4 / C3D10)' },
  { value: 'hexahedral', label: 'Hex', title: 'Hexahedral by subdivision (C3D20R quadratic / C3D8 linear by default)' },
  { value: 'surface_tri', label: 'Tri', title: 'Surface triangles (S3 / S6)' },
  { value: 'surface_quad', label: 'Quad', title: 'Surface quads (S4 / S8)' },
]

const HEX_TITLE_SERVER = 'Hexahedral: swept where a body can be swept (C3D20R quadratic / C3D8I linear by default), tetrahedra elsewhere'

// CalculiX hex formulations per element order (see engine/elements.ts HEX_FORMULATIONS)
const HEX_FORMULATION_OPTIONS: Record<1 | 2, { value: HexFormulation; label: string }[]> = {
  2: [
    { value: 'default', label: 'Reduced integration, C3D20R (recommended)' },
    { value: 'full', label: 'Full integration, C3D20' },
  ],
  1: [
    { value: 'default', label: 'Full integration, C3D8 (stiff in bending; prefer quadratic)' },
    { value: 'incompatible', label: 'Incompatible modes, C3D8I (8-11 % too flexible on subdivision hexes)' },
    { value: 'reduced', label: 'Reduced integration, C3D8R (hourglassing)' },
  ],
}

function GlobalPanel() {
  const gs = useWorkspace((s) => s.settings.global_settings)
  const [maxThreads, setMaxThreads] = useState(4)
  useEffect(() => { api.health().then((h) => setMaxThreads(h.max_threads)).catch(() => undefined) }, [])
  const topology = useWorkspace((s) => s.topology)
  const updateGlobal = useWorkspace((s) => s.updateGlobal)
  const instancingMode = useWorkspace((s) => instancingOf(s.settings).mode)
  const setInstancing = (on: boolean) => {
    useWorkspace.setState((s) => ({ settings: { ...s.settings, instancing: { ...instancingOf(s.settings), mode: on ? 'auto' : 'off' } }, settingsDirty: true, estimateStale: true }))
    void useWorkspace.getState().saveSettings()
  }
  const swept = isSwept(gs, isLocal)
  const shells = useWorkspace((s) => shellBodies(s.settings).length)
  const units = topology?.units ?? 'mm'
  const diag = topology?.diagonal ?? 100
  const autoMax = diag * Math.exp(Math.log(0.08) + gs.fineness * (Math.log(0.012) - Math.log(0.08)))
  const smallFeatureFraction = useWorkspace((s) => s.settings.healing.small_feature_fraction)
  const floorOn = gs.size_floor_from_defeature !== false
  const floorSize = smallFeatureFraction * diag
  const autoMin = effectiveSizes({ ...gs, size_mode: 'auto' }, diag, smallFeatureFraction).min
  // jobs with prism layers keep the set angle and minimum (worker/sizing.for_prism_layers): layer stacks fold on finer facets
  const prismLayers = useWorkspace((s) => s.settings.inflation_controls.some((c) => c.enabled && c.method === 'prism_layers' && (c.entities.length > 0 || !!c.named_selection)))
  const curvAuto = curvatureAuto(gs)
  const curvAngle = effectiveCurvatureAngle(gs)
  const presets: { label: string; title: string; p: Partial<GlobalMeshSettings> }[] = [
    { label: 'Mechanical', title: 'Ansys Mechanical-like: quadratic tets, growth 1.5, automatic curvature angle (36° at medium fineness)', p: { element_type: 'tetrahedral', element_order: 2, growth_rate: 1.5, curvature_normal_angle: 36, curvature_auto: true, capture_curvature: true } },
    { label: 'Nonlinear', title: 'Nonlinear / contact: quadratic tets, growth 1.5, fixed curvature angle 60°', p: { element_type: 'tetrahedral', element_order: 2, growth_rate: 1.5, curvature_normal_angle: 60, curvature_auto: false, capture_curvature: true } },
    { label: 'CFD-grade', title: 'Fine surface capture: linear tets, growth 1.2, automatic curvature angle (18° at medium fineness)', p: { element_type: 'tetrahedral', element_order: 1, growth_rate: 1.2, curvature_normal_angle: 18, curvature_auto: true, capture_curvature: true } },
  ]
  return (
    <div className="flex flex-col">
      <Header title="Global mesh settings" subtitle="Apply to every body unless a local control overrides them" icon={<Hexagon size={15} />} />
      <Collapsible title="Elements">
        <Field label="Physics preference" hint="Presets set element order, growth rate and curvature angle; everything stays editable">
          <div className="flex gap-1.5">{presets.map((pr) => <button key={pr.label} title={pr.title} data-testid={`preset-${pr.label.toLowerCase().replace(/[^a-z0-9]+/g, '-')}`} className="btn-secondary btn-sm flex-1" onClick={() => updateGlobal(pr.p)}>{pr.label}</button>)}</div>
        </Field>
        <Field label="Element shape"><Segmented value={gs.element_type} onChange={(v) => updateGlobal({ element_type: v })} options={isLocal ? ELEMENT_TYPES : ELEMENT_TYPES.map((t) => (t.value === 'hexahedral' ? { ...t, title: HEX_TITLE_SERVER } : t))} className="w-full" /></Field>
        <Field label="Element order" hint="Quadratic elements (C3D10 / C3D20) capture bending and stress gradients far better; linear tets are stiff.">
          <Segmented value={gs.element_order} onChange={(v) => updateGlobal({ element_order: v })} options={[{ value: 1, label: 'Linear' }, { value: 2, label: 'Quadratic' }]} className="w-full" />
        </Field>
        {gs.element_order === 2 && gs.element_type === 'hexahedral' && !swept && <Toggle checked={gs.serendipity} onChange={(v) => updateGlobal({ serendipity: v })} label="Serendipity (20-node hex)" hint="Off: 27-node Lagrange elements" />}
        {gs.element_type === 'hexahedral' && !swept && (
          <Field label="Hex formulation" hint={`Written to the .inp as ${solverType(gs.element_order === 2 ? 'C3D20' : 'C3D8', gs.hex_formulation ?? 'default')}. ${gs.element_order === 1 ? ' Linear subdivision hexes are poor in bending: quadratic (C3D20R) is recommended.' : ''} Wedges (C3D6 / C3D15) and tets have one formulation in CalculiX.`}>
            <Select value={HEX_FORMULATION_OPTIONS[gs.element_order].some((o) => o.value === gs.hex_formulation) ? gs.hex_formulation! : 'default'} onChange={(v) => updateGlobal({ hex_formulation: v })} options={HEX_FORMULATION_OPTIONS[gs.element_order]} />
          </Field>
        )}
        {swept && (
          <Field label="Hex formulation" hint={`Swept hexahedra are written to the .inp as ${sweptSolverType(gs.element_order, gs.hex_formulation)}. Bodies that cannot be swept get tetrahedra, which have one formulation in CalculiX.`}>
            <div data-testid="hex-formulation" data-value={sweptSolverType(gs.element_order, gs.hex_formulation)}>
              <Select value={SWEPT_FORMULATION_OPTIONS[gs.element_order].some((o) => o.value === gs.hex_formulation) ? gs.hex_formulation! : 'default'} onChange={(v) => updateGlobal({ hex_formulation: v })} options={SWEPT_FORMULATION_OPTIONS[gs.element_order]} />
            </div>
          </Field>
        )}
        {gs.element_type === 'hexahedral' && !swept && <div className="text-[11.5px] text-fg-4 bg-bg-1 border border-line-1 rounded-md p-2" data-testid="hex-note" data-method="subdivision">Hexahedra are created by subdividing a tetrahedral mesh (4 hexes per tet). Robust on any CAD, but element quality is lower than a swept/mapped hex mesh.{!isLocal && ' This is the legacy method: switch back to swept hexahedra under Advanced.'}</div>}
        {swept && <div className="text-[11.5px] text-fg-4 bg-bg-1 border border-line-1 rounded-md p-2" data-testid="hex-note" data-method="auto">Swept hexahedra: a body that is a prism (one end face carried straight to the other), a stack of prisms (a stepped shaft, a plate with pockets and bosses) or a solid of revolution gets a quad mesh on one section, swept along or around the body. A body that cannot be swept gets tetrahedra, and the mesh report says why, body by body. Refinement regions and inflation do not act on a swept body.</div>}
      </Collapsible>
      <Collapsible title="Sizing">
        <Field label="Size mode">
          <Segmented value={gs.size_mode} onChange={(v) => updateGlobal({ size_mode: v, max_size: v === 'manual' && !gs.max_size ? Number(autoMax.toPrecision(3)) : gs.max_size, min_size: v === 'manual' && !gs.min_size ? Number((autoMax / 20).toPrecision(3)) : gs.min_size })} options={[{ value: 'auto', label: 'Automatic' }, { value: 'manual', label: 'Manual' }]} className="w-full" />
        </Field>
        {gs.size_mode === 'auto' ? (
          <Field label={<span>Fineness <span className="text-fg-4 font-normal">· max {fmtNum(autoMax)} {units}, min {fmtNum(autoMin)} {units}</span></span>}>
            <Slider value={gs.fineness} onChange={(v) => updateGlobal({ fineness: v })} marks={['Coarse', 'Medium', 'Fine', 'Very fine']} />
          </Field>
        ) : (
          <div className="grid grid-cols-2 gap-2">
            <Field label="Max element size"><NumberField value={gs.max_size} onChange={(v) => updateGlobal({ max_size: v })} unit={units} min={1e-9} /></Field>
            <Field label="Min element size"><NumberField value={gs.min_size} onChange={(v) => updateGlobal({ min_size: v })} unit={units} min={1e-9} /></Field>
          </div>
        )}
        <Field label="Growth rate" hint="Ratio between adjacent element sizes when transitioning from fine to coarse regions (Ansys: 1.2 CFD, 1.5 nonlinear, 1.85 Mechanical fast transition)" inline><NumberField value={gs.growth_rate} onChange={(v) => updateGlobal({ growth_rate: v })} step={0.05} min={1.05} max={3} width="w-28" /></Field>
        <Toggle checked={gs.capture_curvature} onChange={(v) => updateGlobal({ capture_curvature: v })} label="Capture curvature" hint="Refine elements on curved faces so that each element spans at most the normal angle" />
        {gs.capture_curvature && (
          <Field label="Curvature normal angle" hint={`${Math.round(360 / curvAngle)} elements per full circle${curvAuto ? ` · Auto: ${gs.element_order === 1 ? 18 : 36}° for ${gs.element_order === 1 ? 'linear' : 'quadratic'} elements at medium fineness, finer with the fineness slider (the minimum size follows)${prismLayers && gs.element_type === 'tetrahedral' ? `. Not applied while prism inflation layers are active: those jobs use the set angle (${gs.curvature_normal_angle}°)` : ''}` : ''}`} inline>
            <div className="flex items-center gap-2">
              <label className="flex items-center gap-1 text-[11.5px] text-fg-3" title="Derive the angle from element order and fineness"><input type="checkbox" aria-label="Automatic curvature angle" checked={curvAuto} onChange={(e) => updateGlobal(e.target.checked ? { curvature_auto: true } : { curvature_auto: false, curvature_normal_angle: Number(curvAngle.toPrecision(3)) })} />Auto</label>
              {curvAuto ? <span className="w-28 text-right tabular-nums text-fg-2" aria-label="Curvature normal angle (automatic)">{Number(curvAngle.toPrecision(3))}°</span> : <NumberField value={gs.curvature_normal_angle} onChange={(v) => updateGlobal({ curvature_normal_angle: v })} unit="°" step={1} min={3} max={90} width="w-28" />}
            </div>
          </Field>
        )}
        <Toggle checked={gs.capture_proximity} onChange={(v) => updateGlobal({ capture_proximity: v })} label="Capture proximity" hint="Refine narrow gaps between faces of the same body: thin walls and slots" />
        {gs.capture_proximity && <Field label="Cells across gap" hint="Elements through thin walls and across slots (floored at the minimum size)" inline><NumberField value={gs.proximity_cells_across} onChange={(v) => updateGlobal({ proximity_cells_across: Math.round(v) })} step={1} min={1} max={10} width="w-28" /></Field>}
        <Toggle checked={gs.extend_size_from_boundary} onChange={(v) => updateGlobal({ extend_size_from_boundary: v })} label="Extend sizes from boundary" hint="Interior element size grows from the surface mesh size (recommended)" />
        <Toggle checked={floorOn} onChange={(v) => updateGlobal({ size_floor_from_defeature: v })} label="Floor sizes at the small-feature threshold" hint={`The minimum size is at least ${fmtNum(floorSize)} ${units} (${(smallFeatureFraction * 100).toFixed(2)}% of the diagonal, set under Geometry healing), so curvature and proximity refinement stop at features smaller than that. Local sizing controls can still go below it.`} />
        {floorOn && <div className="text-[11px] text-fg-4 -mt-0.5">Features under {fmtNum(floorSize)} {units} are not resolved by the mesh.</div>}
      </Collapsible>
      <Collapsible title="Algorithms & quality" defaultOpen={false}>
        <Field label="Surface algorithm"><Select value={gs.algorithm_2d} onChange={(v) => updateGlobal({ algorithm_2d: v })} options={[
          { value: 'frontal_delaunay', label: 'Frontal-Delaunay (recommended)' }, { value: 'delaunay', label: 'Delaunay' }, { value: 'meshadapt', label: 'MeshAdapt (robust)' }, { value: 'auto', label: 'Automatic' },
          { value: 'frontal_quads', label: 'Frontal-Delaunay for quads' }, { value: 'packing_parallelograms', label: 'Packing of parallelograms' }, { value: 'quasi_structured_quad', label: 'Quasi-structured quad' }]} /></Field>
        <Field label="Volume algorithm" hint="HXT is parallel and fastest for large meshes; Delaunay is the classic fallback; Frontal gives slightly better quality on small models"><Select value={gs.algorithm_3d} onChange={(v) => updateGlobal({ algorithm_3d: v })} options={[{ value: 'hxt', label: 'HXT (parallel Delaunay)' }, { value: 'delaunay', label: 'Delaunay' }, { value: 'frontal', label: 'Frontal (Netgen)' }]} /></Field>
        <Toggle checked={gs.optimize} onChange={(v) => updateGlobal({ optimize: v })} label="Optimize tetrahedra" />
        <Toggle checked={gs.optimize_netgen} onChange={(v) => updateGlobal({ optimize_netgen: v })} label="Netgen optimizer (slower, better)" />
        {gs.element_order === 2 && gs.element_type !== 'hexahedral' && <Field label="Curved element optimization"><Select value={gs.high_order_optimize} onChange={(v) => updateGlobal({ high_order_optimize: v })} options={[{ value: 'none', label: 'Straighten invalid elements (fast)' }, { value: 'optimization', label: 'Local optimization (bounded)' }, { value: 'fast_curving', label: 'Fast curving' }, { value: 'elastic_optimization', label: 'Elastic + optimization (slow)' }, { value: 'elastic', label: 'Elastic analogy' }]} /></Field>}
        <Field label="Smoothing steps" inline><NumberField value={gs.smoothing_steps} onChange={(v) => updateGlobal({ smoothing_steps: Math.round(v) })} step={1} min={0} max={20} width="w-28" /></Field>
        {!isLocal && topology?.instancing?.enabled && (
          <div data-testid="instancing-mode">
            <Toggle checked={instancingMode !== 'off'} onChange={setInstancing} label="Mesh repeated parts once"
              hint="Bodies with one shape are meshed once and the mesh is copied onto the others, each with its own nodes, elements and element set. A control set on one of them applies to all; use Make unique on a body to mesh it alone." />
          </div>
        )}
        {!isLocal && <Field label="Threads" hint={`CPU cores for the meshing job; billed per core-second. This server allows up to ${maxThreads}.`} inline><NumberField value={gs.threads} onChange={(v) => updateGlobal({ threads: Math.max(1, Math.min(maxThreads, Math.round(v))) })} step={1} min={1} max={maxThreads} width="w-28" /></Field>}
      </Collapsible>
      <MeshToSpec />
      {!isLocal && shells > 0 && (
        <Field label="Shell elements" hint="The element the deck names for the quadrilaterals of bodies meshed as shells. The triangles the quad mesher leaves are S6 (quadratic) or S3 (linear).">
          <div data-testid="shell-formulation" data-value={gs.shell_formulation ?? 'default'}>
            <Select value={gs.shell_formulation ?? 'default'} onChange={(v) => updateGlobal({ shell_formulation: v })} options={SHELL_FORMULATION_OPTIONS} />
          </div>
        </Field>
      )}
      {!isLocal && gs.element_type === 'hexahedral' && (
        <Collapsible title={<span data-testid="advanced-section">Advanced</span>} defaultOpen={false}>
          <Field label="Hex method" hint="Swept: every body that can be swept gets hexahedra built layer by layer from a quad mesh of one end face or section; the others get tetrahedra. Subdivision (legacy): every tetrahedron of a tet mesh is cut into four hexahedra, on any body, at lower element quality.">
            <div data-testid="hex-method" data-value={hexMethodOf(gs)}>
              <Select value={hexMethodOf(gs)} onChange={(v) => updateGlobal({ hex_method: v })} options={[{ value: 'auto', label: 'Swept (recommended)' }, { value: 'subdivision', label: 'Subdivision of a tet mesh (legacy)' }]} />
            </div>
          </Field>
        </Collapsible>
      )}
    </div>
  )
}

function HealingPanel() {
  const h = useWorkspace((s) => s.settings.healing)
  const updateHealing = useWorkspace((s) => s.updateHealing)
  const reprocess = useWorkspace((s) => s.reprocess)
  const topology = useWorkspace((s) => s.topology)
  const [draft, setDraft] = useState<HealingSettings>({ ...DEFAULT_HEALING, ...h })
  useEffect(() => setDraft({ ...DEFAULT_HEALING, ...h }), [h])
  const set = (p: Partial<HealingSettings>) => setDraft((d) => ({ ...d, ...p }))
  const applied: HealingSettings = { ...DEFAULT_HEALING, ...(topology?.healing_applied ?? h) }
  // body groups are compared with the settings, not the applied copy: a re-import re-attaches their references
  const strip = (x: HealingSettings) => JSON.stringify({ ...x, body_groups: undefined })
  const groupsKey = (x: HealingSettings) => JSON.stringify((x.body_groups ?? []).map((g) => [g.id, g.name, g.bodies.map((b) => b.tag)]))
  const changed = strip(draft) !== strip(applied) || groupsKey(draft) !== groupsKey({ ...DEFAULT_HEALING, ...h })
  const unitsChanged = draft.source_unit !== applied.source_unit || draft.target_unit !== applied.target_unit || draft.scale_factor !== applied.scale_factor
  const declared = topology?.source_units
  const isStep = !!topology && ['.step', '.stp'].includes(topology.format)
  const autoLabel = declared ? `From file (${UNIT_NAME[declared] ?? declared})` : isStep ? "From file (none declared: mm)" : "Auto (millimetres)"
  return (
    <div>
      <Header title="Healing, defeaturing & units" subtitle="Applied when the CAD file is imported (OpenCASCADE ShapeFix)" icon={<RefreshCw size={15} />} />
      <div className="section-title mb-1.5">Units</div>
      <Field label="File unit" hint="How the numbers in the file are read. Override it when a part was modelled at the wrong scale or the format has no unit (BREP, STL, OBJ)." inline>
        <Select value={draft.source_unit} onChange={(v) => set({ source_unit: v })} className="w-44"
          options={[{ value: 'auto' as const, label: autoLabel }, ...(['mm', 'cm', 'm', 'in', 'ft'] as LengthUnit[]).map((u) => ({ value: u, label: UNIT_NAME[u] }))]} />
      </Field>
      <Field label="Model unit" hint="Unit of the model, the mesh sizes and the solver deck (mm-N-MPa-tonne or m-N-Pa-kg)" inline className="mt-1">
        <Segmented size="sm" value={draft.target_unit} onChange={(v) => set({ target_unit: v })} options={[{ value: 'mm' as const, label: 'mm' }, { value: 'm' as const, label: 'm' }]} />
      </Field>
      <Field label="Extra scale" hint="Uniform scale factor applied on import, on top of the unit conversion" inline className="mt-1">
        <NumberField value={draft.scale_factor} onChange={(v) => set({ scale_factor: v > 0 ? v : 1 })} min={1e-9} precision={6} width="w-28" />
      </Field>
      {unitsChanged && <div className="mt-1.5 text-[11.5px] text-warning">Re-importing rescales the model. Sizes typed into existing controls are not converted.</div>}
      <div className="section-title mt-4 mb-1.5">Healing</div>

      <div className="flex flex-col gap-0.5">
        <Toggle checked={draft.enabled} onChange={(v) => set({ enabled: v })} label="Heal geometry on import" />
        <Toggle checked={draft.fix_degenerated} onChange={(v) => set({ fix_degenerated: v })} label="Fix degenerated edges/faces" disabled={!draft.enabled} />
        <Toggle checked={draft.fix_small_edges} onChange={(v) => set({ fix_small_edges: v })} label="Fix small edges" disabled={!draft.enabled} />
        <Toggle checked={draft.fix_small_faces} onChange={(v) => set({ fix_small_faces: v })} label="Fix small faces" disabled={!draft.enabled} />
        <Toggle checked={draft.sew_faces} onChange={(v) => set({ sew_faces: v })} label="Sew faces (surface-only input)" hint="Only applied when the file has no solids, e.g. IGES" disabled={!draft.enabled} />
        <Toggle checked={draft.make_solids} onChange={(v) => set({ make_solids: v })} label="Build solids from closed shells" disabled={!draft.enabled} />
        <Toggle checked={draft.remove_duplicates} onChange={(v) => set({ remove_duplicates: v })} label="Remove duplicate entities" />
        <Toggle checked={draft.conformal_assembly} onChange={(v) => set({ conformal_assembly: v })} label="Conformal assembly (share faces)" hint="Touching bodies get a shared face so the mesh is continuous across the interface" />
      </div>
      <div className="section-title mt-4 mb-1.5">Large assemblies</div>
      <Field label="Large-assembly mode" hint="Auto switches on above 250 bodies or 10,000 faces: light healing, a 60 s budget for interface checks and no conformal fragment of the whole model (each body is meshed on its own)" inline>
        <Select value={draft.large_assembly ?? 'auto'} onChange={(v) => set({ large_assembly: v })} className="w-44" testId="healing-large-assembly"
          options={[{ value: 'auto' as const, label: 'Auto' }, { value: 'on' as const, label: 'On' }, { value: 'off' as const, label: 'Off' }]} />
      </Field>
      {(draft.large_assembly ?? 'auto') !== 'off' && (
        <div className="flex flex-col gap-0.5 mt-1">
          <Toggle checked={!!draft.large_assembly_small_feature_fixes} onChange={(v) => set({ large_assembly_small_feature_fixes: v })} label="Keep the small-feature fixes" disabled={!draft.enabled} />
          <Toggle checked={!!draft.large_assembly_conformal} onChange={(v) => set({ large_assembly_conformal: v })} label="Keep the conformal fragment" hint="Slow on large assemblies; prefer share-topology groups for the bodies that must share nodes" disabled={!draft.conformal_assembly} />
          <Toggle checked={!!draft.large_assembly_full_interfaces} onChange={(v) => set({ large_assembly_full_interfaces: v })} label="Check every body pair for interfaces" hint="No time budget" />
        </div>
      )}
      <BodyGroupsEditor value={draft.body_groups ?? []} onChange={(g) => set({ body_groups: g })} disabled={!draft.conformal_assembly} />
      <Field label="Small feature threshold" hint="Edges shorter / faces smaller than this fraction of the bounding-box diagonal are flagged" inline className="mt-2">
        <NumberField value={draft.small_feature_fraction * 100} onChange={(v) => set({ small_feature_fraction: v / 100 })} unit="%" step={0.1} min={0.01} max={10} width="w-28" />
      </Field>
      <Field label="Gap tolerance" hint="Bodies closer than this that do not touch are reported as gaps" inline className="mt-1">
        <NumberField value={draft.gap_tolerance ?? 0.1} onChange={(v) => set({ gap_tolerance: v })} unit={topology?.units ?? 'mm'} step={0.01} min={0} width="w-28" />
      </Field>
      <Field label="Tolerance" inline className="mt-1"><NumberField value={draft.tolerance} onChange={(v) => set({ tolerance: v })} precision={2} width="w-28" /></Field>
      <button className="btn-primary w-full mt-4" data-testid="healing-reimport" disabled={!topology || !changed} onClick={() => { updateHealing(draft); void reprocess(draft) }}>
        <RefreshCw size={13} /> Re-import geometry
      </button>
      <div className="text-[11px] text-fg-4 mt-2">Re-importing re-numbers faces and edges; local controls referring to removed entities are reported before meshing.</div>
    </div>
  )
}

/** The name a body or selection gets in the CalculiX deck, with a warning when characters had to change. */
function SolverName({ name, label, kind }: { name: string; label: string; kind: string }) {
  if (!label.trim()) return null
  const written = safeName(name)
  const changed = renamed(name, written)
  return (
    <div className={changed ? 'text-[11.5px] text-warning flex items-start gap-1.5' : 'text-[11.5px] text-fg-4'}>
      {changed && <AlertTriangle size={12} className="mt-0.5 shrink-0" />}
      <span>
        {kind === 'set' ? 'Deck name' : `Deck ${kind}`} <span className="mono">{written}</span>
        {changed && ': CalculiX takes only letters, digits, _ and - (up to 70 characters, not starting with a digit), so the name was changed.'}
      </span>
    </div>
  )
}

/** Share topology per group: bodies of a group share faces (conformal); different groups are tied with *TIE. */
function BodyGroupsEditor({ value, onChange, disabled }: { value: BodyGroup[]; onChange: (g: BodyGroup[]) => void; disabled: boolean }) {
  const topology = useWorkspace((s) => s.topology)
  const selected = useWorkspace((s) => s.selected)
  const settings = useWorkspace((s) => s.settings)
  if (!topology || topology.bodies.length < 2) return null
  // bodies of the selection: selected bodies and the bodies of selected faces
  const picked = [...new Set(selected.flatMap((e) => (e.dim === 3 ? [e.tag] : e.dim === 2 ? topology.faces.find((f) => f.tag === e.tag)?.body_tags ?? [] : [])))].sort((a, b) => a - b)
  const refs = (tags: number[]): EntityRef[] => tags.map((t) => ({ dim: 3, tag: t, fingerprint: fingerprintOf(topology, 3, t) }))
  const scale = topology.scale_applied ?? 1
  const label = (t: number) => displayBodyName({ settings }, t, topology.bodies.find((b) => b.tag === t)?.name ?? `Body ${t}`)
  const update = (id: string, p: Partial<BodyGroup>) => onChange(value.map((g) => (g.id === id ? { ...g, ...p } : g)))
  const add = () => onChange([...value, { id: uid('grp'), name: `Group ${value.length + 1}`, bodies: refs(picked), scale, outdated: false, unresolved: [] }])
  const grouped = new Set(value.flatMap((g) => g.bodies.map((b) => b.tag)))
  const rest = topology.bodies.filter((b) => !grouped.has(b.tag)).length
  return (
    <div className={disabled ? 'mt-3 opacity-50 pointer-events-none' : 'mt-3'}>
      <div className="section-title mb-1 flex items-center gap-1.5"><Boxes size={12} /> Share topology</div>
      <div className="text-[11.5px] text-fg-4 mb-1.5">
        {value.length
          ? `Bodies in one group share faces. Touching bodies of different groups are meshed separately and tied with *TIE in the deck.${rest ? ` The ${rest} other bod${rest === 1 ? 'y shares' : 'ies share'} topology with each other.` : ''}`
          : 'All bodies share topology. Make groups to mesh parts separately and tie them with *TIE instead.'}
      </div>
      <div className="flex flex-col gap-1.5">
        {value.map((g) => (
          <div key={g.id} className="rounded-md border border-line-1 bg-bg-1 p-2 flex flex-col gap-1">
            <div className="flex items-center gap-1.5">
              <TextField value={g.name} onChange={(v) => update(g.id, { name: v })} />
              <button className="icon-btn hover:text-danger" title="Remove group" onClick={() => onChange(value.filter((x) => x.id !== g.id))}><Trash2 size={12} /></button>
            </div>
            <div className="text-[11.5px] text-fg-3 truncate" title={g.bodies.map((b) => label(b.tag)).join(', ')}>
              {g.bodies.length ? g.bodies.map((b) => label(b.tag)).join(', ') : <span className="text-fg-4">no bodies</span>}
            </div>
            {!!g.unresolved?.length && <div className="text-[11.5px] text-warning">{g.unresolved.length} bod{g.unresolved.length === 1 ? 'y was' : 'ies were'} not found after the last re-import.</div>}
            <button className="text-accent hover:underline text-[11px] self-start disabled:text-fg-4 disabled:no-underline" disabled={!picked.length}
              onClick={() => update(g.id, { bodies: refs(picked), unresolved: [], outdated: false, scale })}>
              {picked.length ? `Use the ${picked.length} selected bod${picked.length === 1 ? 'y' : 'ies'}` : 'Select bodies or faces to set the group'}
            </button>
          </div>
        ))}
        <button className="btn-ghost btn-sm w-full justify-center border border-line-1" onClick={add}><Plus size={12} /> {picked.length ? `New group from ${picked.length} selected bod${picked.length === 1 ? 'y' : 'ies'}` : 'New group'}</button>
      </div>
    </div>
  )
}

function SizingPanel({ c }: { c: SizingControl }) {
  const update = useWorkspace((s) => s.updateSizing)
  const remove = useWorkspace((s) => s.removeControl)
  const units = useWorkspace((s) => s.topology?.units ?? 'mm')
  const dim = { body: 3, face: 2, edge: 1, vertex: 0 }[c.kind]
  const gs = useWorkspace((s) => s.settings.global_settings)
  const diag = useWorkspace((s) => s.topology?.diagonal ?? 100)
  const hmax = effectiveSizes(gs, diag).max
  const autoInfl = Math.max(c.element_size, (hmax - c.element_size) / (c.growth_rate - 1))
  return (
    <div>
      <Header title={c.name} subtitle={`${c.kind[0].toUpperCase()}${c.kind.slice(1)} sizing`} icon={<Ruler size={15} />}
        actions={<button className="icon-btn hover:text-danger" title="Delete control" onClick={() => remove('sizing', c.id)}><Trash2 size={13} /></button>} />
      <div className="flex flex-col gap-3">
        <Field label="Name"><TextField value={c.name} onChange={(v) => update(c.id, { name: v })} /></Field>
        <OutdatedBanner kind="sizing" id={c.id} unresolved={c.unresolved} />
        <ScopeSource value={c.named_selection ?? null} dim={dim} onChange={(id) => update(c.id, { named_selection: id })} />
        {c.named_selection
          ? <ScopedSummary entities={c.entities} />
          : <EntityList entities={c.entities} onChange={(e) => update(c.id, { entities: e })} accept={[dim]} hint={`Select ${ENTITY_PLURAL[dim]} in the viewport, then click Add.`} />}
        <Field label="Element size" inline><NumberField value={c.element_size} onChange={(v) => update(c.id, { element_size: v })} unit={units} min={1e-9} width="w-32" /></Field>
        <Field label="Growth rate" inline><NumberField value={c.growth_rate} onChange={(v) => update(c.id, { growth_rate: v })} step={0.05} min={1.05} max={3} width="w-32" /></Field>
        <Field label="Influence distance" hint="Distance over which the local size blends back to the global size. Auto derives it from the growth rate." inline>
          <NumberField value={c.influence_distance} onChange={(v) => update(c.id, { influence_distance: v > 0 ? v : null })} onClear={() => update(c.id, { influence_distance: null })} unit={units} placeholder={`auto ${fmtNum(autoInfl)}`} width="w-32" />
        </Field>
        {c.kind === 'edge' && <Field label="Number of divisions" hint="Overrides the size with a fixed number of elements along each edge" inline><NumberField value={c.num_divisions} onChange={(v) => update(c.id, { num_divisions: v > 0 ? Math.round(v) : null })} onClear={() => update(c.id, { num_divisions: null })} step={1} min={0} placeholder="by size" width="w-32" /></Field>}
        <Toggle checked={c.enabled} onChange={(v) => update(c.id, { enabled: v })} label="Enabled" />
      </div>
    </div>
  )
}

/** Where a control's entities come from: picked in the viewport, or a named selection (resolved when a job is sent). */
function ScopeSource({ value, dim, onChange }: { value: string | null; dim: number; onChange: (id: string | null) => void }) {
  const sets = useWorkspace((s) => s.settings.named_selections)
  const options = [{ value: '', label: 'Picked entities' }, ...sets.map((n) => {
    const k = n.entities.filter((e) => e.dim === dim).length
    return { value: n.id, label: `Named selection: ${n.name} (${k} ${k === 1 ? ENTITY_LABEL[dim].toLowerCase() : ENTITY_PLURAL[dim]})` }
  })]
  if (!sets.length && !value) return null
  return (
    <Field label="Scope from" hint="A named selection keeps this control in step with later edits to the set">
      <Select ariaLabel="Scope from" testId="scope-from" value={value ?? ''} onChange={(v) => onChange(v || null)} options={options} />
    </Field>
  )
}

function ScopedSummary({ entities }: { entities: EntityRef[] }) {
  const topology = useWorkspace((s) => s.topology)
  const focus = useWorkspace((s) => s.focus)
  const setSelected = useWorkspace((s) => s.setSelected)
  const t = topology ? selectionTotals(topology, entities) : null
  return (
    <div className="text-[11.5px] text-fg-3 bg-bg-1 border border-line-1 rounded-md p-2 flex items-center justify-between gap-2">
      <span>{entities.length} {entities.length === 1 ? 'entity' : 'entities'} from the set{t && t.area > 0 ? ` · ${fmtNum(t.area, 4)} ${topology!.units}²` : ''}{t && t.length > 0 ? ` · ${fmtNum(t.length, 4)} ${topology!.units}` : ''}</span>
      <button className="btn-ghost btn-sm" disabled={!entities.length} onClick={() => { setSelected(entities); const b = entities.find((e) => e.dim === 3); if (b && topology) focus(topology.bodies.find((x) => x.tag === b.tag)?.bbox ?? null) }}>Show</button>
    </div>
  )
}

function InflationPanel({ c }: { c: InflationControl }) {
  const update = useWorkspace((s) => s.updateInflation)
  const remove = useWorkspace((s) => s.removeControl)
  const units = useWorkspace((s) => s.topology?.units ?? 'mm')
  const total = c.first_layer_thickness * Array.from({ length: c.num_layers }, (_, i) => c.growth_rate ** i).reduce((a, b) => a + b, 0)
  return (
    <div>
      <Header title={c.name} subtitle="Inflation / boundary layers" icon={<Layers size={15} />}
        actions={<button className="icon-btn hover:text-danger" onClick={() => remove('inflation', c.id)}><Trash2 size={13} /></button>} />
      <div className="flex flex-col gap-3">
        <Field label="Name"><TextField value={c.name} onChange={(v) => update(c.id, { name: v })} /></Field>
        <Field label="Scope"><Segmented value={c.scope} onChange={(v) => update(c.id, { scope: v, entities: [] })} options={[{ value: 'faces', label: 'Selected faces' }, { value: 'body', label: 'Whole body' }]} className="w-full" /></Field>
        <OutdatedBanner kind="inflation" id={c.id} unresolved={c.unresolved} />
        <ScopeSource value={c.named_selection ?? null} dim={c.scope === 'body' ? 3 : 2} onChange={(id) => update(c.id, { named_selection: id })} />
        {c.named_selection
          ? <ScopedSummary entities={c.entities} />
          : <EntityList entities={c.entities} onChange={(e) => update(c.id, { entities: e })} accept={c.scope === 'body' ? [3] : [2]} hint={c.scope === 'body' ? 'Select a body: prism layers are grown on all of its faces.' : 'Select faces; layers on a subset of faces are tetrahedral.'} />}
        <Field label="Method">
          <Select value={c.method} onChange={(v) => update(c.id, { method: v })} options={[{ value: 'prism_layers', label: 'Extruded layers (prisms on whole bodies)' }, { value: 'graded_refinement', label: 'Graded near-wall refinement' }]} />
        </Field>
        <div className="grid grid-cols-2 gap-2">
          <Field label="First layer thickness"><NumberField value={c.first_layer_thickness} onChange={(v) => update(c.id, { first_layer_thickness: v })} unit={units} min={1e-9} /></Field>
          <Field label="Layers"><NumberField value={c.num_layers} onChange={(v) => update(c.id, { num_layers: Math.round(v) })} step={1} min={1} max={40} /></Field>
          <Field label="Growth rate"><NumberField value={c.growth_rate} onChange={(v) => update(c.id, { growth_rate: v })} step={0.05} min={1} max={3} /></Field>
          <Field label="Total thickness"><div className="input flex items-center mono text-fg-2">{fmtNum(total)} {units}</div></Field>
        </div>
        <Toggle checked={c.enabled} onChange={(v) => update(c.id, { enabled: v })} label="Enabled" />
        <div className="text-[11px] text-fg-4">Prism layers are only compatible with tetrahedral meshes. CalculiX reads C3D6 / C3D15 wedge elements directly.</div>
      </div>
    </div>
  )
}

function RegionPanel({ c }: { c: RefinementRegion }) {
  const update = useWorkspace((s) => s.updateRegion)
  const remove = useWorkspace((s) => s.removeControl)
  const units = useWorkspace((s) => s.topology?.units ?? 'mm')
  const topology = useWorkspace((s) => s.topology)
  const selected = useWorkspace((s) => s.selected)
  const placeAtSelection = () => {
    if (!topology) return
    const boxes = selected.map((e) => (e.dim === 3 ? topology.bodies.find((b) => b.tag === e.tag)?.bbox : e.dim === 2 ? topology.faces.find((f) => f.tag === e.tag)?.bbox : e.dim === 0 ? (() => { const v = topology.vertices.find((x) => x.tag === e.tag); return v ? [...v.xyz, ...v.xyz] : null })() : null)).filter(Boolean) as number[][]
    if (!boxes.length) return
    const bb = boxes.reduce((a, b) => [Math.min(a[0], b[0]), Math.min(a[1], b[1]), Math.min(a[2], b[2]), Math.max(a[3], b[3]), Math.max(a[4], b[4]), Math.max(a[5], b[5])])
    const center = [(bb[0] + bb[3]) / 2, (bb[1] + bb[4]) / 2, (bb[2] + bb[5]) / 2]
    const r = Math.max(Math.hypot(bb[3] - bb[0], bb[4] - bb[1], bb[5] - bb[2]) / 2, topology.diagonal * 0.02)
    update(c.id, { center, radius: Number(r.toPrecision(3)), size: [bb[3] - bb[0] || r, bb[4] - bb[1] || r, bb[5] - bb[2] || r].map((v) => Number((v * 1.2).toPrecision(3))) })
  }
  return (
    <div>
      <Header title={c.name} subtitle="Region of influence" icon={<Crosshair size={15} />} actions={<button className="icon-btn hover:text-danger" onClick={() => remove('region', c.id)}><Trash2 size={13} /></button>} />
      <div className="flex flex-col gap-3">
        <Field label="Name"><TextField value={c.name} onChange={(v) => update(c.id, { name: v })} /></Field>
        <Field label="Shape"><Segmented value={c.shape} onChange={(v) => update(c.id, { shape: v })} options={[{ value: 'sphere', label: 'Sphere' }, { value: 'box', label: 'Box' }]} className="w-full" /></Field>
        <Field label={<span className="flex items-center justify-between w-full">Center <button className="text-accent hover:underline text-[11px]" disabled={!selected.length} onClick={placeAtSelection}>place at selection</button></span>}>
          <div className="grid grid-cols-3 gap-1.5">
            {[0, 1, 2].map((i) => <NumberField key={i} value={c.center[i]} onChange={(v) => { const n = [...c.center]; n[i] = v; update(c.id, { center: n }) }} unit={'xyz'[i]} />)}
          </div>
        </Field>
        {c.shape === 'sphere' ? (
          <Field label="Radius" inline><NumberField value={c.radius} onChange={(v) => update(c.id, { radius: v })} unit={units} min={1e-9} width="w-32" /></Field>
        ) : (
          <Field label="Size (x, y, z)"><div className="grid grid-cols-3 gap-1.5">{[0, 1, 2].map((i) => <NumberField key={i} value={c.size[i]} onChange={(v) => { const n = [...c.size]; n[i] = v; update(c.id, { size: n }) }} min={1e-9} />)}</div></Field>
        )}
        <Field label="Element size inside" inline><NumberField value={c.element_size} onChange={(v) => update(c.id, { element_size: v })} unit={units} min={1e-9} width="w-32" /></Field>
        <Field label="Transition thickness" inline><NumberField value={c.transition_thickness} onChange={(v) => update(c.id, { transition_thickness: v > 0 ? v : null })} onClear={() => update(c.id, { transition_thickness: null })} unit={units} placeholder="auto" width="w-32" /></Field>
        <Toggle checked={c.enabled} onChange={(v) => update(c.id, { enabled: v })} label="Enabled" />
      </div>
    </div>
  )
}

function SelectionPanel({ c }: { c: NamedSelection }) {
  const update = useWorkspace((s) => s.updateNamedSelection)
  const remove = useWorkspace((s) => s.removeControl)
  const dims = [...new Set(c.entities.map((e) => e.dim))]
  return (
    <div>
      <Header title={c.name} subtitle="Named selection · exported as node/element sets and surfaces" icon={<Tag size={15} />} actions={<button className="icon-btn hover:text-danger" onClick={() => remove('selection', c.id)}><Trash2 size={13} /></button>} />
      <div className="flex flex-col gap-3">
        <Field label="Name" hint="Becomes the *NSET / *ELSET / *SURFACE name in the CalculiX deck"><TextField value={c.name} onChange={(v) => update(c.id, { name: v })} /></Field>
        <SolverName name={c.name} label={c.name} kind="set" />
        <OutdatedBanner kind="selection" id={c.id} unresolved={c.unresolved} />
        <EntityList entities={c.entities} onChange={(e) => update(c.id, { entities: e })} accept={[0, 1, 2, 3]} hint="Select faces (loads, supports, contact), edges, vertices or bodies." />
        <SetTotals entities={c.entities} />
        <UsedBy id={c.id} />
        <div className="text-[11.5px] text-fg-3 bg-bg-1 border border-line-1 rounded-md p-2 flex flex-col gap-0.5">
          <div className="font-medium text-fg-2">Will export</div>
          {dims.includes(2) && <div>• <span className="mono">*NSET</span> of face nodes and <span className="mono">*SURFACE, TYPE=ELEMENT</span> with element faces (S1…S6)</div>}
          {dims.includes(3) && <div>• <span className="mono">*ELSET</span> with the body's elements</div>}
          {(dims.includes(1) || dims.includes(0)) && <div>• <span className="mono">*NSET</span> with the nodes on the edges / vertices</div>}
          {!dims.length && <div className="text-fg-4">nothing yet, add entities</div>}
        </div>
      </div>
    </div>
  )
}

function SetTotals({ entities }: { entities: EntityRef[] }) {
  const topology = useWorkspace((s) => s.topology)
  if (!topology || !entities.length) return null
  const t = selectionTotals(topology, entities)
  const u = topology.units
  return (
    <div>
      {t.faces > 0 && <Row label={`Total area (${t.faces} ${t.faces === 1 ? 'face' : 'faces'})`} value={`${fmtNum(t.area, 4)} ${u}²`} />}
      {t.edges > 0 && <Row label={`Total length (${t.edges} ${t.edges === 1 ? 'edge' : 'edges'})`} value={`${fmtNum(t.length, 4)} ${u}`} />}
      {t.bodies > 0 && <Row label={`Total volume (${t.bodies} ${t.bodies === 1 ? 'body' : 'bodies'})`} value={`${fmtNum(t.volume, 4)} ${u}³`} />}
      {t.vertices > 0 && <Row label="Vertices" value={t.vertices} />}
    </div>
  )
}

/** Controls scoped by this named selection. */
function UsedBy({ id }: { id: string }) {
  const sizing = useWorkspace((s) => s.settings.sizing_controls)
  const inflation = useWorkspace((s) => s.settings.inflation_controls)
  const inspect = useWorkspace((s) => s.inspect)
  const users = [...sizing.filter((c) => c.named_selection === id).map((c) => ({ kind: 'sizing' as const, c })), ...inflation.filter((c) => c.named_selection === id).map((c) => ({ kind: 'inflation' as const, c }))]
  if (!users.length) return null
  return (
    <div className="text-[11.5px] text-fg-3">
      Scopes {users.map((u, i) => <span key={u.c.id}>{i ? ', ' : ''}<button className="text-accent hover:underline" onClick={() => inspect({ kind: u.kind, id: u.c.id })}>{u.c.name}</button></span>)}: edits to this set apply to {users.length === 1 ? 'it' : 'them'}.
    </div>
  )
}

function ExportButton({ projectId, meshId, fmt, label }: { projectId: string; meshId: string; fmt: string; label: string }) {
  const [busy, setBusy] = useState(false)
  const toast = useWorkspace((s) => s.toast)
  const save = async () => {
    setBusy(true)
    try { await api.download(projectId, meshId, fmt) } catch (e) { toast({ kind: 'error', title: `Export ${fmt} failed`, detail: (e as Error).message }) } finally { setBusy(false) }
  }
  return (
    <button className={`btn-secondary btn-sm justify-start ${fmt === 'inp' ? 'col-span-2 border-accent/40' : ''}`} onClick={save} disabled={busy} data-export={fmt}>
      {busy ? <Loader2 size={12} className="spin" /> : <Download size={12} />} {label}
    </button>
  )
}

function MeshPanel({ id }: { id: string }) {
  const m = useWorkspace((s) => s.meshes.find((x) => x.id === id))
  const projectId = useWorkspace((s) => s.projectId)
  const activeMeshId = useWorkspace((s) => s.activeMeshId)
  const { openMesh, deleteMesh, renameMesh, setDock, setDisplay, generateMesh } = useWorkspace.getState()
  const display = useWorkspace((s) => s.display)
  const currentHash = useWorkspace((s) => s.project?.geometry?.hash)
  const settings = useWorkspace((s) => s.settings)
  const busy = useWorkspace(isBusy)
  const [name, setName] = useState(m?.name ?? '')
  useEffect(() => setName(m?.name ?? ''), [m?.name])
  const stale = useMemo(() => (m ? meshStaleness(m, currentHash, settings) : null), [m, currentHash, settings])
  if (!m || !projectId) return <GlobalPanel />
  const gs = m.settings.global_settings
  const sicn = m.quality.find((q) => q.name === 'element_quality') ?? m.quality.find((q) => q.name === 'sicn')
  const instancing = meshInstancingLine(m, fmtInt)
  const hexLine = isLocal ? null : meshHexLine(m, fmtInt)
  const containment = isLocal ? null : containmentLine(m, fmtInt)
  const repairLine = isLocal ? null : meshRepairLine(m, fmtInt)
  const connectionsLine = isLocal ? null : meshConnectionsLine(m, fmtInt)
  const shellLine = isLocal ? null : meshShellLine(m, (v) => fmtNum(v))
  return (
    <div>
      <Header title={m.name} subtitle={isLocal ? `${timeAgo(m.created_at)} · ${fmtDuration(m.wall_seconds)} on this device` : `${timeAgo(m.created_at)} · ${fmtDuration(m.wall_seconds)} on ${m.cpu_cores} cores · ${fmtCredits(m.cost_credits)}`} icon={<Hexagon size={15} />}
        actions={<button className="icon-btn hover:text-danger" title="Delete mesh" onClick={() => { if (confirm(`Delete mesh "${m.name}"?`)) void deleteMesh(m.id) }}><Trash2 size={13} /></button>} />
      <div className="flex flex-col gap-3">
        {activeMeshId !== m.id && <button className="btn-primary w-full" onClick={() => openMesh(m.id)}>Show in viewport</button>}
        {stale?.outOfDate && (
          <div className="flex flex-col gap-1.5 p-2 rounded-md bg-warning-soft border border-warning/30 text-[12px]" data-testid="mesh-out-of-date">
            <div className="flex items-center gap-2 font-medium"><AlertTriangle size={13} className="text-warning shrink-0" />Out of date</div>
            <ul className="flex flex-col gap-0.5 pl-5 list-disc text-fg-2">{stale.reasons.map((r) => <li key={r}>{r}</li>)}</ul>
            <button className="btn-secondary btn-sm self-start" disabled={busy} title="Generate a new mesh with the current geometry and settings" onClick={() => void generateMesh()}><RefreshCw size={12} /> Regenerate</button>
          </div>
        )}
        <WrapPanelNote meshId={m.id} />
        <Field label="Name"><TextField value={name} onChange={setName} onEnter={() => name.trim() && renameMesh(m.id, name.trim())} onBlur={() => name.trim() && name.trim() !== m.name && renameMesh(m.id, name.trim())} /></Field>
        <div className="grid grid-cols-2 gap-3">
          <Stat label="Elements" value={fmtInt(m.num_elements)} sub={Object.entries(m.element_counts).map(([k, v]) => `${k} ${fmtInt(v)}`).join(' · ')} />
          <Stat label="Nodes" value={fmtInt(m.num_nodes)} sub={gs.element_order === 2 ? 'quadratic' : 'linear'} />
          <Stat label="Min element quality" value={sicn ? fmtNum(sicn.min, 3) : '–'} sub={sicn ? `${fmtInt(sicn.below_threshold)} below ${sicn.threshold}` : ''} />
          {m.gates && <Stat label="Quality gates" value={<Badge tone={VERDICT_TONE[m.gates.verdict]}>{VERDICT_LABEL[m.gates.verdict]}</Badge>} sub={m.gates.verdict === 'pass' ? (m.gates.warned_elements ? `${fmtInt(m.gates.warned_elements)} warn, below threshold` : 'spec 4.3 checks') : `${fmtInt(m.gates.failed_elements)} fail · ${fmtInt(m.gates.warned_elements)} warn`} />}
          {!!m.dof && <Stat label="Degrees of freedom" value={fmtInt(m.dof)} sub={m.shell ? '6 per node' : '3 per node'} />}
          {shellLine && <div data-testid="mesh-shell" data-bodies={m.shell?.bodies.length} data-quad-fraction={m.shell?.quad_fraction} data-thickness={m.shell?.bodies[0]?.thickness ?? ''} data-mass-delta={m.shell?.bodies[0]?.mass_delta_percent ?? ''} title={`Shell elements on the mid-surface of the walls. The deck has one *SHELL SECTION per wall thickness and names the material ${m.shell?.material}: define it in the solver setup. The wall and the mass of each body are under Statistics, per body.`}><Stat label="Shell mesh" value={shellLine.value} sub={shellLine.sub} /></div>}
          {hexLine && <div data-testid="mesh-hex" data-swept={m.hex?.swept_bodies} data-tets={m.hex?.tet_bodies} data-fraction={m.hex?.hex_fraction} title="Bodies that can be swept got swept hexahedra; the others got tetrahedra. The method, the source mesh and the scaled Jacobian of each body are under Statistics, per body."><Stat label="Hex meshing" value={hexLine.value} sub={hexLine.sub} /></div>}
          {repairLine && <div data-testid="mesh-repair" data-status={m.repair?.status} title="Elements at or below the repair target before and after the repair loop. The operators, the largest node move and the volume change are in the quality report."><Stat label="Mesh repair" value={repairLine.value} sub={repairLine.sub} /></div>}
          {instancing && <div data-testid="mesh-instancing" data-meshed={m.instancing?.meshed_bodies} data-copied={m.instancing?.copied_bodies} title="Bodies with one shape were meshed once; the others carry that mesh moved to their place, with their own nodes, elements and element set."><Stat label="Instanced meshing" value={instancing.value} sub={instancing.sub} /></div>}
          {containment && <div data-testid="mesh-containment" data-attempts={m.containment?.attempts} data-path={m.containment?.path} data-unmeshed={m.containment?.unmeshed_bodies ?? 0} title={[...unmeshedLines(m, fmtInt), ...remeshedLines(m)].join('\n') || 'The meshing engine crashed on an earlier attempt; this mesh comes from the automatic retry named here.'}><Stat label={m.containment?.unmeshed_bodies ? 'Not meshed' : (m.containment?.attempts ?? 1) > 1 ? 'Meshing attempts' : 'Second try'} value={containment.value} sub={containment.sub} /></div>}
          {isLocal ? <Stat label="Runtime" value={fmtDuration(m.wall_seconds)} sub={`meshing ${fmtDuration(m.mesh_seconds ?? 0)} · free`} /> : <Stat label="Cost" value={fmtCredits(m.cost_credits)} sub={m.metered_credits != null && m.cost_credits > m.metered_credits ? `min. applied · metered ${fmtCredits(m.metered_credits)}` : `${m.wall_seconds.toFixed(1)} s × ${m.cpu_cores} cores`} />}
        </div>
        {connectionsLine && (
          <div className="p-2 rounded-md border border-line-1 bg-bg-1 text-[12px]" data-testid="mesh-connections" data-bolts={m.connections?.summary.bolts} data-left-out={m.connections?.summary.bodies_left_out}
            data-contact-pairs={m.connections?.summary.contact_pairs} data-preload-total={m.connections?.summary.preload_total}
            title="Idealised fasteners are pre-tensioned beam bolts between the faces they bear on; their bodies are not in this mesh. The deck names every bolt, its preload and the bodies it replaces.">
            <div className="font-medium mb-0.5">Connections</div>
            <div className="text-fg-2">{connectionsLine}</div>
          </div>
        )}
        {m.warnings.length > 0 && <div className="flex flex-col gap-1">{m.warnings.map((w, i) => <div key={i} className="text-[11.5px] text-warning flex gap-1.5"><AlertTriangle size={12} className="shrink-0 mt-0.5" />{w}</div>)}</div>}
        <div>
          <div className="section-title mb-1.5">Display</div>
          <Field label="Color by quality">
            <Select value={display.qualityMetric ?? ''} onChange={(v) => setDisplay({ qualityMetric: v || null })} options={[{ value: '', label: 'Plain shading' }, ...(m.gates ? [{ value: 'gate', label: GATE_METRIC.label }] : []), ...m.quality.map((q) => ({ value: q.name, label: q.label }))]} />
          </Field>
          <Toggle checked={display.showMeshEdges} onChange={(v) => setDisplay({ showMeshEdges: v })} label="Element edges" />
          {!isLocal && m.shell && <div data-testid="mesh-shell-thickness" data-on={display.showShellThickness !== false}><Toggle checked={display.showShellThickness !== false} onChange={(v) => setDisplay({ showShellThickness: v })} label="Shell thickness" hint="Draw both sides of every wall at half its thickness from the mid-surface" /></div>}
          <Toggle checked={display.showWorst} onChange={(v) => setDisplay({ showWorst: v })} label="Mark 25 worst elements" />
          <button className="btn-secondary btn-sm w-full mt-1" onClick={() => setDock(true, 'quality')}>Open quality report</button>
        </div>
        <div>
          <div className="section-title mb-1.5">Export</div>
          <div className="grid grid-cols-2 gap-1.5">
            {[['inp', 'CalculiX / Abaqus .inp'], ['msh', 'gmsh .msh 4.1'], ['vtk', 'VTK legacy'], ['unv', 'Ideas UNV'], ['bdf', 'Nastran BDF']].filter(([fmt]) => m.exports.includes(fmt)).map(([fmt, label]) => (
              <ExportButton key={fmt} projectId={projectId} meshId={m.id} fmt={fmt} label={label} />
            ))}
          </div>
          <div className="text-[11px] text-fg-4 mt-1.5">The .inp carries node/element sets per body and named selection plus element-face surfaces, ready for *BOUNDARY, *CLOAD and *DSLOAD cards.</div>
        </div>
        <div>
          <div className="section-title mb-1.5">Settings snapshot</div>
          <div className="flex flex-wrap gap-1">
            {m.shell ? <span className="chip">Shell</span> : <span className="chip capitalize">{gs.element_type.replace('_', ' ')}</span>}
            <span className="chip">{gs.element_order === 2 ? 'Quadratic' : 'Linear'}</span>
            <span className="chip">{gs.size_mode === 'auto' ? `Fineness ${Math.round(gs.fineness * 100)}%` : `max ${fmtNum(gs.max_size ?? 0)}`}</span>
            {m.wrap ? <span className="chip">Wrap and mesh</span> : m.shell ? <span className="chip">{m.shell.rules.method === 'quasi_structured' ? 'Quasi-structured quads' : 'Mapped + frontal quads'}</span> : <span className="chip">{gs.algorithm_3d.toUpperCase()}</span>}
            {gs.capture_curvature && <span className="chip">Curvature {Number(effectiveCurvatureAngle(gs).toPrecision(3))}°{curvatureAuto(gs) ? ' (auto)' : ''}</span>}
            {gs.capture_proximity && <span className="chip">Proximity {gs.proximity_cells_across} across</span>}
            {m.settings.sizing_controls.length > 0 && <span className="chip">{m.settings.sizing_controls.length} sizing</span>}
            {m.settings.inflation_controls.length > 0 && <span className="chip">{m.settings.inflation_controls.length} inflation</span>}
            {m.settings.named_selections.length > 0 && <span className="chip">{m.settings.named_selections.length} selections</span>}
          </div>
        </div>
      </div>
    </div>
  )
}
