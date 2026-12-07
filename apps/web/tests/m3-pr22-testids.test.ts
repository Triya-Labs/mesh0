/** PR-22 (P3 testability gap): every `data-testid` the ui audit lane selects with `tid('…')` exists in the app's
 * components, so a renamed or dropped selector fails here instead of as a slow Playwright timeout. */
import assert from 'node:assert/strict'
import { readdirSync, readFileSync, statSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { test } from 'node:test'

const WEB = resolve(import.meta.dirname, '..')
const UI_SUITE = resolve(WEB, '../../tests/agentic/suites/ui')

function files(dir: string, ext: RegExp): string[] {
  return readdirSync(dir).flatMap((n) => {
    const p = join(dir, n)
    return statSync(p).isDirectory() ? files(p, ext) : ext.test(n) ? [p] : []
  })
}

/** Literal ids and template prefixes (`preset-${…}` → prefix `preset-`) declared as data-testid in src/components. */
function declared(): { ids: Set<string>; prefixes: string[] } {
  const src = files(resolve(WEB, 'src/components'), /\.tsx$/).map((f) => readFileSync(f, 'utf8')).join('\n')
  const ids = new Set<string>()
  const prefixes: string[] = []
  for (const m of src.matchAll(/data-testid=(?:"([^"]+)"|\{`([^`$]*)\$\{|\{'([^']+)'\}|\{"([^"]+)"\})/g)) {
    if (m[2] !== undefined) prefixes.push(m[2])
    else ids.add(m[1] ?? m[3] ?? m[4])
  }
  // ids handed to components that render them (testId="…" on Select / Slider / Row, 'data-testid': '…' in Node data)
  for (const m of src.matchAll(/testId="([^"]+)"|'data-testid': '([^']+)'/g)) ids.add(m[1] ?? m[2])
  // the face-count buttons of the sweep rows get their id as the last argument of a local helper: faces(tags, what, 'id')
  for (const m of src.matchAll(/\bfaces\([^()]*, '([a-z-]+)'\)/g)) ids.add(m[1])
  return { ids, prefixes }
}

/** Ids the ui specs use: tid('x') and tid(`x-${…}`) (template: prefix only). */
function used(): { ids: Set<string>; prefixes: Set<string> } {
  const src = files(UI_SUITE, /\.ts$/).map((f) => readFileSync(f, 'utf8')).join('\n')
  const ids = new Set<string>()
  const prefixes = new Set<string>()
  for (const m of src.matchAll(/tid\((?:'([^']+)'|`([^`$]*)(\$\{)?[^`]*`)/g)) {
    if (m[1]) ids.add(m[1])
    else if (m[3]) prefixes.add(m[2])
    else ids.add(m[2])
  }
  // BUTTON map values in selection.test.ts are passed to tid() through a variable
  for (const m of src.matchAll(/: '(select-[a-z-]+)'/g)) ids.add(m[1])
  return { ids, prefixes }
}

test('every data-testid the ui lane selects is rendered by a component', () => {
  const d = declared()
  const u = used()
  assert.ok(u.ids.size >= 25, `found only ${u.ids.size} tid() ids in the ui suite`)
  const missing = [...u.ids].filter((id) => !d.ids.has(id) && !d.prefixes.some((p) => id.startsWith(p)))
  assert.deepEqual(missing, [], `ui specs select ids no component renders: ${missing.join(', ')}`)
  const missingPrefixes = [...u.prefixes].filter((p) => !d.prefixes.includes(p) && ![...d.ids].some((id) => id.startsWith(p)))
  assert.deepEqual(missingPrefixes, [])
})

test('histogram bins carry metric, bin and count', () => {
  const ui = readFileSync(resolve(WEB, 'src/components/ui/index.tsx'), 'utf8')
  assert.match(ui, /data-testid="hist-bin" data-metric=\{metric\} data-bin=\{i\} data-count=\{c\}/)
  const dock = readFileSync(resolve(WEB, 'src/components/workspace/Dock.tsx'), 'utf8')
  assert.match(dock, /data-testid="quality-metric-card" data-metric=\{q\.name\}/)
  assert.match(dock, /metric=\{q\.name\}/)
})

test('the ui lane has no improvised selectors left', () => {
  const lib = readFileSync(resolve(UI_SUITE, 'ui_lib.ts'), 'utf8')
  assert.match(lib, /export const MISSING_SELECTORS: Record<string, string> = \{\}/)
})
