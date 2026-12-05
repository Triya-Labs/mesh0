import { clsx } from 'clsx'
import { BookOpen, FileBox, Upload } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { useParams } from 'react-router'
import { HelpView } from '../components/help/HelpView'
import { chapterOf } from '../components/help/chapters'
import { useHelpParam } from '../components/help/useHelpParam'
import { Dock } from '../components/workspace/Dock'
import { GenerateCard } from '../components/workspace/GenerateCard'
import { Inspector } from '../components/workspace/Inspector'
import { MappingDialog } from '../components/workspace/MappingDialog'
import { OutlineTree } from '../components/workspace/OutlineTree'
import { StatusBar } from '../components/workspace/StatusBar'
import { Toasts } from '../components/workspace/Toasts'
import { TopBar } from '../components/workspace/TopBar'
import { ViewportToolbar } from '../components/workspace/ViewportToolbar'
import { Viewport } from '../components/viewport/Viewport'
import { useWorkspace } from '../store/workspace'
import { Dialog, Kbd, Spinner } from '../components/ui'
import { SHORTCUT_GROUPS, SHORTCUTS, keyLabel, matchShortcut, type ShortcutAction } from '../lib/shortcuts'
import { nextRenderMode, renderModeOf, renderModePatch } from '../lib/views'

export function Workspace() {
  const { id } = useParams()
  const openProject = useWorkspace((s) => s.openProject)
  const project = useWorkspace((s) => s.project)
  const leftOpen = useWorkspace((s) => s.leftOpen)
  const rightOpen = useWorkspace((s) => s.rightOpen)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => { if (id) openProject(id).catch((e) => setError((e as Error).message)) }, [id, openProject])
  useShortcuts()

  if (error) return <div className="h-full flex items-center justify-center text-danger">{error}</div>
  return (
    <div className="h-full flex flex-col bg-bg-1">
      <TopBar />
      <div className="flex-1 min-h-0 flex">
        <aside className={clsx('shrink-0 border-r border-line-1 bg-bg-2 overflow-hidden transition-[width]', leftOpen ? 'w-[var(--panel-left)]' : 'w-0')}>
          <OutlineTree />
        </aside>
        <section className="flex-1 min-w-0 flex flex-col">
          <div className="relative flex-1 min-h-0">
            <Viewport />
            {project && <ViewportToolbar />}
            {project && (!project.geometry || project.geometry.status === 'failed') && <UploadOverlay failed={project.geometry?.error ?? null} />}
            {!project && <div className="absolute inset-0 flex items-center justify-center text-fg-3 gap-2"><Spinner /> Loading project…</div>}
          </div>
          <Dock />
        </section>
        <aside className={clsx('shrink-0 border-l border-line-1 bg-bg-2 flex flex-col overflow-hidden transition-[width]', rightOpen ? 'w-[var(--panel-right)]' : 'w-0')}>
          <div className="flex-1 min-h-0 overflow-y-auto p-3"><Inspector /></div>
          <GenerateCard />
        </aside>
      </div>
      <StatusBar />
      <Toasts />
      <MappingDialog />
      <ShortcutsDialog />
      <WorkspaceHelp />
    </div>
  )
}

/** Help over the workspace, driven by `?help=<chapter>`: the workspace stays mounted underneath (project, selection,
 * camera, panels), browser Back or Esc closes it. */
function WorkspaceHelp() {
  const { help, close, setChapter } = useHelpParam()
  if (help === null) return null
  return <HelpView chapter={chapterOf(help)} onChapter={setChapter} onClose={close} closeLabel="Back to workspace" />
}


function UploadOverlay({ failed }: { failed: string | null }) {
  const upload = useWorkspace((s) => s.uploadGeometry)
  const [drag, setDrag] = useState(false)
  const ref = useRef<HTMLInputElement>(null)
  return (
    <div className="absolute inset-0 flex items-center justify-center p-8">
      <div className={clsx('card w-[460px] p-8 flex flex-col items-center text-center gap-3 border-2 border-dashed cursor-pointer', drag ? 'border-accent bg-accent-soft' : 'border-line-2')}
        onDragOver={(e) => { e.preventDefault(); setDrag(true) }} onDragLeave={() => setDrag(false)} onDrop={(e) => { e.preventDefault(); setDrag(false); const f = e.dataTransfer.files[0]; if (f) void upload(f) }} onClick={() => ref.current?.click()}>
        <input ref={ref} type="file" className="hidden" accept=".step,.stp,.iges,.igs,.brep,.brp,.stl,.obj" onChange={(e) => { const f = e.target.files?.[0]; if (f) void upload(f) }} />
        <FileBox size={34} className="text-accent" />
        <div className="text-[15px] font-semibold">{failed ? 'Import failed' : 'Upload geometry'}</div>
        {failed && <div className="text-[12px] text-danger">{failed}</div>}
        <div className="text-[12.5px] text-fg-3">Drop a STEP, IGES, BREP or STL file. We import it with OpenCASCADE, heal it and analyse the topology.</div>
        <button className="btn-primary mt-1"><Upload size={14} /> Choose file</button>
      </div>
    </div>
  )
}

