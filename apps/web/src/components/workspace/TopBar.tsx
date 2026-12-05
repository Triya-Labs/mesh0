import { clsx } from 'clsx'
import { ArrowLeft, BookOpen, Coins, Cpu, PanelLeft, PanelRight, Share2, Zap } from 'lucide-react'
import { useEffect, useState } from 'react'
import { Link } from 'react-router'
import { api, isLocal } from '../../lib/api'
import { fmtCredits, fmtDuration } from '../../lib/format'
import type { Account } from '../../lib/types'
import { activeJob, useWorkspace } from '../../store/workspace'
import { Badge, Spinner, Tooltip } from '../ui'
import { useHelpParam } from '../help/useHelpParam'

export function TopBar() {
  const project = useWorkspace((s) => s.project)
  const job = useWorkspace(activeJob)
  const togglePanel = useWorkspace((s) => s.togglePanel)
  const leftOpen = useWorkspace((s) => s.leftOpen)
  const rightOpen = useWorkspace((s) => s.rightOpen)
  const meshes = useWorkspace((s) => s.meshes)
  const { open: openHelp } = useHelpParam()
  const [account, setAccount] = useState<Account | null>(null)
  const [name, setName] = useState(project?.name ?? '')
  useEffect(() => { setName(project?.name ?? '') }, [project?.name])
  useEffect(() => {
    let alive = true
    if (isLocal) return
    const load = () => api.account().then((a) => alive && setAccount(a)).catch(() => undefined)
    load()
    const t = setInterval(load, 8000)
    return () => { alive = false; clearInterval(t) }
  }, [meshes.length])

  const running = job && (job.status === 'running' || job.status === 'queued')
  return (
    <header className="h-12 shrink-0 flex items-center gap-3 px-3 border-b border-line-1 bg-bg-2/80 backdrop-blur">
      <Link to="/" className="icon-btn" title="Back to projects"><ArrowLeft size={16} /></Link>
      <div className="flex items-center gap-2 min-w-0">
        <img src="/mesh0.svg" className="size-6 rounded-md" alt="" />
        <span className="font-semibold tracking-tight text-[13.5px]">mesh0</span>
        <span className="text-fg-4">/</span>
        <input className="bg-transparent text-[13.5px] font-medium text-fg-1 outline-none rounded px-1 hover:bg-bg-4 focus:bg-bg-4 min-w-[80px] max-w-[320px]"
          value={name} onChange={(e) => setName(e.target.value)}
          onBlur={() => { if (project && name.trim() && name !== project.name) api.updateProject(project.id, { name: name.trim() }).then(() => useWorkspace.getState().refreshProject()) }}
          onKeyDown={(e) => { if (e.key === 'Enter') (e.target as HTMLInputElement).blur() }} />
        {project?.geometry && <Badge tone={project.geometry.status === 'ready' ? 'success' : project.geometry.status === 'failed' ? 'danger' : 'warning'}>{project.geometry.filename}</Badge>}
      </div>
      <div className="flex-1" />
      {job && (
        <div className={clsx('flex items-center gap-2 h-8 px-3 rounded-md border text-[12px]', running ? 'border-accent/40 bg-accent-soft text-fg-1' : job.status === 'failed' ? 'border-danger/40 bg-danger-soft text-danger' : 'border-line-2 bg-bg-3 text-fg-2')}>
          {running ? <Spinner /> : <Zap size={13} className={job.status === 'succeeded' ? 'text-success' : ''} />}
          <span className="font-medium capitalize">{job.kind}</span>
          <span className="text-fg-3">{running ? `${job.message || job.phase} · ${Math.round(job.progress)}%` : `${job.status} · ${fmtDuration(job.wall_seconds)}`}</span>
          {running && <div className="w-24 h-1 rounded-full bg-bg-5 overflow-hidden"><div className="h-full bg-accent transition-[width]" style={{ width: `${job.progress}%` }} /></div>}
        </div>
      )}
      {isLocal ? (
        <Tooltip label="gmsh and OpenCASCADE run in this browser (WebAssembly): free, private, offline-capable">
          <Link to="/?tab=usage" className="flex items-center gap-1.5 h-8 px-2.5 rounded-md border border-line-2 bg-bg-3 text-[12px] hover:bg-bg-4">
            <Cpu size={13} className="text-accent" /><span>On this device</span>
          </Link>
        </Tooltip>
      ) : <Tooltip label={account ? `${account.plan} · 1 credit = $${account.pricing.credit_usd.toFixed(2)}` : 'Credits'}>
        <Link to="/?tab=usage" className="flex items-center gap-1.5 h-8 px-2.5 rounded-md border border-line-2 bg-bg-3 text-[12px] hover:bg-bg-4">
          <Coins size={13} className="text-amber" />
          <span className="mono">{account ? fmtCredits(account.balance_credits) : '…'}</span>
        </Link>
      </Tooltip>}
      <button className="btn-secondary btn-sm" onClick={() => openHelp()} title="Help & user guide" data-testid="open-help"><BookOpen size={13} /> Help</button>
      <button className="btn-secondary btn-sm" onClick={() => navigator.clipboard?.writeText(window.location.href)} title="Copy link"><Share2 size={13} /> Share</button>
      <div className="w-px h-5 bg-line-2 mx-1" />
      <button className={clsx('icon-btn', leftOpen && 'active')} onClick={() => togglePanel('left')} title="Toggle outline"><PanelLeft size={15} /></button>
      <button className={clsx('icon-btn', rightOpen && 'active')} onClick={() => togglePanel('right')} title="Toggle inspector"><PanelRight size={15} /></button>
    </header>
  )
}
