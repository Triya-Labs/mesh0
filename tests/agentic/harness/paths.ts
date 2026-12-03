/** Repository paths, and the web app's node_modules (Playwright, Vite) loaded without new dependencies. */
import { createRequire } from 'node:module'
import { resolve } from 'node:path'
import { pathToFileURL } from 'node:url'

export const ROOT = resolve(import.meta.dirname, '../../..')
export const WEB = resolve(ROOT, 'apps/web')
export const MESHER = resolve(ROOT, 'services/mesher')
export const SAMPLES = resolve(MESHER, 'samples')
export const AGENTIC = resolve(ROOT, 'tests/agentic')
export const HARNESS = resolve(AGENTIC, 'harness')
/** Build outputs and other harness scratch (gitignored). */
export const CACHE = resolve(HARNESS, '.cache')
export const LOCKS = resolve(AGENTIC, '.locks')
export const RAW = resolve(ROOT, 'docs/qa-audit/raw')
export const EVIDENCE = resolve(ROOT, 'docs/qa-audit/evidence')

/** require() rooted at apps/web, so 'playwright' and 'vite' resolve to the app's pinned versions. */
export const webRequire = createRequire(resolve(WEB, 'package.json'))

/** The CLI entry of Vite (spawned as a child process, so each server has its own env). */
export function viteBin(): string {
  return resolve(webRequire.resolve('vite/package.json'), '..', 'bin/vite.js')
}

type Playwright = typeof import('playwright')
let pw: Playwright | null = null
/** Playwright from apps/web/node_modules (CommonJS entry). */
export function playwright(): Playwright {
  pw ??= webRequire('playwright') as Playwright
  return pw
}

/** Dynamic import of an ESM package resolved from apps/web. */
export async function importWeb<T>(name: string): Promise<T> {
  return (await import(pathToFileURL(webRequire.resolve(name)).href)) as T
}
