import { clsx } from 'clsx'
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { useWorkspace } from '../../store/workspace'
import { Kbd } from '../ui'

export function SelectionMenu({ at, onClose }: { at: { x: number; y: number }; onClose: () => void }) {
  const ref = useRef<HTMLDivElement>(null)
  const selected = useWorkspace((s) => s.selected)
  // the entities under the cursor when the menu opened: moving onto the menu leaves the canvas, and the viewport's
  // pointerout clears the live pick stack before an item is clicked (F-34)
  const [pickStack] = useState(() => useWorkspace.getState().pickStack)
  const mode = useWorkspace((s) => s.selectionMode)
  const { expandSelection, invertSelection, selectOther, clearSelection } = useWorkspace.getState()
  const hasFace = selected.some((e) => e.dim === 2)
  const hasEdge = selected.some((e) => e.dim === 1)
  useEffect(() => {
    const away = (e: PointerEvent) => { if (!ref.current?.contains(e.target as Node)) onClose() }
    const key = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('pointerdown', away, true)
    window.addEventListener('keydown', key)
    return () => { window.removeEventListener('pointerdown', away, true); window.removeEventListener('keydown', key) }
  }, [onClose])
  const item = (id: string, label: ReactNode, run: () => void, disabled = false, hint?: ReactNode) => (
    <button role="menuitem" disabled={disabled} data-testid={`selection-menu-${id}`} className={clsx('w-full text-left px-3 py-1.5 text-[12px] flex items-center justify-between gap-4 rounded', disabled ? 'text-fg-4' : 'text-fg-1 hover:bg-bg-3')}
      onClick={() => { run(); onClose() }}>
      <span>{label}</span>{hint && <span className="text-fg-4">{hint}</span>}
    </button>
  )
  return (
    <div ref={ref} role="menu" aria-label="Selection" data-testid="selection-menu" className="absolute z-30 glass rounded-lg border border-line-2 p-1 shadow-lg w-60" style={{ left: at.x, top: at.y }}>
      <div className="px-3 pt-1 pb-0.5 text-[10.5px] uppercase tracking-wide text-fg-4">Expand selection</div>
      {item('tangent', 'Tangent chain', () => expandSelection('tangent'), !hasFace)}
      {item('same-radius', 'Same radius', () => expandSelection('radius'), !hasFace)}
      {item('same-size', hasEdge && !hasFace ? 'Same length' : hasFace && hasEdge ? 'Same area / length' : 'Same area', () => expandSelection('size'), !hasFace && !hasEdge)}
      <div className="h-px bg-line-2 my-1" />
      {item('invert', `Invert (${mode}s)`, invertSelection)}
      {item('select-other', 'Select other', () => selectOther(pickStack), pickStack.length < 2, <Kbd>N</Kbd>)}
      {item('clear', 'Clear selection', clearSelection, !selected.length, <Kbd>Esc</Kbd>)}
    </div>
  )
}
