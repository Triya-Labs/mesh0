# mesh0 — cloud FEA, starting with the mesher

mesh0 is a cloud FEA platform in the making. Its hero feature is an industry-standard mesher that runs in the
browser: upload CAD, inspect and heal the geometry, control the mesh the way you would in Ansys Meshing or
HyperMesh (global sizing, curvature capture, body/face/edge/vertex sizing, inflation layers, regions of
influence, named selections), check element quality, and export a solver-ready CalculiX deck.

**The web app ships as a PWA with no backend**: gmsh and OpenCASCADE run in the browser as WebAssembly, one Web
Worker per job; projects live in IndexedDB; a service worker makes it installable and fully offline. The same UI
can still drive the Python meshing service (`VITE_BACKEND=server`), where every job shows its cost before it runs
and an itemised receipt after.

| Part | Stack | Path |
| --- | --- | --- |
| Web app (PWA) | Vite, React 19, TypeScript, Tailwind v4, react-three-fiber, zustand | `apps/web` |
| In-browser engine | TypeScript port of the workers on **gmsh 5.0 / OpenCASCADE 7.8 (WebAssembly)** | `apps/web/src/engine`, `apps/web/src/local` |
| Meshing service | Python 3.11+, FastAPI, **gmsh 4.15 / OpenCASCADE 7.8**, NumPy | `services/mesher` |
| Docs | architecture, research notes, roadmap, open decisions | `docs/` |

![workspace](docs/images/workspace-mesh.png)

| CAD inspection | Section cut with quality colouring | Dashboard |
| --- | --- | --- |
| ![cad](docs/images/workspace-cad.png) | ![cut](docs/images/section-cut.png) | ![dash](docs/images/dashboard.png) |

## Quick start (PWA, no backend)

Prerequisite: Node ≥ 22.

```bash
cd apps/web && npm install
npm run dev           # http://localhost:5173 — meshing runs in the browser
npm run build         # static site in apps/web/dist: deploy to any static host (see "Deploying")
```

Open http://localhost:5173, click **New project**, pick a sample part (or drop your own STEP), then:
*Global settings → Generate mesh*. Try a face sizing, an inflation control, a named selection and the section
cut (`X`). Export the `.inp` from the mesh inspector. After the first visit it works offline and can be installed.

### Deploying

The build is static files. gmsh-wasm is a pthreads build, so pages must be **cross-origin isolated**:

* Netlify / Cloudflare Pages: `dist/_headers` already sets `Cross-Origin-Opener-Policy: same-origin` and
  `Cross-Origin-Embedder-Policy: require-corp`. Elsewhere, set those two headers on every response.
* Hosts that cannot set headers (GitHub Pages) still work: the service worker adds them, and the app reloads itself
  once on the first visit.
* First load downloads ~42 MB (gmsh-core.wasm is 41 MB, 12 MB gzipped); afterwards everything is served from
  the service-worker cache. The wasm ships as 20 MB parts (`dist/gmsh/wasm.json`), which the engine worker joins,
  so no file exceeds host limits such as Cloudflare Pages' 25 MiB.
* **Cloudflare Workers** (static assets, Git integration "Workers Builds"): `wrangler.jsonc` at the repository root
  builds `apps/web` and serves `apps/web/dist` (SPA fallback, `_headers` applied); the Worker is named `mesh0`. Locally:
  `npx wrangler deploy` (or `--dry-run` to check the build and asset limits without credentials).
* **Cloudflare Pages**: `.github/workflows/deploy.yml` builds and deploys on every push to `main` (project `mesh0`,
  created on the first run). Add the repository secrets `CLOUDFLARE_API_TOKEN` (Account → Cloudflare Pages → Edit)
  and `CLOUDFLARE_ACCOUNT_ID`, or run `npx wrangler pages deploy apps/web/dist --project-name=mesh0` by hand.

### With the meshing service

Prerequisites: Python ≥ 3.11. On Linux gmsh needs the OpenGL/X11 runtime libraries even headless:
`apt-get install libglu1-mesa libgl1 libxrender1 libxcursor1 libxft2 libxinerama1`.

```bash
make setup            # pip install + npm install + regenerate sample STEP parts
make api              # meshing service on http://localhost:8000 (OpenAPI docs at /docs)
make web-server       # web app on http://localhost:5173 (proxies /api to the service)
```

Tests: `make test` (TypeScript typecheck, pytest, and the engine tests: the TypeScript engine on gmsh-wasm checked
against the Python workers — identical topology reports, byte-identical .inp writer, statistically equal meshes) and
`make test-e2e` (the built PWA in headless Chromium: sample → geometry → mesh → .inp, then again offline).

Single container: `make docker` builds the service client of the web app and serves it from the API.

## What the prototype does

