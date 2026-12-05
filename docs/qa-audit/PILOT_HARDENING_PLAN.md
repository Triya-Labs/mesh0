# Pilot hardening plan: MIT pilot to 8/8 (Phase 0 profiling)

Status: **approved by Shubham 2026-12-05** (D1-D5 as recommended, plus the per-part element cap in section 2.4). Baseline `main` = `de23bd9` (Wave 2 pilot
report: 5/8 meshed; `krc_actuator` import timeout, `impeller_gmn50` C3D10 timeout, `knight` C3D10 SIGABRT,
`gt2_pulley_20t` / `chess_clock` inflation blow-ups).

Scope stays server-first: `services/mesher/`, `tests/agentic/pilot/`, `apps/web/` only for warning surfacing.
`apps/web/src/engine/` and `apps/web/src/local/` stay frozen, no WASM work, no `pwa_parity`, no OCP.

## How the numbers were taken

* Cloud container, 4 vCPU, 15 GB, gmsh 4.15.2 (server build), ccx 2.21. The pilot ran on a busier machine (API +
  Vite + Chromium beside the worker), so absolute times here are lower; the failure points are the same.
* The **real worker code** ran under a profiling wrapper (`/tmp/prof`, not committed): every stage function of
  `geometry_worker` / `geometry_io` / `mesh_worker` was timed by monkeypatching, and the process tree's RSS was
  sampled every second. A quadratic `generate(3)` was split into the steps gmsh runs inside it (linear 1D, 2D, 3D,
  `setOrder(2)`, high-order optimisation) so each could be timed and swapped.
* Settings exactly as the pilot: C3D10, fineness 0.5, automatic sizes, 4 threads, HXT; inflation = body-scoped
  prism layers, 3 layers, growth 1.2, first layer `max(suggested min, diag x 1e-3) x 0.5`.
* Decks were checked with the pilot's own `validate_deck` (`inp_validate`) and `ccx_quick`.

## 1. Profiling tables

### 1.1 `krc_actuator.step` (36.8 MB): import

1,607 solids, 27,798 faces, 67,542 edges, 43,248 vertices (after `importShapes`); diagonal 187.6 mm.

| stage (in pipeline order) | wall | peak RSS | notes |
|---|---|---|---|
| `detect_step_units` | 0.6 s | 136 MB | |
| `occ.importShapes` (labels + colours) | 57.9 s | 472 MB | 78 k label lines in the gmsh log |
| `synchronize` after import | 3.2 s | 516 MB | |
| `degenerate_curves` (pole scan) | 1.0 s | | |
| `healShapes` whole model, default fixes | **174.3 s** | 832 MB | removed 12 degenerated (pole) edges; faces 27,798 -> 27,894 |
| `synchronize` after heal | 51.0 s | | |
| `lost_poles` -> **full re-import** (keep path) | 64.9 s | | some bodies lost their pole edges |
| `healShapes(others)` per body, ~1,600 bodies | **~52 min** (extrapolated) | 680 MB | 1.9 s per body (0.1 s heal + rebinding); 787 bodies in 25 min, then stopped |
| `detect_interference` | **28.7 min** (measured, healing off) | 681 MB | 17,217 bbox candidate pairs, capped at 2,000; 300 pairs = 447 s (intersect 71 s, `getDistance` 375 s, one pair 121 s) |
| `removeAllDuplicates` | **> 27 min** (stopped, not finished) | 3.1 GB | |
| `occ.fragment` (conformal, 1,607 bodies) | **> 48 min** (stopped at the 50-min cap, not finished; a second run also passed 33 min) | 3.5 GB | |
| `analyze_topology` (mass, centroid, inertia per entity) | not reached | | behind the fragment; timed in PR-P1 |
| display `tessellate` (current settings) | **421 s** | **2.84 GB** | **10.05 M triangles** for the viewer |
| for comparison: `healShapes` with the 3 small-feature fixes off | 2.9 s + 47 s sync | 769 MB | |

**Total with today's defaults: more than 2.8 hours** (sum of the rows, the open-ended ones at their lower bound). **Stall point:** the 10-min pilot budget ends inside the first heal / re-import. Even with healing off, interface
detection alone takes 29 min, the global fragment more than 48 min, and the display tessellation 7 min / 2.8 GB.
There is no single hot spot: five stages each scale badly with body count, and three of them are hit only because
the model is a 1,600-part assembly.

