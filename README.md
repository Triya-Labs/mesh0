# mesh0 — cloud FEA, starting with the mesher

mesh0 is a cloud FEA platform in the making. Its hero feature is an industry-standard mesher that runs in the
browser: upload CAD, inspect and heal the geometry, control the mesh the way you would in Ansys Meshing or
HyperMesh (global sizing, curvature capture, body/face/edge/vertex sizing, inflation layers, regions of
influence, named selections), check element quality, and export a solver-ready CalculiX deck. Every job shows
its cost before it runs and an itemised receipt after: **transparent pricing is the product**.

This repository contains the working prototype:

| Part | Stack | Path |
| --- | --- | --- |
| Meshing service | Python 3.11+, FastAPI, **gmsh 4.15 / OpenCASCADE 7.8**, NumPy | `services/mesher` |
| Web app | Vite, React 19, TypeScript, Tailwind v4, react-three-fiber, zustand | `apps/web` |
| Docs | architecture, research notes, roadmap, open decisions | `docs/` |

![workspace](docs/images/workspace-mesh.png)

| CAD inspection | Section cut with quality colouring | Dashboard |
| --- | --- | --- |
| ![cad](docs/images/workspace-cad.png) | ![cut](docs/images/section-cut.png) | ![dash](docs/images/dashboard.png) |

## Quick start

Prerequisites: Python ≥ 3.11, Node ≥ 20. On Linux gmsh needs the OpenGL/X11 runtime libraries even headless:
`apt-get install libglu1-mesa libgl1 libxrender1 libxcursor1 libxft2 libxinerama1`.

```bash
make setup            # pip install + npm install + regenerate sample STEP parts
make api              # meshing service on http://localhost:8000 (OpenAPI docs at /docs)
make web              # web app on http://localhost:5173 (proxies /api to the service)
```

Open http://localhost:5173, click **New project**, pick a sample part (or drop your own STEP), then:
*Global settings → Generate mesh*. Try a face sizing, an inflation control, a named selection and the section
cut (`X`). Export the `.inp` from the mesh inspector.

Tests: `make test` (TypeScript typecheck + pytest: gmsh node-ordering self-check against gmsh's own writer,
full pipeline on the sample parts, API flow).

Single container: `make build && docker compose up --build` builds the web app and serves it from the API.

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

**Transparent pricing** — published constants (`/api/pricing`): 1 credit = $0.01, meshing 12 credits per
core-hour ($0.12, billed per second), 1 credit floor per job, 500 free credits a month. A pre-run **estimate**
(elements, nodes, time, credits) is produced by a fast surface-mesh probe and the same formula that bills the
real job on measured wall-clock × cores. Every charge lands in an itemised ledger with seconds, cores and rate.
The research behind the numbers (every incumbent hides its unit price) is in [docs/RESEARCH.md](docs/RESEARCH.md).

## Repository layout

```
apps/web/                 React workspace + dashboard
  src/lib                 API client, M0B binary parser, types mirroring the Python models
  src/store/workspace.ts  all workspace state (selection, settings draft, jobs, meshes, display)
  src/components/viewport CAD model with GPU highlight states + BVH picking, mesh skin, overlays
  src/components/workspace outline tree, inspector editors, generate/estimate card, dock, toolbar
  src/workers/cut.worker.ts interior section cut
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

Proprietary — © mesh0. gmsh is GPL-2+ and is used here as an unmodified separate process; see docs/DECISIONS.md.
