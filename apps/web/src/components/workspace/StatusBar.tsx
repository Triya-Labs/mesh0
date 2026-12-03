import { useEffect, useState } from 'react'
import { api, isLocal } from '../../lib/api'
import { useWorkspace } from '../../store/workspace'
import { Kbd } from '../ui'

export function StatusBar() {
  const [health, setHealth] = useState<{ gmsh: string; cpus: number } | null>(null)
  const [err, setErr] = useState(false)
  const topology = useWorkspace((s) => s.topology)
  const settingsDirty = useWorkspace((s) => s.settingsDirty)
  const mode = useWorkspace((s) => s.selectionMode)
  useEffect(() => { api.health().then((h) => { setHealth(h); setErr(false) }).catch(() => setErr(true)) }, [])
  return (
    <div className="h-6 shrink-0 flex items-center gap-4 px-3 text-[11px] text-fg-4 border-t border-line-1 bg-bg-1">
      <span className="flex items-center gap-1.5"><span className={`size-1.5 rounded-full ${err ? 'bg-danger' : health ? 'bg-success' : 'bg-fg-4'}`} />{err ? 'mesher offline' : health ? (isLocal ? `gmsh ${health.gmsh} · on this device` : `gmsh ${health.gmsh} · ${health.cpus} cores`) : 'connecting…'}</span>
      {topology && <span>units {topology.units} · {topology.stats.bodies} bodies · {topology.stats.faces} faces</span>}
      <span className="capitalize">{mode} selection</span>
      <div className="flex-1" />
      <span className="flex items-center gap-1">{settingsDirty ? 'saving…' : 'settings saved'}</span>
      <span className="hidden lg:flex items-center gap-1"><Kbd>F</Kbd> fit <Kbd>X</Kbd> section <Kbd>⇧G</Kbd> generate <Kbd>1-5</Kbd> select mode <Kbd>Esc</Kbd> clear <Kbd>?</Kbd> all shortcuts</span>
    </div>
  )
}