### 1.2 `impeller_gmn50.step` (2.3 MB, 739 faces): default C3D10

| stage | 4 threads (HXT), run 1 | run 2 | deterministic (1 thread, Delaunay) | peak RSS |
|---|---|---|---|---|
| `load_geometry` | 4.6 s | 4.4 s | 4.1 s | 134 MB |
| 1D / 2D / 3D linear | 2.0 / 7.0 / 19.5 s | 2.3 / 5.8 / 14.4 s | 3.9 / 1.1 / 1.0 s | 174 MB |
| linear tets | 42,951 | 42,959 | 47,429 | |
| `setOrder(2)` (curved) | 1.5 s, **112 inverted** (min scaled Jacobian -5.86) | 1.6 s, 111 inverted | 1.8 s, 138 inverted | 357 MB |
| gmsh `HighOrder` optimisation | **SIGABRT at 114 s** | **SIGABRT at 110 s** | **1,189 s (19.8 min)**, then 0 inverted | 432 MB |
| quality + `.inp` export | – | – | 0.4 s | 438 MB |

* One patch of 19-23 k elements / 65-73 k variables; every barrier pass stops after one iteration (no progress on
  the element at -5.86), 25 passes, then gmsh throws `Failed to reach critical value in pass 0 for measure(s):
  ScaledJac` from inside an OpenMP region -> `std::terminate` -> **signal 6**. The deterministic run is the pilot's
  10-min "hang": the same optimiser, just 20 minutes long.
* The 19.8-min "success" still **fails `inp_validate`** (30 mid-side nodes offset up to 1.91 x the edge length).
* Linear mesh problems that remain whatever the quadratic strategy: 103-155 near-degenerate slivers
  (SICN < 0.01) in the thin blades (verdict FAIL), and in 1 of 4 HXT runs a **zero-volume flat tet** that ccx
  rejects (`nonpositive jacobian`). One run (straight mid-side nodes, 4 threads) also died with **SIGSEGV in 2D**
  ("3 intersections in the 1D mesh (curves 107 108 108)", split level 8). Not seen in the deterministic run.

### 1.3 `knight.step` (696 KB, 28 faces): default C3D10 and inflation

| stage | default, 4 threads (crash run) | default, 4 threads (staged run) | deterministic | `--try-inflation` |
|---|---|---|---|---|
| 1D / 2D / 3D linear | 0.35 / 0.79 / 3.1 s | 0.37 / 0.79 / 2.8 s | 0.9 / 1.4 / 0.5 s | **18.5 / 1.9 / 28.0 s** |
| linear tets | 28.9 k | 28,909 | 28,684 | **918,518** |
| `setOrder(2)` | 2.4 s, 147 inverted volume + 236 inverted surface el. | 2.1 s, 131 inverted | 2.1 s, 141 inverted | 36 s, 71 inverted |
| gmsh `HighOrder` optimisation | **SIGABRT at 92.9 s** (25 passes x 100 its) | 184.9 s, 0 inverted | 282.8 s, 0 inverted | **SIGABRT at 294.6 s** |
| `inp_validate` / ccx | – | **fail** (43 corner Jacobians <= 0, 30 mid-side offsets > 0.5 edge) / pass | **fail** (36 + 30) / – | – |
| peak RSS | 159 MB | 165 MB | 152 MB | 879 MB |

Exact log line before signal 6, identical on default and inflation runs:

```
Info    : Optimization finalized after 100 iterations (208 function evaluations), because the maximum number of steps was taken
Error   : Failed to reach critical value in pass 0 for measure(s): ScaledJac
terminate called after throwing an instance of 'std::runtime_error'
  what():  Failed to reach critical value in pass 0 for measure(s): ScaledJac
```

So the abort is gmsh's **HighOrder (ScaledJac) optimiser**, not HXT: HXT finishes in 3 s every time, and the
deterministic run (Delaunay) reaches the same optimiser. Whether it aborts or "succeeds" depends on the
non-deterministic linear mesh.

### 1.4 Quadratic strategies compared (same linear mesh step, default settings)

