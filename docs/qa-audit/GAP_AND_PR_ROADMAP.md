# Gap and PR roadmap

Every confirmed bug, edge-case failure and capability gap from the QA audit, grouped into self-contained PR blueprints
and ordered by severity (EXECUTION_PLAN §7). Sources: `FINDINGS_LOG.md` (F-1 … F-42, H-1), Wave 3 root-cause docs
(`rootcause/backend.md` groups G1–G16, `rootcause/frontend.md` G1–G9, `rootcause/capability.md` C-1 … C-8).
All `file:line` pointers are on integration commit **`03b08b9`** (application code identical to `main` at `fd70ee1`).

Conventions for every blueprint:
* **Both engines.** Unless marked "PWA only" or "UI", the Python worker and its TypeScript twin carry the same logic and
  the same PR must fix both (the existing parity tests in `services/mesher/tests` and `apps/web/tests` enforce it).
* **Regression hook** = the audit command that fails today and must pass after the fix. All run from the repo root
  after `tests/agentic/setup_env.sh`. When a fix lands, the matching rows in `docs/qa-audit/raw/*.json` flip to `pass`
  on the next `tests/agentic/run.sh <lane>`.
* Effort: S under a day, M a few days, L design work or upstream gmsh.

## Overview

| PR | Title | Severity | Findings | Effort |
| --- | --- | --- | --- | --- |
| PR-01 | Read the declared STEP unit correctly | P0 | F-5, F-11, F-12 | S |
| PR-02 | Find ties between coplanar faces; report contact area and line contacts | P0 | F-13, F-14 (area), F-10 | S |
| PR-03 | Never call a mesh with missing elements a success | P0 | F-27, C-3 | S |
| PR-04 | Survive bad IGES files and sew surface IGES | P0 | F-6, F-7 | S |
| PR-05 | Make virtual topology safe | P0 | F-18, F-19, F-42, N-2 | M |
| PR-06 | Fix the STL pipeline (closure, volume, display, sizing) | P0 | F-16, F-40, F-8, F-38, F-39, F-17 | M |
| PR-07 | Stop HXT crashing the browser tab | P0 (PWA) | F-30, N-1 | S–M |
| PR-08 | Import spheres and other periodic faces after healing | P0 | F-4 | M |
| PR-09 | Safe linear-hex default and a real hex Jacobian metric | P0 | F-3, C-2, C-1, F-2 | S (default, metric), L (true hex) |
| PR-10 | Make the quality verdict trustworthy | P1 | F-1, N-1, C-4, N-2, C-6, C-7, F-37 (threshold) | S–M |
| PR-11 | Prism inflation: fields before the surface mesh, local thickness limits | P1 | F-20, F-21, C-5 | S + L |
| PR-12 | Proximity and the size floor; an honest defeature retry | P1 | F-22, F-28 | S |
| PR-13 | Resolve named-selection-scoped controls in the engines | P1 | F-23 | S |
| PR-14 | Respect "healing off" and "conformal off" | P1 | F-14, F-15 | S |
| PR-15 | PWA: store large meshes as Blobs; portable `.msh` download | P1 (PWA) | F-41, F-24, F-31 | S |
| PR-16 | Node mode picks the node under the cursor | P1 (UI) | F-33 | S |
| PR-17 | Deterministic meshing option and parity metadata | P2 | F-37, F-17, F-26 | S–M |
| PR-18 | UI state: "Select other" menu and persistent body styles | P2 (UI) | F-34, F-36 | S |
| PR-19 | Better failure diagnostics and suppressed-body messages | P2 | F-29, C-8 | M |
| PR-20 | Sizing defaults that respond to fineness and element order | P3 | F-32, F-25 | S |
| PR-21 | Histogram counts on the same precision as isolation | P3 | F-35 | S |
| PR-22 | Testability: stable selectors, CI for the audit suite | P3 | testability gaps, H-1, F-9 | S–M |
| PR-23 | Capability: structured hex and mid-surface shells | P3 | F-2, shell grade C | L |

Suggested order (from `rootcause/backend.md`): PR-01, 02, 03, 04 (small, each removes a P0) → PR-05, 06, 07 (hangs and
crashes) → PR-08, 09, 10 (trustworthy geometry and verdicts) → PR-11 … 16 → P2/P3.

---

## P0 Blockers

