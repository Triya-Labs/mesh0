import { AlertTriangle, ArrowRight, CheckCircle2 } from 'lucide-react'
import { ENTITY_LABEL } from '../../lib/format'
import type { MappingItem } from '../../lib/types'
import { useWorkspace, type InspectorTarget } from '../../store/workspace'
import { Badge, Dialog } from '../ui'

const OWNER_LABEL: Record<MappingItem['owner_kind'], string> = {
  sizing: 'Sizing', inflation: 'Inflation', selection: 'Named selection', virtual: 'Virtual topology', bodies: 'Bodies to mesh', body_name: 'Body name', operation: 'Split', body_group: 'Body group', defeature: 'Defeature step', instancing: 'Instanced meshing', hex_method: 'Mesh method of a body', partition: 'Cut into blocks', body_method: 'Shell or solid of a body', fastener: 'Idealised fastener', interface: 'Interface between bodies',
}

function target(i: MappingItem): InspectorTarget | null {
  if (i.owner_kind === 'sizing') return { kind: 'sizing', id: i.owner_id }
  if (i.owner_kind === 'inflation') return { kind: 'inflation', id: i.owner_id }
  if (i.owner_kind === 'selection') return { kind: 'selection', id: i.owner_id }
  if (i.owner_kind === 'operation') return { kind: 'operation', id: i.owner_id }
  if (i.owner_kind === 'body_group') return { kind: 'healing' }
  if (i.owner_kind === 'defeature') return { kind: 'defeature' }
  return null
}

/** Shown after Replace geometry or a re-heal: how every control reference was re-attached to the new geometry. */
export function MappingDialog() {
  const report = useWorkspace((s) => s.mappingReport)
  const close = () => useWorkspace.getState().showMapping(null)
  if (!report) return null
  const c = report.counts
  const lost = report.items.filter((i) => i.status === 'unmatched' || i.status === 'ambiguous')
  const moved = report.items.filter((i) => i.status === 'remapped')
  // entities a defeature step removed: reported by name, kept by their control as unresolved
  const removed = report.items.filter((i) => i.status === 'removed')
  const total = c.kept + c.remapped + c.unmatched + c.ambiguous + (c.removed ?? 0)
  const open = (i: MappingItem) => {
    const t = target(i)
    if (t) useWorkspace.getState().inspect(t)
    close()
  }
  return (
    <Dialog open onClose={close} width="max-w-2xl" title={report.reason === 'reheal' ? 'Controls after rebuilding the geometry' : `Controls after replacing ${report.previous_filename || 'the geometry'}`}
      footer={<button className="btn-primary" onClick={close}>Done</button>}>
      <div className="flex flex-col gap-3 text-[12.5px]">
        {total === 0 ? (
          <div className="text-fg-3">No control refers to geometry entities, so nothing needed re-attaching.</div>
        ) : lost.length === 0 && removed.length === 0 ? (
          <div className="flex items-center gap-2 p-2.5 rounded-md bg-success-soft border border-success/30"><CheckCircle2 size={14} className="text-success" /> All {total} references found their entity in the new geometry.</div>
        ) : (
          <>
            {lost.length > 0 && (
              <div className="flex items-center gap-2 p-2.5 rounded-md bg-warning-soft border border-warning/30">
                <AlertTriangle size={14} className="text-warning shrink-0" />
                <span><b>{lost.length} reference{lost.length === 1 ? '' : 's'}</b> could not be matched. The controls keep them as unresolved and are marked outdated; re-pick the entities in each control.</span>
              </div>
            )}
            {removed.length > 0 && (
              <div className="flex items-center gap-2 p-2.5 rounded-md bg-warning-soft border border-warning/30" data-testid="mapping-removed">
                <AlertTriangle size={14} className="text-warning shrink-0" />
                <span><b>{removed.length} reference{removed.length === 1 ? ' points' : 's point'}</b> to geometry that defeaturing removed. The controls keep {removed.length === 1 ? 'it' : 'them'} as unresolved; {removed.length === 1 ? 'it comes' : 'they come'} back if the defeature step is switched off.</span>
              </div>
            )}
          </>
        )}
        <div className="flex flex-wrap gap-1.5">
          <Badge tone="success">{c.kept} kept</Badge>
          <Badge tone="accent">{c.remapped} remapped</Badge>
          <Badge tone={c.unmatched ? 'danger' : 'neutral'}>{c.unmatched} unmatched</Badge>
          <Badge tone={c.ambiguous ? 'warning' : 'neutral'}>{c.ambiguous} ambiguous</Badge>
          {c.removed !== undefined && <Badge tone={c.removed ? 'warning' : 'neutral'}>{c.removed} removed by defeaturing</Badge>}
        </div>
        {(lost.length > 0 || moved.length > 0 || removed.length > 0) && (
          <div className="max-h-72 overflow-y-auto rounded-md border border-line-1">
            <table className="w-full text-[12px]">
              <thead className="text-fg-4 text-left sticky top-0 bg-bg-2">
                <tr><th className="px-2 py-1.5 font-medium">Control</th><th className="px-2 py-1.5 font-medium">Entity</th><th className="px-2 py-1.5 font-medium">Result</th></tr>
              </thead>
              <tbody>
                {[...lost, ...removed, ...moved].map((i, k) => (
                  <tr key={k} className="border-t border-line-1 hover:bg-bg-3 cursor-pointer" onClick={() => open(i)}>
                    <td className="px-2 py-1.5"><span className="text-fg-4">{OWNER_LABEL[i.owner_kind]}</span> {i.owner_name}</td>
                    <td className="px-2 py-1.5 mono">
                      {ENTITY_LABEL[i.dim]} {i.old_tag}{i.new_tag !== null && <> <ArrowRight size={10} className="inline" /> {i.new_tag}</>}
                    </td>
                    <td className="px-2 py-1.5">
                      {i.status === 'remapped' && <span className="text-accent">remapped</span>}
                      {i.status === 'unmatched' && <span className="text-danger">no match</span>}
                      {i.status === 'removed' && <span className="text-warning">removed by defeaturing</span>}
                      {i.status === 'ambiguous' && <span className="text-warning" title={`Candidates: ${i.candidates.join(', ')}`}>ambiguous ({i.candidates.length} candidates)</span>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        <div className="text-[11.5px] text-fg-4">Matching uses each entity's type, centroid (within 0.1 % of the model diagonal) and size (within 1 %).{c.removed !== undefined && ' References to geometry that defeaturing changed follow the kernel\'s history of that change first.'}</div>
      </div>
    </Dialog>
  )
}
