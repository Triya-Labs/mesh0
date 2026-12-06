/** The Help guide's chapter list, screenshots and the generated shortcut table. Pure data and functions (no JSX), so
 * the chapter list and the shortcut coverage are unit tested without a browser (tests/help.test.ts). */
import { SHORTCUT_GROUPS, SHORTCUTS, keyLabel, type ShortcutAction, type ShortcutGroup } from '../../lib/shortcuts.ts'

export interface HelpChapter { id: HelpChapterId; n: number; title: string; summary: string }

export type HelpChapterId =
  | 'quickstart'
  | 'workspace-tour'
  | 'geometry-prep'
  | 'selection-and-controls'
  | 'quality-and-failures'
  | 'export'
  | 'shortcuts-faq'

export const HELP_CHAPTERS: HelpChapter[] = [
  { id: 'quickstart', n: 1, title: 'Quickstart', summary: 'Import a STEP file, inspect it, mesh it, check the quality and export a CalculiX deck.' },
  { id: 'workspace-tour', n: 2, title: 'Workspace & viewport tour', summary: 'Outline, inspector, toolbar, views, render modes, body colours, hide / isolate and Node mode.' },
  { id: 'geometry-prep', n: 3, title: 'Importing & preparing geometry', summary: 'File formats, units, healing, small features, defeaturing, plane splits, contacts and gaps, measuring and body groups.' },
  { id: 'selection-and-controls', n: 4, title: 'Selection tools & mesh controls', summary: 'Picking and expanding selections, named selections, element types and every local mesh control.' },
  { id: 'quality-and-failures', n: 5, title: 'Quality diagnostics & fixing failures', summary: 'Pass / Warn / Fail, the quality histograms, out-of-date meshes and the retry actions of a failed job.' },
  { id: 'export', n: 6, title: 'Exporting to CalculiX / Abaqus', summary: 'What the .inp deck holds, which element types it uses, quality sets and *TIE.' },
  { id: 'shortcuts-faq', n: 7, title: 'Keyboard shortcuts & FAQ', summary: 'Every shortcut, and the pitfalls new users hit most often.' },
]

export const HELP_CHAPTER_IDS = HELP_CHAPTERS.map((c) => c.id)
export const DEFAULT_CHAPTER: HelpChapterId = 'quickstart'

/** The chapter a `?help=` value or `#anchor` names; unknown or empty values open the first chapter. */
export function chapterOf(value: string | null | undefined): HelpChapterId {
  const v = (value ?? '').replace(/^#/, '')
  return (HELP_CHAPTER_IDS as string[]).includes(v) ? (v as HelpChapterId) : DEFAULT_CHAPTER
}

/** Screenshots under public/docs/, captured by scripts/capture_help_screenshots.ts (npm run docs:screenshots). */
export const HELP_IMAGES = {
  overview: { file: '01-workspace-overview.png', alt: 'The workspace with a three-body assembly: outline on the left, viewport, inspector and Generate card on the right' },
  prep: { file: '02-geometry-prep-contacts.png', alt: 'Geometry inspector with units, the topology report and the contacts between bodies' },
  selection: { file: '03-selection-and-sizing.png', alt: 'A tangent chain of faces selected and a face sizing control scoped to it' },
  mesh: { file: '04-mesh-result-and-quality.png', alt: 'A meshed cube with the mesh inspector, the quality verdict and the quality histograms' },
  isolate: { file: '05-histogram-isolate-and-node-mode.png', alt: 'One histogram bin isolated in the viewport and a picked node with its id and coordinates' },
  failure: { file: '06-failure-diagnostics.png', alt: 'A failed mesh job: the diagnostics card with Locate and the Retry menu, failing faces selected' },
  export: { file: '07-export-and-shortcuts.png', alt: 'The keyboard shortcuts dialog over the workspace' },
} as const
export type HelpImage = keyof typeof HELP_IMAGES

export interface ShortcutRow { action: ShortcutAction; label: string; note?: string; keys: string[] }

/** Chapter 7's table, built from lib/shortcuts.ts so it can never drift from the keys the workspace handles. */
export function shortcutTable(mac = false): { group: ShortcutGroup; rows: ShortcutRow[] }[] {
  return SHORTCUT_GROUPS.map((group) => ({
    group,
    rows: SHORTCUTS.filter((s) => s.group === group).map((s) => ({ action: s.action, label: s.label, note: s.note, keys: s.keys.map((k) => keyLabel(k, mac)) })),
  }))
}