### PR-01 Read the declared STEP unit correctly
* **Problem.** An inch STEP is reported as mm (F-5); `source_unit=mm` has no effect (F-11); `source_unit=in` converts
  twice and silently produces a 2.58 m part from a 4 in cube (F-12). Affects *Geometry import: file unit / model unit / scale*.
* **Reproduce.** Corpus `D02 cube_in_inches`. `tests/agentic/run.sh import_healing --grep "units D02"`.
* **Root cause.** `services/mesher/mesh0_mesher/worker/geometry_io.py:268-287` (`_UNIT_PATTERNS`, `detect_step_units`)
  returns the first pattern found anywhere; `SI_UNIT(.MILLI.,.METRE.)` inside the INCH `CONVERSION_BASED_UNIT` wins.
  `resolve_scale` (`:54-64`) then treats OCC's already-converted millimetres as native. Twin: `apps/web/src/engine/geometryIo.ts:255-268`, `:53`.
* **Fix.** Follow `GLOBAL_UNIT_ASSIGNED_CONTEXT` to the length unit entity (or test conversion-based units before SI
  units). Warn when an override's scale equals OCC's own conversion factor.
* **Acceptance.** D02 reports `source_units: in`, `scale_applied: 1`; overrides `mm` → 4 mm edge, `in` → 101.6 mm.
  Regression hook: the command above, both modes.

### PR-02 Find ties between coplanar faces; report contact area and line contacts
* **Problem.** With body groups, blocks resting inside a larger coplanar face get no tie: faces are unshared, no
  `*TIE` is written, and CalculiX shows the blocks floating (displacement 7e11 mm) (F-13). Unfragmented contacts are
  listed with area 0 (F-14 area) and edge-only contacts are not reported at all (F-10).
* **Reproduce.** `C04 groups_tie_3body`, `C01 stack_touching` (conformal off), `F02 edge_contact_nonmanifold`.
  `tests/agentic/run.sh import_healing --grep "conformal C04|conformal C01"`; `tests/agentic/run.sh quality_export --grep C04`.
* **Root cause.** `worker/groups.py:85-101` (`_common_area`) uses `occ.intersect` of two faces, which returns nothing for
  coplanar faces in gmsh 4.15; `find_ties` (`:104-144`) therefore keeps no pair. `geometry_worker.py:264-267`
  (`build_interfaces`) writes `area: 0.0` for unfragmented contacts. Twins: `engine/groups.ts:81-95`, `engine/geometry.ts:209`.
* **Fix.** Compute the common region with `occ.fragment(..., removeObject=False, removeTool=False)` and read the pieces
  present in both output maps; pre-filter pairs by antiparallel normals. Reuse it for contact area. Add a
  "line contact (non-manifold edge)" warning entry for edge-only contacts.
* **Acceptance.** C04 reports 2 tied interfaces; the deck has 2 `*TIE` with non-empty coincident surfaces (`inp_validate`);
  `ccx_check` tie load transfer passes (reaction = applied load). C01 conformal-off contact area = 2500 mm². F02 lists one
  line contact. Housing-with-lid still ties (no regression).

### PR-03 Never call a mesh with missing elements a success
* **Problem.** (a) On a self-intersecting part, "Retry with Frontal" returns no tetrahedra; the job succeeds with 2,020
  S6 shells and verdict **PASS** (F-27). (b) Body prism layers create pyramids that the deck writer drops with only a
  warning: the deck has holes (C-3). Both are wrong results presented as valid.