| strategy | knight time | knight verdict | knight inp_validate / ccx | impeller time | impeller inp_validate / ccx |
|---|---|---|---|---|---|
| gmsh `HighOrder` optimiser (today) | 93 s abort or 185-283 s | WARN | **fail** / pass | 110 s abort or 19.8 min | **fail** / pass |
| `HighOrderElastic` | 14.9 s (856 MB peak) | FAIL, 121 inverted | – | – | – |
| `HighOrderFastCurving` | 9.8 s | FAIL, 129 inverted | – | – | – |
| straight mid-side nodes everywhere | **5.5 s** | WARN | pass / pass | 25-29 s | pass / pass, or fail on the zero-volume tet |
| **curved, then straighten only the bad elements** (scaled Jacobian < 0.1; 3 rounds, ~150 of 28.9 k elements) | **7.5 s** (straightening 0.11 s) | **WARN, 0 fail** | **pass / pass** | 33 s (0.24 s) | pass / pass with Netgen; zero-volume tet as above |

"Straighten the bad elements" = move the mid-side nodes of each element whose curved shape is invalid back to its
edge midpoints and repeat until none is left (a few rounds). Everything else keeps its curved, geometry-following
mid-side nodes.

### 1.5 Inflation blow-ups (`--try-inflation`)

| model | why prism layers were not used | graded fallback wall size | elements (default C3D10) | wall | peak RSS |
|---|---|---|---|---|---|
| `gt2_pulley_20t` (3 bodies) | interface faces shared between the bodies -> "subset of faces" | 0.111 = global minimum (hmax 0.857) | **4,664,414** (15,780) | **589 s** (linear 3D 203 s, `setOrder` 182 s) | **6.2 GB** |
| `chess_clock` (2 bodies) | stack 0.80 > half the thinnest wall (0.6 / 0.8) | 1.143 = global minimum (hmax 8.85) | 599,564 (10,681) | 134 s (1D 81 s) | 1.1 GB |
| `knight` (1 body) | stack 0.22 > smallest convex radius (0.062) | 0.308 = global minimum (hmax 2.39) | 918,518 linear, then SIGABRT (28,909) | 295 s | 879 MB |

Root cause: a **body-scoped** prism control that cannot extrude falls back to graded near-wall refinement **on the
whole body surface** at `max(stack height, global minimum)`. The stack is thin, so the wall size is always the global
minimum (hmax / 7.7 here), and with the size smoothing the whole part meshes near that size: 30-300x the default
element count. On top, `for_prism_layers` has already forced one thread + Delaunay (and curvature auto off) for a job
that in the end extrudes nothing, and the graded `Distance` field (all faces, `Sampling` 100) makes 1D meshing take
18-81 s.

### 1.6 Pilot UI screenshot (`knight`)

Confirmed, and **not fixed in code yet**. The click is in `tests/agentic/pilot/pilot_session.ts:286-287`, not in
`run_pilot.py`: it checks only `isVisible()`. The Locate button (`Diagnostics.tsx:146`) is rendered but `disabled`
when the failure names no entities, so `click()` waits 30 s, throws, and the `try` block skips the screenshot
("output screenshot missing or blank"). Fix: click only when `isEnabled()`, with a short timeout, and capture the
screenshot in any case.

## 2. PR plan (three parallel worktrees)

Files are disjoint except `mesh_worker.py`, where P2 owns the quadratic step in `_run` and P3 owns
`_plan_inflation` / `with_graded` / `main()`'s prism-layer settings. Merge order P2, P3, P1 (P1 is the largest).

### PR-P1: large-assembly import (`krc_actuator`)

Files: `worker/geometry_io.py`, `worker/geometry_worker.py`, `worker/groups.py` (if needed), `models.py`
(`HealingSettings`), `tests/test_pilot_p1_large_assembly.py`.

1. **Stage logging**: each import stage reports progress with its name and elapsed seconds; the result carries
   `stage_seconds` so the pilot report and the UI log show where time went.
