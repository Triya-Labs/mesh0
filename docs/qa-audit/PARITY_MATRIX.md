# Server vs Offline PWA parity matrix

Source: `docs/qa-audit/raw/pwa_parity.json` (lane 2E, PR #28), integration branch `claude/project-thread-car9xq` at `03b08b9`.
Server = FastAPI + native gmsh 4.15.2 (4 threads). PWA = in-browser engine on gmsh-wasm 5.0 (Chromium, `localApi`, 1 thread).
Same scenario for both: import → topology → default mesh (C3D10, fineness 0.5) → `.inp`. Budgets: 30 s server, 60 s PWA.
Parity oracle (`tests/agentic/oracles/parity.py`): topology exact, volumes/areas 1e-6, elements and DOF ±10 %,
gate verdict exact, deck structure (element types, sets, surfaces, ties) exact. Rerun any row:
`tests/agentic/run.sh pwa_parity --grep "parity <case>"`.

## Summary

| | Server | PWA (online) | PWA (offline) |
| --- | --- | --- | --- |
| Cases imported / meshed (of 38) | 32 / 29 | 33 / 30 | 7 of the 8 core cases (A03 fails as online) |
| Crashes | 0 (worker segfaults on F05 bad-units IGES are reported as failed jobs) | **1 renderer crash** (E02 v1, F-30) | 0 |
| Timeouts | D01 STL mesh, D05 leaky STL import | 0 | 0 |
| Median mesh time, CAD parts | 1.0 s | 2.6 s (≈ 2–2.5× slower, 1 thread) | equal to online |
| Largest mesh within budget | **1.97 M** elements, 86 s, 3.1 GB RSS | **895 k**, 75 s, 1.9 GB RSS; ~2 M fails to store (IndexedDB 127 MiB value cap, F-41) | n/a |
| Topology on CAD inputs | reference | **identical on every CAD case** | identical |
| Element counts (CAD) | reference | median 0.43 % apart, max 2.4 % | identical to online |
| Gate verdict | reference | **differs on 7 cases** (F-37: threshold-sitting verdicts) | identical to online |
| STL inputs | 32/76/46 faces/edges/verts on D01; times out | 18/44/29; meshes | n/a |

Verdict: **parity is good for CAD (STEP/IGES/BREP) geometry and mesh statistics**; it breaks on STL, on the gate verdict near thresholds, on one assembly that crashes the browser, and on mesh size above ~1 M elements.
The offline PWA is a faithful copy of the online PWA: all 7 importable core cases match exactly, make no network requests and survive an offline reload.

## Per-geometry matrix

| Case | Server import / mesh | PWA import / mesh | Elements S / P | Δ | Verdict S / P | Mesh s S / P | PWA heap / RSS MB | Parity |
|---|---|---|---|---|---|---|---|---|
| A01-brep | ok / ok | ok / ok | 28,487 / 28,549 | 0.2 % | pass / pass | 1.6 / 4.0 | 15 / 424 | pass |
| A01-step | ok / ok | ok / ok | 28,460 / 28,403 | 0.2 % | pass / pass | 1.5 / 3.9 | 15 / 455 | pass |
| A02 | ok / ok | ok / ok | 16,121 / 16,109 | 0.1 % | warn / warn | 1.3 / 2.4 | 14 / 434 | pass |
| A03 | FAIL / – | FAIL / – | — / — | — | — / — | 0.0 / 0.0 | 13 / 424 | pass |
| A04 | ok / ok | ok / ok | 4,869 / 4,872 | 0.1 % | pass / pass | 1.0 / 2.1 | 13 / 484 | pass |
| A05 | ok / ok | ok / ok | 2,398 / 2,413 | 0.6 % | warn / warn | 0.5 / 1.6 | 14 / 471 | pass |
| A06 | ok / ok | ok / ok | 2,210 / 2,192 | 0.8 % | pass / pass | 0.8 / 2.1 | 14 / 498 | pass |
| B01 | ok / ok | ok / ok | 4,109 / 4,108 | 0.0 % | fail / warn | 1.3 / 2.6 | 14 / 429 | fail (mesh.gate_verdict, deck.elsets) |
| B02 | ok / ok | ok / ok | 10,352 / 10,407 | 0.5 % | pass / pass | 1.0 / 2.9 | 14 / 483 | pass |
| B03 | ok / ok | ok / ok | 56,414 / 56,579 | 0.3 % | warn / warn | 2.8 / 6.8 | 15 / 480 | pass |
| B04 | ok / ok | ok / ok | 14,995 / 15,005 | 0.1 % | warn / warn | 2.6 / 5.0 | 14 / 484 | pass |
| B05 | ok / ok | ok / ok | 26,722 / 26,854 | 0.5 % | warn / pass | 1.5 / 5.2 | 15 / 461 | fail (mesh.gate_verdict, deck.elsets) |
| C01 | ok / ok | ok / ok | 23,302 / 23,474 | 0.7 % | warn / warn | 1.3 / 3.1 | 14 / 520 | pass |
| C02 | ok / ok | ok / ok | 23,981 / 23,937 | 0.2 % | warn / pass | 1.3 / 3.1 | 14 / 537 | fail (mesh.gate_verdict, deck.elsets) |
| C03 | ok / ok | ok / ok | 13,747 / 13,742 | 0.0 % | pass / pass | 1.3 / 2.9 | 15 / 530 | pass |
| C04 | ok / ok | ok / ok | 8,866 / 8,973 | 1.2 % | pass / pass | 1.0 / 2.6 | 15 / 514 | pass |
| C05 | ok / ok | ok / ok | 8,370 / 8,490 | 1.4 % | pass / pass | 1.0 / 2.1 | 15 / 537 | pass |
| D01-brep | ok / ok | ok / ok | 2,551 / 2,612 | 2.4 % | warn / warn | 0.5 / 1.8 | 15 / 531 | pass |
| D01-iges | ok / ok | ok / ok | 1,388 / 1,388 | 0.0 % | pass / pass | 0.5 / 1.1 | 15 / 535 | pass |
| D01-step | ok / ok | ok / ok | 2,554 / 2,610 | 2.2 % | warn / warn | 0.8 / 2.1 | 15 / 480 | pass |
| D01-stl | ok / TIMEOUT | ok / ok | — / 139,832 | — | — / warn | 30.0 / 21.6 | 30 / 667 | fail (topology.faces, topology.edges, topology.vertices) |
| D02 | ok / ok | ok / ok | 28,529 / 28,424 | 0.4 % | warn / pass | 1.3 / 3.9 | 17 / 526 | fail (mesh.gate_verdict, deck.elsets) |
| D03 | ok / ok | ok / ok | 28,554 / 28,403 | 0.5 % | pass / pass | 1.5 / 4.2 | 16 / 454 | pass |
| D04 | ok / ok | ok / ok | 4,259 / 4,257 | 0.0 % | warn / warn | 0.8 / 1.3 | 16 / 517 | pass |
| D05-stl_closed | ok / ok | ok / ok | 357,424 / 252,202 | 29.4 % | warn / warn | 19.4 / 27.2 | 19 / 831 | fail (mesh.elements, mesh.dof) |
| D05-stl_leaky | TIMEOUT / – | ok / ok | — / 2 | — | — / fail | 0.0 / 4.1 | 20 / 470 | fail |
| E01-v1 | ok / ok | ok / ok | 5,777 / 5,854 | 1.3 % | pass / warn | 0.8 / 1.8 | 20 / 523 | fail (mesh.gate_verdict, deck.elsets) |
| E02-v1 | ok / ok | ok / FAIL | 5,412 / — | — | pass / — | 0.8 / 0.0 | 18 / 534 | fail · PWA crash |
| E03-v1 | ok / ok | ok / ok | 5,807 / 5,912 | 1.8 % | pass / warn | 0.8 / 2.1 | 16 / 520 | fail (mesh.gate_verdict, deck.elsets) |
| E04-v1 | ok / ok | ok / ok | 17,814 / 17,953 | 0.8 % | pass / pass | 1.0 / 2.9 | 15 / 532 | pass |
| F01 | ok / FAIL | ok / FAIL | — / — | — | — / — | 0.8 / 2.6 | 15 / 445 | pass |
| F02 | ok / ok | ok / ok | 12,045 / 12,067 | 0.2 % | pass / warn | 1.0 / 2.4 | 15 / 532 | fail (mesh.gate_verdict, deck.elsets) |
| F03 | ok / ok | ok / ok | 795,497 / 797,348 | 0.2 % | warn / warn | 37.0 / 74.1 | 20 / 1584 | pass |
| F04 | ok / ok | ok / ok | 201 / 202 | 0.5 % | warn / warn | 1.0 / 1.8 | 14 / 412 | pass |
| F05-iges_bad_units | FAIL / – | FAIL / – | — / — | — | — / — | 0.0 / 0.0 | 14 / 376 | pass |
| F05-png_as_step | FAIL / – | FAIL / – | — / — | — | — / — | 0.0 / 0.0 | 14 / 377 | pass |
| F05-truncated | FAIL / – | FAIL / – | — / — | — | — / — | 0.0 / 0.0 | 14 / 372 | pass |
| F05-zero_byte | FAIL / – | FAIL / – | — / — | — | — / — | 0.0 / 0.0 | 14 / 366 | pass |

`ok` = succeeded, `FAIL` = job failed with a message, `–` = not run. "Parity pass" on rows where both modes fail (A03, F01, F05) means both fail the same way.
`deck.elsets` failures accompany every verdict flip: the `QUALITY_WARN` / `QUALITY_FAIL` sets exist on one side only.

## Divergences and their causes (Wave 3)

| Divergence | Cases | Cause (rootcause/frontend.md) | Finding |
| --- | --- | --- | --- |
| PWA renderer killed while meshing | E02 v1 | HXT in gmsh-wasm hits "memory access out of bounds" with `threads=1` forced by `localApi`; Chromium kills the renderer (Node falls back to Delaunay). Delaunay meshes it in 2.5 s. | F-30 (P0) |
| Gate verdict flips | B01, B05, C02, D02, E01-v1, E03-v1, F02 (C03, E04 in another run) | Different gmsh version and thread count give slightly different meshes; verdicts sit on a threshold | F-37 (P2) |
| STL topology / element counts | D01-stl, D05 | Same `classifySurfaces` call, gmsh 4.15.2 vs 5.0 classify differently; server tessellation stalls on D01 and the leaky D05 | F-17, F-38, F-39, F-40 |
| Meshes above ~1 M elements | F03 ×0.15 | `.m0b` stored as one ArrayBuffer in IndexedDB (≈ 60 B/element + 12 B/node) exceeds Chromium's value cap | F-41 (P1) |
| `.msh` export | all PWA meshes | User `.msh` is the wasm32 binary master with `size_t` 4; 64-bit gmsh refuses it | F-24 / F-31 (P1) |

## Scaling (F03 perforated block, fineness scale on the default size)

| Size scale | Server elements | Server mesh s | PWA elements | PWA mesh s | PWA RSS MB |
| --- | --- | --- | --- | --- | --- |
| default | 795,435 | 38.7 | 797,348 | 72.3 | 1,565 |
| ×0.7 | 805,519 | 35.6 | 807,603 | 67.8 | 1,768 |
| ×0.5 | 821,860 | 36.4 | 824,579 | 70.8 | 1,745 |
| ×0.35 | 848,634 | 35.6 | 850,660 | 73.8 | 1,720 |
| ×0.25 | 894,386 | 38.9 | 894,642 | 74.7 | 1,922 |
| ×0.15 | 1,965,390 | 86.1 | fails to store (F-41) | 157.6 | 3,320 |
| ×0.1 | timeout (120 s) | | skipped | | |

Element count barely responds to the global size between default and ×0.25 (F-32): the 100 holes' curvature and
small-feature sizing dominate. Root cause and grade in `rootcause/backend.md` and `rootcause/capability.md` §13.

## Control remap parity (E pairs)

Mapping reports after replace match **exactly** between modes for E01–E04 (4/4). The follow-up v2 mesh with each pair's
canonical settings times out in **both** modes (F-42; see the roadmap for the cause).