* **Reproduce.** `F01 self_intersecting` + Frontal retry: `tests/agentic/run.sh quality_export --grep failure/F01`.
  `A01` with a body inflation control (5 × 0.2 mm, linear): no suite row yet (found by lane 3C's extra runs, recipe in `rootcause/capability.md` appendix); add `mesh_controls/inflation/A01/prism_body` with the fix. Closest existing hook: `tests/agentic/run.sh mesh_controls --grep inflation/A04`.
* **Root cause.** `worker/mesh_worker.py:248` (`_collect_mesh` falls back to dim 2 when no 3D elements exist),
  `:529-533` (only a warning). `mesh_worker.py:623-624` skips unsupported types; `worker/elements.py:36`
  (`CCX_SUPPORTED`) has no pyramid; pyramids come from `extrudeBoundaryLayer(..., recombine)` at `:104`.
  Twins: `engine/mesh.ts:500-503`, `:616`, `engine/elements.ts:21-23`.
* **Fix.** When a volume mesh was requested, any volume with no elements raises `VolumeMeshError` (feeds diagnostics and
  retries). Fail any job whose deck would skip elements; split each pyramid into two tets (C3D4 / C3D10) before writing.
* **Acceptance.** F01 Frontal retry ends as failed with diagnostics; A01 with layers writes every element
  (`inp_validate`: per-body ELSET volume = body volume) or fails loudly.

### PR-04 Survive bad IGES files and sew surface IGES
* **Problem.** An IGES with an invalid units flag segfaults the geometry worker (server exit -11, PWA "null function")
  and the user sees "Worker exited with code -11" (F-6). Surface-only IGES stays as loose faces because sewing uses the
  1e-8 healing tolerance; the deck volume is wrong (F-7).
* **Reproduce.** `F05 corrupt_inputs` (iges_bad_units), `D01 bar_format_parity` (iges).
  `tests/agentic/run.sh import_healing --grep "F05|D01"`; `tests/agentic/run.sh quality_export --grep D01`.
* **Root cause.** `geometry_io.py:36-47` sets import-time `Geometry.OCCFix*`; with `OCCFixSmallFaces=1` gmsh runs ShapeFix on
  the empty transfer inside `importShapes` (`:86`) and dereferences a null shape. Sewing at `:94-101` uses
  `healing.tolerance`. `jobs.py:251` reports the raw exit code. Twins: `geometryIo.ts:28-37`, `:90`, `:98`.
* **Fix.** Validate the IGES global-section units flag (reject or assume mm with a warning); drop the import-time
  `OCCFix*` options (explicit healing already runs); raise a clear error when import yields no entities; map negative
  exit codes to "the geometry kernel crashed while reading the file". Sew surface-only input with
  `max(tolerance, 1e-7 × diagonal)` or a tolerance ladder, and report the tolerance used.
* **Acceptance.** F05 bad-units IGES fails with a message, no signal exit, in both modes; D01 IGES gives one solid of
  78,429.2 mm³ and a deck with the right volume.

### PR-05 Make virtual topology safe
* **Problem.** A virtual face across a 90° pair crashes the server worker (F-18); a tangent pair at quadratic order hangs
  in the high-order optimiser, and at linear order has no effect (F-19). The second version of every replace/remap pair
  times out in both modes because its settings include a virtual face (F-42, bisected). Successful VT meshes leave
  unused nodes in the deck and FAIL the verdict (N-2).
* **Reproduce.** `B05 selection_fixture`, `E01–E04`. `tests/agentic/run.sh mesh_controls --grep sizing/B05`;
  `tests/agentic/run.sh pwa_parity --grep "E0"`.
* **Root cause.** `mesh_worker.py:436-440` calls `setCompound` with gmsh's default `Mesh.CompoundClassify=1`, which gmsh
  documents as incompatible with high order; the multithreaded 2D mesher races on the 90° compound (`threads=4`).
  Twin: `engine/mesh.ts:415-419`.
* **Fix.** `Mesh.CompoundClassify=0` (at least for quadratic) and map the compound back to its original tags for skin,
  selections and ties; warn or refuse compounds whose faces meet above an angle limit; force `Mesh.MaxNumThreads2D=1`
  while compounds exist; cap the high-order optimiser (`HighOrderMaxIter` / `HighOrderPassMax`) so a stall becomes a
  warning; drop unused nodes before writing the deck.
* **Acceptance.** B05 VT rows finish within budget in both modes and the internal edge is gone from the mesh; all four
  E-pair v2 meshes complete within budget; no free nodes in the deck.

### PR-06 Fix the STL pipeline
* **Problem.** A leaky STL hangs the server import (> 45 s, job limit 30 min) while the PWA silently makes 1 face and 2
  elements (F-16, F-40); STL bodies report volume 0 (F-8); a 310-facet STL produces 320 k display triangles and the
  default mesh times out (F-38); element counts differ 29 % between modes on a closed STL (F-39); topology differs by
  gmsh version (F-17).
* **Reproduce.** `D01 bar_format_parity` (stl), `D05 stl_sphere_and_leaky`.
  `tests/agentic/run.sh import_healing --grep "corrupt D05 leaky"`; `tests/agentic/run.sh pwa_parity --grep "parity D01-stl|parity D05"`.
* **Root cause.** `geometry_worker.py:93` sets volume 0 for mesh sources by construction; `geometry_io.py:150-165` adds a
  volume with `geo.addVolume`, which never checks closure; `tessellate` (`geometry_worker.py:303`) re-meshes the
  classified surfaces; curvature sizing (`sizing.py:61-63`) sees every facet crease as curvature. Twins:
  `geometryIo.ts:140-160`, `geometry.ts:64-68`, `:252-260`, `sizing.ts:61`.
* **Fix.** Check closure on the input triangles (each edge used twice) before creating a volume and warn "not closed";
  compute volume/area/centroid/inertia from closed triangle shells; display the input triangles instead of re-meshing;
  disable or cap curvature sizing for mesh sources; classify in our own code (dihedral angle) for engine-independent topology.
* **Acceptance.** D05 leaky: clear "not closed" warning, no hang, both modes alike. D05 closed: volume within 1 %.
  D01 STL meshes within budget; Server vs PWA element counts within 10 %.

### PR-07 Stop HXT crashing the browser tab (PWA only)
* **Problem.** Meshing the E02 assembly at default settings kills the Chromium renderer: the user loses the tab and any
  unsaved state. The server meshes the same part in 0.8 s (F-30).
* **Reproduce.** `E02 assembly_reordered` v1. `MESH0_QA_MODES=pwa tests/agentic/run.sh quality_export --grep 'sweep/E02/'`;
  `tests/agentic/run.sh pwa_parity --grep "parity E02-v1"`.
* **Root cause.** `apps/web/src/local/localApi.ts:158-167` forces `threads: 1`; single-threaded HXT in gmsh-wasm performs an
  out-of-bounds memory access in its optimisation pass. The engine's HXT→Delaunay fallback (`engine/mesh.ts:488-493`,
  `:674-690`) works in Node, but in Chromium the trap kills the renderer before JS can catch it. `threads > 1` stalls
  instead (N-1). JS heap stays at 14 MB, so this is not an OOM.