2. **Large-assembly mode** (threshold: decision D1), switched on automatically after `importShapes` and named in a
   warning; every part can be turned back on in Healing & units:
   * healing: one whole-model pass with the three small-feature fixes off (measured 50 s instead of 174 s plus a
     52-min per-body re-heal); never the per-body keep path (its cost is per body, 1.9 s each);
   * interface detection: a time budget (60 s) on top of the 2,000-pair cap, cheapest checks first (overlap boolean
     before `getDistance`), and a warning with "checked N of M pairs";
   * no global conformal fragment / `removeAllDuplicates`: bodies mesh independently, touching pairs stay listed
     as contacts, and the warning points to share-topology groups for the bodies that must be conformal.
3. **Display tessellation budget** for every model: coarser curvature and minimum size when the face count is
   large, aiming at no more than ~2 M triangles (to be measured in the PR), so the viewer and the
   `tess.m0b` file stay usable.
4. Even small models: the keep path re-imports the whole file; heal the keep bodies' complement in one call only
   when the body count is small (unchanged behaviour below the threshold).
5. Tests: a synthetic assembly generated in the test (many small boxes and cylinders, a sphere for the pole path)
   that exercises the threshold, the budget warning and the stage timings, plus "below threshold behaves exactly as
   today" (fragmented flag, interfaces, healing warnings unchanged on the existing samples).

