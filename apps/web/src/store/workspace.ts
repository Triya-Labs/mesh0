/** Workspace state: project, geometry, selection, mesh settings draft, jobs, meshes and display options. */
import { create } from 'zustand'
import { api, isLocal } from '../lib/api'
import { fmtDuration } from '../lib/format'
import { parseM0B, type MeshBuffers, type Tessellation } from '../lib/m0b'
import { fingerprintOf, withFingerprints } from '../engine/remap'
import { sectionPlane } from '../lib/plane'
import type { PickedNode } from '../lib/nodes'
import { togglePicked } from '../lib/nodes'
import { entitiesBox, type Projection, type StandardView } from '../lib/views'
import { expandSelection, invertSelection, selectOther, type ExpandKind } from '../lib/selectionTools'
import { bodiesOf, resolveScopedControls } from '../lib/scopedControls'
import { restoreBodyStyles, saveBodyStyles, type BodyStyle } from '../lib/bodyStyles'
import { geometryOperations, isVirtualTopologyOp, operationKey, operationsFor } from '../lib/virtualTopology'
import {
  DEFAULT_SETTINGS, uid,
  type EntityRef, type Estimate, type GeometryTopology, type GlobalMeshSettings, type HealingSettings, type InflationControl, type Job, type MappingReport,
  type DefeatureOperation, type GeometryOperation, type MeshSettings, type MeshSummary, type NamedSelection, type SplitOperation, type PricingRates, type Account, type Project, type ProjectDisplay, type RefinementRegion, type SizingControl,
} from '../lib/types'

/** 'node' picks mesh nodes (only with a mesh open); the others pick CAD entities */
export type SelectionMode = 'body' | 'face' | 'edge' | 'vertex' | 'node'
export type InspectorTarget =
  | { kind: 'project' }
  | { kind: 'geometry' }
  | { kind: 'body'; tag: number }
  | { kind: 'entity'; ref: EntityRef }
  | { kind: 'global' }
  | { kind: 'healing' }
  | { kind: 'sizing'; id: string }
  | { kind: 'inflation'; id: string }
  | { kind: 'region'; id: string }
  | { kind: 'selection'; id: string }
  | { kind: 'mesh'; id: string }
  | { kind: 'operation'; id: string }
  | { kind: 'defeature' }

export type DockTab = 'log' | 'statistics' | 'quality' | 'issues'
export type ClipAxis = 'x' | 'y' | 'z' | 'custom'

export interface DisplayState {
  mode: 'geometry' | 'mesh'
  shaded: boolean
  showEdges: boolean
  showMeshEdges: boolean
  transparent: boolean
  showGrid: boolean
  qualityMetric: string | null
  /** Show only the elements whose value of `metric` lies in [lo, hi] (a histogram bin, or the gate-flagged set). */
  isolate: { metric: string; lo: number; hi: number; label: string } | null
  showWorst: boolean
  /** draw a box around every place the repair stage rewrote elements (server, PR-C2); display only */
  showRepair?: boolean
  /** the body whose cuts into sweepable blocks are drawn (server, PR-B4); display only */
  blockPreview?: number | null
  /** draw the two sides of every shell element at half its wall thickness (server, PR-D3); display only, on unless false */
  showShellThickness?: boolean
  clip: { enabled: boolean; axis: ClipAxis; offset: number; flip: boolean; point?: number[] | null; normal?: number[] | null }
  hiddenBodies: number[]
  /** per-body display colour (null = default) and opacity (1 = opaque); display only, never sent to the mesher. Saved
   * with the project (Project.display.body_styles, by body fingerprint) and restored when the geometry loads. */
  bodyStyles: Record<number, BodyStyle>
  /** wireframe render mode: faces / mesh fill are not drawn (feature edges or element edges only) */
  wireframe: boolean
  projection: Projection
}

export type { BodyStyle }

export interface Toast { id: string; kind: 'info' | 'success' | 'error' | 'warning'; title: string; detail?: string }

export const entityKey = (e: EntityRef) => `${e.dim}:${e.tag}`
export const sameEntity = (a: EntityRef | null, b: EntityRef | null) => !!a && !!b && a.dim === b.dim && a.tag === b.tag

interface WorkspaceState {
  projectId: string | null
  project: Project | null
  topology: GeometryTopology | null
  tessellation: Tessellation | null
  geometryLoading: boolean
  geometryError: string | null

  selectionMode: SelectionMode
  selected: EntityRef[]
  hovered: EntityRef | null
  /** entities under the cursor, front to back (for "select other") */
  pickStack: EntityRef[]
  /** a plain left-drag draws a selection box instead of orbiting */
  boxMode: boolean
  inspector: InspectorTarget
  focusRequest: { bbox: number[] | null; nonce: number }
  /** a standard view the camera should turn to (then fit everything) */
  viewRequest: { view: StandardView; nonce: number }
  shortcutsOpen: boolean
  /** mesh nodes picked in node mode */
  pickedNodes: PickedNode[]

  settings: MeshSettings
  settingsDirty: boolean
  settingsRevision: number
  pricing: PricingRates | null
  account: Account | null

  jobs: Record<string, Job>
  activeJobId: string | null
  watchers: Record<string, () => void>

  estimate: Estimate | null
  estimateJobId: string | null
  estimateStale: boolean

  meshes: MeshSummary[]
  activeMeshId: string | null
  meshBuffers: MeshBuffers | null
  meshLoading: { loaded: number; total: number } | null

  display: DisplayState
  dockOpen: boolean
  dockTab: DockTab
  leftOpen: boolean
  rightOpen: boolean
  toasts: Toast[]
  /** shown in the mapping dialog after a Replace or re-heal */
  mappingReport: MappingReport | null
  /** body whose name is being edited in the outline (F2) */
  renamingBody: number | null

