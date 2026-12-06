/** Virtual topology 2.0 in the workspace (server backend only): the suggestion card in the geometry panel and the
 * inspector of a "suppress strip faces" / "suppress short edges" operation. The work itself is done by the OCP
 * kernel on the server (services/mesher/mesh0_mesher/worker/virtual_topology.py). */
import { AlertTriangle, Merge, Trash2 } from 'lucide-react'
import { isLocal } from '../../lib/api'
import { fmtNum } from '../../lib/format'
import type { VirtualTopologyOperation } from '../../lib/types'
import { describeSuggestion, geometryOperations, isVirtualTopologyOp, limitNow, roundLimitUp } from '../../lib/virtualTopology'
import { operationsPending, useWorkspace } from '../../store/workspace'
import { Field, NumberField, Row, TextField, Toggle } from '../ui'

const STATUS: Record<string, { label: string; tone: string }> = {
  applied: { label: 'Applied', tone: 'text-success' },
  partly_applied: { label: 'Partly applied', tone: 'text-warning' },
  not_found: { label: 'Nothing under the limit', tone: 'text-fg-3' },
  failed: { label: 'Failed', tone: 'text-danger' },
  disabled: { label: 'Disabled', tone: 'text-fg-4' },
}

const small = (v: number) => fmtNum(v, 3)

/** Geometry panel: strip faces and short edges the import found under the automatic limit, with one button that
 * adds both operations and rebuilds the geometry. Nothing is rendered when there is nothing to suggest. */
export function VirtualTopologySuggestion() {
  const topology = useWorkspace((s) => s.topology)
  const busy = useWorkspace((s) => s.project?.geometry?.status === 'processing')
  const hasOps = useWorkspace((s) => geometryOperations(s.settings).some((o) => isVirtualTopologyOp(o) && o.enabled))
  const sug = topology?.suggested.virtual_topology
  if (isLocal || !topology || !sug) return null
  const what = describeSuggestion(sug, topology.units, small)
  if (!what) return null
  return (
    <div className="mt-3 p-2.5 rounded-md bg-warning-soft border border-warning/30 text-[12px]" data-testid="vt-suggestion">
      <div className="flex items-start gap-2">
        <AlertTriangle size={14} className="text-warning shrink-0 mt-0.5" />
        <span><b>{what}</b> under {small(roundLimitUp(sug.limit))} {topology.units} (1/10,000 of the part size). Features this small usually give near-degenerate elements that fail the quality check.</span>
      </div>
      <button className="btn-secondary btn-sm mt-2 w-full" data-testid="vt-suppress" disabled={busy} onClick={() => void useWorkspace.getState().suppressSmallFeatures()}>
        <Merge size={12} /> {busy ? 'Rebuilding geometry…' : hasOps ? 'Raise the limit and rebuild geometry' : 'Suppress them and rebuild geometry'}
      </button>
      <div className="mt-1.5 text-[11.5px] text-fg-4">No surface is changed: each strip is taken out of the topology and its neighbours meet at one edge. The report states the largest deviation and the volume before and after.</div>
    </div>
  )
}

