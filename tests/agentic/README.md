# mesh0 agentic QA suite: shared contract

This file is the interface every audit lane builds against. Plan: `docs/qa-audit/EXECUTION_PLAN.md`.
Change this file only from the coordinating thread (integration branch `claude/project-thread-car9xq`).

## Ground rules

* **No production code edits.** Audit lanes write only under `tests/corpus/`, `tests/agentic/`, `docs/qa-audit/`,
  and only inside the directory their lane owns (table below).
* Integration branch: `claude/project-thread-car9xq`. Each lane works on its own branch based on it and opens its
  PR **into the integration branch**, not into `main`. The integration branch goes to `main` as one PR after Wave 4.
* Every script stays runnable as a permanent regression suite. No network access at test time except localhost.
* Environment setup: `tests/agentic/setup_env.sh` (apt: `libglu1-mesa libgl1 libxrender1 libxcursor1 libxft2
  libxinerama1 calculix-ccx`; `pip install -r services/mesher/requirements.txt`; `npm ci` in `apps/web`). Playwright's
  Chromium is pre-installed in the cloud container; never run `playwright install` there.

## Directory ownership

| Lane | Owns |
| --- | --- |
| 1A corpus | `tests/corpus/` |
| 1B oracles | `tests/agentic/oracles/` |
| 1C harness | `tests/agentic/harness/`, `tests/agentic/setup_env.sh`, `tests/agentic/run.sh` |
| 2A import/healing | `tests/agentic/suites/import_healing/`, `docs/qa-audit/raw/import_healing.json`, `docs/qa-audit/evidence/import_healing/` |
| 2B mesh controls | `tests/agentic/suites/mesh_controls/`, `docs/qa-audit/raw/mesh_controls.json`, `docs/qa-audit/evidence/mesh_controls/` |
| 2C quality/failure/export | `tests/agentic/suites/quality_export/`, `docs/qa-audit/raw/quality_export.json`, `docs/qa-audit/evidence/quality_export/` |
| 2D UI | `tests/agentic/suites/ui/`, `docs/qa-audit/raw/ui.json`, `docs/qa-audit/evidence/ui/` |
| 2E PWA offline + parity | `tests/agentic/suites/pwa_parity/`, `docs/qa-audit/raw/pwa_parity.json`, `docs/qa-audit/evidence/pwa_parity/` |
| 3A/3B/3C | `docs/qa-audit/rootcause/<backend|frontend|capability>.md` |
| Coordinator | this README, `docs/qa-audit/*.md` |

## Corpus (`tests/corpus/`)

* `generate_corpus.py` (gmsh OCC Python API, deterministic; `--check` regenerates into a temp dir and compares sha256).
* Files under `tests/corpus/<tier>/<ID>_<slug>.<ext>`; E-tier pairs as `<ID>_<slug>.v1.step` / `.v2.step` plus
  `<ID>.settings.json` (canonical controls defined by locators). STEP/IGES headers normalised (fixed timestamp, author,
  originating system) so bytes are stable.
* `manifest.json` follows the schema in EXECUTION_PLAN §2.1 and `manifest.schema.json` (owned by 1A).

### Manifest truth conventions (the geometry oracle assumes these)

* `area` is the sum of body areas (a face shared by two bodies is counted twice).
* `centroid` is volume-weighted over all bodies; `inertia_unit_density` is the 3×3 tensor about that combined centroid
  at density 1 (mm⁵); masses use 7850 (steel) and 2700 (aluminium) kg/m³.
* `interfaces`: list of `{kind: contact|overlap, tied: bool, area, volume, bodies: [locator, locator]}`.
* `remap`: `{counts: {kept, remapped, unmatched, ambiguous}, items: [{owner_name, dim?, status | [allowed statuses]}]}`.
* `midsurface` (tier J, Wave D): `{bodies: [{class, thickness, area, faces, free_edges, shell_volume, mass_delta_percent}], why}`,
  one entry per body in file order. `area` is the area of the mid-surface with every wall carried to the mid plane of
  the wall it joins; `free_edges` counts the edges that belong to one face (ends of walls and holes; a full circle is
  one edge); `shell_volume` is area × thickness and `mass_delta_percent` compares it with `truth.volume`.
  A body with more than one wall thickness or a tapered wall (J04, J05; PR-D2) has `thickness: null` and `walls: [{thickness,
  area, faces, tapered?, min?, max?}]`, thinnest first (a tapered wall by the mean of its thickness, which is its value at
  the middle of its face); `shell_volume` is the sum of area × thickness. J04 also gives `taper`, the closed form of the
  thickness along the tapered wall's mid-plane.
