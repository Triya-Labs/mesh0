/** Resolve corpus locators with the harness's reference resolver (tests/agentic/harness/locate.ts) on a geometry
 * worker's output, so test_corpus.py can check that it agrees with the exact OpenCASCADE resolution.
 *
 *   node tests/corpus/locate_with_harness.ts <out_dir with topology.json + tess.m0b>  < {name: locator}  > {name: tag | "error: ..."}
 */
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { locateAll } from '../agentic/harness/locate.ts'

const dir = process.argv[2]
const topo = JSON.parse(readFileSync(join(dir, 'topology.json'), 'utf8'))
const raw = readFileSync(join(dir, 'tess.m0b'))
const tess = raw.buffer.slice(raw.byteOffset, raw.byteOffset + raw.byteLength) as ArrayBuffer
const locators = JSON.parse(readFileSync(0, 'utf8'))
const { tags, errors } = locateAll(topo, locators, tess)
const out: Record<string, number | string> = {}
for (const [k, v] of Object.entries(tags)) out[k] = v.tag
for (const [k, v] of Object.entries(errors)) out[k] = `error: ${v}`
process.stdout.write(JSON.stringify(out))
