/** The workspace keyboard map: one list of shortcuts, matched against key events by `matchShortcut` and shown in the
 * "Keyboard shortcuts" dialog. Pure data and functions, so it is unit tested without a browser.
 *
 * Keys are matched on `KeyboardEvent.key` (letters, case-insensitive) or `KeyboardEvent.code` (numpad keys, so that
 * they work with NumLock off and stay apart from the digit row). Ctrl also matches Cmd on macOS. Browser chords that
 * pages cannot or should not take over (Ctrl+F, Ctrl+V, Ctrl+E, Ctrl+B, Ctrl+1..9 on the digit row) are not used. */

export type ShortcutAction =
  | 'help'
  | 'clear-selection'
  | 'rename-body'
  | 'fit'
  | 'fit-all'
  | 'view-home'
  | 'view-front' | 'view-back' | 'view-right' | 'view-left' | 'view-top' | 'view-bottom'
  | 'toggle-projection'
  | 'cycle-render-mode'
  | 'toggle-edges'
  | 'toggle-clip'
  | 'toggle-quality'
  | 'generate'
  | 'mode-body' | 'mode-face' | 'mode-edge' | 'mode-vertex' | 'mode-node'
  | 'select-other'
  | 'box-mode'
  | 'hide-bodies' | 'isolate-bodies' | 'show-all-bodies'

export interface KeySpec {
  /** KeyboardEvent.key, compared case-insensitively */
  key?: string
  /** KeyboardEvent.code, used instead of key when set */
  code?: string
  ctrl?: boolean
  shift?: boolean
  alt?: boolean
  /** match whether or not Shift is held (keys like "?" that need Shift on some layouts) */
  anyShift?: boolean
}

export interface Shortcut { action: ShortcutAction; keys: KeySpec[]; label: string; group: ShortcutGroup; note?: string }
export type ShortcutGroup = 'General' | 'View' | 'Display' | 'Selection' | 'Mesh'
export const SHORTCUT_GROUPS: ShortcutGroup[] = ['General', 'View', 'Display', 'Selection', 'Mesh']

export const SHORTCUTS: Shortcut[] = [
  { action: 'help', keys: [{ key: '?', anyShift: true }], label: 'Show keyboard shortcuts', group: 'General' },
  { action: 'clear-selection', keys: [{ key: 'Escape' }], label: 'Clear selection', group: 'General' },
  { action: 'rename-body', keys: [{ key: 'F2' }], label: 'Rename the selected body', group: 'General' },

  { action: 'fit', keys: [{ key: 'f' }], label: 'Fit the selection (or everything)', group: 'View', note: 'Double-click an entity to fit it' },
  { action: 'fit-all', keys: [{ key: 'a' }], label: 'Fit everything', group: 'View', note: 'Double-click empty space' },
  { action: 'view-home', keys: [{ key: 'Home' }, { code: 'Numpad0' }], label: 'Home (isometric) view', group: 'View' },
  { action: 'view-front', keys: [{ code: 'Numpad1' }], label: 'Front view (-Y)', group: 'View' },
  { action: 'view-back', keys: [{ code: 'Numpad1', ctrl: true }], label: 'Back view (+Y)', group: 'View' },
  { action: 'view-right', keys: [{ code: 'Numpad3' }], label: 'Right view (+X)', group: 'View' },
  { action: 'view-left', keys: [{ code: 'Numpad3', ctrl: true }], label: 'Left view (-X)', group: 'View' },
  { action: 'view-top', keys: [{ code: 'Numpad7' }], label: 'Top view (+Z)', group: 'View' },
  { action: 'view-bottom', keys: [{ code: 'Numpad7', ctrl: true }], label: 'Bottom view (-Z)', group: 'View' },
  { action: 'toggle-projection', keys: [{ code: 'Numpad5' }], label: 'Perspective / orthographic', group: 'View' },

  { action: 'cycle-render-mode', keys: [{ key: 'F6' }, { key: 'w' }], label: 'Cycle shaded with edges, shaded, wireframe', group: 'Display', note: 'Some browsers keep F6 for the address bar; W always works' },
  { action: 'toggle-edges', keys: [{ key: 'e' }], label: 'Feature edges on or off', group: 'Display' },
  { action: 'toggle-clip', keys: [{ key: 'x' }], label: 'Section cut', group: 'Display' },
  { action: 'toggle-quality', keys: [{ key: 'q' }], label: 'Colour the mesh by quality', group: 'Display' },

  { action: 'mode-body', keys: [{ key: '1' }], label: 'Select bodies', group: 'Selection' },
  { action: 'mode-face', keys: [{ key: '2' }], label: 'Select faces', group: 'Selection' },
  { action: 'mode-edge', keys: [{ key: '3' }], label: 'Select edges', group: 'Selection' },
  { action: 'mode-vertex', keys: [{ key: '4' }], label: 'Select vertices', group: 'Selection' },
  { action: 'mode-node', keys: [{ key: '5' }], label: 'Pick mesh nodes (id and coordinates)', group: 'Selection', note: 'Needs a mesh; Shift-click adds a node' },
  { action: 'select-other', keys: [{ key: 'n' }], label: 'Select other (next entity under the cursor)', group: 'Selection' },
  { action: 'box-mode', keys: [{ key: 'b' }], label: 'Box select mode on or off', group: 'Selection', note: 'Or Shift+drag; left to right is a window, right to left a crossing box' },

  { action: 'hide-bodies', keys: [{ key: 'h' }], label: 'Hide the bodies of the selection', group: 'Display' },
  { action: 'isolate-bodies', keys: [{ key: 'i' }], label: 'Isolate the bodies of the selection', group: 'Display', note: 'Again to show everything' },
  { action: 'show-all-bodies', keys: [{ key: 'A', shift: true }], label: 'Show all bodies', group: 'Display' },

  { action: 'generate', keys: [{ key: 'G', shift: true }], label: 'Generate the mesh', group: 'Mesh' },
]

