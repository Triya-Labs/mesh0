# mesh0 QA audit report

Audit of `main` at `fd70ee1` (PRs #3–#20), run 2026-12-03 on the integration branch `claude/project-thread-car9xq`.
Application code was read-only throughout; everything added lives in `tests/corpus/`, `tests/agentic/` and `docs/qa-audit/`
and stays runnable as a regression suite (`tests/agentic/setup_env.sh`, then `tests/agentic/run.sh [lane]`).

Companion documents: [PARITY_MATRIX.md](PARITY_MATRIX.md) (Server vs offline PWA, per geometry),
[GAP_AND_PR_ROADMAP.md](GAP_AND_PR_ROADMAP.md) (23 PR blueprints, P0–P3), [FINDINGS_LOG.md](FINDINGS_LOG.md) (every finding
with its rerun command), root-cause analyses in [rootcause/](rootcause/), plan in [EXECUTION_PLAN.md](EXECUTION_PLAN.md).

## Executive summary

**mesh0's core path works and is accurate.** Importing a STEP solid, healing it, meshing it with the default quadratic
tetrahedra and exporting a CalculiX deck gives results an analyst can trust: mid-side nodes lie on the CAD (≤ 1e-13 mm),
C3D10 cantilever and tube deflections are within 0.8 % of beam theory in CalculiX, torus volume error is 0.02 %, and the
deck passes every structural check (ids, connectivity, winding, sets, surfaces) on every mesh the corpus produced. Server
and browser engines agree exactly on topology for every CAD input and within 0.4 % (median) on element counts, and the
offline PWA reproduces the online PWA bit for bit with no network access.

**It is not yet safe outside that path.** The audit found **9 P0 blockers**: wrong geometry or results with no warning
(inch STEP scaled twice; a shell-only mesh passing as a solid with verdict PASS; body-group assemblies exported with no
`*TIE`, so the blocks float in the solver; a deck with dropped pyramid elements; a default linear-hex element that is
8–11 % too flexible), crashes and hangs (bad IGES segfaults the worker, virtual topology crashes or hangs, a leaky STL hangs the
server, one assembly kills the browser tab) and a plain sphere that cannot be imported. Most are small, local fixes in the
shared engine logic (11 of the 23 PR blueprints are effort S).

**The quality verdict cannot be used as an acceptance gate yet** (grade D): tied and inflated meshes always FAIL,
degenerate elements only WARN, the hex Jacobian metric is constant, and verdicts flip between runs on one element.

## What was tested

| Item | Count |
| --- | --- |
| Synthetic CAD corpus | 30 geometries, 46 files (STEP, IGES, BREP, STL + v1/v2 pairs + corrupt inputs), 4.8 MB, byte-reproducible, analytical ground truth in `tests/corpus/manifest.json` |
| Oracles | geometry vs analytic truth, `.inp` validator (syntax, winding, hex types, QUALITY sets, surfaces, ties), CalculiX 2.21 solver checks, mesh metrics, Server/PWA parity |
| Graded result rows | **1,203** across 5 lanes: 1,047 pass, 127 fail, 20 timeout, 6 known gap, 3 skip, **0 harness errors, 0 flaky** |
| Modes | Server (FastAPI + gmsh 4.15.2), PWA online (gmsh-wasm 5.0 in Chromium), PWA offline (service worker, network off), UI (Playwright) |
| Feature coverage | every feature of the audit scope has ≥ 1 graded row (81 feature keys, EXECUTION_PLAN §5) |
| Findings | 42 numbered findings (F-1 … F-42) + 8 from capability grading (C-1 … C-8) + 2 new from root cause (N-1, N-2) + 1 harness bug (H-1) |

| Lane | Rows | Pass | Fail | Timeout | Other |
| --- | --- | --- | --- | --- | --- |
| Import & healing (2A) | 412 | 366 | 39 | 1 | 6 known gap |
| Mesh controls (2B) | 172 | 135 | 27 | 8 | 2 skip |
| Quality, failure & export (2C) | 370 | 334 | 36 | 0 | |
| UI selection & viewing (2D) | 75 | 67 | 8 | 0 | |
| PWA offline & parity (2E) | 174 | 145 | 17 | 11 | 1 skip |

## Capability scorecard

Scale A (production quality) … F (broken), against what an analyst expects from an Ansys Meshing / HyperMesh-class
pre-processor at the same settings. Meshing grades (tet, hex, shell, inflation, proximity, VT, contact, remap, verdict,
performance, parity) are lane 3C's (`rootcause/capability.md`); the other rows are graded by the coordinator on the
same scale from the lane pass rates and the severity of their findings.

| Feature group | Grade | Evidence | Blocks production decks? |
| --- | --- | --- | --- |
| Geometry import (STEP/BREP) | **B** | Topology, volume, area, inertia exact on 24 of 25 STEP parts; sphere fails (F-4) | Sphere/periodic parts (F-4) |
| Geometry import (IGES/STL) | **D** | IGES not sewn (F-7), bad IGES crashes (F-6); STL volume 0, leaky STL hangs, display explodes (F-8, F-16, F-38) | Yes for IGES/STL input |
| Units and scale | **C** | mm/m/scale factor right; inch STEP misreported and double-scaled on override (F-5, F-12) | Yes for inch files |
| Healing switches | **C** | Visible options work, but "healing off" and "conformal off" still merge topology (F-14, F-15) | No |
| Interfaces, gaps, measurement | **A−** | Overlap volume, contacts, < 0.1 mm gaps, distances and angles all exact; contact area 0 when unfragmented (F-14) | No |
| Plane split and replay | **A** | Every keep variant and replay after re-heal, replace and unit change pass, both modes | No |
| Tet meshing, quadratic (default) | **A−** | EQ min ≈ 0.28, mean ≈ 0.73; C3D10 cantilever 0.992, tube 0.996 of analytic | No |
| Tet meshing, linear | **B** | Same quality; torus −4.9 % volume at default curvature (F-25) | No (usual C3D4 caveats) |
| Hex meshing (subdivision) | **D** | Corner SJ median 0.50; nodes off curved faces (F-2); C3D8I default 8–11 % too flexible, not converging (F-3, C-2) | **Yes** (C3D8I default) |
| Shell meshing | **C** | Area exact, quads where asked; no mid-surface or thickness | For shell analysis |
| Local sizing and regions | **B+** | Body/face/edge/vertex sizing and box/sphere regions within band; scoped sizing ignored by the API (F-23) | No |
| Inflation | **D** | Face scope is a no-op (F-20); body layers drop pyramids (C-3), PLC failures (C-5) | When used |
| Proximity and size floor | **C** | 5 mm wall reaches 3 cells; 1 mm wall capped at ~1.9 by the default floor (F-22); defeature retry backfires (F-28) | No (opt-in) |
| Virtual topology / defeaturing | **F** | Crashes, hangs or no effect (F-18, F-19, F-42); no geometric feature removal | When used |
| Contact and `*TIE` | **D** | Shared topology and housing tie correct (ccx −500 N exact); coplanar group faces give no tie (F-13) | **Yes** for multi-group assemblies |
| Control remap (replace / re-heal / rescale) | **B** | 24/24 mapping reports match truth in both modes; v2 meshing blocked by VT (F-42) | No |
| Quality metrics and verdict | **D** | Tie/layer/VT nodes FAIL clean meshes (F-1, N-1, N-2); degenerates only WARN (C-6); constant hex Jacobian (C-1); nondeterministic flips (F-37) | **Yes** as an acceptance gate |
| Failure diagnosis and retries | **C** | Diagnostics card and all 5 retries work in the UI; Frontal "success" with no volume (F-27); no face named on PLC (F-29) | F-27 |
| `.inp` export | **B+** | Every deck structurally valid; C3D20R/C3D8I defaults and QUALITY sets correct; dropped pyramids (C-3) and missing ties (F-13) aside | via C-3, F-13 |
| Selection tools | **A−** | Tangent chain, same radius, same size, invert, box select (window and crossing), saved selections all pass; menu "Select other" broken (F-34) | No |
| Viewing and shortcuts | **B+** | 28/28 shortcuts, 7 views, ortho, render modes pass; Node mode names the wrong node (F-33); body styles lost on reload (F-36) | F-33 misleads |
| Mass and inertia | **A** | UI mass for steel/aluminium and API inertia match analytic values (sphere excluded) | No |
| Performance | **C** | Server ≈ 23 k elements/s, 1.97 M in 86 s; PWA ≈ 11.7 k/s, ~0.9 M max (F-41), E02 crashes the tab (F-30) | No for server parts under ~2 M elements |
| Offline PWA | **A** | 7/7 importable core parts identical to online, no network, survives offline reload | No |
| Server vs PWA parity | **B−** | Topology exact (CAD); elements median 0.43 % apart; 7 verdict flips; STL diverges | For STL |

**Production verdict.** Today mesh0 decks are fit for production analysis for single-body or shared-topology solid
STEP parts meshed with the default quadratic tets, provided the analyst reads the quality statistics rather than the
verdict. Fixing the P0 list (roadmap PR-01 … PR-09) and the verdict (PR-10) removes every blocker in the table above
except the hex and shell capability gaps (PR-23).

## Mesh quality across the corpus (default C3D10, server)

From `rootcause/capability.md` §1–3 (76 extra meshes plus the lane rows). EQ = Ansys element quality.

| Tier | EQ min | EQ mean | SICN min | Jacobian ratio min | Max dihedral | Notes |
| --- | --- | --- | --- | --- | --- | --- |
| A primitives | 0.273–0.334 | 0.715–0.853 | 0.053–0.377 | 0.074 (torus) | ≤ 151.5° | sphere cannot mesh (F-4) |
| B thin walls / features | 0.011–0.283 | 0.423–0.730 | 0.014–0.357 | 0.061 | ≤ 151.4° | slivers forced by 0.05 mm chamfer, 0.3 mm pin hole (no defeaturing) |
| C assemblies | 0.283–0.300 | 0.720–0.739 | 0.339–0.358 | 0.646 | ≤ 151.4° | |
| D formats / units | 0.280–0.287 | 0.713–0.739 | 0.253–0.343 | 0.445 | ≤ 151.4° | |
| E replace pairs | 0.272–0.298 | 0.721–0.739 | 0.077–0.357 | 0.145 | ≤ 151.5° | |
| F stress | 0.002–0.294 | 0.004–0.736 | 0.040–0.346 | 0.079 | ≤ 155° | 1000:1 needle: aspect > 30 everywhere (expected) |

Solver checks (CalculiX 2.21, `oracles/ccx_check.py`), tip deflection / beam theory: C3D10 0.992 (bar), 0.996 (tube);
C3D20R 0.993 (bar) and 1.008 (tube); C3D4 0.973 (tube, expected stiffness); **C3D8I (default linear hex) 1.083–1.112**;
housing tie reaction −500 N exact; C04 group tie missing, blocks unrestrained.

## Strengths

* Shared engine logic in Python and TypeScript with parity tests: 1 bug usually means 1 fix in 2 files, and both modes
  already agree on topology and mesh statistics.
* Quadratic tet meshing, curved-element health and deck correctness are at commercial-tool level on clean parts.
* Interface detection, gap tolerance, measurements, plane splits and control remapping are exact, including across
  unit changes and geometry replacement.
* The offline PWA is a faithful, network-free copy of the online app.
* Selection and viewing tools are broad and nearly all correct; shortcuts are complete.

## Limits and risks

* Silent wrong results are the main risk class (F-12, F-27, F-13, C-3, F-3/C-2, F-33): each looks valid in the UI.
* Robustness on non-STEP input (IGES, STL) and with advanced controls (virtual topology, inflation) is low: crashes,
  hangs and no-ops.
* The verdict needs a redesign before it can gate jobs or CI.
* The two gmsh versions (4.15.2 server, 5.0 WASM) and threads (4 vs 1) guarantee small mesh differences; parity checks
  need tolerances and a deterministic mode (PR-17).
* The browser engine tops out near 0.9 M elements and runs ≈ 2–2.5× slower than the server.

## How to reproduce

```bash
tests/agentic/setup_env.sh                 # apt libs + calculix-ccx, pip requirements, npm ci (Chromium is pre-installed in cloud containers)
python3 tests/corpus/generate_corpus.py --check
tests/agentic/run.sh harness               # ~35 s
tests/agentic/run.sh import_healing        # each lane 15–40 min, serial browser lock
tests/agentic/run.sh mesh_controls quality_export ui pwa_parity
```

Every failing row in `docs/qa-audit/raw/<lane>.json` carries its own `command` to rerun just that case.
