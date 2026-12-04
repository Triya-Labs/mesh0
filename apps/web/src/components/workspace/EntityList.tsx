import { Crosshair, MousePointer2, Replace, X } from 'lucide-react'
import { ENTITY_LABEL } from '../../lib/format'
import type { EntityRef } from '../../lib/types'
import { entityKey, useWorkspace } from '../../store/workspace'

/** Shared entity scope editor used by sizing / inflation / named selection inspectors. */
export function EntityList({ entities, onChange, accept, hint }: { entities: EntityRef[]; onChange: (e: EntityRef[]) => void; accept: number[]; hint?: string }) {
  const selected = useWorkspace((s) => s.selected)
  const hover = useWorkspace((s) => s.hover)
  const topology = useWorkspace((s) => s.topology)
  const focus = useWorkspace((s) => s.focus)
  const setSelectionMode = useWorkspace((s) => s.setSelectionMode)
  const usable = selected.filter((e) => accept.includes(e.dim))
  const add = (replace: boolean) => {
    const base = replace ? [] : entities
    const keys = new Set(base.map(entityKey))
    onChange([...base, ...usable.filter((e) => !keys.has(entityKey(e)))])
  }
  const bboxOf = (e: EntityRef) => {
    if (!topology) return null
    if (e.dim === 3) return topology.bodies.find((b) => b.tag === e.tag)?.bbox ?? null
    if (e.dim === 2) return topology.faces.find((f) => f.tag === e.tag)?.bbox ?? null
    return null
  }
  const modeFor = accept.includes(2) ? 'face' : accept.includes(3) ? 'body' : accept.includes(1) ? 'edge' : 'vertex'
  const exists = (e: EntityRef) => {
    if (!topology) return true
    const list = e.dim === 3 ? topology.bodies : e.dim === 2 ? topology.faces : e.dim === 1 ? topology.edges : topology.vertices
    return (list as { tag: number }[]).some((x) => x.tag === e.tag)
  }
  const missing = entities.filter((e) => !exists(e)).length
  return (
    <div className="flex flex-col gap-1.5">
      <div className="flex items-center justify-between">
        <span className="field-label">Scope · {entities.length} {entities.length === 1 ? 'entity' : 'entities'}{missing > 0 && <span className="text-danger"> · {missing} missing</span>}</span>
        <div className="flex items-center gap-1">
          <button className="btn-ghost btn-sm" title={`Set selection mode to ${modeFor}`} onClick={() => setSelectionMode(modeFor)}><MousePointer2 size={12} /> Pick</button>
          <button className="btn-secondary btn-sm" disabled={!usable.length} title="Add the current viewport selection" data-testid="entities-add" onClick={() => add(false)}>+ Add {usable.length ? `(${usable.length})` : ''}</button>
          <button className="icon-btn" disabled={!usable.length} title="Replace with current selection" onClick={() => add(true)}><Replace size={13} /></button>
        </div>
      </div>
      {hint && !entities.length && <div className="text-[11.5px] text-fg-4 bg-bg-1 border border-dashed border-line-2 rounded-md p-2">{hint}</div>}
      {entities.length > 0 && (
        <div className="flex flex-wrap gap-1 max-h-28 overflow-y-auto p-1.5 rounded-md bg-bg-1 border border-line-1">
          {entities.map((e) => (
            <span key={entityKey(e)} className={`chip group/chip cursor-default ${exists(e) ? '' : 'border-danger/50 text-danger'}`} title={exists(e) ? undefined : 'This entity no longer exists (geometry was re-imported)'} onMouseEnter={() => hover(e)} onMouseLeave={() => hover(null)}>
              {ENTITY_LABEL[e.dim]} {e.tag}
              {bboxOf(e) && <button className="text-fg-4 hover:text-fg-1" title="Zoom" onClick={() => focus(bboxOf(e))}><Crosshair size={10} /></button>}
              <button className="text-fg-4 hover:text-danger" title="Remove" onClick={() => onChange(entities.filter((x) => entityKey(x) !== entityKey(e)))}><X size={10} /></button>
            </span>
          ))}
        </div>
      )}
    </div>
  )
}