export interface KeyEventLike { key: string; code: string; ctrlKey: boolean; metaKey: boolean; shiftKey: boolean; altKey: boolean }

export function matchesKey(spec: KeySpec, e: KeyEventLike): boolean {
  if (spec.code ? e.code !== spec.code : e.key.toLowerCase() !== spec.key!.toLowerCase()) return false
  // the digit row "5" must not be taken for numpad 5 and the other way round
  if (!spec.code && e.code.startsWith('Numpad')) return false
  if (!!spec.ctrl !== (e.ctrlKey || e.metaKey)) return false
  if (!!spec.alt !== e.altKey) return false
  if (!spec.anyShift && !!spec.shift !== e.shiftKey) return false
  return true
}

export function matchShortcut(e: KeyEventLike, list: Shortcut[] = SHORTCUTS): ShortcutAction | null {
  for (const s of list) if (s.keys.some((k) => matchesKey(k, e))) return s.action
  return null
}

const CODE_LABELS: Record<string, string> = { Numpad0: 'Num 0', Numpad1: 'Num 1', Numpad3: 'Num 3', Numpad5: 'Num 5', Numpad7: 'Num 7' }

/** Human label for a key, e.g. "Ctrl+Num 1" or "Shift+G". */
export function keyLabel(k: KeySpec, mac = false): string {
  const parts: string[] = []
  if (k.ctrl) parts.push(mac ? '⌘' : 'Ctrl')
  if (k.alt) parts.push(mac ? '⌥' : 'Alt')
  if (k.shift) parts.push('Shift')
  const base = k.code ? (CODE_LABELS[k.code] ?? k.code) : k.key === 'Escape' ? 'Esc' : k.key!.length === 1 ? k.key!.toUpperCase() : k.key!
  parts.push(base)
  return parts.join('+')
}

/** First key label of an action, for tooltips. */
export function shortcutLabel(action: ShortcutAction, mac = false): string {
  const s = SHORTCUTS.find((x) => x.action === action)
  return s ? keyLabel(s.keys[0], mac) : ''
}

/** Pairs of shortcuts that would fire on the same key event (should be empty). */
export function conflicts(list: Shortcut[] = SHORTCUTS): [ShortcutAction, ShortcutAction][] {
  const out: [ShortcutAction, ShortcutAction][] = []
  const all = list.flatMap((s) => s.keys.map((k) => ({ a: s.action, k })))
  for (let i = 0; i < all.length; i++) {
    for (let j = i + 1; j < all.length; j++) {
      const x = all[i].k, y = all[j].k
      const sameKey = (x.code ?? x.key!.toLowerCase()) === (y.code ?? y.key!.toLowerCase())
      const shiftOverlap = x.anyShift || y.anyShift || !!x.shift === !!y.shift
      if (sameKey && !!x.ctrl === !!y.ctrl && !!x.alt === !!y.alt && shiftOverlap && all[i].a !== all[j].a) out.push([all[i].a, all[j].a])
    }
  }
  return out
}
