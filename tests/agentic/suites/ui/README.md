# Lane 2D: UI selection, viewing and quality panels

Playwright specs on the **Vite dev server**. Since Milestone 3 (PR-22) the lane reads `MESH0_QA_MODES` and opens the
app with the **FastAPI backend by default** (`VITE_BACKEND=server` against a fresh service, the production mesher);
`MESH0_QA_MODES=pwa` opens the frozen in-browser engine instead. Row ids are the same in both modes; each row records
its backend in `metrics.ui_backend` and in its rerun `command`. Results: `docs/qa-audit/raw/ui.json`; screenshots and
failure logs: `docs/qa-audit/evidence/ui/`.

```bash
MESH0_QA_MODES=server tests/agentic/run.sh ui                           # everything (takes the browser lock)
MESH0_QA_MODES=server tests/agentic/run.sh ui --grep "ui/select/behind" # one row
MESH0_QA_MODES=pwa tests/agentic/run.sh ui                              # the frozen PWA engine
apps/web/node_modules/.bin/tsc -p tests/agentic/suites/ui               # type-check
```

| File | Rows |
| --- | --- |
| `selection.test.ts` | B05 tangent chain, same radius (×3), same area, invert; C04 invert in body mode; select behind (N and the right-click menu); box select window (real Shift+drag) and crossing (box mode, B); saved selection bound to a face sizing control |
| `viewing.test.ts` | C04 hide / isolate / show all (H, I, Shift+A, outline, chip) and body colour + transparency incl. persistence; A01 seven standard views (camera forward and up vectors), ortho toggle, render-mode cycle with pixel checks, every entry of `lib/shortcuts.ts`, Node mode vs the deck's `*NODE` lines |
| `quality.test.ts` | A01 histogram bin isolation for every metric, out-of-date mark after a settings change and after Replace (E01); F01 diagnostics card, Locate and every Retry option; mass panel for steel and aluminium (A01–A03); physics presets (A06) |
| `server_smoke.test.ts` | always the FastAPI backend (the CI PR gate runs these, `--grep "server/"`): tangent chain (B05), front view + ortho, histogram bin, Node mode (A01) |
| `instances.test.ts` | always the FastAPI backend (in the PR gate, `server/instances`): G01 re-imported in large-assembly mode through the UI (instanced import, Wave A PR-A2): outline groups "M5_bolt × 12" and "Block × 4" against the manifest's `instancing` truth, members and group selection; inspector rows of a copy (shape, position, prototype) and the geometry panel's distinct-shape count; Interfaces panel in the "checking" state (the service's report served with `interface_status: "checking"`) and after the follow-on stage; instanced meshing (PR-A3): the inspector's shared-mesh row, Make unique on one bolt, Generate, the mesh panel's meshed / copied counts against the manifest and the service's per-body rows |
| `sweep_classes.test.ts` | always the FastAPI backend (in the PR gate, `server/sweep`): the sweep class of a body in the outline tag, the Body inspector and the geometry panel (Wave B PR-B1) on A06 (one-to-one along X, ends = locators `fixed_end` / `tip`), H01 (stacked along X, 4 cap levels) and H07 (not sweepable: reason and the "face in the way" button, which selects a round face of the part). Oracle: `mesh_expect.sweep_class` and the locators of the manifest |
| `hex_blocks.test.ts` | always the FastAPI backend (in the PR gate, `server/hex_blocks`): a body cut into sweepable blocks (Wave B PR-B4) on H03: the outline tag and the Body inspector say "2 blocks, 1 cut", the link selects the inside-corner edge, **Show blocks** draws the cut face in the viewport before any mesh (screenshots, the cut colour at the projected cut and not beside it), **Keep these cuts** records the cut (saved settings and the `partition` step of the recipe document read back from the service), and a hex mesh comes out all hexahedra with the recorded cut applied. Oracle: the manifest and how H03 is built (`generate_corpus.py`) |
| `wrap.test.ts` | always the FastAPI backend (in the PR gate, `server/wrap`): "Wrap and mesh" (Wave C PR-C4) on F01, whose default mesh fails: the failure card carries the offer and its button while the saved settings stay without the flag (`offer`); pressing it gives a mesh whose banner in the viewport shows the volume delta and the largest distance of the mesh's own summary, with the mesh panel's wrap row and the Generate card's note (`banner`, screenshots); turning the wrap off there removes the flag and the next job fails as before (`off`). Oracle: the mesh summary served by the service |
| `connections.test.ts` | always the FastAPI backend (in the PR gate, `server/connections`): the read-only Connections panel of the geometry inspector (Wave D PR-D5). J07: the headline and counts (9 bolted joints, 34 fastener bodies), two rows (the eight bolts share a name; the stud), the evidence of an opened row (name, shape, context) with its eight groups, and what a row's select button selects: exactly the bolts, washers and nuts of `truth.fasteners`. G01: the 12 bolts listed as candidates with the reason, none pre-selected, no joint. The saved settings are the same before and after. Oracle: the manifest (`truth.fasteners`, `truth.instancing`) |
| `shell_mesh.test.ts` | always the FastAPI backend (in the PR gate, `server/shell`): "Shell" per body (Wave D PR-D3). J01: the body panel offers Solid / Shell with the wall table and the mass of the shell, which are those of the topology report and of `truth.midsurface` (`offer`); choosing Shell saves the choice and the Generate card names S8R; the mesh is all shell elements (S8R, a few S6) with the section, the quad share and the mass delta of the mesh summary in the mesh panel and under Statistics, 6 degrees of freedom per node, the wall of every element in the viewer's buffers and the thickness toggle on (`mesh`, screenshots); back to Solid removes the choice from the saved settings and leaves the mesh marked as made with other settings (`back_to_solid`). A06 (a solid bar): no offer is shown (`ui/server/shell/A06`). Oracle: the manifest and the mesh summary served by the service |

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
* **Selectors** are `data-testid`s (table below); `ui_lib.ts` `tid(id, attrs)` builds them and `MISSING_SELECTORS` is empty.

## Stable selectors (PR-22)

The P3 testability gap from the audit is closed: every element the specs act on has a `data-testid`.

| UI element | Selector |
| --- | --- |
| quality metric card (dock) | `quality-metric-card` + `data-metric` |
| histogram bins | `hist-bin` + `data-metric`, `data-bin`, `data-count`, `data-picked` |
| isolate chip | `isolate-chip` (+ `data-metric`), label `isolate-label` |
| dock tabs | `dock-tab-<tab>` (e.g. `dock-tab-quality`) |
| outline body rows | `outline-body` + `data-body-tag`, `data-hidden`; buttons `outline-body-visibility`, `outline-body-isolate` |
| outline geometry file, global settings, add buttons | `outline-geometry-file`, `outline-global-settings`, `outline-add-<group>` (e.g. `outline-add-sizing-controls`) |
| named selection rows | `outline-named-selection` + `data-id` |
| outline instance groups (instanced import) | `outline-instance-group` + `data-prototype` (body tag), `data-count`, `data-open`; members are `outline-body` rows under it |
| instance rows (Inspector) | `body-instance` + `data-prototype`, `data-count` (body panel); `body-instance-mesh` + `data-shared`, `data-unique` and the `instance-make-unique` button; `instancing-mode` (global settings); `mesh-instancing` + `data-meshed`, `data-copied` (mesh panel); `geometry-instancing` + `data-prototypes`, `data-bodies` (geometry panel) |
| Interfaces panel | `interfaces-section` + `data-status` (`checking` \| `done` \| `failed`), `data-interfaces`, `data-gaps` |
| Connections panel (fasteners) | `connections-section` + `data-status` (`checking` \| `done` \| `not_analysed`), `data-groups`, `data-joints`, `data-seated`, `data-bodies`, `data-other`; `connections-headline`, `connections-summary`; rows `connections-family` + `data-kind`, `data-count` with buttons `connections-toggle`, `connections-locate`; the opened row `connections-evidence` with `connections-group` + `data-id`; candidates in no group `connections-candidate` + `data-count` |
| Shell per body | `body-shell` + `data-value` (`solid` \| `shell`), `data-thickness`, `data-faces`, `data-mass-delta`; `body-shell-method`; `body-shell-walls` + `data-rows` with rows `body-shell-wall` + `data-thickness`, `data-faces`, `data-area`; `body-shell-mass-delta`, `body-shell-edges`, `body-shell-note`; `shell-formulation` + `data-value` (global settings); `generate-element` (Generate card); `mesh-shell` + `data-bodies`, `data-quad-fraction`, `data-thickness`, `data-mass-delta` and `mesh-shell-thickness` + `data-on` (mesh panel); `body-shell-row` (Statistics, per body) |
| healing panel | `outline-healing`, `healing-large-assembly` (select), `healing-reimport` |
| mesh list rows | `mesh-row` + `data-mesh-id`, `data-active`, `data-out-of-date`; `mesh-row-failed` |
| body colour / transparency | `body-colour`, `body-transparency` (`aria-label="Body transparency"`), `body-transparency-value` |
| mass properties | `mass-panel`, `mass-material` (select), rows `mass-mass`, `mass-inertia-diag`, `mass-inertia-offdiag` with `data-value` (model units; inertia as a JSON array) |
| physics presets | `preset-mechanical`, `preset-nonlinear`, `preset-cfd-grade` |
| selection tools (Inspector) | `select-tangent`, `select-same-radius`, `select-same-size`, `select-invert` |
| selection right-click menu | `selection-menu`, items `selection-menu-<tangent \| same-radius \| same-size \| invert \| select-other \| clear>` |
| diagnostics card | `diagnostics-card`, `diagnostics-locate`, `diagnostics-retry`, `diagnostics-retry-menu`, items `retry-option` + `data-retry-key`, label `retry-option-label` |
| wrap offer, banner, notes (PR-C4) | `diagnostics-wrap`, `diagnostics-wrap-text`, `diagnostics-wrap-button` (failure card); `wrap-banner` + `data-mesh-id`, `data-volume-delta`, `data-distance-max`, with `wrap-banner-title`, `wrap-banner-volume`, `wrap-banner-distance` (viewport); `mesh-wrap` (mesh panel); `wrap-on` and its `wrap-off` button (Generate card) |
| generate, quick named selection, scope, add to set | `generate-mesh`, `quick-named-selection`, `scope-from`, `entities-add` |
| hidden-bodies chip, replace geometry | `hidden-bodies-chip` (+ `data-count`), `replace-geometry-input` |
| out-of-date marks | `mesh-out-of-date`, `active-mesh-stale` (existing) |

Picking an entity on the canvas stays a real pointer click at a world point projected through the live camera
(`viewBridge`): a WebGL canvas has no DOM per entity, by design.

Before committing evidence, run `python3 tests/agentic/suites/ui/shrink_evidence.py` (needs Pillow): it scales the
screenshots to 2/3 and palettises them (~24 MB → ~7 MB). Pixel checks use the full-size frames during the run.