/** Inspector of one virtual-topology operation: limit, status with the kernel's numbers, apply. */
export function VirtualTopologyPanel({ op }: { op: VirtualTopologyOperation }) {
  const topology = useWorkspace((s) => s.topology)
  const pending = useWorkspace(operationsPending)
  const busy = useWorkspace((s) => s.project?.geometry?.status === 'processing')
  const { updateOperation, removeOperation, applyOperations } = useWorkspace.getState()
  const st = topology?.operations?.find((o) => o.id === op.id)
  const report = topology?.virtual_topology
  const units = topology?.units ?? 'mm'
  const scale = topology?.scale_applied ?? 1
  const strips = op.kind === 'merge_faces'
  const limit = limitNow(op, scale)
  const setLimit = (v: number) => { if (v > 0) updateOperation(op.id, strips ? { max_width: v, scale } : { max_length: v, scale }) }
  const skipped = (report?.skipped ?? []).filter((c) => c.kind === (strips ? 'strip_face' : 'short_edge'))
  const autoLimit = topology ? roundLimitUp(1e-4 * topology.diagonal) : null
  return (
    <div data-testid="vt-panel">
      <div className="flex items-start gap-2 pb-3 border-b border-line-1 mb-3">
        <span className="mt-0.5 text-accent"><Merge size={15} /></span>
        <div className="flex-1 min-w-0">
          <div className="text-[13.5px] font-semibold truncate">{op.name}</div>
          <div className="text-[11.5px] text-fg-3 truncate">{strips ? 'Virtual topology · strip faces' : 'Virtual topology · short edges'}</div>
        </div>
        <button className="icon-btn hover:text-danger" title="Delete operation" onClick={() => removeOperation(op.id)}><Trash2 size={13} /></button>
      </div>
      <div className="flex flex-col gap-3">
        {st && !pending && <Row label="Status" value={<span className={STATUS[st.status]?.tone} data-testid="vt-status">{STATUS[st.status]?.label ?? st.status}</span>} />}
        {st && !pending && st.message && <div className={`text-[12px] ${st.status === 'failed' ? 'text-danger' : 'text-fg-2'}`}>{st.message}</div>}
        {st && !pending && report?.applied && (st.numbers?.collapsed ?? 0) > 0 && (
          <div>
            <Row label="Largest deviation" value={`${small(report.max_deviation)} ${units}`} />
            <Row label="Volume" value={`${fmtNum(report.volume_before, 6)} → ${fmtNum(report.volume_after, 6)} ${units}³ (${report.volume_delta_percent >= 0 ? '+' : ''}${report.volume_delta_percent.toFixed(4)} %)`} />
            <Row label="Faces / edges" value={`${report.counts_before.faces} → ${report.counts_after.faces} / ${report.counts_before.edges} → ${report.counts_after.edges}`} />
            <Row label="Engine" value={report.engine === 'ocp' ? 'OCP kernel' : report.engine} />
          </div>
        )}
        {!pending && skipped.length > 0 && (
          <div className="p-2.5 rounded-md bg-warning-soft border border-warning/30 text-[12px]">
            <b>{skipped.length} left as {skipped.length === 1 ? 'it is' : 'they are'}.</b>
            <ul className="mt-1 list-disc pl-4">{skipped.slice(0, 5).map((c, i) => <li key={i}>at ({c.centroid.map((v) => fmtNum(v, 4)).join(', ')}): {c.reason}</li>)}</ul>
            {skipped.length > 5 && <div className="mt-1 text-fg-4">and {skipped.length - 5} more (see the log)</div>}
          </div>
        )}
        <Field label="Name"><TextField value={op.name} onChange={(v) => updateOperation(op.id, { name: v })} /></Field>
        <Toggle checked={op.enabled} onChange={(v) => updateOperation(op.id, { enabled: v })} label="Enabled" />
        <Field label={strips ? `Suppress strip faces narrower than (${units})` : `Suppress edges shorter than (${units})`}
          hint={autoLimit ? `Automatic limit for this part: ${small(autoLimit)} ${units} (1/10,000 of its diagonal). A larger limit removes larger features; check the report and the mesh after raising it.` : undefined}>
          <NumberField value={limit} onChange={setLimit} min={0} precision={6} />
        </Field>
        <button className="btn-primary w-full" data-testid="vt-apply" disabled={!pending || busy || !(limit > 0)} onClick={() => void applyOperations()}>
          {busy ? 'Rebuilding geometry…' : pending ? 'Apply and rebuild geometry' : 'Up to date'}
        </button>
        <div className="text-[11.5px] text-fg-4">
          {strips
            ? 'Each strip face is taken out of the topology; the faces beside it then meet at one edge. No surface is moved or re-fitted, so the mesh leaves the CAD by at most the strip width, at that edge only.'
            : 'Each short edge is taken out of the topology; its two end points become one vertex.'}
          {' '}Runs after healing and before the splits, on every import, re-heal and Replace.
        </div>
      </div>
    </div>
  )
}