* **Fix.** Use Delaunay for 3D in the browser (at least for multi-volume models); Delaunay meshed E02 in 2.5 s on one
  thread. Keep `threads: 1` (N-1). Longer term, run the engine worker in a separate process (e.g. a cross-origin isolated
  iframe) so a trap costs a job, not the tab.
* **Acceptance.** E02 v1 meshes in the PWA, element count within 10 % of the server, no page crash.

### PR-08 Import spheres and other periodic faces after healing
* **Problem.** A plain sphere cannot be imported with default healing: "Impossible to mesh periodic surface 1" (F-4).
  Blocks every downstream feature on spherical/periodic parts in both modes, online and offline.
* **Reproduce.** `A03 sphere_r50`. `tests/agentic/run.sh import_healing --grep A03`; `tests/agentic/run.sh mesh_controls --grep A03`.
* **Root cause.** Any `occ.healShapes` pass (`geometry_io.py:95-102`) with fixDegenerated, fixSmallEdges or fixSmallFaces
  removes the sphere's degenerate pole edges (topology 1/3/2 → 1/1/2); the unguarded display tessellation
  (`geometry_worker.py:303`, called at `:426`) then fails the whole import. Twins: `geometryIo.ts:98`, `geometry.ts:252-260`.
* **Fix.** After healing, detect periodic faces that lost degenerated edges and keep the unhealed face (or re-import that
  body unhealed) with a log line; make the display tessellation per-face fault tolerant so it can never fail an import.
* **Acceptance.** A03 imports with V and inertia within tolerance, meshes, and its mass rows pass in the UI.

### PR-09 Safe linear-hex default and a real hex Jacobian metric
* **Problem.** The default linear hex (C3D8I) on mesh0's subdivision hexes is 8–11 % too flexible in CalculiX and does
  not converge with refinement (A04 tube 1.104 → 1.112 with 4.4× elements; A06 bar +8.3 %), whereas a structured C3D8I
  bar is within 1.3 % (F-3, C-2). The hex Jacobian metric is a constant 0.2327 for every subdivided hex, so hex Jacobian
  gates never fire (C-1). Subdivided hexes also leave boundary nodes off curved faces (F-2: up to 0.74 mm; C3D20R volume +0.42 %).
* **Reproduce.** `A06 cantilever_200x20x20`, `A04 tube`. `tests/agentic/run.sh quality_export --grep 'tie_solver/A06_C3D8I'`;
  `tests/agentic/run.sh mesh_controls --grep "element_types/A05"`.