function useShortcuts() {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement
      if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable)) return
      if (e.repeat || e.defaultPrevented || document.querySelector('[role=dialog]')) return
      const action = matchShortcut(e)
      if (!action || !runShortcut(action)) return
      e.preventDefault()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])
}

/** Runs a shortcut action; false when it does not apply now (the key then keeps its browser meaning). */
function runShortcut(action: ShortcutAction): boolean {
  const s = useWorkspace.getState()
  switch (action) {
    case 'help': s.setShortcutsOpen(true); return true
    case 'clear-selection': s.clearSelection(); return true
    case 'rename-body': {
      // rename the selected body in the outline
      const tag = s.inspector.kind === 'body' ? s.inspector.tag : s.selected.find((x) => x.dim === 3)?.tag
      if (tag === undefined || !s.topology?.bodies.some((b) => b.tag === tag)) return false
      s.setRenamingBody(tag)
      return true
    }
    case 'fit': s.focusEntities(); return true
    case 'fit-all': s.focusEntities([]); return true
    case 'view-home': s.setView('home'); return true
    case 'view-front': s.setView('front'); return true
    case 'view-back': s.setView('back'); return true
    case 'view-right': s.setView('right'); return true
    case 'view-left': s.setView('left'); return true
    case 'view-top': s.setView('top'); return true
    case 'view-bottom': s.setView('bottom'); return true
    case 'toggle-projection': s.setDisplay({ projection: s.display.projection === 'perspective' ? 'orthographic' : 'perspective' }); return true
    case 'cycle-render-mode': s.setDisplay(renderModePatch(nextRenderMode(renderModeOf(s.display)))); return true
    case 'toggle-edges': s.setDisplay({ showEdges: !s.display.showEdges, wireframe: false }); return true
    case 'toggle-clip': s.setClip({ enabled: !s.display.clip.enabled }); return true
    case 'toggle-quality':
      if (!s.meshBuffers) return false
      s.setDisplay({ qualityMetric: s.display.qualityMetric ? null : 'element_quality' })
      return true
    case 'generate': {
      // Shift+G only: a bare key must not start a billable job
      const est = s.estimate
      if (!s.topology || est?.too_large || (est && s.account && est.credits > s.account.balance_credits)) return false
      void s.generateMesh()
      return true
    }
    case 'hide-bodies': { const b = s.selectionBodies(); if (!b.length) return false; s.hideBodies(b); return true }
    case 'isolate-bodies': { const b = s.selectionBodies(); if (!b.length) return false; s.isolateBodies(b); return true }
    case 'show-all-bodies': s.showAllBodies(); return true
    case 'mode-body': s.setSelectionMode('body'); return true
    case 'mode-face': s.setSelectionMode('face'); return true
    case 'mode-edge': s.setSelectionMode('edge'); return true
    case 'mode-vertex': s.setSelectionMode('vertex'); return true
    case 'mode-node':
      if (!s.meshBuffers) return false
      s.setSelectionMode('node')
      return true
    case 'select-other': s.selectOther(); return true
    case 'box-mode': s.setBoxMode(!s.boxMode); return true
  }
}

function ShortcutsDialog() {
  const open = useWorkspace((s) => s.shortcutsOpen)
  const setOpen = useWorkspace((s) => s.setShortcutsOpen)
  const { open: openHelp } = useHelpParam()
  const mac = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform)
  return (
    <Dialog open={open} onClose={() => setOpen(false)} title="Keyboard shortcuts" width="max-w-2xl">
      <div className="grid grid-cols-2 gap-x-6 gap-y-4 max-h-[70vh] overflow-y-auto text-[12px]">
        {SHORTCUT_GROUPS.map((g) => (
          <div key={g}>
            <div className="text-[11px] uppercase tracking-wide text-fg-4 mb-1.5">{g}</div>
            {SHORTCUTS.filter((x) => x.group === g).map((x) => (
              <div key={x.action} className="flex items-start justify-between gap-3 py-1 border-b border-line-1 last:border-0">
                <div>
                  <div className="text-fg-2">{x.label}</div>
                  {x.note && <div className="text-[11px] text-fg-4">{x.note}</div>}
                </div>
                <div className="flex gap-1 shrink-0">{x.keys.map((k, i) => <Kbd key={i}>{keyLabel(k, mac)}</Kbd>)}</div>
              </div>
            ))}
          </div>
        ))}
      </div>
      <div className="flex items-center justify-between gap-3 mt-3">
        <div className="text-[11px] text-fg-4">Numpad views use the number pad; without one, use the views menu next to the view cube.</div>
        <button className="btn-ghost btn-sm shrink-0" data-testid="shortcuts-full-guide" onClick={() => { setOpen(false); openHelp('shortcuts-faq') }}><BookOpen size={13} /> Full guide</button>
      </div>
    </Dialog>
  )
}