  // actions
  openProject(id: string): Promise<void>
  refreshProject(): Promise<void>
  loadGeometry(): Promise<void>
  /** Fetch the topology report again and keep the view, the display buffers and the selection (same entity tags). */
  refreshTopology(): Promise<void>
  reprocess(h: HealingSettings): Promise<void>
  uploadGeometry(file: File): Promise<void>
  setSelectionMode(m: SelectionMode): void
  hover(e: EntityRef | null): void
  select(e: EntityRef | null, additive?: boolean): void
  setSelected(list: EntityRef[]): void
  clearSelection(): void
  setPickStack(list: EntityRef[]): void
  setBoxMode(on: boolean): void
  /** the result of a box selection: added to the selection, or replacing it */
  selectMany(list: EntityRef[], additive: boolean): void
  /** grow the selection: tangent chain, same radius, or same area/length (lib/selectionTools.ts) */
  expandSelection(kind: ExpandKind): void
  /** every visible entity of the current mode that is not selected */
  invertSelection(): void
  /** swap the picked entity under the cursor for the next one behind it; `stack` is the pick stack to use (the context
   * menu passes the one it saw when it opened, because moving onto the menu clears the live one) */
  selectOther(stack?: EntityRef[]): void
  inspect(t: InspectorTarget): void
  focus(bbox: number[] | null): void
  /** frame the given entities (or the selection, or everything when there is none) */
  focusEntities(refs?: EntityRef[]): void
  setView(view: StandardView): void
  setShortcutsOpen(open: boolean): void
  pickNode(n: PickedNode | null, additive?: boolean): void
  toggleBodyHidden(tag: number): void
  /** hide these bodies (H hides the bodies of the selection) */
  hideBodies(tags: number[]): void
  /** show only these bodies; isolating the bodies already shown alone shows everything again */
  isolateBodies(tags: number[]): void
  showAllBodies(): void
  setBodyStyle(tag: number, p: Partial<BodyStyle>): void
  /** bodies owning the current selection (or the body in the Inspector) */
  selectionBodies(): number[]

  updateGlobal(p: Partial<GlobalMeshSettings>): void
  updateHealing(p: Partial<HealingSettings>): void
  addSizing(kind?: SizingControl['kind']): string
  addInflation(): string
  addRegion(shape?: RefinementRegion['shape']): string
  addNamedSelection(): string
  updateSizing(id: string, p: Partial<SizingControl>): void
  updateInflation(id: string, p: Partial<InflationControl>): void
  updateRegion(id: string, p: Partial<RefinementRegion>): void
  updateNamedSelection(id: string, p: Partial<NamedSelection>): void
  removeControl(kind: 'sizing' | 'inflation' | 'region' | 'selection', id: string): void
  /** forget the references a geometry change could not match and clear the outdated flag */
  dismissUnresolved(kind: 'sizing' | 'inflation' | 'selection', id: string): void
  renameBody(tag: number, name: string): void
  setRenamingBody(tag: number | null): void
  /** add a split of the body by the section plane (or its mid-plane); not applied until applyOperations() */
  addSplit(bodyTag: number): string
  updateOperation(id: string, p: Partial<GeometryOperation>): void
  /** server only: add the "suppress strip faces" and "suppress short edges" operations at the limit the topology
   * report suggests (or set the existing ones to it) and rebuild the geometry with them */
  suppressSmallFeatures(): Promise<void>
  removeOperation(id: string): void
  /** replace the defeature steps, save them and rebuild the geometry with them (server) */
  applyDefeature(steps: DefeatureOperation[]): Promise<void>
  /** save the operations and rebuild the geometry with them */
  applyOperations(): Promise<void>
  /** the operations the current geometry was built with (JSON), to tell pending edits apart */
  appliedOperations: string
  showMapping(r: MappingReport | null): void
  assignSelectionTo(kind: 'sizing' | 'inflation' | 'selection', id: string, replace?: boolean): void
  saveSettings(): Promise<void>

  runEstimate(): Promise<void>
  generateMesh(name?: string): Promise<void>
  cancelJob(id: string): Promise<void>
  watchJob(job: Job): void
  loadMeshes(): Promise<void>
  openMesh(id: string | null): Promise<void>
  deleteMesh(id: string): Promise<void>
  renameMesh(id: string, name: string): Promise<void>

  setDisplay(p: Partial<DisplayState>): void
  setClip(p: Partial<DisplayState['clip']>): void
  setDock(open: boolean, tab?: DockTab): void
  togglePanel(side: 'left' | 'right'): void
  toast(t: Omit<Toast, 'id'>): void
  dismissToast(id: string): void
}

let saveTimer: ReturnType<typeof setTimeout> | null = null
/** body styles waiting to be saved (debounced: the opacity slider fires on every step) */
let displaySave: { pid: string; display: ProjectDisplay; timer: ReturnType<typeof setTimeout> } | null = null
function flushDisplay() {
  if (!displaySave) return
  const { pid, display, timer } = displaySave
  clearTimeout(timer)
  displaySave = null
  void api.updateProject(pid, { display }).catch(() => undefined)
}
// a reload or a closed tab right after a colour change still saves it
if (typeof window !== 'undefined') window.addEventListener('pagehide', flushDisplay)
const estimateRevisions: Record<string, number> = {}

const defaultDisplay: DisplayState = {
  mode: 'geometry', shaded: true, showEdges: true, showMeshEdges: true, transparent: false, showGrid: true, qualityMetric: null, isolate: null, showWorst: false,
  clip: { enabled: false, axis: 'z', offset: 0.5, flip: false }, hiddenBodies: [], bodyStyles: {}, wireframe: false, projection: 'perspective',
}

/** Replace the selection; the Inspector follows it unless a control is being edited. */
function applySelection(set: (p: Partial<WorkspaceState>) => void, get: () => WorkspaceState, next: EntityRef[]) {
  set({ selected: next })
  const insp = get().inspector
  const editing = insp.kind === 'sizing' || insp.kind === 'inflation' || insp.kind === 'selection'
  if (editing) return
  const last = next[next.length - 1]
  if (last) set({ inspector: last.dim === 3 && next.length === 1 ? { kind: 'body', tag: last.tag } : { kind: 'entity', ref: last } })
}

