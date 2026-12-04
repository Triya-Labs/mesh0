/** Settings the browser engine actually meshes with (PWA only; the service keeps the user's settings).
 *
 * gmsh-wasm's HXT 3D mesher can hit a WebAssembly "memory access out of bounds" trap. In Node that error is catchable
 * and the engine's HXT -> Delaunay retry recovers, but in Chromium the trap kills the renderer and the whole tab dies
 * before the retry runs (QA audit F-30, PR-07). So in the browser every 3D mesh uses Delaunay, on one thread.
 *
 * One thread without HXT is reproducible run to run, so every browser mesh reports `deterministic: true` in its summary
 * (engine/sizing.ts runsDeterministic), with the threads and 3D algorithm it actually used (F-37, D6). A user-chosen
 * Frontal 3D stays Frontal unless the settings ask for deterministic mode, which means Delaunay in both engines. */
import type { MeshSettings } from '../lib/types.ts'

export const BROWSER_DELAUNAY_WARNING =
  'On this device the 3D mesh uses the Delaunay algorithm instead of HXT: HXT can crash the browser tab. Use the server for HXT.'

export interface BrowserMeshSettings { settings: MeshSettings; warnings: string[] }

export function browserMeshSettings(settings: MeshSettings): BrowserMeshSettings {
  const gs = settings.global_settings
  const hxt = gs.algorithm_3d === 'hxt'
  return {
    // one browser thread: gmsh-wasm's OpenMP threads do not speed meshing up (spikes/gmsh-wasm)
    settings: { ...settings, global_settings: { ...gs, threads: 1, ...(hxt ? { algorithm_3d: 'delaunay' as const } : {}) } },
    warnings: hxt ? [BROWSER_DELAUNAY_WARNING] : [],
  }
}