* **Root cause.** `worker/elements.py:43-44` maps linear hexes to `C3D8I` by default; incompatible modes are sensitive to
  the distorted corner angles subdivision produces. `worker/quality.py:137` / `engine/quality.ts:142` take gmsh `minSJ`,
  which is degenerate for subdivided hexes. Subdivision splits tets, so new nodes are not projected onto the CAD.
* **Fix.** (S) Make quadratic C3D20R the hex default and, for linear hexes from subdivision, default to C3D8 with a warning
  or refuse C3D8I; compute the hex quality from corner scaled Jacobians. (L, see PR-23) structured/swept hex meshing.
* **Acceptance.** Default hex cantilever within 5 % of analytic; hex Jacobian statistics vary per element (min ≈ 0.0001–0.14
  on the corpus) and drive the gates.

---

## P1 Accuracy / correctness

### PR-10 Make the quality verdict trustworthy
* **Problem.** Every tied assembly FAILs (`duplicate_nodes` counts the deliberately separate tie nodes, 1,282–1,400 on
  the housing) (F-1); every body-inflation mesh FAILs from layer seams (N-1/C-4); VT meshes FAIL from unused nodes (N-2);
  near-degenerate elements only WARN (hex SICN 4.7e-5 on C02, triangle aspect 5.3e6 on D04) (C-6); the edge-ratio gate
  flags every boundary-layer element (C-7); verdicts flip on one warned element (F-37).
* **Reproduce.** housing sample with a lid group, `A06` with body layers, `B05` with VT, `C02` hex, `D04`, `B05` default
  (3 runs). `tests/agentic/run.sh quality_export --grep 'tie_solver/housing'`, `--grep 'sweep/C02'`, `--grep 'sweep/D04'`; `tests/agentic/run.sh mesh_controls --grep "inflation/A06|sizing/B05"`; `tests/agentic/run.sh pwa_parity --grep "parity B05"`.
* **Root cause.** `worker/quality.py:267-281` (`node_checks`) and `:284-289` (`gate_summary`) run at
  `mesh_worker.py:544`, before tie surfaces are known (`:605`); FAIL triggers only at SICN ≤ 0 (`quality.py:248`); any warn
  count > 0 warns. Twins: `quality.ts:290`, `:312-328`, `mesh.ts:535`.
* **Fix.** Pass tie face sets to `node_checks` and report tie nodes as info; remove layer/VT unused nodes before writing;
  FAIL below a small positive SICN/Jacobian; layer-aware aspect limits; a relative WARN threshold (e.g. > 0.01 % of
  elements); use a KD-tree for duplicate detection.
* **Acceptance.** Housing with lid: verdict not FAIL; C02 hex and D04 FAIL; the same B05 mesh gives the same verdict in 3 runs.

### PR-11 Prism inflation: fields before the surface mesh, local thickness limits
* **Problem.** Face-scoped prism inflation warns that it falls back to graded refinement and then refines nothing (A06:
  2,243 elements with or without the control, 56,216 when set to graded directly) (F-20); body layers plus face sizing
  fail with a PLC error (F-21, partly reproduced); body layers fail on B02, B03, B05 and invert 4 elements on D01 (C-5).
* **Reproduce.** `A06`, `B03`. `tests/agentic/run.sh mesh_controls --grep inflation/A06`; B03/B02/B05 body layers come from lane 3C extra runs (add suite rows with the fix).
* **Root cause.** `mesh_worker.py:489` runs `generate(2)` before the size fields are built (`:504`); `sizing.py:33-37`
  ignores converted controls for `Mesh.MeshSizeMin`; the only thickness guard is global (8 % of bbox, `mesh_worker.py:93-101`).
  Twin: `mesh.ts:457-483`.
* **Fix.** Decide fallbacks first, then `apply_global` and `build_fields`, then the surface pre-mesh; rebuild fields
  after the layer step. Limit stack thickness per face by local feature size / proximity, or catch the PLC and retry the
  body without layers with a warning (S), collision-aware growth (L).
* **Acceptance.** Face-scoped control changes the mesh as graded refinement does; B03 with body layers meshes or reports
  "layers removed on N faces"; no inverted elements on D01.