export const useWorkspace = create<WorkspaceState>((set, get) => ({
  projectId: null,
  project: null,
  topology: null,
  tessellation: null,
  geometryLoading: false,
  geometryError: null,
  selectionMode: 'face',
  selected: [],
  hovered: null,
  pickStack: [],
  boxMode: false,
  inspector: { kind: 'project' },
  focusRequest: { bbox: null, nonce: 0 },
  viewRequest: { view: 'home', nonce: 0 },
  shortcutsOpen: false,
  pickedNodes: [],
  settings: structuredClone(DEFAULT_SETTINGS),
  settingsDirty: false,
  settingsRevision: 0,
  pricing: null,
  account: null,
  jobs: {},
  activeJobId: null,
  watchers: {},
  estimate: null,
  estimateJobId: null,
  estimateStale: true,
  meshes: [],
  activeMeshId: null,
  meshBuffers: null,
  meshLoading: null,
  display: defaultDisplay,
  dockOpen: true,
  dockTab: 'log',
  leftOpen: true,
  rightOpen: true,
  toasts: [],
  mappingReport: null,
  renamingBody: null,
  appliedOperations: '[]',

  async openProject(id) {
    // tear down previous watchers and any pending autosave of the previous project
    Object.values(get().watchers).forEach((u) => u())
    if (saveTimer) { clearTimeout(saveTimer); saveTimer = null }
    flushDisplay() // body styles belong to the project being left; send them now
    set({
      projectId: id, project: null, topology: null, tessellation: null, geometryError: null, selected: [], hovered: null, inspector: { kind: 'project' },
      jobs: {}, activeJobId: null, watchers: {}, estimate: null, estimateStale: true, meshes: [], activeMeshId: null, meshBuffers: null,
      display: { ...defaultDisplay }, settingsDirty: false, mappingReport: null,
    })
    const project = await api.project(id)
    if (get().projectId !== id) return // the user moved on to another project meanwhile
    set({ project, settings: project.mesh_settings, appliedOperations: opsKey(project.mesh_settings) })
    void api.pricing().then((p) => set({ pricing: p })).catch(() => undefined)
    void api.account().then((a) => set({ account: a })).catch(() => undefined)
    const jobs = await api.jobs(id).catch(() => [] as Job[])
    if (get().projectId !== id) return
    const running = jobs.filter((j) => j.status === 'running' || j.status === 'queued')
    set({ jobs: Object.fromEntries(jobs.map((j) => [j.id, j])) })
    running.forEach((j) => get().watchJob(j))
    if (project.geometry?.status === 'processing' && project.geometry.job_id && !running.find((j) => j.id === project.geometry!.job_id)) {
      // job finished between calls
      await get().refreshProject()
    }
    if (get().project?.geometry?.status === 'ready') await get().loadGeometry()
    await get().loadMeshes()
  },

  async refreshProject() {
    const id = get().projectId
    if (!id) return
    const project = await api.project(id)
    if (get().projectId !== id) return
    const wasReady = get().project?.geometry?.status === 'ready'
    if (displaySave?.pid === id) project.display = displaySave.display // not saved yet: keep the newer local copy
    set({ project })
    if (project.geometry?.status === 'ready' && (!wasReady || !get().topology)) await get().loadGeometry()
  },

  async loadGeometry() {
    const id = get().projectId
    if (!id) return
    set({ geometryLoading: true, geometryError: null })
    try {
      const [topology, buf] = await Promise.all([api.topology(id), api.tessellation(id)])
      if (get().projectId !== id) return
      const tessellation = parseM0B(buf) as Tessellation
      // saved body styles follow their bodies by fingerprint (a re-heal or replace can change the tags)
      const bodyStyles = restoreBodyStyles(get().project?.display, topology)
      set((s) => ({ topology, tessellation, geometryLoading: false, estimateStale: true, display: { ...s.display, bodyStyles } }))
      // operations saved but never applied (e.g. the page was reloaded before Apply) are still pending
      const ids = (l: { id: string }[] | undefined) => (l ?? []).map((o) => o.id).join()
      if (ids(get().settings.operations) !== ids(topology.operations)) set({ appliedOperations: '' })
      // the same for defeature steps (server): every enabled step must be in the report of this geometry
      const reported = new Set((topology.defeature?.steps ?? []).map((d) => d.id))
      if ((get().settings.defeature_steps ?? []).some((d) => d.enabled && !reported.has(d.id))) set({ appliedOperations: '' })
      get().focus(topology.bbox)
      if (get().inspector.kind === 'project') set({ inspector: { kind: 'geometry' } })
    } catch (e) {
      set({ geometryLoading: false, geometryError: (e as Error).message })
    }
  },

  async reprocess(h) {
    const id = get().projectId
    if (!id) return
    await flushSettings(get) // the service re-attaches the saved controls to the new geometry
    try {
      const job = await api.reprocessGeometry(id, h)
      set((s) => ({ settings: { ...s.settings, healing: h }, project: s.project ? { ...s.project, geometry: s.project.geometry ? { ...s.project.geometry, status: 'processing', job_id: job.id } : null } : null }))
      get().watchJob(job)
      get().setDock(true, 'log')
    } catch (e) {
      get().toast({ kind: 'error', title: 'Re-import failed', detail: (e as Error).message })
    }
  },

  async refreshTopology() {
    const id = get().projectId
    if (!id) return
    try {
      const topology = await api.topology(id)
      if (get().projectId === id) set({ topology })
    } catch { /* the report shown stays */ }
  },

  async uploadGeometry(file) {
    const id = get().projectId
    if (!id) return
    await flushSettings(get)
    try {
      const job = await api.uploadGeometry(id, file)
      set({ topology: null, tessellation: null, meshBuffers: null, activeMeshId: null, selected: [], display: { ...get().display, mode: 'geometry' } })
      await get().refreshProject()
      get().watchJob(job)
      get().setDock(true, 'log')
    } catch (e) {
      get().toast({ kind: 'error', title: 'Upload failed', detail: (e as Error).message })
    }
  },

  setSelectionMode(m) {
    if (m === 'node') {
      // node picking works on the mesh: show it, or stay in the current mode when there is none
      if (!get().meshBuffers) return
      set({ selectionMode: m, hovered: null, display: { ...get().display, mode: 'mesh' } })
      return
    }
    set({ selectionMode: m, hovered: null })
  },
  hover(e) { if (!sameEntity(e, get().hovered)) set({ hovered: e }) },
  select(e, additive = false) {
    if (!e) { if (!additive) set({ selected: [] }); return }
    const cur = get().selected
    const idx = cur.findIndex((x) => sameEntity(x, e))
    let next: EntityRef[]
    if (additive) next = idx >= 0 ? cur.filter((_, i) => i !== idx) : [...cur, e]
    else next = idx >= 0 && cur.length === 1 ? [] : [e]
    set({ selected: next })
    const insp = get().inspector
    const editing = insp.kind === 'sizing' || insp.kind === 'inflation' || insp.kind === 'selection'
    if (!editing && next.length) set({ inspector: e.dim === 3 ? { kind: 'body', tag: e.tag } : { kind: 'entity', ref: next[next.length - 1] } })
  },
  setSelected(list) { set({ selected: list }) },
  clearSelection() { set({ selected: [], hovered: null, pickedNodes: [] }) },
  setPickStack(list) {
    const cur = get().pickStack
    if (cur.length === list.length && cur.every((e, i) => sameEntity(e, list[i]))) return
    set({ pickStack: list })
  },
  setBoxMode(on) { set({ boxMode: on }) },
  selectMany(list, additive) {
    const cur = additive ? get().selected : []
    const have = new Set(cur.map((e) => `${e.dim}:${e.tag}`))
    const next = [...cur, ...list.filter((e) => !have.has(`${e.dim}:${e.tag}`))]
    if (!additive || next.length !== cur.length) applySelection(set, get, next)
  },
  expandSelection(kind) {
    const { topology, tessellation, selected, display } = get()
    if (!topology || !tessellation) return
    const next = expandSelection(topology, tessellation, selected, kind, display.hiddenBodies)
    const added = next.length - selected.length
    const what = kind === 'tangent' ? 'tangent faces' : kind === 'radius' ? 'faces with the same radius' : 'entities of the same size'
    if (!selected.some((e) => e.dim === 2 || (kind === 'size' && e.dim === 1))) {
      get().toast({ kind: 'info', title: kind === 'size' ? 'Select a face or an edge first' : 'Select a face first' })
      return
    }
    if (!added) { get().toast({ kind: 'info', title: `No other ${what}` }); return }
    applySelection(set, get, next)
    get().toast({ kind: 'success', title: `Added ${added} ${what}` })
  },
  invertSelection() {
    const { topology, selected, selectionMode, display } = get()
    if (!topology || selectionMode === 'node') return
    applySelection(set, get, invertSelection(topology, selectionMode, selected, display.hiddenBodies))
  },
  selectOther(stack) {
    const r = selectOther(stack ?? get().pickStack, get().selected)
    if (!r) { get().toast({ kind: 'info', title: 'Nothing else under the cursor' }); return }
    applySelection(set, get, r.selected)
    set({ hovered: r.picked })
  },
  inspect(t) { set({ inspector: t }) },
  focus(bbox) { set((s) => ({ focusRequest: { bbox, nonce: s.focusRequest.nonce + 1 } })) },
  hideBodies(tags) {
    if (!tags.length) return
    set((s) => ({ display: { ...s.display, hiddenBodies: [...new Set([...s.display.hiddenBodies, ...tags])] }, hovered: null }))
    const hidden = new Set(get().display.hiddenBodies)
    const left = get().topology ? bodiesOf(get().topology!, get().selected) : []
    if (left.length && left.every((b) => hidden.has(b))) set({ selected: [] })
  },
  isolateBodies(tags) {
    const topo = get().topology
    if (!topo || !tags.length) return
    const want = new Set(tags)
    const others = topo.bodies.map((b) => b.tag).filter((t) => !want.has(t))
    const cur = new Set(get().display.hiddenBodies)
    const already = others.length > 0 && others.every((t) => cur.has(t)) && tags.every((t) => !cur.has(t))
    set((s) => ({ display: { ...s.display, hiddenBodies: already ? [] : others }, hovered: null }))
  },
  showAllBodies() { set((s) => ({ display: { ...s.display, hiddenBodies: [] } })) },
  setBodyStyle(tag, p) {
    set((s) => {
      const cur = s.display.bodyStyles[tag] ?? { color: null, opacity: 1 }
      const next = { ...cur, ...p }
      const styles = { ...s.display.bodyStyles }
      if (next.color === null && next.opacity >= 1) delete styles[tag]
      else styles[tag] = next
      return { display: { ...s.display, bodyStyles: styles } }
    })
    // persist with the project (not MeshSettings: a colour change never marks a mesh out of date)
    const { projectId, project, topology } = get()
    if (!projectId || !project || !topology) return
    const display = saveBodyStyles(get().display.bodyStyles, topology, project.display)
    set({ project: { ...project, display } })
    if (displaySave) clearTimeout(displaySave.timer)
    displaySave = { pid: projectId, display, timer: setTimeout(flushDisplay, 200) }
  },
  selectionBodies() {
    const { topology, selected, inspector } = get()
    if (!topology) return []
    const tags = bodiesOf(topology, selected)
    if (!tags.length && inspector.kind === 'body') return [inspector.tag]
    return tags
  },
  focusEntities(refs) {
    const { topology, selected, meshBuffers } = get()
    const list = refs ?? selected
    const all = meshBuffers?.meta.bbox ?? topology?.bbox ?? null
    get().focus((topology && list.length ? entitiesBox(topology, list) : null) ?? all)
  },
  setView(view) { set((s) => ({ viewRequest: { view, nonce: s.viewRequest.nonce + 1 } })) },
  setShortcutsOpen(open) { set({ shortcutsOpen: open }) },
  pickNode(n, additive = false) {
    if (!n) { if (!additive) set({ pickedNodes: [] }); return }
    set({ pickedNodes: togglePicked(get().pickedNodes, n, additive) })
  },
  toggleBodyHidden(tag) {
    set((s) => {
      const h = s.display.hiddenBodies.includes(tag) ? s.display.hiddenBodies.filter((t) => t !== tag) : [...s.display.hiddenBodies, tag]
      return { display: { ...s.display, hiddenBodies: h } }
    })
  },

  updateGlobal(p) { mutateSettings(set, get, (s) => ({ ...s, global_settings: { ...s.global_settings, ...p } })) },
  updateHealing(p) { mutateSettings(set, get, (s) => ({ ...s, healing: { ...s.healing, ...p } })) },
  addSizing(kind) {
    const { selected, selectionMode, topology } = get()
    const k = kind ?? (selectionMode === 'node' ? 'face' : selectionMode)
    const dim = { body: 3, face: 2, edge: 1, vertex: 0 }[k]
    const entities = selected.filter((e) => e.dim === dim)
    const n = get().settings.sizing_controls.length + 1
    const base = topology ? topology.suggested.max_size : 1
    const c: SizingControl = { id: uid('siz'), name: `${k[0].toUpperCase()}${k.slice(1)} sizing ${n}`, enabled: true, kind: k, entities, element_size: round3(base / 4), growth_rate: 1.2, influence_distance: null, num_divisions: null }
    mutateSettings(set, get, (s) => ({ ...s, sizing_controls: [...s.sizing_controls, c] }))
    set({ inspector: { kind: 'sizing', id: c.id }, selectionMode: k === 'body' ? 'body' : k })
    return c.id
  },
  addInflation() {
    const { selected, topology } = get()
    const faces = selected.filter((e) => e.dim === 2)
    const bodies = selected.filter((e) => e.dim === 3)
    const scope: InflationControl['scope'] = faces.length === 0 && bodies.length > 0 ? 'body' : 'faces'
    const base = topology ? topology.suggested.max_size : 1
    const c: InflationControl = { id: uid('inf'), name: `Inflation ${get().settings.inflation_controls.length + 1}`, enabled: true, scope, entities: scope === 'body' ? bodies : faces, first_layer_thickness: round3(base / 15), growth_rate: 1.2, num_layers: 5, method: 'prism_layers' }
    mutateSettings(set, get, (s) => ({ ...s, inflation_controls: [...s.inflation_controls, c] }))
    set({ inspector: { kind: 'inflation', id: c.id } })
    return c.id
  },
  addRegion(shape = 'sphere') {
    const { topology } = get()
    const bb = topology?.bbox ?? [0, 0, 0, 1, 1, 1]
    const center = [(bb[0] + bb[3]) / 2, (bb[1] + bb[4]) / 2, (bb[2] + bb[5]) / 2]
    const diag = topology?.diagonal ?? 1
    const c: RefinementRegion = { id: uid('reg'), name: `${shape === 'sphere' ? 'Sphere' : 'Box'} of influence ${get().settings.refinement_regions.length + 1}`, enabled: true, shape, center, radius: round3(diag / 8), size: [diag / 5, diag / 5, diag / 5].map(round3), element_size: round3((topology?.suggested.max_size ?? 1) / 4), transition_thickness: null }
    mutateSettings(set, get, (s) => ({ ...s, refinement_regions: [...s.refinement_regions, c] }))
    set({ inspector: { kind: 'region', id: c.id } })
    return c.id
  },
  addNamedSelection() {
    const { selected } = get()
    const c: NamedSelection = { id: uid('sel'), name: `Selection ${get().settings.named_selections.length + 1}`, entities: [...selected], color: null }
    mutateSettings(set, get, (s) => ({ ...s, named_selections: [...s.named_selections, c] }))
    set({ inspector: { kind: 'selection', id: c.id } })
    return c.id
  },
  updateSizing(id, p) { mutateSettings(set, get, (s) => ({ ...s, sizing_controls: s.sizing_controls.map((c) => (c.id === id ? { ...c, ...p } : c)) })) },
  updateInflation(id, p) { mutateSettings(set, get, (s) => ({ ...s, inflation_controls: s.inflation_controls.map((c) => (c.id === id ? { ...c, ...p } : c)) })) },
  updateRegion(id, p) { mutateSettings(set, get, (s) => ({ ...s, refinement_regions: s.refinement_regions.map((c) => (c.id === id ? { ...c, ...p } : c)) })) },
  updateNamedSelection(id, p) { mutateSettings(set, get, (s) => ({ ...s, named_selections: s.named_selections.map((c) => (c.id === id ? { ...c, ...p } : c)) })) },
  removeControl(kind, id) {
    mutateSettings(set, get, (s) => ({
      ...s,
      sizing_controls: kind === 'sizing' ? s.sizing_controls.filter((c) => c.id !== id) : s.sizing_controls,
      inflation_controls: kind === 'inflation' ? s.inflation_controls.filter((c) => c.id !== id) : s.inflation_controls,
      refinement_regions: kind === 'region' ? s.refinement_regions.filter((c) => c.id !== id) : s.refinement_regions,
      named_selections: kind === 'selection' ? s.named_selections.filter((c) => c.id !== id) : s.named_selections,
    }))
    set({ inspector: { kind: 'global' } })
  },
  assignSelectionTo(kind, id, replace = false) {
    const sel = get().selected
    const merge = (cur: EntityRef[], dimFilter?: (d: number) => boolean) => {
      const add = dimFilter ? sel.filter((e) => dimFilter(e.dim)) : sel
      const base = replace ? [] : cur
      const keys = new Set(base.map(entityKey))
      return [...base, ...add.filter((e) => !keys.has(entityKey(e)))]
    }
    if (kind === 'sizing') {
      const c = get().settings.sizing_controls.find((x) => x.id === id)
      if (!c) return
      const dim = { body: 3, face: 2, edge: 1, vertex: 0 }[c.kind]
      get().updateSizing(id, { entities: merge(c.entities, (d) => d === dim) })
    } else if (kind === 'inflation') {
      const c = get().settings.inflation_controls.find((x) => x.id === id)
      if (!c) return
      get().updateInflation(id, { entities: merge(c.entities, (d) => (c.scope === 'body' ? d === 3 : d === 2)) })
    } else {
      const c = get().settings.named_selections.find((x) => x.id === id)
      if (!c) return
      get().updateNamedSelection(id, { entities: merge(c.entities) })
    }
  },
  dismissUnresolved(kind, id) {
    const clear = <T extends { id: string; outdated?: boolean; unresolved?: EntityRef[] }>(list: T[]) => list.map((c) => (c.id === id ? { ...c, outdated: false, unresolved: [] } : c))
    mutateSettings(set, get, (s) => ({
      ...s,
      sizing_controls: kind === 'sizing' ? clear(s.sizing_controls) : s.sizing_controls,
      inflation_controls: kind === 'inflation' ? clear(s.inflation_controls) : s.inflation_controls,
      named_selections: kind === 'selection' ? clear(s.named_selections) : s.named_selections,
    }))
  },
  renameBody(tag, name) {
    const original = get().topology?.bodies.find((b) => b.tag === tag)?.name
    const n = name.trim()
    mutateSettings(set, get, (s) => {
      const rest = (s.body_names ?? []).filter((b) => b.outdated || b.entity.tag !== tag)
      // renaming back to the CAD name (or to nothing) removes the override
      return { ...s, body_names: !n || n === original ? rest : [...rest, { entity: { dim: 3, tag }, name: n }] }
    })
  },
  showMapping(r) { set({ mappingReport: r }) },
  setRenamingBody(tag) { set({ renamingBody: tag }) },
  addSplit(bodyTag) {
    const { topology, display, settings } = get()
    const b = topology?.bodies.find((x) => x.tag === bodyTag)
    const bb = b?.bbox ?? topology?.bbox ?? [0, 0, 0, 1, 1, 1]
    // the section plane when it is on, else the body's mid-plane across its longest side
    let plane = display.clip.enabled && topology ? sectionPlane(display.clip, topology.bbox) : null
    if (!plane) {
      const ext = [bb[3] - bb[0], bb[4] - bb[1], bb[5] - bb[2]]
      const i = ext.indexOf(Math.max(...ext))
      plane = { point: [(bb[0] + bb[3]) / 2, (bb[1] + bb[4]) / 2, (bb[2] + bb[5]) / 2], normal: [0, 1, 2].map((k) => (k === i ? 1 : 0)) }
    }
    const op: SplitOperation = {
      id: uid('op'), name: `Split ${(settings.operations ?? []).length + 1}`, kind: 'split', enabled: true,
      body: { dim: 3, tag: bodyTag, fingerprint: topology ? fingerprintOf(topology, 3, bodyTag) : null },
      point: plane.point.map(round6), normal: plane.normal.map(round6), keep: 'both', scale: topology?.scale_applied ?? 1, outdated: false,
    }
    mutateSettings(set, get, (s) => ({ ...s, operations: [...(s.operations ?? []), op] }))
    set({ inspector: { kind: 'operation', id: op.id } })
    return op.id
  },
  // the list is typed as splits (the browser engine's view); on the server it can hold the virtual-topology kinds too
  updateOperation(id, p) { mutateSettings(set, get, (s) => ({ ...s, operations: (s.operations ?? []).map((o) => (o.id === id ? { ...o, ...p } as SplitOperation : o)) })) },
  async suppressSmallFeatures() {
    const { topology, settings } = get()
    const sug = topology?.suggested.virtual_topology
    if (isLocal || !topology || !sug) return
    if (isBusy(get())) { get().toast({ kind: 'warning', title: 'A job is already running', detail: 'Wait for it to finish or cancel it first.' }); return }
    const fresh = operationsFor(sug, topology.scale_applied, uid)
    const have = geometryOperations(settings).filter(isVirtualTopologyOp)
    // one operation of each kind is enough: an existing one is switched on and set to the suggested limit
    const merged = geometryOperations(settings).map((o) => {
      const f = fresh.find((x) => x.kind === o.kind)
      return isVirtualTopologyOp(o) && f ? { ...f, id: o.id, name: o.name } : o
    })
    const added = fresh.filter((f) => !have.some((o) => o.kind === f.kind))
    // before the splits: the operations run right after healing, whatever their place in the list
    mutateSettings(set, get, (s) => ({ ...s, operations: [...added, ...merged] as SplitOperation[] }))
    set({ inspector: { kind: 'operation', id: (added[0] ?? have[0]).id } })
    await get().applyOperations()
  },
  removeOperation(id) {
    mutateSettings(set, get, (s) => ({ ...s, operations: (s.operations ?? []).filter((o) => o.id !== id) }))
    set({ inspector: { kind: 'geometry' } })
  },
  async applyOperations() {
    await get().reprocess(get().settings.healing)
  },
  async applyDefeature(steps) {
    mutateSettings(set, get, (s) => ({ ...s, defeature_steps: steps }))
    await get().reprocess(get().settings.healing)
  },
  async saveSettings() {
    const { projectId, settings } = get()
    if (!projectId) return
    try {
      await api.putSettings(projectId, settings)
      set({ settingsDirty: false })
    } catch (e) {
      get().toast({ kind: 'error', title: 'Could not save mesh settings', detail: (e as Error).message })
    }
  },

  async runEstimate() {
    const { projectId, settings, settingsRevision } = get()
    if (!projectId || operationsPending(get())) return
    try {
      const job = await api.estimate(projectId, settings)
      set({ estimateJobId: job.id })
      estimateRevisions[job.id] = settingsRevision
      get().watchJob(job)
    } catch (e) {
      get().toast({ kind: 'error', title: 'Estimate failed', detail: (e as Error).message })
    }
  },
  async generateMesh(name) {
    const { projectId, settings, meshes } = get()
    if (!projectId) return
    if (isBusy(get())) { get().toast({ kind: 'warning', title: 'A job is already running', detail: 'Wait for it to finish or cancel it first.' }); return }
    if (operationsPending(get())) { get().toast({ kind: 'warning', title: 'Apply the geometry operations first', detail: 'The geometry operations changed since the geometry was built.' }); return }
    await get().saveSettings()
    try {
      const job = await api.createMesh(projectId, name ?? `Mesh ${meshes.length + 1}`, settings)
      set({ activeJobId: job.id })
      get().watchJob(job)
      get().setDock(true, 'log')
    } catch (e) {
      get().toast({ kind: 'error', title: 'Could not start meshing', detail: (e as Error).message })
    }
  },
  async cancelJob(id) {
    try { await api.cancelJob(id) } catch { /* ignore */ }
  },
  watchJob(job) {
    if (get().watchers[job.id]) return
    /** The project and its new geometry, with the settings the service re-attached to the new entity tags. */
    const takeGeometry = async (j: Job, early = false) => {
      await get().refreshProject()
      const p = get().project
      if ((j.status === 'succeeded' || (early && p?.geometry?.status === 'ready')) && p && !get().settingsDirty) {
        // the controls were re-attached to the new entity tags by the service: take its settings
        set({ settings: p.mesh_settings, settingsRevision: get().settingsRevision + 1, estimateStale: true, appliedOperations: opsKey(p.mesh_settings) })
        const m = p.geometry?.mapping
        if (m && m.job_id === j.id) set({ mappingReport: m })
      }
    }
    set((s) => ({ jobs: { ...s.jobs, [job.id]: job }, activeJobId: job.kind === 'estimate' ? s.activeJobId : job.id }))
    const unsub = api.watchJob(
      job.id,
      (j) => {
        set((s) => ({ jobs: { ...s.jobs, [j.id]: j } }))
        // instanced import (server): the geometry is usable while the job goes on with the interface checks
        if (j.kind === 'geometry' && j.status === 'running' && (j.result as { geometry_ready?: boolean } | null)?.geometry_ready && !earlyGeometry[j.id]) {
          earlyGeometry[j.id] = takeGeometry(j, true).then(() => {
            get().toast({ kind: 'success', title: 'Geometry ready', detail: `${(j.result as { stats?: { faces?: number } })?.stats?.faces ?? ''} faces analysed. Interface checks are still running.` })
          }).catch(() => undefined)
        }
      },
      async (j) => {
        set((s) => {
          const w = { ...s.watchers }
          delete w[j.id]
          return { watchers: w }
        })
        if (j.kind === 'geometry') {
          const early = earlyGeometry[j.id]
          delete earlyGeometry[j.id]
          if (early) {
            // the geometry was taken when it became ready: only the report changes now (interfaces, gaps, warnings)
            await early
            await get().refreshProject()
            if (get().project?.geometry?.status === 'ready') await get().refreshTopology()
            else set({ topology: null, tessellation: null, selected: [] }) // the follow-on stage proved the geometry wrong: the service withdrew it
          } else {
            await takeGeometry(j)
          }
          if (regenerateAfterGeometry) {
            // a retry from the failure diagnostics changed the healing: mesh again once the geometry is rebuilt
            regenerateAfterGeometry = false
            if (j.status === 'succeeded') void get().generateMesh()
          }
          const t = get().topology
          if (j.status === 'succeeded' && early) {
            if (t?.interface_status === 'failed') get().toast({ kind: 'warning', title: 'Interfaces not checked', detail: 'The interface check did not finish. See the geometry warnings.' })
            else get().toast({ kind: 'success', title: 'Interface checks finished', detail: t ? `${t.interfaces.length} interfaces, ${t.gaps.length} gaps` : undefined })
          }
          else if (j.status === 'succeeded') get().toast({ kind: 'success', title: 'Geometry ready', detail: `${(j.result as { stats?: { faces?: number } })?.stats?.faces ?? ''} faces analysed` })
          else if (j.status === 'failed') get().toast({ kind: 'error', title: 'Geometry processing failed', detail: j.error ?? undefined })
        } else if (j.kind === 'estimate') {
          if (j.status === 'succeeded') {
            // settings changed while the estimate ran: show it, but keep it marked stale so a fresh one follows
            const stale = estimateRevisions[j.id] !== undefined && estimateRevisions[j.id] !== get().settingsRevision
            delete estimateRevisions[j.id]
            set({ estimate: (j.result as { estimate: Estimate }).estimate, estimateStale: stale })
          }
          else if (j.status === 'failed') { set({ estimateStale: false }); get().toast({ kind: 'error', title: 'Estimate failed', detail: j.error ?? undefined }) }
          else if (j.status === 'cancelled' && get().estimateJobId === j.id) set({ estimateStale: false })
        } else if (j.kind === 'mesh') {
          if (j.status === 'succeeded') {
            const mid = (j.result as { mesh_id?: string })?.mesh_id
            await get().loadMeshes()
            if (mid) await get().openMesh(mid)
            get().toast({ kind: 'success', title: 'Mesh generated', detail: isLocal ? `${j.message} · ${fmtDuration(j.wall_seconds)} on this device` : `${j.message} · ${j.cost_credits?.toFixed(2)} credits` })
            const g = get().meshes.find((m) => m.id === mid)?.gates
            if (g?.verdict === 'fail') get().toast({ kind: 'warning', title: 'Mesh fails a quality gate', detail: `${g.failed_elements.toLocaleString()} elements must be fixed before solving. See the quality report.` })
            get().setDock(true, 'quality')
            await get().refreshProject()
            void api.account().then((a) => set({ account: a })).catch(() => undefined)
          } else if (j.status === 'failed') {
            get().toast({ kind: 'error', title: 'Meshing failed', detail: j.error ?? undefined })
            get().setDock(true, 'log')
          }
        }
      },
    )
    set((s) => ({ watchers: { ...s.watchers, [job.id]: unsub } }))
  },
  async loadMeshes() {
    const id = get().projectId
    if (!id) return
    const meshes = await api.meshes(id)
    set({ meshes })
  },
  async openMesh(id) {
    const pid = get().projectId
    if (!pid) return
    // node ids belong to one mesh
    set({ pickedNodes: [], ...(!id && get().selectionMode === 'node' ? { selectionMode: 'face' as const } : {}) })
    if (!id) { set({ activeMeshId: null, meshBuffers: null, display: { ...get().display, mode: 'geometry' } }); return }
    set({ activeMeshId: id, meshLoading: { loaded: 0, total: 0 }, inspector: { kind: 'mesh', id }, display: { ...get().display, isolate: null } })
    try {
      const buf = await api.meshBuffer(pid, id, (loaded, total) => { if (get().activeMeshId === id) set({ meshLoading: { loaded, total } }) })
      if (get().activeMeshId !== id || get().projectId !== pid) return // a different mesh was opened meanwhile
      const parsed = parseM0B(buf) as MeshBuffers
      set({ meshBuffers: parsed, meshLoading: null, display: { ...get().display, mode: 'mesh' } })
    } catch (e) {
      if (get().activeMeshId !== id) return
      set({ meshLoading: null })
      get().toast({ kind: 'error', title: 'Could not load mesh', detail: (e as Error).message })
    }
  },
  async deleteMesh(id) {
    const pid = get().projectId
    if (!pid) return
    await api.deleteMesh(pid, id)
    if (get().activeMeshId === id) await get().openMesh(null)
    await get().loadMeshes()
    await get().refreshProject()
    set({ inspector: { kind: 'global' } })
  },
  async renameMesh(id, name) {
    const pid = get().projectId
    if (!pid) return
    await api.renameMesh(pid, id, name)
    await get().loadMeshes()
  },

  setDisplay(p) { set((s) => ({ display: { ...s.display, ...p } })) },
  setClip(p) { set((s) => ({ display: { ...s.display, clip: { ...s.display.clip, ...p } } })) },
  setDock(open, tab) { set((s) => ({ dockOpen: open, dockTab: tab ?? s.dockTab })) },
  togglePanel(side) { set((s) => (side === 'left' ? { leftOpen: !s.leftOpen } : { rightOpen: !s.rightOpen })) },
  toast(t) {
    const id = uid('toast')
    set((s) => ({ toasts: [...s.toasts, { ...t, id }] }))
    setTimeout(() => get().dismissToast(id), t.kind === 'error' ? 9000 : 5000)
  },
  dismissToast(id) { set((s) => ({ toasts: s.toasts.filter((t) => t.id !== id) })) },
}))