* `fasteners` (J07, Wave D): `{order, groups: [{kind, bolt, nut, washers, clamped, threaded, axis: {point, direction},
  shank_radius, grip_length, head_side, bearing_outer_radius, thread_length?}], counts, not_fasteners, conventions,
  reach}`. Bodies are locator keys and `order` lists them as the file writes them. The axis point is the centre of the
  bearing plane under the head (a stud: under its nut) and the direction runs from there along the shank; the grip
  length is measured between the bearing faces on the clamped bodies, washers not counted.

### Locator format (used by manifest, settings files and every suite)

```jsonc
{ "dim": 2, "point": [x, y, z], "normal": [nx, ny, nz] }   // face: closest face to point, normal check optional
{ "dim": 1, "point": [x, y, z] }                            // edge: closest edge to point
{ "dim": 0, "point": [x, y, z] }                            // vertex
{ "dim": 3, "point": [x, y, z] }                            // body containing the point (or closest centroid)
```

Points are in the file's model units **after** import scaling to mm. Resolution against a `GeometryTopology` (plus
its viewport tessellation where available) is done by `oracles/locate.py` (Python) and `harness/locate.ts`
(TypeScript, the reference implementation). Both implement this **one rule** and must give the same tags:

With `tol = 1e-3 × topology.diagonal`:
* dim 0: the vertex within `tol` of the point.
* dim 1 / dim 2: the edge / face closest to the point, measured on the viewport tessellation (edge polylines, face
  triangles). With `normal` (faces), drop faces whose normal at the closest point has dot < 0.9 with it; if that leaves
  none, ignore the sign (OCC parametric normals are not always outward). The closest must lie within `snap` (default
  2 % of the diagonal, covers chord error), and every other candidate must be farther by more than `tol`, else ambiguous.
* dim 3: the body whose closed tessellated boundary contains the point (ray parity); if none contains it, the body with
  the closest centroid, unambiguous by `tol`.
* No tessellation: dims 1/2 fall back to bbox containment inflated by `tol`, which must be unique.

Zero or several matches are an error (`LocateError` / `status: fail`), never a guess. Corpus authors (1A) place
locator points on the entity (face interiors away from edges by more than 2 × `tol`) so both resolvers agree trivially.

## Oracles (`tests/agentic/oracles/`, Python 3.11+, numpy, gmsh)

Every oracle is a module runnable as `python3 -m tests.agentic.oracles.<name>` from the repo root, reading one JSON
object on stdin and writing one JSON object on stdout:

```jsonc
// out
{ "oracle": "inp_validate", "status": "pass" | "fail" | "skip", "checks": [ { "name": "...", "status": "pass|fail|skip", "expected": ..., "actual": ..., "detail": "..." } ] }
```

Modules: `geometry` (topology report vs manifest truth), `inp_validate` (deck structure, winding, sets, ties, and
since PR-D6 the connection rows `connections.*`: beams with a section and two distinct nodes, couplings on surfaces
that exist and are not empty, every dependent node constrained once, every pre-tension node used once and off the
coupling reference nodes, contact pairs on two different surfaces; beam and spring elements and their nodes are kept
apart from the mesh, so the mesh rows grade the mesh alone),
`ccx_check` (append material/BC/load, run ccx with timeout; `skip` if ccx is absent, never `pass`), `bolt_check`
(a deck with beam bolts: the preload step, then the bolts locked and an optional load; every bolt at its preload,
the contact pairs carrying the sum, no singular matrix; `skip` without ccx), `mesh_metrics`
(from `.msh`: volume sum, Jacobians, cells across a locator ray, min edge), `parity` (two driver results → diff),
`locate` (locators → tags). Each has unit tests in `tests/agentic/oracles/tests/` runnable with `pytest`.

Shell decks (Wave D PR-D3). `inp_validate` runs its shell checks whenever the deck has shell elements with a
`*SHELL SECTION`: `shell_section_sets_exist`, `shell_elements_in_one_section`, `shell_section_material`,
`shell_thickness_positive` (sections and `*NODAL THICKNESS`), `shell_elements_not_inverted`,
`shell_normals_consistent` (across every edge of exactly two elements that is not a fold of more than 60 degrees),
`shell_thickness_vs_curvature`, `body_elsets_cover_shells`, and with `expect.shell_area` (+ `shell_area_rel`) /
`expect.min_quad_fraction` the area and the share of quadrilaterals; `stats.shell` has the counts. `ccx_check`
takes a shell deck as it takes a solid one (the material goes to every section, a fixed selection holds all 6
degrees of freedom, face loads on S1 / S2 and edge loads on S3 to S6) and, for a comparison of a shell with a solid,
`probes: [{name, point}]`, `gauges: [{name, point, radius}]` and
`reference: {probes: {name: value}, gauges: {name: value}, rel}`: the displacement magnitude and the von Mises
stress are read at the points by a least-squares fit over the 16 nearest nodes, never at the nearest node.