**Geometry processing** — STEP (preferred), IGES, BREP and STL/OBJ input. OpenCASCADE ShapeFix healing with
explicit, user-visible options; sewing and solid creation only for surface-only files (so multi-body solids are
never merged); touching bodies are fragmented so assemblies mesh conformally with shared faces. Full topology
report (bodies, faces with surface type and area, edges, vertices) and **small-feature detection** (short
edges, small faces, sliver faces, tiny bodies) with hints. A curvature-adapted tessellation drives the viewport.

**Meshing** — tetrahedral (C3D4/C3D10), hexahedral by subdivision (C3D8/C3D20), triangle/quad shells; linear or
quadratic; automatic sizing from a fineness slider or manual min/max; growth rate; curvature capture by normal
angle; HXT / Delaunay / Frontal volume algorithms; optimisation options. Local controls map onto gmsh size
fields: body / face / edge / vertex sizing with growth-rate-derived influence distance, edge divisions, sphere
and box regions of influence, **inflation layers** (true extruded prisms on whole bodies, tetrahedral layers on
face subsets, or graded near-wall refinement), virtual topology (compound faces), body suppression.

**Quality & inspection** — SICN, gamma, aspect ratio, equivolume skewness and scaled Jacobian / Jacobian ratio
with histograms, acceptance thresholds and the 25 worst elements (locate them in the viewport). Flat-shaded
mesh skin with quality colouring, element edges, and **interior section cuts** computed in a web worker (cut
through the real volume elements, not just the skin).

**Export** — CalculiX/Abaqus `.inp` written by mesh0 itself: node/element sets per body and named selection,
`*SURFACE, TYPE=ELEMENT` with correct S1…S6 face ids, gmsh→Abaqus node reordering for C3D10/C3D20/C3D15
(verified against gmsh's own writer in the tests); plus `.msh`, `.vtk`, `.unv`, `.bdf`.

**Transparent pricing** (service mode; meshing in the PWA runs on the user's device and is free) — published constants (`/api/pricing`): 1 credit = $0.01, meshing 12 credits per
core-hour ($0.12, billed per second), 1 credit floor per job, 500 free credits a month. A pre-run **estimate**
(elements, nodes, time, credits) is produced by a fast surface-mesh probe and the same formula that bills the
real job on measured wall-clock × cores. Every charge lands in an itemised ledger with seconds, cores and rate.
The research behind the numbers (every incumbent hides its unit price) is in [docs/RESEARCH.md](docs/RESEARCH.md).

## Repository layout

```
apps/web/                 React workspace + dashboard (PWA)
  src/engine              TypeScript twin of the Python workers on gmsh-wasm (geometry, sizing, mesh, quality, .inp, M0B)
  src/local               in-browser backend: same API as the service, IndexedDB store, one engine Web Worker per job
  src/sw.js               service worker template (precache incl. gmsh-wasm, cross-origin isolation headers)
  src/lib                 API client (local or server), M0B binary parser, types mirroring the Python models
  src/store/workspace.ts  all workspace state (selection, settings draft, jobs, meshes, display)
  src/components/viewport CAD model with GPU highlight states + BVH picking, mesh skin, overlays
  src/components/workspace outline tree, inspector editors, generate/estimate card, dock, toolbar
  src/workers/cut.worker.ts interior section cut
  tests/                  engine tests + parity with the Python workers (node --test), tests/e2e: PWA in Chromium
services/mesher/
  mesh0_mesher/models.py  API contract (pydantic)
  mesh0_mesher/worker/    gmsh workers: geometry_io, geometry_worker, sizing, mesh_worker, quality, elements, inp_writer, binary
  mesh0_mesher/jobs.py    one subprocess per job, JSON-lines IPC, progress parsing of gmsh's log
  mesh0_mesher/routers/   projects & geometry, meshes & jobs, account & pricing, SSE events
  samples/                generated sample parts (bracket, flange, housing assembly, tiny_features)
  tests/                  node-ordering self-check, pipeline, API
docs/                     ARCHITECTURE.md, ROADMAP.md, DECISIONS.md, RESEARCH.md (+ research/*.json)
```

See [docs/USER_GUIDE.md](docs/USER_GUIDE.md) for a walkthrough, [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the design, [docs/ROADMAP.md](docs/ROADMAP.md) for the path
to production and [docs/DECISIONS.md](docs/DECISIONS.md) for the choices made on your behalf and the questions
that still need an owner's answer.

## License

Proprietary — © mesh0. gmsh is GPL-2+. The service runs it as an unmodified separate process; **the PWA ships
gmsh-wasm (gmsh and OpenCASCADE statically linked, GPL-2.0-or-later) to every visitor, which the separate-process
argument does not cover** — see the open licensing question in docs/DECISIONS.md before a commercial launch.
