# mesh0 QA audit: Phase 0 discovery and execution plan

Status: **awaiting approval** (Phase 0 gate). Nothing outside `docs/qa-audit/` has been written yet.
Baseline: `main` at `fd70ee1` (includes PRs #3 to #20). Branch: `claude/project-thread-car9xq`.

Out of scope, recorded as known gaps rather than bugs (pending the server-vs-browser system-of-record decision):
STEP body names from XDE, `NS_` named-selection tags from CAD, BRepCheck validity reports.

---

## 1. Discovery findings

### 1.1 Layout and stack

| Part | Stack | Path | Launch |
| --- | --- | --- | --- |
| Web app / PWA | Vite 8, React 19, TS 6, zustand, r3f | `apps/web` | `npm run dev` (local engine), `VITE_BACKEND=server npm run dev` (proxies `/api` to `MESH0_API`, default `127.0.0.1:8000`), `npm run build` + `vite preview` (PWA with service worker) |
| In-browser engine | TS port of the Python workers on `@loumalouomega/gmsh-wasm` 0.4.0 (**gmsh 5.0**, OCCT 7.8), one Web Worker per job, IndexedDB store | `apps/web/src/engine`, `apps/web/src/local` | inside the PWA; also runnable in Node (`tests/helpers.ts:newGmsh`) |
| Meshing service | Python, FastAPI, **gmsh 4.15.2** (pip), NumPy, pydantic; one subprocess per job with JSON-lines IPC | `services/mesher` | `uvicorn mesh0_mesher.main:app`; env `MESH0_DATA_DIR`, `MESH0_MAX_THREADS`, `MESH0_JOB_TIMEOUT_S` (unset: 1800 s, and 4 s more per distinct body of an instanced job up to 7200 s; set: that limit for every job) |
| CI | `.github/workflows/ci.yml`: pytest, web typecheck/lint/build, engine parity (`npm test`), PWA e2e (Chromium online + offline) | | |

Key architectural fact for the audit: `apps/web/src/lib/api.ts` exposes **one `Api` surface** with two
implementations, `remoteApi` (HTTP to FastAPI) and `localApi` (gmsh-wasm workers + IndexedDB). The harness drives the
same scenario code through either, which makes Server-vs-PWA parity a property of the harness rather than a second suite.

### 1.2 Server API (all under `/api`)

Projects: `GET/POST /projects`, `GET/PATCH/DELETE /projects/{pid}`, `GET /samples`, `GET /formats`.
Geometry: `POST /projects/{pid}/geometry` (multipart upload = import or **replace**), `POST .../geometry/sample/{s}`,
`POST .../geometry/reprocess` (body = `HealingSettings`: re-heal, units, scale, `body_groups`), `GET .../geometry/topology`,
`GET .../geometry/tessellation`, `POST .../geometry/measure` (`{a,b}` EntityRefs → distance, points, angle), `GET .../geometry/source`.
Settings: `GET/PUT /projects/{pid}/mesh-settings` (`MeshSettings`: global, healing, sizing, inflation, regions, named
selections, virtual topology, suppressed `bodies`, `body_names`, split `operations`).
Meshing: `POST .../estimate`, `POST .../meshes`, `GET .../meshes[/{mid}]`, `GET .../meshes/{mid}/buffer` (M0B binary),
`GET .../meshes/{mid}/export/{inp|msh|vtk|unv|bdf}`. Jobs: `GET /jobs`, `GET /jobs/{id}?since=`, `POST /jobs/{id}/cancel`, SSE `/jobs/{id}/events`.

Outputs the oracles read: `GeometryTopology` (bodies with volume/area/centroid/**unit-density inertia**, faces, edges,
vertices, small_features, interfaces with `kind`/`tied`/`volume`, gaps, `units`, `source_units`, `scale_applied`,
`operations` status), `GeometryState.mapping` (kept / remapped / unmatched / ambiguous per control),
`MeshSummary` (element_counts, quality metrics with std/p99.9, `gates.verdict`, `dof`, worst elements, warnings),
`job.result.diagnostics` on failure.

### 1.3 `.inp` structure (`worker/inp_writer.py`, mirrored by `engine/inpWriter.ts`, byte-identical by existing tests)

`*HEADING` → `*NODE, NSET=NALL` → `*ELEMENT, TYPE=<ccx>, ELSET=ALL_<type>` blocks → `*ELSET, ELSET=EALL, GENERATE` →
`*ELSET` per body / named selection / `QUALITY_FAIL` / `QUALITY_WARN` → `*NSET` → `*SURFACE, NAME=…, TYPE=ELEMENT` (S1…S6)
→ `*TIE, NAME=…` with `TIE<k>_SLAVE`/`TIE<k>_MASTER`. Hex defaults via `elements.py:solver_type`: linear → `C3D8I`,
quadratic serendipity → `C3D20R`. No `*MATERIAL`/`*STEP` is written (mesh-only deck), so the solver oracle appends them.

### 1.4 Frontend testability

* Only **3** `data-testid`s exist (`active-mesh-stale`, `mesh-out-of-date`, `diagnostics-card`) plus `data-export`, `data-status`.
  UI specs will use roles, titles and visible text (as `tests/e2e/pwa.e2e.ts` does) and, in dev-server mode,
  read state by importing the app's own module instance: `page.evaluate(() => import('/src/store/workspace.ts'))`
  (Vite serves one module per URL, so this is the live store; read-only use, no source change). Lack of stable
  selectors is itself logged as a P3 gap.
* Mass is **frontend-only**: `Inspector.tsx:MassProperties` multiplies the API's unit-density inertia/volume by a density
  preset kept in `localStorage['mesh0.density']`. The mass oracle therefore checks the API inertia tensor analytically and
  the UI panel text for the chosen material.
* Viewport picking is WebGL raycasting on a canvas; selection-tool specs pick through the store's actions and verify
  results in the store and in screenshots, plus a small number of real canvas clicks (box select, select-behind) to
  cover the pointer path.

### 1.5 Environment inventory (this cloud container)

| Tool | Status |
| --- | --- |
| Python 3.13.18, pytest | present |
| gmsh 4.15.2 (pip) with OCC STEP/IGES/BREP/STL write | installed during discovery (`pip install -r services/mesher/requirements.txt`); needed `apt-get install libglu1-mesa libgl1 libxrender1 libxcursor1 libxft2 libxinerama1` |
| FastAPI / uvicorn / numpy / pydantic | installed from requirements |
| Node 22.23, npm, `apps/web` deps (incl. playwright 1.63.0, gmsh-wasm 0.4.0) | `npm ci` done |
| Chromium for Playwright | pre-installed at `/opt/pw-browsers` (do **not** run `playwright install`) |
| CalculiX `ccx` 2.21 | **installed** via `apt-get install calculix-ccx` → full solver oracle available |
| cadquery / OCP | absent; not needed (gmsh OCC kernel covers all corpus construction and export) |
| Docker | present, unused |
| Resources | 4 vCPU, 15 GB RAM, ample disk |

Prerequisite script (Wave 1 writes it as `tests/agentic/setup_env.sh`): the apt packages above + `calculix-ccx`,
`pip install -r services/mesher/requirements.txt`, `npm ci` in `apps/web`. Fallback if `ccx` is unavailable on a
runner: the `.inp` validator still runs every structural check and marks solver checks `skipped`, never `passed`.

### 1.6 Baseline of the existing suites (before any audit code)

All green: 54 pytest, 112 engine/parity, 13 PWA e2e. Details in §8.

### 1.7 Pre-identified risk areas (hypotheses to test, not findings)

1. **Engine version split**: server gmsh 4.15.2 vs PWA gmsh 5.0. Existing parity tests claim identical topology and
   statistically equal meshes on the 8 samples; the corpus will probe beyond them (IGES, STL, units, failures).
2. **Determinism**: regenerating `services/mesher/samples` rewrites every STEP (header timestamps), so corpus files must be
   normalised (fixed `FILE_NAME` timestamp/author) to be byte-stable and hashable.
3. **Hex** is "hexahedral by subdivision": expect 100 % hex counts but degraded quality; the capability grade must
   look at Jacobian/aspect ratio, not just element type.
4. **Remap** tolerance is centroid 0.1 % of diagonal and size 1 %; designed pairs sit on both sides of these limits.
5. **Mass** depends on a browser preference, so server-only flows cannot verify it.
6. **Known flaky**: one API test in `test_api.py`/`test_operations.py` (CI race), and `test_proximity_detection_is_cheap_on_housing`
   (wall-clock ratio). The audit re-runs infra failures once and labels them `flaky`, not `bug`.

---

## 2. Synthetic CAD corpus (30 geometries, 6 tiers)

Generator: `tests/corpus/generate_corpus.py`, gmsh OpenCASCADE Python API only, deterministic (fixed parameters, no
randomness; STEP/IGES headers normalised after writing; `sha256` recorded). Default unit mm. Primary format STEP;
other formats where the test needs them. Files are committed (total budget **≤ 15 MB**, every file ≤ 3 MB) and the
generator has a `--check` mode that regenerates into a temp dir and compares hashes.

### Tier A: analytical primitives (closed-form truth)

| ID | Geometry | Formats | Ground truth |
| --- | --- | --- | --- |
| A01 `cube_100` | 100 mm cube at origin | STEP, BREP | V = 1e6, A = 6e4, I_c = m·a²/6 per axis, 1/6/12/8 topology |
| A02 `cylinder_r25_h100` | Ø50 × 100 | STEP | V = πr²h, A = 2πr(r+h), I_zz = mr²/2, I_xx = m(3r²+h²)/12, 3 faces |
| A03 `sphere_r50` | Ø100 sphere | STEP | V = 4/3πr³, A = 4πr², I = 2/5·mr² |
| A04 `tube_ri20_ro25_l200` | thick tube, 5 mm wall | STEP | V, A, I_zz = m(ri²+ro²)/2; wall thickness 5 for proximity |
| A05 `torus_R60_r10` | torus | STEP | V = 2π²Rr², A = 4π²Rr; single doubly-curved face (curvature capture) |
| A06 `cantilever_200x20x20` | prismatic bar | STEP | V, I; hex-sweepable; **solver oracle**: tip deflection PL³/3EI (+ Timoshenko shear term) for C3D20R / C3D8I / C3D10 / C3D8 |

### Tier B: thin walls and defeaturing

| ID | Geometry | Purpose / truth |
| --- | --- | --- |
| B01 `thin_plate_1mm_slot` | 120 × 60 × 1 plate, 0.6 mm slot, Ø8 hole | proximity: ≥ N cells across 1 mm thickness and 0.6 mm slot when on, fewer when off |
| B02 `shelled_box_1p5` | 80 × 60 × 40 box shelled to 1.5 mm, open top | thin-wall proximity, shell (surface) meshing, V exact |
| B03 `block_tiny_fillet_chamfer` | 50 mm block with r 0.2 fillet, 0.1 chamfer, 0.05 mm short edge | small-feature list (kinds, counts, values); size floor on vs off changes min element size |
| B04 `plate_pinhole_sliver` | plate with Ø0.3 pin hole and a 0.02 mm sliver face from an offset cut | small_face / sliver_face detection, defeature threshold retry |
| B05 `selection_fixture` | block with fillet chain (tangent), 4 holes Ø10, 2 holes Ø6, 3 equal-area pads | tangent-chain / same-radius / same-size expected face sets (by locator), invert counts |

### Tier C: multi-body and contacts

| ID | Geometry | Truth |
| --- | --- | --- |
| C01 `stack_touching` | two 50 mm cubes sharing a 50×50 face | 1 contact, area 2500, conformal shared nodes on the face |
| C02 `overlap_2mm` | two blocks overlapping by 2 mm | 1 overlap, volume exact (50·50·2), overlap body count |
| C03 `gaps_0p05_and_0p5` | three blocks: 0.05 mm gap (below 0.1 tolerance) and 0.5 mm gap | 1 gap reported (0.05 ± 1e-6), the 0.5 mm one not; distances via measure |
| C04 `groups_tie_3body` | base plate + two blocks on it, groups {base}, {blocks} | 2 tied interfaces → 2 `*TIE` with non-empty surfaces; blocks share topology with each other only if touching; **solver oracle**: tied assembly in tension carries load (reaction = applied) |
| C05 `pin_in_hole_clearance` | Ø20 pin in Ø20.16 hole (0.08 radial clearance) + 30° rotated block 15 mm away | curved gap < 0.1 detected; measure: distance 15.000, angle 30° between face normals |

### Tier D: dirty CAD and format parity

| ID | Geometry | Truth |
| --- | --- | --- |
| D01 `bar_format_parity` | A06 bar with a Ø10 cross hole, written as STEP, IGES, BREP, STL (fine) | same V/A/topology for STEP/IGES/BREP (IGES may import as faces → sewn); STL V within 0.5 %, faces = facets |
| D02 `cube_in_inches` | 4 in cube, STEP declared INCH | `source_units` = in, `scale_applied` = 25.4, V = (101.6)³ mm³ |
| D03 `cube_in_metres` | 0.1 m cube, STEP declared METRE | scale 1000, V = 1e6 mm³; also scale_factor override test |
| D04 `open_shell_box` | box with one face removed + 1e-6 mm vertex jitter | healing visible: sewing result, solid not formed → warning; reheal with options on/off |
| D05 `stl_sphere_and_leaky` | closed STL sphere + STL with a missing triangle | closed → solid, V within 1 %; leaky → clear error or warning, no hang |

### Tier E: replace / remap pairs (v1 → v2)

| ID | Change | Expected mapping report |
| --- | --- | --- |
| E01 `bracket_hole_moved` | one hole moved 5 mm | controls on unchanged faces `kept`; on the hole face `unmatched` (beyond 0.1 % of diag); none dropped |
| E02 `assembly_reordered` | same 3 bodies written in a different order (tags shuffle) | all `remapped`, zero lost; body groups and split still valid |
| E03 `bracket_mm_vs_in` | v2 = v1 exported in inches | all `kept`/`remapped` via scale; split point scaled |
| E04 `block_fillet_added` | v2 adds a fillet on one edge | the filleted edge's control `unmatched`; adjacent face controls follow `remapped` or `ambiguous` exactly as the rule predicts |

Each pair carries a canonical settings file (`E0x.settings.json`) with face/edge/vertex/body sizing, inflation, a named
selection, virtual topology, a suppressed body, a split plane and a body group, all defined by locators.

### Tier F: failure and stress

| ID | Geometry | Expectation |
| --- | --- | --- |
| F01 `self_intersecting` | a solid whose face pierces another | mesh fails cleanly; `diagnostics` names failing face(s); retry options offered |
| F02 `edge_contact_nonmanifold` | two cubes touching along one edge only | no crash; interface/contacts behaviour recorded |
| F03 `perforated_block_100` | 150 mm block with 10 × 10 Ø4 holes | performance scaling, element counts, timing; timeout budget 120 s server / 240 s browser |
| F04 `needle_1000_to_1` | 1000 × 1 × 1 bar | sizing sanity (no runaway element counts at default fineness), aspect-ratio warnings |
| F05 `corrupt_inputs` | zero-byte `.step`, truncated STEP, PNG renamed `.step`, IGES with bad units | clean 4xx/failed job with a message, never a hang or a 500 |

Estimated footprint: ~6 MB (STEP 10–200 KB each; D01/D05 STL ~1–2 MB; F03 STEP ~1 MB).

### 2.1 `tests/corpus/manifest.json` schema

```jsonc
{
  "version": 1, "generator": "tests/corpus/generate_corpus.py", "gmsh": "4.15.2", "unit": "mm",
  "geometries": [{
    "id": "A02", "slug": "cylinder_r25_h100", "tier": "A",
    "files": { "step": { "path": "A/A02_cylinder_r25_h100.step", "sha256": "…", "bytes": 0 } },
    "source_unit": "mm",
    "truth": {
      "bodies": 1, "faces": 3, "edges": 3, "vertices": 2,
      "volume": 196349.54, "area": 19634.95, "bbox": [-25,-25,0,25,25,100], "centroid": [0,0,50],
      "inertia_unit_density": [[…],[…],[…]],          // about the centroid, density 1
      "mass_kg": { "steel": 1.5413, "aluminium": 0.5301 },
      "interfaces": [], "gaps": [], "small_features": { "min": {}, "max": {} },
      "measurements": [{ "a": {"locator": …}, "b": {"locator": …}, "distance": 0, "angle_deg": 90 }],
      "remap": null
    },
    "locators": { "top_face": { "dim": 2, "point": [0,0,100], "normal": [0,0,1] } },
    "tolerances": { "volume_rel": 1e-4, "area_rel": 1e-3, "inertia_rel": 1e-3, "mesh_volume_rel": { "order1": 0.03, "order2": 0.005 } },
    "mesh_expect": { "should_mesh": true, "hex_sweepable": false, "proximity_cells": null },
    "budget_s": { "server": 30, "browser": 60 },
    "features": ["import.step", "mass", "inertia", "mesh.tet", "export.inp"]
  }]
}
```

Locators (point + normal / point on edge) are resolved to tags from the topology report at test time, so ground truth never
depends on gmsh tag order (which differs between engines and after replace).

---

## 3. Oracles (`tests/agentic/oracles/`, Python, JSON in/out CLIs callable from any suite)

1. `geometry.py`: compares topology/volume/area/centroid/inertia/bbox/interfaces/gaps/small features/measurements to
   the manifest with per-field tolerances; resolves locators to tags.
2. `inp_validate.py`: parses a deck and checks: keyword syntax and order; unique node/element ids; every connectivity id
   exists; node count per type; **positive corner Jacobian / signed volume** per element (winding); hex type is `C3D20R`
   (quadratic) / `C3D8I` (linear) by default and follows `hex_formulation`; `QUALITY_FAIL`/`QUALITY_WARN` sizes equal
   `gates.failed_elements`/`warned_elements` and their members really violate the thresholds (recomputed); every
   `*SURFACE` face id is a boundary face of its element; each `*TIE` names two existing non-empty surfaces whose faces
   are geometrically coincident within tolerance; per-body ELSET volumes sum to the body volume.
3. `ccx_check.py`: appends `*MATERIAL` (steel), boundary on a locator face, `*STATIC` load, runs `ccx` with a timeout, and
   checks: solver accepted the deck (no `*ERROR`), cantilever tip deflection vs analytical (A06), load transfer across
   `*TIE` (C04), reaction balance. Records `skipped` if `ccx` is missing.
4. `mesh_metrics.py`: from `.msh`/M0B: element-volume sum vs CAD volume, min/percentile Jacobian, aspect ratio, cells
   across thin walls along locator rays (proximity), min edge length vs size floor.
5. `parity.py`: Server vs PWA diff of topology (exact counts, volumes 1e-6), mapping reports (exact), element counts
   (±10 %, versions differ), gate verdicts (exact), deck structure (same set names and types), timings.

## 4. Harness (`tests/agentic/harness/`, TypeScript on `node --test`, same runtime as the existing suites)

* `servers.ts`: boots uvicorn on a free port with `MESH0_DATA_DIR=<tmp>`, Vite dev (local or `VITE_BACKEND=server` +
  `MESH0_API`), and `vite preview` of the built PWA, each on isolated ports, with readiness probes and guaranteed teardown.
* `drivers.ts`: `ServerDriver` (the `remoteApi` calls over HTTP from Node) and `PwaDriver` (Playwright page on the dev
  server that imports `/src/lib/api.ts` and calls `localApi` in the browser). Both implement one `Driver` interface;
  scenarios are written once.
* `browser.ts`: Chromium launcher (pre-installed, `--trace off`), console/pageerror/WebGL-context-lost/worker-error
  watchers, offline toggle after `navigator.serviceWorker.ready`, screenshot + log capture on failure, `performance.memory`
  and JS heap sampling.
* `budget.ts`: per-step deadlines (server 30 s, browser 60 s, stress tier explicit), job cancel on timeout, result
  recorded as `timeout` instead of hanging.
* `results.ts`: every test writes rows `{lane, geometry, feature, mode, status: pass|fail|skip|timeout|flaky|known_gap, metrics, evidence}` to `docs/qa-audit/raw/<lane>.json`.

Playwright and Vite are loaded from `apps/web/node_modules` through `createRequire`, so the audit adds no dependencies.
Entry points: `npm --prefix apps/web exec -- node --test tests/agentic/suites/<lane>/*.test.ts` wrapped as
`tests/agentic/run.sh [lane…]`.

---

## 5. Feature coverage matrix

Legend: S = server lane, P = PWA lane (in-browser engine), U = browser UI spec, ⊘ = known gap (excluded).

| Feature | Geometries | Suite | Modes | Oracle |
| --- | --- | --- | --- | --- |
| STEP import | all STEP | 2A | S P | topology counts, V/A vs truth |
| IGES import | D01 | 2A | S P | parity with STEP version |
| BREP import | A01, D01 | 2A | S P | parity with STEP version |
| STL import | D01, D05 | 2A | S P | V within 0.5–1 %, leaky handled |
| Visible healing options | D04, B04 | 2A | S P U | reprocess with each toggle; warnings/report change |
| Conformal assemblies | C01, C04 | 2A, 2C | S P | shared face count; coincident nodes in mesh |
| Topology report | all | 2A | S P | counts + face types vs truth |
| Small-feature detection | B03, B04 | 2A | S P | kinds/values vs truth |
| File unit / model unit / scale | D02, D03, E03 | 2A | S P U | `source_units`, `scale_applied`, V scaled |
| Mass and inertia | A01–A06 | 2A (API inertia), 2D (UI mass) | S P U | analytic tensor; UI mass for steel/aluminium |
| Overlap / touch / < 0.1 mm gap | C01–C03, C05 | 2A | S P | interface kinds, areas, overlap V, gap distances |
| Distance and angle measure | C03, C05, A01 | 2A | S P | distance/angle vs truth |
| Plane split | A01, A06, E01–E03 | 2A | S P | body count/volumes after split; `keep` variants |
| Split re-applied after re-heal / replace / unit change | E01–E03, D02 | 2A | S P | `operations` status, volumes after replay |
| Shared topology per group vs `*TIE` | C04, E02 | 2C | S P | interface `tied`; deck `*TIE` + ccx load transfer |
| Tet linear / quadratic | A01–A05, B, C | 2B | S P | element types, V error, Jacobian |
| Hex linear / quadratic | A01, A06 | 2B | S P | hex ratio, Jacobian, ccx deflection |
| Shell tri / quad | B02, A01 | 2B | S P | element types (S3/S4/S6/S8), area vs truth |
| Body / face / edge / vertex sizing | A06, B05 | 2B | S P | local h measured near locator vs requested |
| Inflation layers (prism / face / graded) | A04, A06 | 2B | S P | prism count, first-layer thickness, layer count |
| Regions of influence (sphere/box) | A01 | 2B | S P | local h inside region vs outside |
| Named selections | B05, C04 | 2B, 2C | S P | ELSET/NSET/SURFACE present with expected members |
| Virtual topology | B05 | 2B | S P | compound face meshed without the internal edge |
| Body suppression | C04 | 2B | S P | suppressed body absent from mesh and deck |
| Physics presets | A06 | 2D | U | settings after preset click equal the preset table |
| Proximity capture | B01, B02, A04 | 2B | S P | cells across thickness/slot, on vs off |
| Size floor on / off | B03, B04 | 2B | S P | min element size vs floor |
| Control persistence + report accuracy (replace / re-heal / rescale) | E01–E04 | 2B | S P U | mapping report = manifest expectation, item by item |
| Pass / Warn / Fail verdicts | A01, F04, B03 | 2C | S P | verdict recomputed from metrics and thresholds |
| DOF count | all meshed | 2C | S P | dof = 3 × nodes in deck |
| Per-metric statistics | all meshed | 2C | S P | min/max/mean/std/p99.9 recomputed from mesh |
| Histogram bar click-filter | A01 | 2D | U | isolated element count = bin count |
| Out-of-date flag | A01, E01 | 2C, 2D | U | flag set on geometry/settings change, cleared on revert / remesh |
| Failure diagnosis + retry | F01, B04 | 2C | S P U | diagnostics entities, highlighted faces, retry changes settings |
| Expand tangent / same radius / same size | B05 | 2D | U | expected face sets |
| Invert / select behind / box select | B05, C04 | 2D | U | counts, pointer path |
| Saved selection bound to sizing | B05 | 2D, 2B | U S | scoped control resolves to the named selection's faces |
| Hide / isolate / show all | C04 | 2D | U | visibility state + screenshots |
| Per-body colour / transparency | C04 | 2D | U | store state, persisted |
| Shortcut map | n/a | 2D | U | every entry in `lib/shortcuts.ts` triggers its action |
| Standard / ortho views | A01 | 2D | U | camera direction/projection per view |
| Shaded / edges / wireframe | A01 | 2D | U | render mode cycle + screenshots |
| Node mode (ids, coordinates) | A01 | 2D | U | picked node id/coords equal the deck's `*NODE` line |
| `.inp` export | all meshed | 2C | S P | full validator |
| `C3D20R` / `C3D8I` defaults | A06 | 2C | S P | validator + ccx |
| `QUALITY_FAIL` / `QUALITY_WARN` | F04, B03 | 2C | S P | set sizes and members |
| `*TIE` | C04 | 2C | S P | validator + ccx |
| Offline PWA | core 8 (A01, A03, A06, B01, C01, C04, D01-step, F01) | 2E | P offline | same results online vs offline; SW serves everything |
| Server vs PWA parity | all | 2E | S P | parity engine |
| STEP body names, `NS_` tags, BRepCheck | n/a | n/a | ⊘ | recorded as known gaps |

---

## 6. Wave architecture

All sub-agents run in the cloud container, on this branch, each with a **disjoint write directory**. No sub-agent edits
application source. The main agent owns `docs/qa-audit/*.md` and merges results. Sub-agents use the session's default
model (Opus); the Wave 3 read-only tracers use the `Explore`-style read-only toolset. A shared `tests/agentic/README.md`
contract (Driver interface, result row schema, locator format) is written by the main agent **before** Wave 1 starts, so
parallel builders agree on interfaces.

| Wave | Agents (parallel) | Scope | Writes only to | Depends on |
| --- | --- | --- | --- | --- |
| 1 | **1A corpus-builder** | generator, 30 geometries, manifest, `--check` mode, size check | `tests/corpus/` | contract |
| 1 | **1B oracle-validator-builder** | oracles 1–5 + their unit tests on hand-written tiny decks | `tests/agentic/oracles/` | contract |
| 1 | **1C harness-builder** | servers, drivers, browser, budget, results, `setup_env.sh`, `run.sh`, smoke test booting all 3 targets | `tests/agentic/harness/`, `tests/agentic/*.sh` | contract |
| Gate 1 | main | `generate_corpus.py --check` 100 %, manifest validates against schema, oracle unit tests pass, all 3 targets boot and serve a sample | | |
| 2 | **2A suite-import-healing** | §5 import/healing/units/mass/interfaces/measure/split rows | `tests/agentic/suites/import_healing/`, `docs/qa-audit/raw/import_healing.json` | Gate 1 |
| 2 | **2B suite-mesh-controls** | element types, local controls, proximity, floor, remap | `…/suites/mesh_controls/`, `raw/mesh_controls.json` | Gate 1 |
| 2 | **2C suite-quality-failure-export** | gates, stats, stale, diagnostics, tie, `.inp` + ccx across tiers | `…/suites/quality_export/`, `raw/quality_export.json` | Gate 1 |
| 2 | **2D suite-ui-selection-viewing** | Playwright UI specs | `…/suites/ui/`, `raw/ui.json`, `docs/qa-audit/evidence/ui/` | Gate 1 |
| 2 | **2E suite-pwa-offline-parity** | whole corpus through in-browser engine, offline subset, timing/heap, parity diff | `…/suites/pwa_parity/`, `raw/pwa_parity.json`, `evidence/pwa/` | Gate 1 |
| Gate 2 | main | all raw JSON present; every §5 row has ≥ 1 result; infra failures re-run once and labelled; zero unexplained harness crashes | | |
| 3 | **3A root-cause-backend-mesher** (read-only) | trace S-mode failures to `file:line` | `docs/qa-audit/rootcause/backend.md` | Gate 2 |
| 3 | **3B root-cause-frontend-pwa** (read-only) | trace P/U failures and divergences | `docs/qa-audit/rootcause/frontend.md` | Gate 2 |
| 3 | **3C mesh-capability-assessor** (read-only) | maturity grades per capability with metrics | `docs/qa-audit/rootcause/capability.md` | Gate 2 |
| 4 | main | `REPORT.md`, `PARITY_MATRIX.md`, `GAP_AND_PR_ROADMAP.md` (P0–P3 PR blueprints) | `docs/qa-audit/*.md` | Wave 3 |

Concurrency limits on this 4-vCPU / 15 GB container: Wave 2 runs **5 agents** but test execution is serialised through a
lock file in the harness for browser lanes (2D, 2E) and capped at 2 concurrent gmsh jobs for server lanes, so timing
numbers stay meaningful. Expected wall-clock: Wave 1 ≈ 1–1.5 h, Wave 2 ≈ 2–3 h, Wave 3 ≈ 1 h, Wave 4 ≈ 30 min.
That is 11 sub-agents in total, which is token-heavy; the alternative is running Waves 1–3 sequentially in this thread
(fewer tokens, roughly 2× wall-clock).

Commits: each wave lands as commits on `claude/project-thread-car9xq`; one PR collects the audit, opened after Gate 1 as
a draft and marked ready after Wave 4. CI is not changed (that would be a production edit); `run.sh` documents how to run it.

---

## 7. Severity rubric for the roadmap

* **P0 Blocker**: crash, hang, data loss, corrupt or solver-rejected deck, wrong result silently presented as valid.
* **P1 Accuracy / correctness**: geometry/mass/measurement outside tolerance, wrong mapping report, wrong verdict, bad winding, `*TIE` wrong.
* **P2 UX / parity**: Server vs PWA divergence, misleading message, missing feedback, offline gaps.
* **P3 Enhancement**: missing capability or testability (e.g. stable `data-testid`s), performance headroom.

---

## 8. Baseline of existing suites in this container

Run on 2026-12-03 at `fd70ee1`, 4 vCPU container:

| Suite | Command | Result | Wall-clock |
| --- | --- | --- | --- |
| Service pytest | `cd services/mesher && python3 -m pytest -q` | 54 passed | 84 s |
| Engine + parity (gmsh-wasm vs Python) | `cd apps/web && npm test` | 112 / 112 passed | 135 s |
| PWA e2e (Chromium, online + offline) | `npm run build && npm run test:e2e` | 13 / 13 passed | 96 s |

The known-flaky API test did not fail in this run. `make samples` was **not** used for the baseline: it rewrites every
sample STEP (header timestamps), see risk 2 in §1.7.
