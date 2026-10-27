// Module worker: one gmsh-wasm instance per job, the browser equivalent of the per-job Python process.
import initialize from '../node_modules/@loumalouomega/gmsh-wasm/dist/gmsh.mjs'
import descriptor from '../node_modules/@loumalouomega/gmsh-wasm/dist/gmsh-descriptor.mjs'
import { replay } from '../replay.mjs'

self.onmessage = async ({ data: { traceUrl, files: fileUrls, threads } }) => {
  try {
    const trace = await (await fetch(traceUrl)).json()
    const files = {}
    for (const c of trace.calls) {
      const p = c.args.fileName
      if (p && c.fn !== 'write' && !files[p]) {
        const name = p.slice(p.lastIndexOf('/') + 1)
        files[p] = new Uint8Array(await (await fetch(fileUrls[name])).arrayBuffer())
      }
    }
    let lines = 0
    const t = performance.now()
    const gmsh = await initialize({
      // gmsh's terminal log is how the service derives phase/percent; here it is a callback
      print: (l) => { lines++; if (/^Info\s*:\s*(Meshing|Done|Optimiz)/.test(l)) self.postMessage({ log: l }) },
      printErr: () => { lines++ },
    })
    const moduleLoadSeconds = (performance.now() - t) / 1000
    const report = replay(gmsh, descriptor, trace, files, { threads })
    Object.assign(report, {
      runtime: navigator.userAgent, wasmGmsh: descriptor.version, moduleLoadSeconds, threads: threads ?? trace.threads,
      gmshLogLines: lines, peakHeapMB: gmsh.module.wasmMemory.buffer.byteLength / 2 ** 20,
      crossOriginIsolated: self.crossOriginIsolated, hardwareConcurrency: navigator.hardwareConcurrency,
    })
    self.postMessage({ report })
  } catch (e) {
    self.postMessage({ error: String(e?.stack ?? e) })
  }
}
