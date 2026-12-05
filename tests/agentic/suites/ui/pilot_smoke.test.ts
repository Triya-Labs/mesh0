/** PR-2 pilot smoke (server mode): run_pilot.py on two corpus STEP files (C04 three-body *TIE assembly, B04 plate with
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
