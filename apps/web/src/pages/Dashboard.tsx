import { clsx } from 'clsx'
import { ArrowRight, BookOpen, Boxes, Coins, Cpu, FileBox, Hexagon, Plus, Receipt, Sparkles, Trash2, Upload, Zap, Calculator, Clock, WifiOff } from 'lucide-react'
import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router'
import { api, isLocal } from '../lib/api'
import { fmtBytes, fmtCredits, fmtDuration, fmtInt, fmtUsd, timeAgo } from '../lib/format'
import type { Account, Project, Sample } from '../lib/types'
import { Badge, Dialog, EmptyState, Spinner, Stat, TextField } from '../components/ui'

export function Dashboard() {
  const [projects, setProjects] = useState<Project[] | null>(null)
  const [account, setAccount] = useState<Account | null>(null)
  const [samples, setSamples] = useState<Sample[]>([])
  const [open, setOpen] = useState(false)
  const [params] = useSearchParams()
  const [tab, setTab] = useState<'projects' | 'usage'>(params.get('tab') === 'usage' ? 'usage' : 'projects')
  const navigate = useNavigate()
  const [offline, setOffline] = useState(false)
  const load = useCallback(() => {
    api.projects().then((p) => { setProjects(p); setOffline(false) }).catch(() => { setProjects([]); setOffline(true) })
    api.account().then(setAccount).catch(() => undefined)
  }, [])
  useEffect(() => { load(); api.samples().then(setSamples).catch(() => undefined) }, [load])

  const remove = async (p: Project) => {
    if (!confirm(`Delete project "${p.name}" and all its meshes?`)) return
    await api.deleteProject(p.id)
    load()
  }

  return (
    <div className="h-full overflow-y-auto dash-bg">
      <header className="sticky top-0 z-20 h-14 flex items-center gap-4 px-6 border-b border-line-1 glass">
        <div className="flex items-center gap-2.5"><img src="/mesh0.svg" className="size-7 rounded-lg" alt="" /><span className="font-semibold text-[15px] tracking-tight">mesh0</span><Badge tone="accent">prototype</Badge></div>
        <nav className="flex items-center gap-1 ml-6">
          <button className={clsx('tab', tab === 'projects' && 'active')} onClick={() => setTab('projects')}>Projects</button>
          <button className={clsx('tab', tab === 'usage' && 'active')} onClick={() => setTab('usage')}>{isLocal ? 'Runs & storage' : 'Usage & pricing'}</button>
        </nav>
        <div className="flex-1" />
        {isLocal && <Badge tone="success"><WifiOff size={11} className="inline -mt-0.5 mr-1" />works offline</Badge>}
        {account && !isLocal && <div className="flex items-center gap-2 text-[12.5px]"><Coins size={14} className="text-amber" /><span className="mono">{fmtCredits(account.balance_credits)}</span><span className="text-fg-4">≈ {fmtUsd(account.balance_credits * account.pricing.credit_usd)}</span></div>}
        <Link to="/help" className="btn-secondary" data-testid="open-help" title="Help & user guide"><BookOpen size={14} /> Help</Link>
        <button className="btn-primary" onClick={() => setOpen(true)}><Plus size={14} /> New project</button>
      </header>

      <main className="max-w-[1240px] mx-auto px-6 py-8">
        {offline && isLocal && <div className="mb-5 rounded-lg border border-danger/40 bg-danger-soft px-4 py-2.5 text-[12.5px]"><b>This browser blocks local storage.</b> mesh0 keeps projects in IndexedDB; allow site data (or leave private browsing) and reload.</div>}
        {offline && !isLocal && <div className="mb-5 flex items-center justify-between rounded-lg border border-danger/40 bg-danger-soft px-4 py-2.5 text-[12.5px]"><span><b>Cannot reach the meshing service.</b> Start it with <span className="mono">make api</span> and retry.</span><button className="btn-secondary btn-sm" onClick={load}>Retry</button></div>}
        {tab === 'projects' ? (
          <>
            <section className="grid grid-cols-1 lg:grid-cols-[1.4fr_1fr] gap-5 mb-10">
              <div className="card p-6 relative overflow-hidden">
                <div className="absolute -right-16 -top-16 size-64 rounded-full bg-accent/10 blur-3xl pointer-events-none" />
                <div className="text-[11px] uppercase tracking-[0.1em] text-accent font-semibold mb-2">{isLocal ? 'FEA · Mesher · on your device' : 'Cloud FEA · Mesher'}</div>
                <h1 className="text-[26px] font-semibold tracking-tight leading-tight max-w-[520px]">{isLocal ? 'Industry-grade meshing that runs entirely in your browser.' : 'Industry-grade meshing in the browser, priced by the second.'}</h1>
                <p className="text-fg-3 mt-2 max-w-[560px]">Upload a STEP file, inspect and heal the geometry, control sizing, inflation layers and named selections like you would in Ansys Meshing, and export a solver-ready CalculiX deck. {isLocal ? 'gmsh and OpenCASCADE run on this device as WebAssembly: your geometry never leaves it, and it works offline.' : 'Every job shows its cost before it runs and its receipt after.'}</p>
                <div className="flex items-center gap-2 mt-5">
                  <button className="btn-primary h-9" onClick={() => setOpen(true)}><Upload size={14} /> Upload geometry</button>
                  <button className="btn-secondary h-9" onClick={() => setOpen(true)}><Sparkles size={14} /> Start from a sample</button>
                </div>
                <div className="flex flex-wrap gap-1.5 mt-5 text-[11px]">{['STEP', 'IGES', 'BREP', 'STL', 'Tet / Hex / Shell', 'Linear & quadratic', 'Inflation layers', 'Named selections', 'CalculiX .inp', 'gmsh · OpenCASCADE'].map((t) => <span key={t} className="chip">{t}</span>)}</div>
              </div>
              {isLocal ? <DeviceCard account={account} /> : <PricingCard account={account} />}
            </section>

            <div className="flex items-center justify-between mb-3">
              <h2 className="text-[15px] font-semibold">Projects {projects && <span className="text-fg-4 font-normal">· {projects.length}</span>}</h2>
            </div>
            {projects === null ? (
              <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4">{[0, 1, 2].map((i) => <div key={i} className="skeleton h-40" />)}</div>
            ) : projects.length === 0 ? (
              <div className="card"><EmptyState icon={<Boxes size={28} />} title="No projects yet">Create a project from a STEP upload or one of the bundled sample parts to try the mesher.</EmptyState></div>
            ) : (
              <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4">
                {projects.map((p) => (
                  <div key={p.id} className="card p-4 flex flex-col gap-3 hover:border-line-3 transition-colors group relative cursor-pointer" onClick={() => navigate(`/p/${p.id}`)}>
                    <div className="flex items-start gap-3">
                      <div className="size-10 rounded-lg bg-bg-4 border border-line-2 flex items-center justify-center text-accent shrink-0"><Hexagon size={18} /></div>
                      <div className="min-w-0 flex-1">
                        <div className="font-semibold truncate text-[13.5px]">{p.name}</div>
                        <div className="text-[11.5px] text-fg-3 truncate">{p.geometry ? p.geometry.filename : 'No geometry'} · {timeAgo(p.updated_at)}</div>
                      </div>
                      <button className="icon-btn opacity-0 group-hover:opacity-100 hover:text-danger" onClick={(e) => { e.stopPropagation(); void remove(p) }} title="Delete project"><Trash2 size={13} /></button>
                    </div>
                    <div className="grid grid-cols-3 gap-2">
                      <Stat label="Bodies" value={p.geometry?.stats?.bodies ?? '–'} />
                      <Stat label="Meshes" value={p.mesh_ids.length} />
                      {isLocal ? <Stat label="Updated" value={timeAgo(p.updated_at)} mono={false} /> : <Stat label="Spent" value={fmtCredits(p.credits_spent)} />}
                    </div>
                    <div className="flex items-center justify-between text-[11.5px]">
                      {p.geometry ? <Badge tone={p.geometry.status === 'ready' ? 'success' : p.geometry.status === 'failed' ? 'danger' : 'warning'}>{p.geometry.status}</Badge> : <Badge>empty</Badge>}
                      <span className="text-accent flex items-center gap-1 opacity-0 group-hover:opacity-100 transition-opacity">Open <ArrowRight size={12} /></span>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </>
        ) : (
          <UsageTab account={account} projects={projects ?? []} />
        )}
      </main>
      <NewProjectDialog open={open} onClose={() => setOpen(false)} samples={samples} onCreated={(id) => navigate(`/p/${id}`)} />
    </div>
  )
}

function DeviceCard({ account }: { account: Account | null }) {
  const [health, setHealth] = useState<Awaited<ReturnType<typeof api.health>> | null>(null)
  useEffect(() => { api.health().then(setHealth).catch(() => undefined) }, [])
  const isolated = typeof self !== 'undefined' && self.crossOriginIsolated
  return (
    <div className="card p-5 flex flex-col gap-3">
      <div className="flex items-center justify-between"><span className="section-title flex items-center gap-1.5"><Cpu size={12} /> Runs on this device</span><Badge tone="success">free · private</Badge></div>
      <div className="grid grid-cols-2 gap-3">
        <Stat label="Mesher" value={health ? `gmsh ${health.gmsh.split(' ')[0]}` : '…'} sub="OpenCASCADE 7.8 · WebAssembly" />
        <Stat label="Cost" value="Free" sub="no meter, no account" />
        <Stat label="Projects" value={account ? account.projects : '…'} sub={account ? `${fmtBytes(account.storage_bytes)} used in this browser, incl. the offline copy of the app` : ''} />
        <Stat label="Offline" value={'serviceWorker' in navigator ? 'Ready' : 'Unavailable'} sub={isolated ? 'cross-origin isolated' : 'reload once to enable threads'} />
      </div>
      {account?.pricing.billing_charter && <ul className="text-[11.5px] text-fg-3 flex flex-col gap-0.5 list-disc pl-4">{account.pricing.billing_charter.map((r) => <li key={r}>{r}</li>)}</ul>}
      <div className="text-[11px] text-fg-4">Typical quadratic tet meshes in a browser tab:</div>
      <div className="grid grid-cols-3 gap-2">
        {account?.pricing.examples?.map((e) => (
          <div key={e.label} className="rounded-md border border-line-1 bg-bg-1 p-2 text-[11.5px]"><div className="text-fg-2 font-medium">{e.label}</div><div className="text-fg-4 flex items-center gap-1"><Clock size={10} /> ~{fmtDuration(e.seconds)}</div></div>
        ))}
      </div>
    </div>
  )
}

function PricingCard({ account }: { account: Account | null }) {
  const [rates, setRates] = useState<Awaited<ReturnType<typeof api.pricing>> | null>(null)
  useEffect(() => { api.pricing().then(setRates).catch(() => undefined) }, [])
  return (
    <div className="card p-5 flex flex-col gap-3">
      <div className="flex items-center justify-between"><span className="section-title flex items-center gap-1.5"><Receipt size={12} /> Transparent pricing</span><Badge tone="success">no seats · no quotes</Badge></div>
      {rates ? (
        <>
          <div className="grid grid-cols-2 gap-3">
            <Stat label="1 credit" value={fmtUsd(rates.credit_usd)} />
            <Stat label="Meshing" value={`${rates.mesh_credits_per_core_hour ?? (rates.mesh_credits_per_core_second * 3600).toFixed(1)} cr`} sub={`per core·hour (${fmtUsd(rates.mesh_usd_per_core_hour)}) · billed per second`} />
            <Stat label="Minimum per job" value={fmtCredits(rates.mesh_min_credits)} />
            <Stat label={<span>Free each month <Badge tone="violet">planned</Badge></span>} value={fmtCredits(rates.free_credits_per_month)} />
          </div>
          <div className="rounded-md bg-bg-1 border border-line-1 p-2.5 text-[11.5px] text-fg-3 mono">{rates.formula}</div>
          {rates.billing_charter && <ul className="text-[11.5px] text-fg-3 flex flex-col gap-0.5 list-disc pl-4">{rates.billing_charter.map((r) => <li key={r}>{r}</li>)}</ul>}
          <div className="text-[11px] text-fg-4">Typical quadratic tet meshes on 4 cores:</div>
          <div className="grid grid-cols-3 gap-2">
            {rates.examples?.map((e) => (
              <div key={e.label} className="rounded-md border border-line-1 bg-bg-1 p-2 text-[11.5px]"><div className="text-fg-2 font-medium">{e.label}</div><div className="text-fg-4 flex items-center gap-1"><Clock size={10} /> ~{fmtDuration(e.seconds)}</div><div className="text-accent mono">{fmtCredits(e.credits)} <span className="text-fg-4">{fmtUsd(e.usd)}</span></div></div>
            ))}
          </div>
          {account && <div className="text-[11.5px] text-fg-3 flex items-center gap-1.5"><Zap size={12} className="text-amber" /> Balance {fmtCredits(account.balance_credits)} · {account.projects} projects · {fmtBytes(account.storage_bytes)} stored</div>}
        </>
      ) : <div className="skeleton h-32" />}
    </div>
  )
}

function UsageTab({ account, projects }: { account: Account | null; projects: Project[] }) {
  if (!account) return <div className="skeleton h-64" />
  const spent = account.ledger.filter((l) => l.credits < 0).reduce((a, l) => a - l.credits, 0)
  return (
    <div className="grid grid-cols-1 lg:grid-cols-[1fr_380px] gap-5">
      <div className="card">
        <div className="panel-header">{isLocal ? 'Runs on this device · every job, itemised' : 'Ledger · every charge, itemised'}</div>
        {account.ledger.length === 0 && <div className="px-4 py-6 text-[12.5px] text-fg-4">No meshes generated yet.</div>}
        <div className="divide-y divide-line-1">
          {account.ledger.map((l) => (
            <div key={l.id} className="flex items-center gap-3 px-4 py-2.5 text-[12.5px]">
              <span className={clsx('size-7 rounded-md flex items-center justify-center shrink-0', l.kind === 'mesh' ? 'bg-accent-soft text-accent' : 'bg-success-soft text-success')}>{l.kind === 'mesh' ? <Hexagon size={13} /> : <Coins size={13} />}</span>
              <div className="flex-1 min-w-0">
                <div className="truncate">{l.description}</div>
                <div className="text-[11px] text-fg-4">{new Date(l.at).toLocaleString()}{l.project_id && <> · <Link className="hover:text-accent" to={`/p/${l.project_id}`}>{projects.find((p) => p.id === l.project_id)?.name ?? l.project_id}</Link></>}
                  {l.detail?.wall_seconds != null && (isLocal ? <> · {fmtDuration(l.detail.wall_seconds as number)}</> : <> · {fmtDuration(l.detail.wall_seconds as number)} × {String(l.detail.cores)} cores × {Number(l.detail.rate).toPrecision(3)} cr/core·s{l.detail.minimum_applied ? ` = ${Number(l.detail.metered_credits).toFixed(3)} cr, minimum applied` : ''}</>)}</div>
              </div>
              {isLocal ? <span className="mono text-success">free</span> : <span className={clsx('mono', l.credits < 0 ? 'text-fg-1' : 'text-success')}>{l.credits > 0 ? '+' : ''}{l.credits.toFixed(3)} cr</span>}
            </div>
          ))}
        </div>
      </div>
      {isLocal ? (
        <div className="card p-5 text-[12.5px] text-fg-3 flex flex-col gap-2 self-start">
          <div className="section-title flex items-center gap-1.5"><Cpu size={12} /> Local meshing</div>
          <p>Every geometry import and mesh runs in a Web Worker in this tab, on gmsh {`5.0`} and OpenCASCADE compiled to WebAssembly. Nothing is uploaded and nothing is billed.</p>
          <p>Projects, meshes and exports are kept in this browser ({fmtBytes(account.storage_bytes)} used, including the ~42 MB offline copy of the app). Clearing site data removes them; export the .inp / .msh files you want to keep.</p>
          <p>Very large meshes are limited by the browser's memory (about 2.5 M elements).</p>
        </div>
      ) : (
      <div className="flex flex-col gap-4">
        <div className="card p-5 grid grid-cols-2 gap-4">
          <Stat label="Balance" value={fmtCredits(account.balance_credits)} sub={fmtUsd(account.balance_credits * account.pricing.credit_usd)} />
          <Stat label="Spent" value={fmtCredits(spent)} sub={fmtUsd(spent * account.pricing.credit_usd)} />
          <Stat label="Plan" value={account.plan} mono={false} />
          <Stat label={<span>Storage <Badge tone="violet">metering planned</Badge></span>} value={fmtBytes(account.storage_bytes)} sub={`${account.pricing.storage_credits_per_gb_month} cr / GB·month`} />
        </div>
        <div className="card p-5 text-[12.5px] text-fg-3 flex flex-col gap-2">
          <div className="section-title flex items-center gap-1.5"><Calculator size={12} /> How we bill</div>
          <p>Meshing is metered on the wall-clock seconds your job occupies, multiplied by the cores you chose. The rate is fixed and published; the estimate you see before clicking Generate uses the same formula on a predicted duration.</p>
          <p>Storage will be billed per GB-month on the geometry, meshes and exports you keep (metering is not switched on in this prototype). Deleting a mesh stops its storage charge immediately.</p>
          <p>Solver runs (CalculiX, later Code_Aster) will be billed the same way: core-seconds at a published rate, estimate first.</p>
        </div>
      </div>
      )}
    </div>
  )
}

function NewProjectDialog({ open, onClose, samples, onCreated }: { open: boolean; onClose: () => void; samples: Sample[]; onCreated: (id: string) => void }) {
  const [name, setName] = useState('')
  const [file, setFile] = useState<File | null>(null)
  const [sample, setSample] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [drag, setDrag] = useState(false)
  const inputRef = useRef<HTMLInputElement>(null)
  useEffect(() => { if (open) { setName(''); setFile(null); setSample(null); setError(null) } }, [open])
  const pick = (f: File | null) => { setFile(f); setSample(null); if (f && !name) setName(f.name.replace(/\.[^.]+$/, '')) }
  const create = async () => {
    setBusy(true); setError(null)
    try {
      const p = await api.createProject({ name: name || (sample ? samples.find((s) => s.id === sample)?.name ?? 'Project' : 'Untitled project'), sample })
      if (file) await api.uploadGeometry(p.id, file)
      onCreated(p.id)
    } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  return (
    <Dialog open={open} onClose={onClose} title="New project" width="max-w-2xl"
      footer={<><button className="btn-ghost" onClick={onClose}>Cancel</button><button className="btn-primary" disabled={busy || (!file && !sample)} onClick={create}>{busy ? <Spinner /> : <Plus size={14} />} Create project</button></>}>
      <div className="flex flex-col gap-4">
        <div className="flex flex-col gap-1"><span className="field-label">Project name</span><TextField value={name} onChange={setName} placeholder="e.g. Bracket rev B" /></div>
        <div className={clsx('rounded-xl border-2 border-dashed p-6 flex flex-col items-center gap-2 text-center transition-colors cursor-pointer', drag ? 'border-accent bg-accent-soft' : file ? 'border-success/50 bg-success-soft/40' : 'border-line-2 hover:border-line-3 bg-bg-1')}
          onDragOver={(e) => { e.preventDefault(); setDrag(true) }} onDragLeave={() => setDrag(false)} onDrop={(e) => { e.preventDefault(); setDrag(false); pick(e.dataTransfer.files[0] ?? null) }} onClick={() => inputRef.current?.click()}>
          <input ref={inputRef} type="file" className="hidden" accept=".step,.stp,.iges,.igs,.brep,.brp,.stl,.obj" onChange={(e) => pick(e.target.files?.[0] ?? null)} />
          <FileBox size={26} className={file ? 'text-success' : 'text-fg-4'} />
          {file ? <div className="text-[13px]"><b>{file.name}</b> <span className="text-fg-3">· {fmtBytes(file.size)}</span></div> : <div className="text-[13px] text-fg-2">Drop a CAD file here or click to browse</div>}
          <div className="text-[11.5px] text-fg-4">STEP (preferred) · IGES · BREP · STL (remeshed from the triangulation) · up to 200 MB</div>
        </div>
        <div>
          <div className="field-label mb-1.5">…or start from a sample part</div>
          <div className="grid grid-cols-2 gap-2">
            {samples.map((s) => (
              <button key={s.id} className={clsx('text-left rounded-lg border p-3 transition-colors', sample === s.id ? 'border-accent bg-accent-soft' : 'border-line-2 bg-bg-1 hover:border-line-3')} onClick={() => { setSample(s.id); setFile(null); if (!name) setName(s.name) }}>
                <div className="flex items-center justify-between"><span className="font-medium text-[12.5px]">{s.name}</span><Badge tone={s.difficulty === 'easy' ? 'success' : s.difficulty === 'hard' ? 'danger' : 'warning'}>{s.difficulty}</Badge></div>
                <div className="text-[11.5px] text-fg-3 mt-0.5">{s.description}</div>
              </button>
            ))}
          </div>
        </div>
        {error && <div className="text-danger text-[12px]">{error}</div>}
      </div>
    </Dialog>
  )
}

export { fmtInt }