### PR-12 Proximity and the size floor; an honest defeature retry
* **Problem.** Proximity reaches ~1.9 cells across B01's 1 mm plate and 1.1 across its slot (target 3) because the default
  size floor caps it (F-22). The "Raise defeature threshold" retry removes nothing; it only coarsens the floor, and on B04
  turns a working mesh into an overlapping-facets failure (F-28).
* **Reproduce.** `B01 thin_plate_1mm_slot`, `B04 plate_pinhole_sliver`. `tests/agentic/run.sh mesh_controls --grep proximity/B01`;
  `tests/agentic/run.sh quality_export --grep 'quality_export/failure/B04'`.
* **Root cause.** `sizing.py:198` clamps proximity sizes to the floored `hmin` (`apply_global` `:49-51`); `Mesh.MeshSizeMin`
  (`:54-57`) is lowered only for explicit controls. `apps/web/src/components/workspace/Diagnostics.tsx:76-81` changes only
  `healing.small_feature_fraction`. Twins: `sizing.ts:41-55`, `:206`.
* **Fix.** Count proximity sizes as local controls (or warn "proximity limited by the size floor to N cells"); relabel
  the retry and stop offering it for overlapping facets (suggest a local size instead) until real defeaturing exists.
* **Acceptance.** B01 ≥ 3 cells across the plate with proximity on and default floor; B04 retry list no longer makes a
  working mesh fail.

### PR-13 Resolve named-selection-scoped controls in the engines
* **Problem.** A sizing or inflation control scoped to a named selection works only when sent from the web UI; any API
  client silently loses it (F-23).
* **Reproduce.** `B05`. `tests/agentic/run.sh mesh_controls --grep sizing/B05`.
* **Root cause.** `models.py` documents `named_selection` as resolved client-side in `apps/web/src/lib/scopedControls.ts`;
  `sizing.py:241-281` (`build_fields`) and `_prism_layers` read only `entities`. Twin: `sizing.ts` `buildFields`.
* **Fix.** Resolve `named_selection` against `settings.named_selections` in both workers; remove the client copy.
* **Acceptance.** The scoped-control row passes through `serverDriver` without the UI.

### PR-14 Respect "healing off" and "conformal off"
* **Problem.** With conformal assembly off, C01 still shares its contact face (F-14); with healing off, D04's topology is
  still merged (5/13/9 instead of 5/20/20) (F-15, P2).
* **Reproduce.** `tests/agentic/run.sh import_healing --grep "conformal C01|healing D04"`.
* **Root cause.** `geometry_io.py:111-116` runs `occ.removeAllDuplicates()` whenever `remove_duplicates` is on, regardless of
  `enabled` and `conformal_assembly`. Twin: `geometryIo.ts:108-112`.
* **Fix.** Skip global fragmenting when conformal is off; gate duplicate removal on `healing.enabled` or show it as its own
  visible step.
* **Acceptance.** C01 conformal off: 0 shared faces; D04 healing off: 5/20/20.

### PR-15 PWA: store large meshes as Blobs; portable `.msh` download (PWA only)
* **Problem.** Meshes around 2 M elements cannot be stored ("serialized value too large, 151 MB, max 133 MB"), so the PWA
  tops out at ~0.9 M elements where the server does 1.97 M (F-41). The `.msh` download is unreadable by 64-bit gmsh (F-24, F-31).
* **Reproduce.** `F03` at size ×0.15; `A06`. `tests/agentic/run.sh pwa_parity --grep "perf F03"`;
  `tests/agentic/run.sh mesh_controls --grep "msh_export/A06"`.
* **Root cause.** `apps/web/src/local/localApi.ts:299`, `:301` store `.m0b` and the `.msh` master as `ArrayBuffer` values
  (Chromium caps one value at 127 MiB); `.inp` already goes in as a Blob (`engine/worker.ts:71`). The master is written
  binary by wasm32 (`engine/mesh.ts:617-624`, `size_t` = 4) and served unchanged by `exportBlob` (`localApi.ts:380-385`).
* **Fix.** Store `.m0b` and `.msh` as `Blob`; serve user `.msh` through `exportMesh` (`mesh.ts:703-716`) as ASCII or
  re-encoded binary.
* **Acceptance.** F03 ×0.15 succeeds in the PWA; desktop gmsh 4.15 reads the PWA `.msh`.

### PR-16 Node mode picks the node under the cursor (UI)
* **Problem.** Clicking the front face of a meshed cube reports a node 100–118 mm away on another face, in both modes and
  projections; the panel's id and coordinates are self-consistent, so the wrong answer looks right (F-33). The hover
  marker is wrong too.