function round3(v: number) { return Number(v.toPrecision(3)) }
function round6(v: number) { return Math.abs(v) < 1e-12 ? 0 : Number(v.toPrecision(6)) }

/** The parts of the operations that change the geometry (not the outdated flag or the resolved tag). */
function opsKey(s: MeshSettings): string {
  const splits = geometryOperations(s).map(operationKey)
  const steps = s.defeature_steps ?? []
  if (!steps.length) return JSON.stringify(splits)
  // defeature steps (server): what they remove, not the face signatures the service refreshes after each rebuild
  return JSON.stringify([splits, steps.filter((d) => d.enabled).map((d) => [d.id, d.feature, d.max_size ?? null, d.engine ?? 'auto', d.max_volume_change_percent ?? 0.5, d.faces.length])])
}

/** True when the operations were edited since the geometry was built with them. */
export const operationsPending = (s: Pick<WorkspaceState, 'settings' | 'appliedOperations'>): boolean => opsKey(s.settings) !== s.appliedOperations

function mutateSettings(
  set: (p: Partial<WorkspaceState>) => void,
  get: () => WorkspaceState,
  fn: (s: MeshSettings) => MeshSettings,
) {
  // every new entity reference gets its fingerprint, so it can be found again after a geometry change
  // controls scoped by a named selection follow the set's current entities
  const next = withFingerprints(resolveScopedControls(fn(get().settings)), get().topology)
  set({ settings: next, settingsDirty: true, estimateStale: true, settingsRevision: get().settingsRevision + 1 })
  if (saveTimer) clearTimeout(saveTimer)
  saveTimer = setTimeout(() => void get().saveSettings(), 800)
}

