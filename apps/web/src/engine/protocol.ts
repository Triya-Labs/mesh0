/** Messages between the page (local/jobs.ts) and the engine worker (engine/worker.ts). */
import type { EntityRef, HealingSettings, Measurement, MeshSettings, SplitOperation } from '../lib/types.ts'
import type { GeometryOutput } from './geometry.ts'
import type { ExportFormat, MeshResultSummary, RawEstimate } from './mesh.ts'

export type EngineRequest =
  | { kind: 'geometry'; filename: string; source: Uint8Array; healing: HealingSettings; operations?: SplitOperation[] }
  | { kind: 'mesh' | 'estimate'; filename: string; source: Uint8Array; settings: MeshSettings; bodyNames: Record<number, string>; meshName: string; units: string }
  | { kind: 'export'; msh: Uint8Array; format: Exclude<ExportFormat, 'inp' | 'msh'> }
  | { kind: 'measure'; filename: string; source: Uint8Array; healing: HealingSettings; a: EntityRef; b: EntityRef; operations?: SplitOperation[] }

export type EngineResult =
  | { kind: 'geometry'; output: GeometryOutput; seconds: number }
  | { kind: 'mesh'; summary: MeshResultSummary; buffer: ArrayBuffer; inp: Blob; msh: Uint8Array | null; seconds: number }
  | { kind: 'estimate'; estimate: RawEstimate; warnings: string[]; seconds: number }
  | { kind: 'export'; data: Uint8Array }
  | { kind: 'measure'; measurement: Measurement }

export type EngineMessage =
  | { type: 'progress'; progress: number; phase: string; message: string }
  | { type: 'log'; level: 'info' | 'warning' | 'error' | 'debug'; text: string }
  | { type: 'gmsh'; line: string }
  | { type: 'result'; result: EngineResult }
  | { type: 'error'; error: string; stack?: string }