## Harness (`tests/agentic/harness/`, TypeScript, `node --test`)

Playwright and Vite are loaded from `apps/web/node_modules` via `createRequire`; no new dependencies.

```ts
export type Mode = 'server' | 'pwa'
export interface Driver {
  mode: Mode
  // mirrors apps/web/src/lib/api.ts (Api); same names, same payloads, same return types
  createProject(name: string): Promise<Project>
  uploadGeometry(pid: string, file: { name: string; bytes: Uint8Array }): Promise<Job>
  reprocessGeometry(pid: string, healing: HealingSettings): Promise<Job>
  topology(pid: string): Promise<GeometryTopology>
  project(pid: string): Promise<Project>                 // includes geometry.mapping
  measure(pid: string, a: EntityRef, b: EntityRef): Promise<Measurement>
  getSettings(pid: string): Promise<MeshSettings>
  putSettings(pid: string, s: MeshSettings): Promise<MeshSettings>
  createMesh(pid: string, name: string, s: MeshSettings): Promise<Job>
  mesh(pid: string, mid: string): Promise<MeshSummary>
  exportText(pid: string, mid: string, fmt: 'inp' | 'msh' | 'vtk'): Promise<string>
  waitJob(jobId: string, budgetMs: number): Promise<Job>  // resolves on done/failed; on budget: cancels, returns status 'timeout'
  close(): Promise<void>
  // added by 1C (PR #21): tessellation, job, cancelJob, importGeometry, meshAndWait, target, page, watcher;
  // a timed-out DriverJob also carries budget_ms and status_after_cancel. See harness/drivers.ts.
}
export function serverDriver(): Promise<Driver>          // uvicorn on a free port, MESH0_DATA_DIR=<tmp>
export function pwaDriver(opts?: { offline?: boolean }): Promise<Driver>  // Chromium on Vite dev, localApi in page
```

Offline mode cannot import `/src` from a production build, so `harness/build_pwa.ts` builds a copy into
`tests/agentic/harness/.cache/dist-pwa` with one extra inline module setting `window.__mesh0QA = { api }`;
`apps/web/dist` and `vite.config.ts` are untouched.

Also: `servers.ts` (boot/teardown uvicorn, vite dev local, vite dev `VITE_BACKEND=server`, vite preview of the build,
isolated free ports, readiness probes), `browser.ts` (console/pageerror/WebGL context lost/worker error watchers,
offline toggle after `serviceWorker.ready`, screenshot + logs on failure, heap sampling), `budget.ts`
(server 30 s, browser 60 s defaults; manifest `budget_s` overrides), `oracle.ts` (spawn a Python oracle with JSON),
`results.ts` (writer below), `locate.ts`, `corpus.ts` (load manifest, read files).

Default budgets: geometry or mesh job 30 s server / 60 s browser; tier F stress uses manifest `budget_s`.
Concurrency: browser lanes take `tests/agentic/.locks/browser.lock` (serialised); server lanes at most 2 concurrent jobs.

## Result rows (`docs/qa-audit/raw/<lane>.json`)

```jsonc
{ "lane": "mesh_controls", "commit": "<sha>", "started": "ISO", "finished": "ISO", "env": { "gmsh_py": "4.15.2", "gmsh_wasm": "5.0", "ccx": "2.21" },
  "rows": [ {
    "id": "mesh_controls/proximity/B01/server",
    "feature": "mesh.proximity",            // a key from the feature matrix (EXECUTION_PLAN §5)
    "geometry": "B01", "mode": "server" | "pwa" | "pwa-offline" | "ui",
    "status": "pass" | "fail" | "skip" | "timeout" | "flaky" | "known_gap" | "error",   // error = harness/infra problem
    "expected": {}, "actual": {}, "metrics": { "seconds": 0, "elements": 0 },
    "evidence": ["docs/qa-audit/evidence/mesh_controls/B01-proximity.png"],
    "command": "tests/agentic/run.sh mesh_controls --grep B01",
    "notes": ""
  } ] }
```

`fail` means the product disagrees with the oracle; `error` means the harness could not decide. Infra errors are re-run
once; a pass on re-run is recorded as `flaky` with both attempts in `notes`.

## Running

`tests/agentic/run.sh [lane …] [--grep pattern]` runs `node --test` over `tests/agentic/suites/<lane>/*.test.ts` and
`pytest tests/agentic/oracles/tests`. With no lane it runs everything.
