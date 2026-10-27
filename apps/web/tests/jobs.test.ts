/** The in-browser job manager (src/local/jobs.ts) with a fake engine worker. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import type { EngineMessage } from '../src/engine/protocol.ts'
import { manager, setWorkerFactory } from '../src/local/jobs.ts'
import type { Job } from '../src/lib/types.ts'

/** A worker that replies with `messages` after the request arrives, or never (for cancellation tests). */
function fakeWorker(messages: EngineMessage[] | null) {
  const w = {
    onmessage: null as ((e: { data: EngineMessage }) => void) | null,
    onerror: null,
    terminated: false,
    postMessage() { if (messages) setTimeout(() => { for (const m of messages) w.onmessage?.({ data: m }) }, 5) },
    terminate() { w.terminated = true },
  }
  return w
}
const RESULT: EngineMessage = { type: 'result', result: { kind: 'export', data: new Uint8Array(1) } }
const req = { kind: 'export', msh: new Uint8Array(1), format: 'vtk' } as const

test('nobody sees the final status before the completion callback has stored the results', async () => {
  setWorkerFactory(() => fakeWorker([{ type: 'gmsh', line: 'Info    : Meshing 3D...' }, RESULT]) as unknown as Worker)
  const job = manager.newJob('prj_a', 'mesh')
  const seen: string[] = []
  manager.watch(job.id, (j) => seen.push(j.status))
  let stored = false
  const finished = new Promise<void>((resolve) => {
    manager.start(job, req, async (j, _result, status) => {
      assert.equal(status, 'succeeded')
      // while results are being written the job still reads as running, for listeners and for get()/running()
      assert.equal(manager.get(j.id)!.status, 'running')
      assert.equal(manager.running('prj_a', 'mesh').length, 1)
      await new Promise((r) => setTimeout(r, 20))
      stored = true
      resolve()
    })
  })
  await finished
  await new Promise((r) => setTimeout(r, 0))
  assert.ok(stored)
  assert.equal(manager.get(job.id)!.status, 'succeeded')
  assert.equal(seen.at(-1), 'succeeded')
  assert.ok(seen.slice(0, -1).every((s) => s === 'running'))
  assert.ok(manager.get(job.id)!.progress === 100)
})

test('cancelling runs the completion callback and terminates the worker', async () => {
  const w = fakeWorker(null)
  setWorkerFactory(() => w as unknown as Worker)
  const job = manager.newJob('prj_b', 'geometry')
  const outcome = new Promise<Job['status']>((resolve) => manager.start(job, req, (_j, _r, status) => resolve(status)))
  manager.cancel(job.id)
  assert.equal(await outcome, 'cancelled')
  assert.ok(w.terminated)
  await new Promise((r) => setTimeout(r, 0))
  assert.equal(manager.get(job.id)!.status, 'cancelled')
  assert.equal(manager.running('prj_b').length, 0)
})

test('engine errors fail the job with the message and a failing callback marks it failed', async () => {
  setWorkerFactory(() => fakeWorker([{ type: 'error', error: 'Volume meshing failed: HXT 3D mesh failed in /job/source.step' }]) as unknown as Worker)
  const a = manager.newJob('prj_c', 'mesh')
  await new Promise<void>((resolve) => manager.start(a, req, () => resolve()))
  await new Promise((r) => setTimeout(r, 0))
  assert.equal(a.status, 'failed')
  assert.equal(a.error, 'Volume meshing failed: HXT 3D mesh failed in source.step') // paths are scrubbed
  setWorkerFactory(() => fakeWorker([RESULT]) as unknown as Worker)
  const b = manager.newJob('prj_c', 'mesh')
  manager.start(b, req, () => { throw new Error('quota exceeded') })
  await new Promise((r) => setTimeout(r, 30))
  assert.equal(b.status, 'failed')
  assert.match(b.error!, /Post-processing failed: quota exceeded/)
})

test('gmsh log lines drive the progress phases', async () => {
  setWorkerFactory(() => fakeWorker([
    { type: 'gmsh', line: 'Info    : Meshing 2D...' },
    { type: 'gmsh', line: 'Info    : [ 50%] Meshing surface 7 (Cylinder, Frontal-Delaunay)' },
    { type: 'gmsh', line: 'Info    : Done meshing 3D (Wall 0.1s, CPU 0s)' },
  ]) as unknown as Worker)
  const job = manager.newJob('prj_d', 'mesh')
  manager.start(job, req)
  try {
    await new Promise((r) => setTimeout(r, 20))
    assert.equal(job.phase, 'meshing_2d')
    assert.ok(job.progress >= 56, String(job.progress))
    assert.deepEqual(job.log.map((l) => l.text), ['Meshing 2D...', '[ 50%] Meshing surface 7 (Cylinder, Frontal-Delaunay)', 'Done meshing 3D (Wall 0.1s, CPU 0s)'])
  } finally {
    manager.cancel(job.id)
  }
})