* **Reproduce.** `A01`. `tests/agentic/run.sh ui --grep "standard|node-mode"`; `tests/agentic/run.sh ui --grep ui/server`.
* **Root cause.** `apps/web/src/components/viewport/MeshSkin.tsx` indexes the skin triangle soup by `hit.faceIndex`, but
  `computeBoundsTree()` has added and re-sorted an index buffer; `CadModel.tsx:196` shows the correct pattern.
* **Fix.** Use `hit.face.a/b/c` (or read through the index) to find the hit triangle's vertices.
* **Acceptance.** Picked node within one element size of the click on A01 in all views, both modes.

---

## P2 UX / parity

### PR-17 Deterministic meshing option and parity metadata
* **Problem.** The gate verdict differs between server and PWA on 7 corpus parts, and the set changes between runs (F-37);
  STL topology differs by gmsh version (F-17); a region-size band is missed in the PWA only (F-26, within noise).
* **Reproduce.** `tests/agentic/run.sh pwa_parity --grep "parity"`; `tests/agentic/run.sh mesh_controls --grep regions/A01`.
* **Root cause.** Server default `threads=4` (`models.py` `GlobalMeshSettings.threads`, applied at `sizing.py:80-83`) makes
  gmsh's parallel 2D/HXT nondeterministic (B05: 3 runs, 3 counts, pass/pass/warn); the PWA always uses 1 thread
  (`localApi.ts:160-161`) on gmsh 5.0 vs server 4.15.2.
* **Fix.** A "deterministic" option (1D/2D single-threaded, seeded HXT) used for parity and audits; record threads,
  algorithm actually used and gmsh version in `MeshSummary`; plan to pin one gmsh version across modes. Verdict
  robustness comes from PR-10.
* **Acceptance.** Same verdict across 3 server runs and across modes on the 7 listed parts.

### PR-18 UI state: "Select other" menu and persistent body styles (UI)
* **Problem.** The right-click "Select other" does nothing (the N key works) (F-34). Per-body colour and transparency are
  lost on reload (F-36).
* **Reproduce.** `B05`, `C04`. `tests/agentic/run.sh ui --grep "ui/select/behind|body-colour"`.
* **Root cause.** Opening the menu fires `pointerout`; `components/viewport/CadModel.tsx:226` clears `pickStack`, and
  `SelectionMenu.tsx:35` → `store/workspace.ts:400-405` reads it empty. `bodyStyles` live in `DisplayState`
  (`store/workspace.ts:52`, `setBodyStyle` `:425-433`), which `openProject` resets and nothing persists.
* **Fix.** Snapshot the pick stack when the menu opens; persist `bodyStyles` (and decide about hidden bodies) with the
  project's settings, keyed by body fingerprint so styles follow remaps.
* **Acceptance.** Both UI rows pass.

### PR-19 Better failure diagnostics and suppressed-body messages
* **Problem.** On a PLC failure with Delaunay the diagnostics name no face, only a point (F-29). A control on a
  suppressed body is reported as "refers to entities that no longer exist / no valid faces", which reads like a remap
  bug (C-8).
* **Reproduce.** `F01` with Delaunay: `tests/agentic/run.sh quality_export --grep failure/F01`. E02 canonical settings.
* **Root cause.** gmsh 4.15's tetgen does not print the facet/segment lines `worker/diagnostics.py:15,94-96` parses.
  `mesh_worker.py:427-431` deletes suppressed bodies before the stale-reference check (`:457-460`). Twins:
  `engine/diagnostics.ts`, `mesh.ts:406-410`, `:436`.
* **Fix.** After a PLC failure, find intersecting surface triangles ourselves (AABB tree) and report their faces; classify
  entities on suppressed bodies as "suppressed" with their own message.
* **Acceptance.** F01 Delaunay diagnostics list at least one failing face; E02 says "applies to a suppressed body".

---

## P3 Enhancements

### PR-20 Sizing defaults that respond to fineness and element order
* **Problem.** On F03 the fineness slider changes the element count by only ×1.03 (curvature sizing dominates) (F-32);
  linear tets on the torus lose 4.9 % volume at the default 36° curvature angle (F-25).
