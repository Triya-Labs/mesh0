// The repair report of a server mesh job and the "Mesh to spec" contract (Wave C PR-C2). Server only: both
// components render nothing when the backend is local.
import clsx from 'clsx'
import { Eye, Wrench } from 'lucide-react'
import { isLocal } from '../../lib/api'
import { fmtInt, fmtNum } from '../../lib/format'
import { absorbedLine, causeRows, contractOf, GATE_MAX_EDGE_RATIO, GATE_MIN_SICN, operatorLines, repairStatus, volumeChangePercent, withContract } from '../../lib/repair'
import type { MeshSummary, RepairContract } from '../../lib/types'
import { useWorkspace } from '../../store/workspace'
import { Badge, Collapsible, Field, NumberField, Toggle } from '../ui'

/** What the repair stage did to the active mesh: counts before and after, one line per operator, the largest node
 * move, the volume change, and the CAD faces it absorbed. The button draws the repaired regions in the viewport. */
export function RepairReportCard({ m }: { m: MeshSummary }) {
  const shown = useWorkspace((s) => !!s.display.showRepair)
  const r = m.repair
  if (isLocal || !r || !r.before || r.status === 'off' || r.status === 'no_tetrahedra') return null
  const status = repairStatus(r)
  const after = r.after ?? r.before
  const volume = volumeChangePercent(r)
  const lines = operatorLines(r)
  const absorbed = absorbedLine(r)
  const regions = r.regions?.length ?? 0
  const { setDisplay, focus } = useWorkspace.getState()
  const show = () => {
    if (!shown && r.regions?.length) {
      const boxes = r.regions.map((g) => g.bbox ?? [g.center[0] - g.radius, g.center[1] - g.radius, g.center[2] - g.radius, g.center[0] + g.radius, g.center[1] + g.radius, g.center[2] + g.radius])
      const pad = Math.max(1e-3, (m.bbox[3] - m.bbox[0]) * 0.02)
      focus([Math.min(...boxes.map((b) => b[0])) - pad, Math.min(...boxes.map((b) => b[1])) - pad, Math.min(...boxes.map((b) => b[2])) - pad,
        Math.max(...boxes.map((b) => b[3])) + pad, Math.max(...boxes.map((b) => b[4])) + pad, Math.max(...boxes.map((b) => b[5])) + pad])
    }
    setDisplay({ showRepair: !shown, ...(shown ? {} : { mode: 'mesh' as const }) })
  }
  return (
    <div className="rounded-md border border-line-1 bg-bg-1 p-2 flex flex-col gap-1.5" data-testid="repair-report" data-status={r.status}
      data-before={r.before.failing} data-after={after.failing} data-regions={regions} data-absorbed={r.absorbed?.faces.length ?? 0}>
      <div className="flex items-center justify-between gap-2">
        <span className="text-[11.5px] font-medium flex items-center gap-1"><Wrench size={11} /> Mesh repair</span>
        <Badge tone={status.tone}>{status.label}</Badge>
      </div>
      <div className="grid grid-cols-2 gap-x-2 text-[11px]">
        <span className="text-fg-3">At or below SICN {fmtNum(r.contract.min_sicn ?? GATE_MIN_SICN, 3)}</span>
        <span className="mono text-right" data-testid="repair-counts">{fmtInt(r.before.failing)} → {fmtInt(after.failing)}</span>
        <span className="text-fg-3">Elements</span>
        <span className="mono text-right">{fmtInt(r.before.tetrahedra)} → {fmtInt(after.tetrahedra)}</span>
        <span className="text-fg-3">Largest node move</span>
        <span className="mono text-right" data-testid="repair-move">{fmtNum(r.largest_node_move, 3)}</span>
        {volume != null && <><span className="text-fg-3">Volume change</span><span className="mono text-right" data-testid="repair-volume">{volume === 0 ? '0' : volume.toExponential(1)} %</span></>}
        {r.curved_only != null && r.curved_only > 0 && <><span className="text-fg-3">Failing only when curved</span><span className="mono text-right text-warning">{fmtInt(r.curved_only)}</span></>}
      </div>
      {causeRows(r.before).length > 0 && <div className="text-[10.5px] text-fg-4" data-testid="repair-causes">Before: {causeRows(r.before).map(([k, n]) => `${k} ${fmtInt(n)}`).join(' · ')}</div>}
      {after.failing > 0 && causeRows(after).length > 0 && <div className="text-[10.5px] text-warning">Left: {causeRows(after).map(([k, n]) => `${k} ${fmtInt(n)}`).join(' · ')}</div>}
      {lines.length > 0 && (
        <div className="flex flex-col border-t border-line-1/60 pt-1" data-testid="repair-operators">
          {lines.map((o) => (
            <div key={o.key} className={clsx('flex items-center justify-between gap-2 text-[11px] py-[1px]', o.kept ? 'text-fg-2' : 'text-fg-4')} title={o.note || undefined} data-operator={o.key} data-kept={o.kept}>
              <span className="truncate">{o.label}{o.steps ? ` (${fmtInt(o.steps)})` : ''}</span>
              <span className="mono shrink-0">{o.kept ? `${fmtInt(o.before)} → ${fmtInt(o.after)}` : 'not kept'}</span>
            </div>
          ))}
        </div>
      )}
      {absorbed && <div className="text-[10.5px] text-fg-3" data-testid="repair-absorbed" title="Every element on these faces was collapsed into the neighbouring faces, like faces removed by defeaturing. Named selections that pointed at them are listed in the warnings.">Absorbed: {absorbed}</div>}
      {regions > 0 && <button className="btn-secondary btn-sm" data-testid="repair-show" aria-pressed={shown} onClick={show} title="Draw a box around every place where elements were rewritten"><Eye size={12} /> {shown ? 'Hide repaired region' : `Show repaired region${regions > 1 ? 's' : ''}`}</button>}
      <div className="text-[10.5px] text-fg-4 leading-snug" data-testid="repair-message">{r.message}</div>
    </div>
  )
}

