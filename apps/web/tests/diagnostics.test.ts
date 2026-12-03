/** Failure diagnostics: a mesh that cannot be made names the failing entities, in the browser engine and the
 * Python workers alike (engine/diagnostics.ts against worker/diagnostics.py). */
import initialize from '@loumalouomega/gmsh-wasm'
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { diagnose } from '../src/engine/diagnostics.ts'
import type { Gmsh } from '../src/engine/gmsh.ts'
import { runMesh } from '../src/engine/mesh.ts'
import type { EngineMessage } from '../src/engine/protocol.ts'
import { withDefaults } from '../src/engine/settings.ts'
import { manager, setWorkerFactory } from '../src/local/jobs.ts'
import type { Job, JobDiagnostics, JobLogLine } from '../src/lib/types.ts'
import { runGeometry } from '../src/engine/geometry.ts'
import { PYTHON_SKIP, newGmsh, python, quiet, sample } from './helpers.ts'

/** Run the engine in this process and replay what it said through the job manager, like the browser worker does. */
async function failedMeshJob(name: string): Promise<Job> {
  const messages: EngineMessage[] = []
  const gmsh = (await initialize({ print: (line: string) => messages.push({ type: 'gmsh', line }), printErr: (line: string) => messages.push({ type: 'gmsh', line }) })) as Gmsh
  const emit = { progress: (progress: number, phase: string, message = '') => messages.push({ type: 'progress', progress, phase, message }), log: (text: string, level: JobLogLine['level'] = 'info') => messages.push({ type: 'log', level, text }) }
  const s = withDefaults({ global_settings: { element_order: 1, threads: 1 } })
  assert.throws(() => runMesh(gmsh, { filename: `${name}.step`, source: sample(`${name}.step`), settings: s, mode: 'mesh', bodyNames: {}, meshName: 't' }, emit), (e: Error) => {
    messages.push({ type: 'error', error: e.message })
    return true
  })
  setWorkerFactory(() => {
    const w = { onmessage: null as ((e: { data: EngineMessage }) => void) | null, onerror: null, postMessage() { setTimeout(() => { for (const m of messages) w.onmessage?.({ data: m }) }, 1) }, terminate() {} }
    return w as unknown as Worker
  })
  const job = manager.newJob('prj_diag', 'mesh')
  await new Promise<void>((resolve) => manager.start(job, { kind: 'export', msh: new Uint8Array(1), format: 'vtk' }, () => resolve()))
  await new Promise((r) => setTimeout(r, 0))
  return manager.get(job.id)!
}

const pyDiagnose = (cases: { error: string | null; log: Pick<JobLogLine, 'level' | 'text'>[] }[]) => python(
  'import json, sys\nfrom mesh0_mesher.worker.diagnostics import diagnose\n'
  + 'print(json.dumps([diagnose(c["error"], [(l["level"], l["text"]) for l in c["log"]]) for c in json.load(sys.stdin)]))', cases) as JobDiagnostics[]

test('the self-intersecting sample fails and the pierced bottom face is named', async () => {
  const job = await failedMeshJob('self_intersecting')
  assert.equal(job.status, 'failed')
  const d = (job.result as { diagnostics: JobDiagnostics }).diagnostics
  assert.equal(d.category, 'intersection')
  // the faces that intersect contain the reported point (the bottom face, z = 0, and the side faces piercing it)
  const { gmsh } = await newGmsh()
  const topo = runGeometry(gmsh, { filename: 'self_intersecting.step', source: sample('self_intersecting.step'), healing: withDefaults().healing }, quiet).topology
  const named = d.entities.filter((e) => e.dim === 2).map((e) => e.tag)
  assert.ok(named.length && d.point && Math.abs(d.point[2]) < 1e-6, JSON.stringify(d))
  for (const t of named) {
    const bb = topo.faces.find((f) => f.tag === t)!.bbox
    for (let k = 0; k < 3; k++) assert.ok(bb[k] - 1e-6 <= d.point![k] && d.point![k] <= bb[k + 3] + 1e-6, `face ${t} does not contain the point`)
  }
  assert.match(d.message, new RegExp(`surface ${named[0]}\\b`))
  if (!PYTHON_SKIP) {
    // the Python rules read this browser log to the same result
    assert.deepEqual(pyDiagnose([{ error: job.error, log: job.log }])[0], d)
  }
})

const CASES: { error: string | null; log: Pick<JobLogLine, 'level' | 'text'>[] }[] = [
  { error: 'Meshing failed', log: [{ level: 'info', text: 'Meshing 1D...' }, { level: 'info', text: 'Done meshing 1D (Wall 0.01s, CPU 0.01s)' }, { level: 'info', text: 'Meshing 2D...' }, { level: 'info', text: '[ 40%] Meshing surface 12 (BSpline surface, Frontal-Delaunay)' }] },
  { error: 'Error: crashed', log: [{ level: 'info', text: 'Meshing 1D...' }, { level: 'info', text: '[ 10%] Meshing curve 7 (Line)' }] },
  { error: null, log: [{ level: 'info', text: 'Meshing 3D...' }, { level: 'warning', text: 'No elements in volume 3' }, { level: 'info', text: 'Done meshing 3D' }] },
  { error: 'Volume meshing failed: Invalid boundary mesh (overlapping facets) on surface 7 surface 9', log: [{ level: 'info', text: 'Meshing 3D...' }] },
  { error: 'Unable to recover the edge 1234 on curve 5 (on surface 3)', log: [] },
  { error: 'Volume meshing failed: left 3 near-degenerate tetrahedra with gamma < 0.001', log: [{ level: 'info', text: 'Meshing 3D...' }, { level: 'info', text: 'Done meshing 3D' }] },
  { error: 'Volume meshing failed: HXT 3D mesh failed', log: [{ level: 'info', text: 'Meshing 3D...' }, { level: 'warning', text: 'Inflation failed on body 2: whatever' }] },
  { error: 'RuntimeError: something else', log: [] },
]

test('the rules: categories and entities', () => {
  const d = CASES.map((c) => diagnose(c.error, c.log))
  assert.deepEqual(d.map((x) => x.category), ['surface', 'curve', 'empty_volume', 'intersection', 'boundary_recovery', 'slivers', 'volume', 'other'])
  assert.deepEqual(d[0].entities, [{ dim: 2, tag: 12 }])
  assert.deepEqual(d[1].entities, [{ dim: 1, tag: 7 }])
  assert.deepEqual(d[2].entities, [{ dim: 3, tag: 3 }])
  assert.deepEqual(d[3].entities, [{ dim: 2, tag: 7 }, { dim: 2, tag: 9 }])
  assert.deepEqual(d[4].entities, [{ dim: 1, tag: 5 }, { dim: 2, tag: 3 }])
  assert.deepEqual(d[7].entities, [])
})

test('parity with the Python rules', { skip: PYTHON_SKIP }, () => {
  assert.deepEqual(pyDiagnose(CASES), CASES.map((c) => diagnose(c.error, c.log)))
})
