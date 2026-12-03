/** Fill partial settings with the defaults of services/mesher/mesh0_mesher/models.py (pydantic does this server-side). */
import { DEFAULT_GLOBAL, DEFAULT_HEALING, uid } from '../lib/types.ts'
import type { BodyGroup, BodyName, HealingSettings, SplitOperation, InflationControl, MeshSettings, NamedSelection, RefinementRegion, SizingControl, VirtualTopology } from '../lib/types.ts'

type Partial2<T> = { [K in keyof T]?: T[K] extends (infer U)[] ? Partial<U>[] : T[K] extends object ? Partial<T[K]> : T[K] }
export type MeshSettingsInput = Partial2<MeshSettings>

export function healingWithDefaults(h?: Partial<HealingSettings>): HealingSettings {
  const out = { ...DEFAULT_HEALING, ...(h ?? {}) }
  out.body_groups = ((out.body_groups ?? []) as Partial<BodyGroup>[]).map((g): BodyGroup => ({
    id: uid('grp'), name: 'Group', bodies: [], scale: 1, outdated: false, unresolved: [], ...g,
  }))
  return out
}

export function withDefaults(s: MeshSettingsInput = {}): MeshSettings {
  return {
    global_settings: { ...DEFAULT_GLOBAL, ...(s.global_settings ?? {}) },
    healing: healingWithDefaults(s.healing),
    sizing_controls: (s.sizing_controls ?? []).map((c): SizingControl => ({
      id: uid('siz'), name: 'Sizing', enabled: true, kind: 'face', entities: [], element_size: 1.0, growth_rate: 1.2, influence_distance: null, num_divisions: null, ...c,
    })),
    inflation_controls: (s.inflation_controls ?? []).map((c): InflationControl => ({
      id: uid('inf'), name: 'Inflation', enabled: true, scope: 'faces', entities: [], first_layer_thickness: 0.2, growth_rate: 1.2, num_layers: 5, method: 'prism_layers', ...c,
    })),
    refinement_regions: (s.refinement_regions ?? []).map((c): RefinementRegion => ({
      id: uid('reg'), name: 'Refinement region', enabled: true, shape: 'sphere', center: [0, 0, 0], radius: 10, size: [10, 10, 10], element_size: 1.0, transition_thickness: null, ...c,
    })),
    named_selections: (s.named_selections ?? []).map((c): NamedSelection => ({ id: uid('sel'), name: 'Selection', entities: [], color: null, ...c })),
    virtual_topology: (s.virtual_topology ?? []).map((c): VirtualTopology => ({ id: uid('vt'), name: 'Virtual face', dim: 2, tags: [], ...c })),
    bodies: s.bodies ?? [],
    body_names: (s.body_names ?? []) as BodyName[],
    operations: ((s.operations ?? []) as Partial<SplitOperation>[]).map((o): SplitOperation => ({
      id: uid('op'), name: 'Split', kind: 'split', enabled: true, body: { dim: 3, tag: -1 }, point: [0, 0, 0], normal: [0, 0, 1], keep: 'both', scale: 1, outdated: false, ...o,
    })),
  }
}