/** "Mesh to spec": the contract of the repair loop in the global mesh settings. */
export function MeshToSpec() {
  const gs = useWorkspace((s) => s.settings.global_settings)
  const updateGlobal = useWorkspace((s) => s.updateGlobal)
  if (isLocal) return null
  const on = (gs.repair ?? 'auto') !== 'off'
  const c = contractOf(gs)
  const set = (patch: RepairContract) => {
    updateGlobal({ repair_contract: withContract(gs.repair_contract, patch) })
  }
  return (
    <Collapsible title={<span data-testid="mesh-to-spec">Mesh to spec</span>} defaultOpen={false}>
      <div data-testid="repair-mode" data-value={on ? 'auto' : 'off'}>
        <Toggle checked={on} onChange={(v) => updateGlobal({ repair: v ? 'auto' : 'off' })} label="Repair failing elements"
          hint="After meshing, elements at or below the target are repaired where they stand: short boundary edges are collapsed, flat elements removed, slivers inside a body re-meshed. A step is kept only if it improves the mesh, and the report says what was done." />
      </div>
      {on && <>
        <Field label="Target minimum SICN" hint={`Elements at or below this are repaired. ${GATE_MIN_SICN} is the quality gate's fail line; a higher target also works on elements the gate only warns about.`} inline>
          <div data-testid="repair-min-sicn"><NumberField value={c.min_sicn} onChange={(v) => set({ min_sicn: v })} step={0.01} min={GATE_MIN_SICN} max={0.9} width="w-28" /></div>
        </Field>
        <Field label="Maximum edge ratio" hint={`Optional. Elements whose longest edge is more than this many times the shortest are repaired too (at most ${GATE_MAX_EDGE_RATIO}). Empty: not a target.`} inline>
          <div data-testid="repair-edge-ratio"><NumberField value={c.max_edge_ratio} onChange={(v) => set({ max_edge_ratio: v })} onClear={() => set({ max_edge_ratio: null })} step={1} min={1.5} max={GATE_MAX_EDGE_RATIO} placeholder="none" width="w-28" /></div>
        </Field>
        <Field label="Element cap" hint="Optional. The repair never grows the mesh beyond this many elements. Empty: the part cap of the job." inline>
          <div data-testid="repair-cap"><NumberField value={c.max_elements} onChange={(v) => set({ max_elements: Math.round(v) })} onClear={() => set({ max_elements: null })} step={1000} min={1} precision={0} placeholder="none" width="w-28" /></div>
        </Field>
        <Field label="Allowed deviation" hint="How far a boundary node may move off the CAD, in percent of the local element size (and never more than 0.5 % of the body's diagonal). 0 keeps the surface where it is: no edge is collapsed." inline>
          <div data-testid="repair-deviation"><NumberField value={c.max_move_size_fraction * 100} onChange={(v) => set({ max_move_size_fraction: v / 100 })} unit="%" step={5} min={0} max={100} precision={1} width="w-28" /></div>
        </Field>
        <div data-testid="repair-remesh" data-value={c.local_remesh ? 'on' : 'off'}>
          <Toggle checked={c.local_remesh} onChange={(v) => set({ local_remesh: v })} label="Allow one new mesh with a finer local size"
            hint="The last step, when elements are still left: the job is meshed once more with a finer size around them, and that mesh is kept only if fewer are left. Off: the mesh away from the repaired places stays exactly the mesh without repair." />
        </div>
      </>}
    </Collapsible>
  )
}
