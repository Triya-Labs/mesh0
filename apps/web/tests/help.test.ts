/** Help guide (PR-3): chapter list and anchors, chapter 7's shortcut table covers every shortcut, and the screenshots
 * exist within their size budget (no browser; the rendered page is checked by tests/agentic/suites/ui/help_docs.test.ts). */
import assert from 'node:assert/strict'
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { resolve } from 'node:path'
import { test } from 'node:test'
import { DEFAULT_CHAPTER, HELP_CHAPTERS, HELP_IMAGES, chapterOf, shortcutTable } from '../src/components/help/chapters.ts'
import { SHORTCUT_GROUPS, SHORTCUTS, keyLabel } from '../src/lib/shortcuts.ts'

const WEB = resolve(import.meta.dirname, '..')
const CONTENT = readFileSync(resolve(WEB, 'src/components/help/HelpContent.tsx'), 'utf8')

test('seven chapters in order, with unique anchor ids', () => {
  assert.deepEqual(HELP_CHAPTERS.map((c) => c.id), ['quickstart', 'workspace-tour', 'geometry-prep', 'selection-and-controls', 'quality-and-failures', 'export', 'shortcuts-faq'])
  assert.deepEqual(HELP_CHAPTERS.map((c) => c.n), [1, 2, 3, 4, 5, 6, 7])
  for (const c of HELP_CHAPTERS) {
    assert.match(c.id, /^[a-z][a-z-]*$/, 'anchor ids are valid CSS ids')
    assert.ok(c.title && c.summary, `${c.id} has a title and summary`)
    assert.ok(CONTENT.includes(`case '${c.id}':`), `${c.id} has a body in HelpContent.tsx`)
  }
})

test('chapterOf reads ?help= values and #anchors, and falls back to the first chapter', () => {
  assert.equal(chapterOf('export'), 'export')
  assert.equal(chapterOf('#shortcuts-faq'), 'shortcuts-faq')
  assert.equal(chapterOf(''), DEFAULT_CHAPTER)
  assert.equal(chapterOf(null), DEFAULT_CHAPTER)
  assert.equal(chapterOf('nope'), DEFAULT_CHAPTER)
})

test('chapter 7 lists every shortcut with all of its keys, in the dialog groups', () => {
  const table = shortcutTable()
  assert.deepEqual(table.map((g) => g.group), SHORTCUT_GROUPS)
  const rows = table.flatMap((g) => g.rows)
  assert.equal(rows.length, SHORTCUTS.length)
  for (const s of SHORTCUTS) {
    const r = rows.find((x) => x.action === s.action)
    assert.ok(r, `${s.action} is in chapter 7`)
    assert.equal(r.label, s.label)
    assert.deepEqual(r.keys, s.keys.map((k) => keyLabel(k)))
  }
  // macOS labels use the command key
  assert.ok(shortcutTable(true).flatMap((g) => g.rows).some((r) => r.keys.some((k) => k.startsWith('⌘'))))
  // the chapter renders the generated table, not a hand-written copy
  assert.match(CONTENT, /function ShortcutsFaq[\s\S]*shortcutTable\(mac\)/)
})

test('every screenshot is used once, exists, and fits the size budget', () => {
  const dir = resolve(WEB, 'public/docs')
  const files = readdirSync(dir).filter((f) => f.endsWith('.png')).sort()
  const used = Object.values(HELP_IMAGES).map((i) => i.file).sort()
  assert.deepEqual(files, used, 'public/docs holds exactly the screenshots the guide shows')
  for (const key of Object.keys(HELP_IMAGES)) assert.equal(CONTENT.split(`img="${key}"`).length - 1, 1, `${key} is shown once`)
  let total = 0
  for (const f of files) {
    const n = statSync(resolve(dir, f)).size
    total += n
    assert.ok(n <= 350 * 1024, `${f} is ${n} bytes (budget 350 KB)`)
    const head = readFileSync(resolve(dir, f)).subarray(0, 26)
    assert.equal(head.readUInt32BE(16), 1440, `${f} is 1440 px wide`)
    assert.equal(head.readUInt32BE(20), 900, `${f} is 900 px high`)
    assert.equal(head[25], 3, `${f} is a palette PNG`)
  }
  assert.ok(total <= 2.5 * 1024 * 1024, `screenshots total ${total} bytes (budget 2.5 MB)`)
})
