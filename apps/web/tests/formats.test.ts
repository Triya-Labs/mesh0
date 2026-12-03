/** The .inp deck and the M0B container must be byte-compatible with the Python service. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { pack } from '../src/engine/binary.ts'
import { CCX_SUPPORTED, solverType, type HexFormulation } from '../src/engine/elements.ts'
import { fmtG, safeName, writeInp, type InpBlock } from '../src/engine/inpWriter.ts'
import { parseM0B } from '../src/lib/m0b.ts'
import { PYTHON_SKIP, python } from './helpers.ts'

const NUMBERS = [0, 1, -1, 0.1, 1 / 3, -2 / 3, 1e-5, 1.5e-5, 123456789.123, 1234567890123, 9.9999999999, 99.99999999995, 1e10, 1e-4, 0.00012345678912, -7.25e-12, 6.02214076e23, 42.5, 120.0000001, -1e-7]

test('fmtG matches printf %.10g', { skip: PYTHON_SKIP }, () => {
  const theirs = python('import json,sys; print(json.dumps(["%.10g" % x for x in json.load(sys.stdin)]))', NUMBERS) as string[]
  assert.deepEqual(NUMBERS.map((x) => fmtG(x)), theirs)
})

test('safeName matches the Python writer', { skip: PYTHON_SKIP }, () => {
  const names = ['Fixed', 'body sel', '  1st face ', '__x__', 'a/b\\c', '', 'É', 'x'.repeat(90)]
  const theirs = python('import json,sys\nfrom mesh0_mesher.worker.inp_writer import safe_name\nu=set()\nprint(json.dumps([safe_name(n, u) for n in json.load(sys.stdin)] + [safe_name("Fixed", u)]))', names) as string[]
  const used = new Set<string>()
  assert.deepEqual([...names.map((n) => safeName(n, used)), safeName('Fixed', used)], theirs)
})

test('.inp deck is byte-identical to write_inp', { skip: PYTHON_SKIP }, () => {
  // a synthetic deck exercising every branch: 4/10/20-node blocks (continuation lines), an unsupported type,
  // element sets longer than 16 entries, node sets and element-face surfaces
  const nodes = Float64Array.from({ length: 60 * 3 }, (_, i) => Math.sin(i) * 100 + i / 7)
  const mk = (n: number, w: number) => Int32Array.from({ length: n * w }, (_, i) => (i * 7) % 60 + 1)
  const blocks: InpBlock[] = [
    { ccx: 'C3D4', conn: mk(5, 4), width: 4, elset: 'ALL_C3D4', firstId: 1 },
    { ccx: 'C3D10', conn: mk(3, 10), width: 10, elset: 'ALL_C3D10', firstId: 6 },
    { ccx: 'C3D20', conn: mk(2, 20), width: 20, elset: 'ALL_C3D20', firstId: 9 },
    { ccx: 'PYR5', conn: mk(1, 5), width: 5, elset: 'ALL_PYR5', firstId: 11 },
  ]
  const elsets = new Map([['BODY_Main', Array.from({ length: 10 }, (_, i) => i + 1)], ['Big set', Array.from({ length: 37 }, (_, i) => i + 1)], ['empty', []]])
  const nsets = new Map([['Fixed', Array.from({ length: 16 }, (_, i) => i + 3)], ['Load face', [1, 2, 3]]])
  const surfaces = new Map<string, [number, number][]>([['Fixed', [[1, 1], [2, 3], [7, 4]]], ['none', []]])
  const ours = writeInp({ heading: 'mesh0 - t - bracket.step', nodes, blocks, nodeSets: nsets, elementSets: elsets, surfaces, units: 'mm' })
  const theirs = python(`
import json, sys, tempfile, numpy as np
from mesh0_mesher.worker.inp_writer import write_inp
d = json.load(sys.stdin)
blocks = [{"ccx": b["ccx"], "conn": np.array(b["conn"]).reshape(-1, b["width"]), "elset": b["elset"], "first_id": b["firstId"]} for b in d["blocks"]]
f = tempfile.NamedTemporaryFile(suffix=".inp", delete=False).name
info = write_inp(f, heading=d["heading"], nodes=np.array(d["nodes"]).reshape(-1, 3), blocks=blocks,
                 node_sets={k: np.array(v, dtype=np.int64) for k, v in d["nsets"]}, element_sets={k: np.array(v, dtype=np.int64) for k, v in d["elsets"]},
                 surfaces={k: [tuple(x) for x in v] for k, v in d["surfaces"]}, units="mm")
print(json.dumps({"text": open(f).read(), "info": info}))
`, {
    heading: 'mesh0 - t - bracket.step', nodes: Array.from(nodes), blocks: blocks.map((b) => ({ ...b, conn: Array.from(b.conn) })),
    nsets: [...nsets], elsets: [...elsets], surfaces: [...surfaces],
  }) as { text: string; info: { skipped_types: string[]; elements_written: number } }
  assert.equal(ours.text.join(''), theirs.text)
  assert.deepEqual(ours.skippedTypes, theirs.info.skipped_types)
  assert.equal(ours.elementsWritten, theirs.info.elements_written)
})

test('M0B round trip through lib/m0b.ts and the Python unpacker', { skip: PYTHON_SKIP }, () => {
  const buf = pack({
    nodes: { data: Float32Array.from([1, 2, 3, 4.5, 5, 6]), shape: [2, 3] },
    conn: { data: Uint32Array.from([0, 1, 2]), shape: [1, 3] },
    flag: { data: Uint8Array.from([1, 2, 3]), shape: [3] }, // forces padding
    body: { data: Uint16Array.from([7]), shape: [1] },
  }, { kind: 'mesh', note: 'é' })
  const ours = parseM0B(buf)
  assert.deepEqual(Array.from(ours.buffers.nodes), [1, 2, 3, 4.5, 5, 6])
  assert.deepEqual(Array.from(ours.buffers.flag), [1, 2, 3])
  assert.deepEqual(ours.meta, { kind: 'mesh', note: 'é' })
  const theirs = python(`
import json, sys, base64
from mesh0_mesher.worker.binary import unpack
b, meta = unpack(base64.b64decode(json.load(sys.stdin)))
print(json.dumps({"meta": meta, "buffers": {k: [v.dtype.str, list(v.shape), v.ravel().tolist()] for k, v in b.items()}}))
`, Buffer.from(buf).toString('base64')) as { meta: unknown; buffers: Record<string, [string, number[], number[]]> }
  assert.deepEqual(theirs.meta, { kind: 'mesh', note: 'é' })
  assert.deepEqual(theirs.buffers.nodes, ['<f4', [2, 3], [1, 2, 3, 4.5, 5, 6]])
  assert.deepEqual(theirs.buffers.conn, ['<u4', [1, 3], [0, 1, 2]])
  assert.deepEqual(theirs.buffers.flag, ['|u1', [3], [1, 2, 3]])
  assert.deepEqual(theirs.buffers.body, ['<u2', [1], [7]])
})

test('hex formulation names match the Python worker', { skip: PYTHON_SKIP }, () => {
  const cases: [string, HexFormulation][] = []
  for (const ccx of ['C3D8', 'C3D20', 'C3D15', 'C3D10']) for (const f of ['default', 'full', 'reduced', 'incompatible'] as HexFormulation[]) cases.push([ccx, f])
  const theirs = python('import json,sys\nfrom mesh0_mesher.worker.elements import solver_type\nprint(json.dumps([solver_type(c, f) for c, f in json.load(sys.stdin)]))', cases) as string[]
  assert.deepEqual(cases.map(([c, f]) => solverType(c, f)), theirs)
  assert.equal(solverType('C3D20'), 'C3D20R')
  assert.equal(solverType('C3D8'), 'C3D8')
  assert.equal(solverType('C3D8', 'incompatible'), 'C3D8I')
  for (const t of theirs) assert.ok(CCX_SUPPORTED.has(t), t)
})
