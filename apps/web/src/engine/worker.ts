/// <reference lib="webworker" />
/** One job per worker: the browser equivalent of the service's process-per-job isolation. gmsh keeps global state and
 * can leave its mesher locked after a failure, so the page terminates the worker when the job ends. */
import type { Gmsh } from './gmsh.ts'
import type { EngineMessage, EngineRequest, EngineResult } from './protocol.ts'
import { runGeometry } from './geometry.ts'
import { crashMessage } from './geometryIo.ts'
import { runMeasure } from './measure.ts'
import { exportMesh, runMesh } from './mesh.ts'

declare const self: DedicatedWorkerGlobalScope

const post = (m: EngineMessage, transfer: Transferable[] = []) => self.postMessage(m, transfer)

/** gmsh-wasm's .wasm, joined from the parts vite.config.ts splits it into (static hosts cap file sizes). */
async function wasmBytes(base: string): Promise<Uint8Array<ArrayBuffer>> {
  const manifest = (await (await fetch(`${base}wasm.json`)).json()) as { bytes: number; parts: string[] }
  const parts = await Promise.all(manifest.parts.map(async (p) => {
    const res = await fetch(`${base}${p}`)
    if (!res.ok) throw new Error(`Could not load the mesher (${p}: HTTP ${res.status})`)
    return new Uint8Array(await res.arrayBuffer())
  }))
  const out = new Uint8Array(manifest.bytes)
  let o = 0
  for (const p of parts) { out.set(p, o); o += p.byteLength }
  if (o !== manifest.bytes) throw new Error('Could not load the mesher (incomplete download)')
  return out
}

/** gmsh-wasm is served as-is under <base>/gmsh/ (vite.config.ts): its pthread workers resolve next to it, and they get
 * the compiled module from this instance, so only this one instantiation needs the joined bytes. */
async function loadGmsh(): Promise<Gmsh> {
  const base = new URL(`${import.meta.env.BASE_URL}gmsh/`, self.location.href).href
  const [mod, bytes] = await Promise.all([
    import(/* @vite-ignore */ `${base}gmsh.mjs`) as Promise<{ initialize: (o: object) => Promise<Gmsh> }>,
    wasmBytes(base),
  ])
  return mod.initialize({
    instantiateWasm(imports: WebAssembly.Imports, receive: (instance: WebAssembly.Instance, module: WebAssembly.Module) => void) {
      WebAssembly.instantiate(bytes, imports).then((r) => receive(r.instance, r.module), (e) => post({ type: 'error', error: `Could not start the mesher: ${e}` }))
      return {}
    },
    print: (line: string) => post({ type: 'gmsh', line }),
    printErr: (line: string) => post({ type: 'gmsh', line }),
  })
}

self.onmessage = async ({ data: req }: MessageEvent<EngineRequest>) => {
  const emit = {
    progress: (progress: number, phase: string, message = '') => post({ type: 'progress', progress, phase, message }),
    log: (text: string, level: 'info' | 'warning' | 'error' | 'debug' = 'info') => post({ type: 'log', level, text }),
  }
  try {
    emit.progress(1, 'starting', 'Loading the mesher')
    const gmsh = await loadGmsh()
    const t0 = performance.now()
    let result: EngineResult
    let transfer: Transferable[] = []
    if (req.kind === 'geometry') {
      const output = runGeometry(gmsh, { filename: req.filename, source: req.source, healing: req.healing, operations: req.operations ?? [], threads: 1 }, emit)
      result = { kind: 'geometry', output, seconds: (performance.now() - t0) / 1000 }
      transfer = [output.tessellation]
    } else if (req.kind === 'measure') {
      result = { kind: 'measure', measurement: runMeasure(gmsh, req) }
    } else if (req.kind === 'export') {
      const data = exportMesh(gmsh, req.msh, req.format)
      result = { kind: 'export', data }
      transfer = [data.buffer]
    } else {
      const out = runMesh(gmsh, { filename: req.filename, source: req.source, settings: req.settings, mode: req.kind, bodyNames: req.bodyNames, meshName: req.meshName, units: req.units }, emit)
      if (out.mode === 'mesh') {
        result = { kind: 'mesh', summary: out.summary, buffer: out.buffer, inp: new Blob(out.inp, { type: 'text/plain' }), msh: out.msh, seconds: out.seconds }
        transfer = [out.buffer, ...(out.msh ? [out.msh.buffer] : [])]
      } else {
        result = { kind: 'estimate', estimate: out.estimate, warnings: out.warnings, seconds: out.seconds }
      }
    }
    post({ type: 'result', result }, transfer)
  } catch (e) {
    const err = e as Error
    post({ type: 'error', error: crashMessage(req.kind, e) ?? err?.message ?? String(e), stack: err?.stack })
  }
}