Target: `krc_actuator` imports in under 5 min on 4 vCPU with peak RSS under 3 GB, and then meshes (C3D10 of 1,607
independent bodies; the mesh time will be measured in the re-run, it may need the pilot's 15-min cap).

### PR-P2: resilient quadratic meshing (`impeller_gmn50`, `knight`)

Files: `worker/mesh_worker.py` (quadratic step of `_run`), new `worker/high_order.py`, `worker/sizing.py`
(`apply_global` high-order options only), `jobs.py` (crash guard), `models.py` (one setting value),
`tests/test_pilot_p2_high_order.py`.

1. Quadratic tets are made in explicit steps: linear `generate(3)`, then `setOrder(2)` with curved mid-side nodes,
   then **straighten the invalid elements** (new `high_order.straighten_invalid`: scaled Jacobian below 0.1, a
   corner Jacobian <= 0 or a mid-side node off its edge by more than half the edge length, the same checks
   `inp_validate` and ccx apply), iterated until clean. Measured 0.1-0.25 s.
2. gmsh's `HighOrder` optimiser only by choice (decision D2). When it runs, it is bounded: fewer passes
   (`HighOrderPassMax`), a stage time budget, and the straightening pass always runs after it (its "successful"
   output failed `inp_validate` on every model).
3. **Crash guard**, generalising PR-1's Blossom guard: the worker announces the risky stage (`high_order`,
   `recombination`, `mesh_2d`, `mesh_3d`) before entering it; when it dies on a signal or a stage overruns its
   budget, `jobs.py` relaunches once with that stage's fallback: `high_order` -> straighten only, `recombination` ->
   simple (today's behaviour), meshing in a non-deterministic run -> deterministic (one thread, Delaunay). A clear
   warning names the retry. Never a silent SIGABRT, never a 10-min wait.
4. **Zero-volume tet guard** before the deck is written: a linear tet with no volume (impeller, 1 run in 4) gets a
   `Netgen` + default optimisation pass; if one is still left, the job retries deterministically, and if it is still
   there it fails with the element named (and Locate enabled) instead of writing a deck ccx rejects.
5. The summary reports `high_order: {"mode": "curved" | "curved_straightened" | "straight", "straightened": n}` and
   a warning lists how many elements use straight edges.
6. Tests: a curved part whose default curving inverts elements (cylinder with fillets, fine curvature) gives 0
   invalid elements and passes `inp_validate`; a simulated abort in the high-order stage (worker exits with
   SIGABRT after announcing it) relaunches once with the straighten fallback; zero-volume guard on a hand-made tet.

### PR-P3: bounded inflation fallback + pilot screenshot fix (`gt2_pulley_20t`, `chess_clock`)

Files: `worker/mesh_worker.py` (`_plan_inflation`, `with_graded`, `main()`), `worker/sizing.py`
(`for_prism_layers`, graded field), `tests/agentic/pilot/pilot_session.ts`, `tests/test_pilot_p3_inflation.py`.

1. **Element budget** for the body-scoped graded fallback (decision D4): estimate the near-wall element count from
   the selected surface area and band volume, and raise the wall size until the estimate fits; the warning says the
   requested and the used wall size.
2. Decide the prism plan **before** forcing prism-layer settings: when no body extrudes, keep the user's threads,
   HXT and automatic curvature.
3. Cheaper graded field (fewer `Distance` samples on large surfaces) so 1D meshing is not 18-81 s.
4. `pilot_session.ts`: click Locate only when enabled (short timeout), always capture the failure screenshot.
5. Tests: `_plan_inflation` + budget on a small body whose fallback would exceed the budget (estimate below the cap,
   warning text), and settings stay non-deterministic when nothing extrudes.

### 2.4 Per-part element cap (added at approval, owned by PR-P3)

Shubham, at approval: cap the mesh size per part, because a million tets already needs too much RAM; **1 M tets is
the ceiling, the beta runs at 500 k**.

* Two settings in `config.py`, environment-overridable: `max_tets_per_part` (default **500,000** for the beta) and
  `max_nodes_per_part` (default derived: 1.45 x the tet cap for C3D10, 0.27 x for C3D4, the ratios `_estimate`
  already uses). Hard ceiling 1,000,000 tets whatever the environment says. The existing workspace
  `max_elements` (12 M) stays as the whole-job limit.
* Checked **before the 3D mesh**, from the surface mesh of each body (`_estimate`'s calibrated
  `1.13 V (T/A)^1.5` per volume): a body over the cap stops the job before the expensive step with a clear message
  naming the body, its estimate, the cap, and the max size that would fit. Hex counts 4 tets per hex as in
  `_estimate`.
* Checked again **after the linear 3D mesh and before `setOrder(2)`** (the RAM-heavy step: 182 s and +1.4 GB on
  the pulley) against the real count per volume, so a bad estimate cannot slip through.
* The inflation fallback budget (D4) is taken from the same cap: the wall size grows until the body's estimate fits.
* The pilot report shows a capped model as `CAPPED` with the message, not as a crash or a timeout.

## 3. Decisions for Shubham

* **D1. Large-assembly threshold.** Recommended: **more than 250 bodies or more than 10,000 faces** switches on
  large-assembly mode (light healing, 60 s interface budget, no global conformal fragment), with a warning and
  per-item overrides. Alternative: a higher threshold (500 bodies), or keep the global fragment but time-box it.
* **D2. Default quadratic strategy.** Recommended: **curved mid-side nodes + straighten the invalid elements, gmsh's
  optimiser off by default** (still selectable): 5-7 s instead of 93 s-20 min, deterministic, and the only variant
  whose decks passed `inp_validate` and ccx on both models. Alternative: keep the optimiser first with a 120 s budget
  and straighten as fallback (keeps optimised shapes when it works, costs up to 2 min plus a relaunch).
* **D3. Verdict when elements were straightened.** Recommended: **the quality gates decide (PASS stays PASS), plus a
  warning** and `high_order.straightened` in the summary; straight edges on a few boundary elements are a small
  geometric error, not a quality failure. Alternative: always at least WARN.
* **D4. Inflation fallback budget.** Recommended: graded fallback capped at **4x the default mesh's estimated
  elements, at least 250 k**; the wall size grows to fit and the warning says so. Alternative: no graded fallback
  for body-scoped prism controls (skip inflation on that body with a warning), until collision-aware layers (PR-11 L)
  exist.
* **D5. Impeller slivers.** 103-155 near-degenerate tets (SICN < 0.01) in the thin blades give a quality verdict
  FAIL in every variant, while `inp_validate` and ccx pass. Recommended: count the 8/8 goal as import + mesh +
  `inp_validate` + ccx (the impeller row then reads FAIL on quality, not MESH FAIL) and track sliver removal for
  thin walls separately (it belongs with the mid-surface shell work). Alternative: add a sliver pass to PR-P2.

## 4. After approval

Briefs for PR-P1 / P2 / P3 go to `/mnt/project-files/qa-audit/pilot-hardening-briefs.md` and one thread per PR is
started. Each PR adds unit tests in `services/mesher/tests`, passes `pytest`, `npm test`, `tsc -b`, lint and the
server-only PR gate (`MESH0_QA_MODES=server`). After the merges: the pilot re-run on the same eight files
(`--try-hex --try-shell --try-inflation`, one model per run), a before/after table against `de23bd9`, and the 4-lane
server audit for regressions. Then stop for review before Milestone 4A.
