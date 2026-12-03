/** The synthetic corpus (tests/corpus/, built by lane 1A): manifest access, file bytes with hash check, and the
 * existing service samples for tests that must not depend on the corpus. */
import { createHash } from 'node:crypto'
import { existsSync, readFileSync } from 'node:fs'
import { basename, resolve } from 'node:path'
import type { Locator } from './locate.ts'
import { ROOT, SAMPLES } from './paths.ts'

export const CORPUS = resolve(ROOT, 'tests/corpus')
export const MANIFEST = resolve(CORPUS, 'manifest.json')

export interface CorpusFile { path: string; sha256: string; bytes: number }

/** One geometry of manifest.json (EXECUTION_PLAN §2.1). Fields beyond these are kept as-is. */
export interface CorpusEntry {
  id: string
  slug: string
  tier: string
  files: Record<string, CorpusFile>
  source_unit?: string
  truth: Record<string, unknown>
  locators?: Record<string, Locator>
  tolerances?: Record<string, unknown>
  mesh_expect?: Record<string, unknown>
  budget_s?: { server?: number; browser?: number }
  features?: string[]
  [k: string]: unknown
}

export interface Manifest { version: number; generator?: string; gmsh?: string; unit?: string; geometries: CorpusEntry[] }

export function hasCorpus(): boolean {
  return existsSync(MANIFEST)
}

/** The parsed manifest; throws with a clear message when the corpus has not been generated. */
export function loadManifest(): Manifest {
  if (!hasCorpus()) throw new Error(`no corpus manifest at ${MANIFEST}: run python3 tests/corpus/generate_corpus.py`)
  const m = JSON.parse(readFileSync(MANIFEST, 'utf8')) as Manifest
  if (!Array.isArray(m.geometries)) throw new Error('manifest.json has no geometries array')
  return m
}

export function entry(id: string, m: Manifest = loadManifest()): CorpusEntry {
  const e = m.geometries.find((g) => g.id === id)
  if (!e) throw new Error(`corpus has no geometry ${id}`)
  return e
}

/** Entries filtered by tier and/or feature key. */
export function entries(filter: { tier?: string; feature?: string; ids?: string[] } = {}, m: Manifest = loadManifest()): CorpusEntry[] {
  return m.geometries.filter((g) => (!filter.tier || g.tier === filter.tier) && (!filter.feature || (g.features ?? []).includes(filter.feature)) && (!filter.ids || filter.ids.includes(g.id)))
}

/** A corpus file as an upload: bytes are checked against the manifest's sha256 (a stale corpus is an error). */
export function corpusFile(e: CorpusEntry, format = Object.keys(e.files)[0]): { name: string; bytes: Uint8Array; path: string } {
  const f = e.files[format]
  if (!f) throw new Error(`${e.id} has no ${format} file (has ${Object.keys(e.files).join(', ')})`)
  const path = resolve(CORPUS, f.path)
  const bytes = new Uint8Array(readFileSync(path))
  const sha = createHash('sha256').update(bytes).digest('hex')
  if (f.sha256 && sha !== f.sha256) throw new Error(`${f.path}: sha256 ${sha} does not match the manifest (${f.sha256}); regenerate the corpus`)
  return { name: basename(path), bytes, path }
}

/** A file of services/mesher/samples (bracket.step, housing.step, ...). */
export function sampleFile(name: string): { name: string; bytes: Uint8Array; path: string } {
  const path = resolve(SAMPLES, name)
  return { name, bytes: new Uint8Array(readFileSync(path)), path }
}