* **Root cause.** Fineness moves only `hmax` (`sizing.py:19-30`); 36° = 10 segments per 2π.
* **Fix.** Let fineness scale the curvature angle and minimum size; default 18° for linear elements.
* **Acceptance.** `tests/agentic/run.sh pwa_parity --grep "perf F03"` shows count rising with fineness;
  `tests/agentic/run.sh mesh_controls --grep element_types/A05` within 3 %.

### PR-21 Histogram counts on the same precision as isolation
* **Problem.** Clicking the 45–49.5° bin isolates 4,773 elements while the bar says 4,770 (F-35).
* **Root cause.** Counts binned on float64 (`engine/quality.ts:218-219`, Python twin); isolation filters the float32
  `q_*` buffer (`engine/mesh.ts:640`, `mesh_worker.py:644`) via `lib/gates.ts:17-25`.
* **Fix.** Bin the float32-rounded values. **Acceptance.** `tests/agentic/run.sh ui --grep histogram`.

### PR-22 Testability: stable selectors, CI for the audit suite
* **Problem.** The UI has 3 `data-testid`s; the UI suite relies on visible text, titles and importing the store
  (list: `tests/agentic/suites/ui/README.md`, `rootcause/frontend.md` "Testability gaps"). The audit suite is not in CI.
  Harness gap H-1 (`Driver.exportText` decodes binary `.msh` as UTF-8, `tests/agentic/harness/drivers.ts:40`) and the
  torus bbox tolerance (F-9) are test-side fixes.
* **Fix.** Add `data-testid`s on the listed controls; add `exportBytes` to the drivers; loosen the bbox oracle for
  doubly curved faces; add a CI job running `tests/agentic/run.sh harness import_healing quality_export` on PRs and the
  full suite nightly (≈ 2 h serial on 4 vCPU).

### PR-23 Capability: structured hex and mid-surface shells
* **Problem.** Hex meshing is by tet subdivision (grade D: corner SJ median 0.50, nodes off curved faces, F-2); shells are
  skins of solids without mid-surfaces, thickness or `*SHELL SECTION` (grade C).
* **Fix direction.** Transfinite / swept hex for sweepable bodies (A06, D01 qualify in the corpus) with projection onto
  CAD; mid-surface extraction for thin bodies (B01, B02) with thickness assignment.
* **Acceptance.** A06 swept hex: all hex, corner SJ ≥ 0.9, cantilever within 2 %; B02 mid-surface shell with
  `*SHELL SECTION` thickness 1.5.

---

## Known gaps (not bugs, excluded pending the server-vs-browser decision)

STEP body names from XDE, `NS_` named-selection tags from CAD, BRepCheck validity reports (6 `known_gap` rows in
`raw/import_healing.json`).

## Finding index

| Finding | PR | | Finding | PR | | Finding | PR |
| --- | --- | --- | --- | --- | --- | --- | --- |
| F-1 | PR-10 | | F-15 | PR-14 | | F-29 | PR-19 |
| F-2 | PR-09, PR-23 | | F-16 | PR-06 | | F-30 | PR-07 |
| F-3 | PR-09 | | F-17 | PR-06, PR-17 | | F-31 | PR-15 |
| F-4 | PR-08 | | F-18 | PR-05 | | F-32 | PR-20 |
| F-5 | PR-01 | | F-19 | PR-05 | | F-33 | PR-16 |
| F-6 | PR-04 | | F-20 | PR-11 | | F-34 | PR-18 |
| F-7 | PR-04 | | F-21 | PR-11 | | F-35 | PR-21 |
| F-8 | PR-06 | | F-22 | PR-12 | | F-36 | PR-18 |
| F-9 | PR-22 (oracle) | | F-23 | PR-13 | | F-37 | PR-10, PR-17 |
| F-10 | PR-02 | | F-24 | PR-15 | | F-38 | PR-06 |
| F-11 | PR-01 | | F-25 | PR-20 | | F-39 | PR-06 |
| F-12 | PR-01 | | F-26 | PR-17 (noise) | | F-40 | PR-06 |
| F-13 | PR-02 | | F-27 | PR-03 | | F-41 | PR-15 |
| F-14 | PR-02, PR-14 | | F-28 | PR-12 | | F-42 | PR-05 |
| C-1, C-2 | PR-09 | | C-3 | PR-03 | | C-4, C-6, C-7, N-1, N-2 | PR-10 (N-2 also PR-05) |
| C-5 | PR-11 | | C-8 | PR-19 | | H-1 | PR-22 (harness) |
