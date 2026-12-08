/** PR-2 pilot smoke (server mode; the batch mode of Wave C PR-C5 is the second test): run_pilot.py on two corpus STEP files (C04 three-body *TIE assembly, B04 plate with
 * a pinhole and a sliver) into a temp folder, then check the report, the JSON rows and the screenshots. Plain node
 * assertions (no audit rows). The name carries `server/`, so the PR gate's `ui --grep "server/"` runs it. */
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, statSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { test } from 'node:test'
import { ROOT, corpusFile, entry, withBrowserLock } from '../../harness/index.ts'
import { decodePng } from './ui_lib.ts'

test('pilot/smoke server/ C04 B04', { timeout: 20 * 60_000 }, async () => {
  const tmp = mkdtempSync(join(tmpdir(), 'mesh0-pilot-smoke-'))
  try {
    const models = resolve(tmp, 'models'), out = resolve(tmp, 'results')
    mkdirSync(models)
    for (const id of ['C04', 'B04']) copyFileSync(corpusFile(entry(id)).path, resolve(models, `${id}.step`))
    // the pilot starts its own API, Vite dev and Chromium per model: hold the cross-lane browser lock meanwhile
    const r = await withBrowserLock(async () => spawnSync(process.env.MESH0_QA_PYTHON ?? 'python3',
      ['tests/agentic/pilot/run_pilot.py', models, '--out', out, '--cap-min', '8', '--title', 'Pilot smoke'],
      { cwd: ROOT, encoding: 'utf8', timeout: 19 * 60_000 }))
    const log = `${r.stdout}\n${r.stderr}`
    assert.equal(r.status, 0, `run_pilot.py exit ${r.status}:\n${log.slice(-4000)}`)

    const report = readFileSync(resolve(out, 'PILOT_REPORT.md'), 'utf8')
    for (const h of ['## Executive summary', '## Visual model gallery', '| Input (Imported CAD) | Output (Mesh & Quality) |', '## Friction log', '## Milestone 4 priority recommendation'])
      assert.ok(report.includes(h), `report has "${h}"`)
    const data = JSON.parse(readFileSync(resolve(out, 'pilot_results.json'), 'utf8')) as { models: Record<string, any>[] }
    assert.deepEqual(data.models.map((m) => m.id).sort(), ['B04', 'C04'])
    for (const m of data.models) {
      assert.equal(m.import?.status, 'succeeded', `${m.id} imported: ${JSON.stringify(m.import)?.slice(0, 500)}`)
      assert.equal(m.mesh?.status, 'succeeded', `${m.id} meshed: ${JSON.stringify(m.mesh)?.slice(0, 500)}`)
      assert.ok(m.mesh.elements > 0 && m.mesh.dof > 0 && ['pass', 'warn', 'fail'].includes(m.mesh.verdict), `${m.id} mesh metrics`)
      assert.ok(typeof m.mesh.worst?.sicn === 'number', `${m.id} worst SICN`)
      assert.ok(['pass', 'fail'].includes(m.inp_validate?.status), `${m.id} inp_validate ran: ${JSON.stringify(m.inp_validate)?.slice(0, 300)}`)
      assert.ok(m.ccx && m.ccx.status, `${m.id} ccx check recorded`)
      for (const k of ['input', 'output']) {
        const p = m.screenshots?.[k]?.path as string | undefined
        assert.ok(p && existsSync(p) && statSync(p).size > 10_000, `${m.id} ${k} screenshot exists and is not empty`)
        assert.ok(report.includes(`screenshots/${m.id}_0${k === 'input' ? 1 : 2}_${k}.png`), `report embeds the ${k} screenshot of ${m.id}`)
        // not blank: the canvas area holds more than one colour
        const px = decodePng(readFileSync(p))
        const seen = new Set<string>()
        for (let i = 1; i < 32; i++) for (let j = 1; j < 32; j++) seen.add(px.at((px.width * i) / 32, (px.height * j) / 32).join(','))
        assert.ok(seen.size > 8, `${m.id} ${k} screenshot is not blank (${seen.size} colours sampled)`)
      }
    }
    // C04 is a three-body assembly in two share-topology groups: its deck carries *TIE
    const c04 = data.models.find((m) => m.id === 'C04')!
    assert.equal(c04.import.bodies, 3)
  } finally {
    rmSync(tmp, { recursive: true, force: true })
  }
})

/** Wave C PR-C5: the batch mode of the pilot (no browser) on two tiny corpus files, as the benchmark of the pilot suite
 * runs every model: rows, the benchmark table and its JSON, the solver chosen by the deck's size, and --resume after
 * a model whose row is missing (as when the run was killed during it). */
