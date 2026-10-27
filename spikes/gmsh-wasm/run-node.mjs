// node run-node.mjs out/native-geometry/trace.json [threads]
import { readFileSync } from 'node:fs'
import initialize from '@loumalouomega/gmsh-wasm'
import descriptor from './node_modules/@loumalouomega/gmsh-wasm/dist/gmsh-descriptor.mjs'
import { replay } from './replay.mjs'

const trace = JSON.parse(readFileSync(process.argv[2], 'utf8'))
const threads = process.argv[3] != null ? Number(process.argv[3]) : null
const files = {}
for (const c of trace.calls) {
  const p = c.args.fileName
  if (p && c.fn !== 'write') files[p] = new Uint8Array(readFileSync(p))
}

const log = []
const t = performance.now()
const gmsh = await initialize({ print: (l) => log.push(l), printErr: (l) => log.push(l) })
const loadSeconds = (performance.now() - t) / 1000
// GMSH_OPTIONS='{"Mesh.Algorithm3D":1}' overrides recorded options (diagnostics)
const options = process.env.GMSH_OPTIONS ? JSON.parse(process.env.GMSH_OPTIONS) : null
const report = replay(gmsh, descriptor, trace, files, { threads, options })
report.runtime = `node ${process.version}`
report.wasmGmsh = descriptor.version
report.moduleLoadSeconds = loadSeconds
report.threads = threads ?? trace.threads
report.gmshLogLines = log.length
report.gmshLogSample = log.filter((l) => /Meshing|Done|Info/.test(l)).slice(0, 8)
report.peakHeapMB = gmsh.module.wasmMemory.buffer.byteLength / 2 ** 20
console.log(JSON.stringify(report, null, 1))
process.exit(0)
