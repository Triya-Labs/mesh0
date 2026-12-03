# Lane 2D: UI selection, viewing and quality panels

Playwright specs on the PWA **Vite dev server** (local in-browser engine) plus one server-mode smoke
(`VITE_BACKEND=server` against a fresh FastAPI). Results: `docs/qa-audit/raw/ui.json`; screenshots and failure logs:
`docs/qa-audit/evidence/ui/`.

```bash
tests/agentic/run.sh ui                          # everything (~25 min, takes the browser lock)
tests/agentic/run.sh ui --grep "ui/select/behind" # one row
apps/web/node_modules/.bin/tsc -p tests/agentic/suites/ui   # type-check
```

| File | Rows |
| --- | --- |
| `selection.test.ts` | B05 tangent chain, same radius (×3), same area, invert; C04 invert in body mode; select behind (N and the right-click menu); box select window (real Shift+drag) and crossing (box mode, B); saved selection bound to a face sizing control |
| `viewing.test.ts` | C04 hide / isolate / show all (H, I, Shift+A, outline, chip) and body colour + transparency incl. persistence; A01 seven standard views (camera forward and up vectors), ortho toggle, render-mode cycle with pixel checks, every entry of `lib/shortcuts.ts`, Node mode vs the deck's `*NODE` lines |
| `quality.test.ts` | A01 histogram bin isolation for every metric, out-of-date mark after a settings change and after Replace (E01); F01 diagnostics card, Locate and every Retry option; mass panel for steel and aluminium (A01–A03); physics presets (A06) |
| `server_smoke.test.ts` | the same UI with the FastAPI backend: tangent chain (B05), front view + ortho, histogram bin, Node mode (A01) |

How the specs work:

* **Seeds are real clicks.** `pickFace` turns to standard views, moves the cursor over triangle centroids of the target
  face (projected through the live camera from `components/viewport/viewBridge.ts`) until the app reports that face
  under the cursor, then clicks (Shift for additive) and checks the selection. Box selection is a real Shift+drag or a
  plain drag in box mode.
* **Store reads are read-only.** Assertions read the live zustand store with `import('/src/store/workspace.ts')`
  (Vite dev serves one module instance per URL). No spec calls a store action to make something happen; every action
  goes through a button, menu, key or pointer.
* **Oracles**: manifest `selection_sets` and locators (B05, C04), analytic masses and inertia (A01–A03), the deck's
  `*NODE` lines (Node mode), a recount of the mesh buffer's per-element quality values (histogram), camera matrices
  (views), and screenshot pixels against a body-hidden reference frame (render modes, body colour).
* **Missing selectors** worked around are listed in `ui_lib.ts` `MISSING_SELECTORS` (P3 testability gap).

## Missing stable selectors (P3 testability gap)

The app has three `data-testid`s (`active-mesh-stale`, `mesh-out-of-date`, `diagnostics-card`). Everything else was reached this way:

| UI element | Workaround |
| --- | --- |
| histogram bins | SVG <rect> children of the metric card button, picked by index; no data-bin attribute |
| quality metric card | button containing the metric label text |
| body colour / transparency | input[aria-label="Body colour"] and the unlabeled range slider after the "Transparency" text |
| outline body rows | tree rows found by body name text; no data-body-tag |
| physics preset buttons | button by visible label (Mechanical / Nonlinear / CFD-grade) |
| mass properties rows | Row label text "Mass"; value parsed from text, no data attribute |
| expand / invert tools | buttons by visible text in the Inspector SelectionTools, or the right-click menu |
| diagnostics retry menu | role=menuitem by label text |
| out-of-date marks | data-testid="mesh-out-of-date" / "active-mesh-stale" exist; mesh list rows have none |
| canvas entity picking | world point projected through the live camera (viewBridge) and clicked; no DOM per entity |

Before committing evidence, run `python3 tests/agentic/suites/ui/shrink_evidence.py` (needs Pillow): it scales the
screenshots to 2/3 and palettises them (~24 MB → ~7 MB). Pixel checks use the full-size frames during the run.