test('pilot/batch server/ A01 C04 benchmark and resume', { timeout: 10 * 60_000 }, () => {
  const tmp = mkdtempSync(join(tmpdir(), 'mesh0-pilot-batch-'))
  try {
    const models = resolve(tmp, 'models'), out = resolve(tmp, 'results')
    mkdirSync(models)
    for (const id of ['A01', 'C04']) copyFileSync(corpusFile(entry(id)).path, resolve(models, `${id}.step`))
    // the iterative solver from 20,000 nodes on, so that this tiny run takes both solver paths (the product default is 150,000)
    const args = ['tests/agentic/pilot/run_pilot.py', models, '--batch', '--out', out, '--cap-min', '4', '--ccx-iterative-above', '20000']
    const run = (extra: string[]) => spawnSync(process.env.MESH0_QA_PYTHON ?? 'python3', [...args, ...extra], { cwd: ROOT, encoding: 'utf8', timeout: 9 * 60_000 })
    let r = run([])
    assert.equal(r.status, 0, `run_pilot.py --batch exit ${r.status}:\n${`${r.stdout}\n${r.stderr}`.slice(-4000)}`)

    const data = JSON.parse(readFileSync(resolve(out, 'pilot_results.json'), 'utf8')) as { mode: string; models: Record<string, any>[] }
    assert.equal(data.mode, 'batch')
    assert.deepEqual(data.models.map((m) => m.id).sort(), ['A01', 'C04'])
    for (const m of data.models) {
      assert.equal(m.import?.status, 'succeeded', `${m.id} imported: ${JSON.stringify(m.import)?.slice(0, 500)}`)
      assert.equal(m.mesh?.status, 'succeeded', `${m.id} meshed: ${JSON.stringify(m.mesh)?.slice(0, 500)}`)
      assert.ok(m.mesh.elements > 0 && m.mesh.nodes > 0 && Object.keys(m.mesh.element_counts).join() === 'C3D10', `${m.id}: the pilot's default mesh is C3D10`)
      assert.ok(['pass', 'warn', 'fail'].includes(m.mesh.verdict) && typeof m.mesh.worst?.sicn === 'number', `${m.id} verdict and worst SICN`)
      assert.ok(existsSync(m.mesh.deck) && statSync(m.mesh.deck).size > 1000, `${m.id} deck exported`)
      assert.equal(m.inp_validate?.status, 'pass', `${m.id} inp_validate: ${JSON.stringify(m.inp_validate)?.slice(0, 500)}`)
      assert.ok(['pass', 'warn'].includes(m.ccx?.status), `${m.id} solved: ${JSON.stringify(m.ccx)?.slice(0, 500)}`)
      assert.equal(m.ccx.solver, m.mesh.nodes > 20000 ? 'ITERATIVE CHOLESKY' : 'direct', `${m.id}: solver by deck size (${m.mesh.nodes} nodes)`)
      assert.ok(m.row_finished && m.row_key?.sha256?.length === 64, `${m.id} row is finished and keyed`)
    }
    assert.equal(data.models.find((m) => m.id === 'C04')!.import.bodies, 3)
    assert.deepEqual(data.models.map((m) => m.ccx.solver).sort(), ['ITERATIVE CHOLESKY', 'direct'], 'both solver paths ran')

    const bench = JSON.parse(readFileSync(resolve(out, 'pilot_benchmark.json'), 'utf8'))
    assert.deepEqual([bench.total.models, bench.total.imported, bench.total.meshed, bench.total.deck_valid, bench.total.solved, bench.total.solvable], [2, 2, 2, 2, 2, 2])
    assert.equal(bench.total.percent.solvable, 100)
    assert.equal(bench.gate.pass, false, 'two models are not the suite: the gate is never passed by a partial run')
    const md = readFileSync(resolve(out, 'PILOT_BENCHMARK.md'), 'utf8')
    for (const h of ['## Gate C-PILOT', '## Benchmark table', '## By category', '## Models'])
      assert.ok(md.includes(h), `benchmark has "${h}"`)

    // resume: C04's row is gone, as when the run was killed during it. A01 is taken over, C04 runs again
    rmSync(resolve(out, 'rows', 'C04.json'))
    const before = statSync(resolve(out, 'raw', 'A01.json')).mtimeMs
    r = run(['--resume'])
    assert.equal(r.status, 0, `run_pilot.py --batch --resume exit ${r.status}:\n${`${r.stdout}\n${r.stderr}`.slice(-4000)}`)
    assert.equal((r.stdout.match(/\(taken over\)/g) ?? []).length, 1, r.stdout)
    assert.equal(statSync(resolve(out, 'raw', 'A01.json')).mtimeMs, before, 'A01 was not run again')
    assert.ok(existsSync(resolve(out, 'rows', 'C04.json')), 'C04 has its finished row again')
    const again = JSON.parse(readFileSync(resolve(out, 'pilot_results.json'), 'utf8')) as { resumed_rows: number; models: Record<string, any>[] }
    assert.equal(again.resumed_rows, 1)
    assert.equal(again.models.length, 2)
  } finally {
    rmSync(tmp, { recursive: true, force: true })
  }
})
