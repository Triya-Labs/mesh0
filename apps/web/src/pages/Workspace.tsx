import { clsx } from 'clsx'
import { FileBox, Upload } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { useParams } from 'react-router'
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
import { Spinner } from '../components/ui'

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
    </div>
  )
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
      if (e.key === 'Escape') { useWorkspace.getState().clearSelection(); return }
      if (e.ctrlKey || e.metaKey || e.altKey) return // leave browser shortcuts alone
      const s = useWorkspace.getState()
      switch (e.key.toLowerCase()) {
        case 'f2': {
          // rename the selected body in the outline
          const tag = s.inspector.kind === 'body' ? s.inspector.tag : s.selected.find((x) => x.dim === 3)?.tag
          if (tag === undefined || !s.topology?.bodies.some((b) => b.tag === tag)) return
          s.setRenamingBody(tag)
          break
        }
        case 'f': s.focus(s.topology?.bbox ?? null); break
        case 'x': s.setClip({ enabled: !s.display.clip.enabled }); break
        case 'g': {
          // Shift+G only: a bare key must not start a billable job
          if (!e.shiftKey) return
          const est = s.estimate
          if (!s.topology || est?.too_large || (est && s.account && est.credits > s.account.balance_credits)) return
          void s.generateMesh()
          break
        }
        case '1': s.setSelectionMode('body'); break
        case '2': s.setSelectionMode('face'); break
        case '3': s.setSelectionMode('edge'); break
        case '4': s.setSelectionMode('vertex'); break
        case 'n': s.selectOther(); break
        case 'b': s.setBoxMode(!s.boxMode); break
        case 'h': s.hideBodies(s.selectionBodies()); break
        case 'i': s.isolateBodies(s.selectionBodies()); break
        case 'a': if (!e.shiftKey) return; s.showAllBodies(); break
        case 'e': s.setDisplay({ showEdges: !s.display.showEdges }); break
        case 'q': if (s.meshBuffers) s.setDisplay({ qualityMetric: s.display.qualityMetric ? null : 'element_quality' }); break
        default: return
      }
      e.preventDefault()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])
}