let regenerateAfterGeometry = false
/** Geometry jobs whose output was taken while they still ran (instanced import): job id -> that load. */
const earlyGeometry: Record<string, Promise<void> | undefined> = {}
/** Generate a mesh as soon as the geometry job that is about to start (or running) succeeds. */
export function regenerateAfterNextGeometry() { regenerateAfterGeometry = true }

/** Save pending settings now (instead of after the autosave delay). */
async function flushSettings(get: () => WorkspaceState) {
  if (saveTimer) { clearTimeout(saveTimer); saveTimer = null }
  if (get().settingsDirty) await get().saveSettings()
}

/** Body name with the user's rename (F2) on top of the CAD name. */
export function displayBodyName(s: Pick<WorkspaceState, 'settings'>, tag: number, fallback: string): string {
  const o = (s.settings.body_names ?? []).find((b) => !b.outdated && b.entity.tag === tag)
  return o?.name || fallback
}

/** Entities highlighted by the control currently open in the inspector (rendered with a tint). */
const EMPTY_ENTITIES: EntityRef[] = []
export function controlEntities(s: WorkspaceState): EntityRef[] {
  // selectors must return stable references when nothing changed (zustand / useSyncExternalStore)
  const i = s.inspector
  if (i.kind === 'sizing') return s.settings.sizing_controls.find((c) => c.id === i.id)?.entities ?? EMPTY_ENTITIES
  if (i.kind === 'inflation') return s.settings.inflation_controls.find((c) => c.id === i.id)?.entities ?? EMPTY_ENTITIES
  if (i.kind === 'selection') return s.settings.named_selections.find((c) => c.id === i.id)?.entities ?? EMPTY_ENTITIES
  return EMPTY_ENTITIES
}

export const activeJob = (s: WorkspaceState): Job | null => (s.activeJobId ? s.jobs[s.activeJobId] ?? null : null)
export const isBusy = (s: WorkspaceState): boolean => Object.values(s.jobs).some((j) => j.kind !== 'estimate' && (j.status === 'running' || j.status === 'queued'))
