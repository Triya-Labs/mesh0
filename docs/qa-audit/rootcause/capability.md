# Mesh capability assessment (lane 3C)

Analysed commit: **`03b08b9`** (integration branch `claude/project-thread-car9xq` after Gate 2; application code is
unchanged in `25f5a94`). Inputs: `docs/qa-audit/raw/*.json` (1,203 rows), `FINDINGS_LOG.md`, plus targeted extra runs
made for this report in a scratch directory (server mode through the FastAPI service, PWA mode through the lane 1C
harness, CalculiX 2.21 through `oracles/ccx_check.py`). Application code was not modified. Every number below is either
quoted from a raw row (row id given) or from an extra run (recipe in the appendix).

Grades are maturity grades against what a structural analyst expects from an Ansys Meshing / HyperMesh-class
pre-processor at the same settings:

| Grade | Meaning |
| --- | --- |
| **A** | Production quality: correct and robust across the corpus; matches commercial-tool behaviour |
| **B** | Usable for production with known, documented limits |
| **C** | Works on simple parts; analyst must check every result by hand |
| **D** | Unreliable: silent wrong results or frequent failure on ordinary parts |
| **F** | Broken: crashes, hangs or no effect |

The Ansys/HyperMesh comparison is an expectation baseline (documented defaults and common rules of thumb), not a
side-by-side run: no commercial tool was available in this container.

## Scorecard

| # | Capability area | Grade | Key metric behind the grade | Blocks production decks? |
| --- | --- | --- | --- | --- |
| 1 | Tet meshing, quadratic (C3D10, the default) | **A−** | Mid-side nodes exactly on CAD (max deviation 1e-13 mm); volume error ≤ 0.02 % on the torus; ccx cantilever 0.992 and tube 0.996 of analytic | No (with A03 sphere excluded, see F-4) |
| 2 | Tet meshing, linear (C3D4) | **B** | Same element quality as C3D10; torus volume −4.9 % at the default curvature angle (F-25); tube 0.973 (stiff, as expected for C3D4) | No, with the usual C3D4 caveats |
| 3 | Element quality across tiers | **B** | Clean parts: Ansys element quality min 0.26–0.33, mean 0.72–0.74, max dihedral ≤ 151.5°; feature-driven slivers on B03/B04 (min angle 1.15° / 0.46°) | No |
| 4 | Quality metrics and verdict trustworthiness | **D** | Hex Jacobian metric is a constant 0.2327 in both modes (new C-1); degenerate elements only WARN (C-6); tied and inflated meshes always FAIL (F-1, C-4) | **Yes**: the verdict cannot be used as an acceptance gate |
| 5 | Hex meshing by tet subdivision (C3D8I / C3D20R) | **D** | Corner scaled Jacobian median 0.50–0.54 (min 0.12–0.14, 0.0001 on C02); boundary nodes up to 0.74 mm off CAD (F-2); C3D8I 8.3–11.2 % too flexible and not converging with refinement (F-3, C-2) | **Yes** for the C3D8I default; C3D20R on flat-faced parts is usable |
| 6 | Shell meshing (S3/S6/S4/S8) | **C** | 16/16 rows pass, area exact, 100 % quads where requested; but shells are skins of solids: no mid-surface, no thickness or `*SHELL SECTION` | Yes for thin-wall shell analysis (capability missing) |
| 7 | Inflation (prism layers) | **D** | Body scope, 14 bodies: 5 clean, 1 with pyramids dropped from the deck (C-3), 1 with 4 inverted, 3 PLC failures, 4 skipped by the 8 % guard; face scope is a no-op (F-20) | Yes when used (holes in the deck) |
| 8 | Proximity capture | **C** | 5 mm wall: 0.77 → 3.0 cells across (target 3). 1 mm plate: 1.87 with the default size floor (F-22); 3.3 with the floor off but 1.19 M C3D10 in 54 s | No (opt-in), but default floor defeats it |
| 9 | Size floor (defeaturing size) | **C** | B03: elements −45 % and elements under the floor 33 k → 2 k; the tiny chamfer is still meshed (min edge 0.05 mm, aspect 61) | No |
| 10 | Defeaturing and virtual topology | **F** | No geometric feature removal; virtual topology crashes the worker (F-18), hangs (F-19) or has no effect (internal edge still meshed) | Yes when used |
| 11 | Contact and `*TIE` | **D** | Shared topology and the housing tie are correct (ccx reaction −500 N exact); C04 groups: 0 ties, ccx displacement 7e11 mm, blocks float (F-13) | **Yes** for multi-group assemblies |
| 12 | Control remap on replace / re-heal / rescale | **B** | 24/24 mapping reports match the manifest in both modes; parity 4/4; but v2 meshes with the canonical settings time out (F-42) and one remapped control is reported as having no faces at mesh time (C-8) | No (report is right; check controls before meshing) |
| 13 | Performance and scale | **C** | Server ≈ 23 k elements/s end to end, largest 1.97 M in 86 s (3.1 GB RSS); PWA ≈ 11.7 k elements/s, largest 895 k in 75 s, ≥ 1.5 M fails to store (F-41), E02 crashes the tab (F-30) | No for server parts under ~2 M elements |
| 14 | Server vs PWA parity | **B−** | Topology exact on every CAD input; element counts median 0.43 % apart (max 2.4 %); same quality distributions; verdict flips on 7 parts (F-37); STL diverges (F-17, F-38–F-40) | No for CAD inputs; yes for STL |

**Production verdict.** mesh0 decks are fit for production **only** for single-body (or shared-topology) solid parts
meshed with the default quadratic tets (C3D10), after the analyst ignores the gate verdict and inspects quality
directly. The grades that block production use are 4 (verdict), 5 (C3D8I default on subdivided hexes), 11 (`*TIE`
between body groups), 7 and 10 when those controls are used, plus F-4 (sphere import) from the import lane.

---

## 1–3. Tet meshing and element quality by tier (server, default settings)

76 extra meshes: every corpus STEP (25 geometries; A03, F01, F05 cannot mesh by design or by F-4), each as `tet2`
(default: C3D10, fineness 0.5, HXT, curvature 36°), `tet1` and `hex1`. All 76 succeeded.

Element quality of the default C3D10 meshes, by tier (Ansys element-quality definition as computed by
`worker/quality.py:70`; SICN and gamma from gmsh; Jacobian ratio = min/max det J of the curved element):

| Tier (parts) | EQ min | EQ mean | SICN min | gamma min | Jacobian ratio min | max dihedral | worst part |
| --- | --- | --- | --- | --- | --- | --- | --- |
| A primitives (A01, A02, A04, A05, A06) | 0.273–0.334 | 0.715–0.853 | 0.053–0.377 | 0.250–0.379 | 0.074 (A05 torus) | ≤ 151.5° | A05: 2 elements with Jacobian < 0.1 |
| B thin walls / features (B01–B05) | 0.011–0.283 | 0.423–0.730 | 0.014–0.357 | 0.018–0.358 | 0.061 (B03) | ≤ 151.4° | B04 sliver hole: min angle 0.46°, aspect 148 |
| C assemblies (C01–C05) | 0.283–0.300 | 0.720–0.739 | 0.339–0.358 | 0.288–0.298 | 0.646 | ≤ 151.4° | none |
| D formats / units (D01–D03) | 0.280–0.287 | 0.713–0.739 | 0.253–0.343 | 0.284–0.324 | 0.445 | ≤ 151.4° | none |
| E bracket pairs v1 (E01–E04) | 0.272–0.298 | 0.721–0.739 | 0.077–0.357 | 0.261–0.333 | 0.145 (E03) | ≤ 151.5° | E03: curved-element Jacobian 0.145 |
| F stress (F02, F03, F04) | 0.002–0.294 | 0.004–0.736 | 0.040–0.346 | 0.041–0.329 | 0.079 (F03) | ≤ 155° | F04 1000:1 needle: every element aspect > 30 (expected) |

Reading the numbers:

* **Clean prismatic and curved parts (A, C, D, E)** are uniformly good: EQ min ≈ 0.28, mean ≈ 0.73, no dihedral
  above 151.5°, no skewness above 0.94. That is the band an analyst expects from Ansys Meshing's default patch-conforming
  tets (common acceptance: EQ min > 0.1–0.2, skewness max < 0.9–0.95).
* **Tier B** is where quality drops, and it drops for geometric reasons: B03's 0.05 mm chamfer and B04's sliver force
  elements of min angle 1.15° / 0.46° and edge ratios of 61 / 148. Ansys would remove those features with its
  defeaturing size or pinch controls before meshing; mesh0 has no feature removal (area 10), so the slivers survive.
* **Curved (quadratic) element health is good.** The worst curved-element Jacobian ratios are 0.061 (B03), 0.074
  (A05), 0.079 (F03) and 0.145 (E03), all above the 0.025 FAIL gate (Ansys' equivalent "Jacobian ratio > 40" error).
  Mid-side nodes sit exactly on the CAD: the boundary-node deviation from the source surfaces is ≤ 1e-13 mm for every
  tet2 and tet1 mesh (25 parts, up to 4,000 sampled boundary nodes each).
* **Geometric and solver accuracy of C3D10 is A-grade**: torus volume error 0.02 % (`mesh_controls/element_types/A05/tet2/*`),
  A06 cantilever 0.992 of analytic (`quality_export/A06/*/C3D10/solver.ccx`), A04 tube cantilever 0.996 at default size
  and 0.997 at fineness 0.9 (extra run, below). C3D4 is 0.973 on the tube (the expected stiffness of linear tets).
* **Linear tets miss curvature at the default 36° normal angle** (F-25: torus −4.9 %). The nodes are on the CAD; the
  error is chordal (10 segments per 2π on the r 10 minor circle). Ansys at "fine" span angle would behave similarly for
  linear elements; with the quadratic default this is a P2, as logged.
* **A03 sphere cannot be meshed at all** (F-4, both modes). It is graded in the import lane, but it caps area 1 at A−.

Server vs PWA on the same settings (extra PWA spot check, `A05`, `B03`, `C02`): Jacobian ratio min 0.074 vs 0.073 (A05),
SICN min 0.024 vs 0.033 (B03), EQ min 0.028 vs 0.028 (B03), max dihedral 151.4° vs 151.4° (C02). The quality
distributions are the same within mesh noise.

## 4. Quality metrics and verdict trustworthiness — D

The per-element statistics are computed correctly for tets, but the gate verdict is not usable as an acceptance gate.

| Problem | Evidence | Effect |
| --- | --- | --- |
| **C-1 (new)**: hex "Jacobian" is a constant | gmsh `minSJ` returns 0.232727… for **every** subdivided hex: min = median = max in all 25 hex meshes (server), and in the PWA (A05, B03, C02 spot check). An independent corner scaled Jacobian on the same `.msh` gives min 0.0001–0.14, median 0.50–0.54. A structured transfinite cube gives `minSJ` = 1.0, so the call works on regular hexes and is blind on subdivision hexes (gmsh 4.15.2 and gmsh-wasm 5.0) | The `jacobian_warn` / `jacobian_fail` rules can never fire on hexes. Pointer: `worker/quality.py:137` (`_safe(tags, "minSJ")`), TS twin `apps/web/src/engine/quality.ts:142` |
| **C-6 (new)**: degenerate elements only WARN | C02 hex1: one hex with corner angle 0.004° and SICN 4.7e-5 (corner SJ 1.2e-4) → verdict `warn` (both modes). D04 open box: a zero-angle surface triangle with edge ratio 5.3e6 → `warn` | FAIL only triggers at SICN ≤ 0 (`quality.py:248`, `quality.ts:290`); a near-zero-volume element is let through |
| F-1 and **C-4 (new)**: false FAIL from node checks | Every tied assembly fails on `duplicate_nodes` (F-1: housing 1,400). Every body-scoped prism mesh fails on 1–35 orphan nodes that coincide with used nodes (A01 10, A02 2, D01 10; checked on the `.msh`: each orphan has a used twin, no crack) | Users learn to ignore FAIL. Pointer: `quality.py:267-282` (`node_checks`) |
| F-27 | F01 "Retry with Frontal" returns only S6 shells, verdict PASS | A failed solid mesh passes the gate |
| **C-7 (new, P3)**: edge-ratio gate is not layer-aware | Body prism meshes: 13,501 of 16,810 prisms on A02 warn `aspect_warn`; A04 3,445 `aspect_hard` | Expected high-aspect boundary layers drown real warnings |
| F-37 | 7 parts flip verdict between modes | Verdict is threshold noise on borderline parts |

Fix direction: compute the hex scaled Jacobian from corner nodes in the worker (8 corner triple products, as in the
appendix script) in both twins; add a FAIL rule on SICN / corner Jacobian below a small positive value (e.g. 0.01);
exclude orphan nodes that coincide with a used node and tie-surface nodes from `duplicate_nodes`, and drop orphan nodes
from the deck; exempt prism layers from the edge-ratio gate. Effort M. Acceptance: `run.sh quality_export --grep
'quality_export/sweep/C02'` plus the hex rows of `run.sh mesh_controls --grep element_types`.

## 5. Hex meshing (subdivision) — D

`sizing.apply_global` (`worker/sizing.py:88-95`; TS twin `engine/sizing.ts:86-95`) makes every hex mesh by splitting a
Delaunay tet mesh (`SubdivisionAlgorithm=2`) with straight mid-side nodes (`SecondOrderLinear=1`, no high-order
optimisation). Measured on 25 parts:

| Metric | Subdivision hexes (hex1) | Default tets (tet2) | Analyst expectation (Ansys sweep / MultiZone on these shapes) |
| --- | --- | --- | --- |
| Element count | 3.6–4.5× the tet count (A01 127 k vs 28.5 k) | – | Swept hexes: far fewer elements than tets for the same size |
| Ansys element quality mean | 0.52–0.58 on clean parts (B01 0.32) | 0.72–0.74 | 0.9+ for swept prismatic parts |
| Corner scaled Jacobian (own computation) | min 0.12–0.14 on clean parts (0.0001 on C02, 0.005 on B04), median 0.50–0.54, 4–14 % of elements below 0.3 | – | > 0.5 everywhere, usually ~1 |
| Max corner angle | 166–168° on clean parts, up to 178.6–180° on B03 / B04 / C02: every hex mesh warns `max_angle_warn` (A01: 2,722 elements) | ≤ 151.5° | < 160° (Abaqus limit used by mesh0) |
| Boundary-node deviation from CAD | A05 torus up to 0.74 mm (7 % of r 10), A04 tube up to 0.38 mm (8 % of the 5 mm wall), E01 / E03 / D01 0.30–0.33 mm, B05 0.30 mm; flat-faced parts exact | ≤ 1e-13 mm | 0 (nodes projected onto CAD) |
| Volume error | torus −4.9 %, cylinder −0.27 % | torus −0.02 % | < 0.1 % for quadratic |

Solver consequences (CalculiX 2.21, A04 tube as a clamped cantilever, 1 kN tip load, Timoshenko reference 0.07658 mm):

| Deck | Elements | Tip / analytic |
| --- | --- | --- |
| C3D10 default | 4,863 | **0.996** |
| C3D10 fineness 0.9 | 21,483 | 0.997 |
| C3D4 | 4,865 | 0.973 |
| C3D20R (hex2) | 19,468 | 1.008 |
| **C3D8I (hex1, the linear-hex default)** | 19,524 | **1.104** |
| **C3D8I fineness 0.9** | 85,304 | **1.112** |

The C3D8I error **does not shrink with refinement** (+10.4 % → +11.2 %), and the A06 bar, whose faces are all flat so
every node is on the CAD (deviation 0), is also +8.3 % (`quality_export/A06/*/C3D8I/solver.ccx`) while a structured
C3D8I bar is within 1.3 % (F-3). So **C-2 (new, refines F-3): the C3D8I error comes from element distortion, not from
F-2's off-surface nodes.** Incompatible-mode hexes are known to be over-flexible on non-parallelogram shapes, and every
subdivision hex has a 166–168° corner. C3D8 (full integration) on the same A06 mesh is 0.969 (stiff, shear locking) and
C3D20R is 0.993, so the formulation, not the mesh, carries the error.

Ansys / HyperMesh comparison: the manifest marks A01 and A06 `hex_sweepable`, and A02, A04, D01–D03 are extrusions
of a single profile too. An analyst who asks for hexes on them expects a swept or mapped mesh with Jacobians near 1 and
nodes on the CAD. mesh0 has no sweep, map or MultiZone method.

Blocks production: **yes for C3D8I** (the default for linear hexes, `worker/elements.py:43`): a silent 8–11 %
stiffness error that refinement does not fix is a "wrong result silently presented as valid" (§7 P0). Recommend raising
F-3 from P1 to **P0 while C3D8I stays the default on subdivision hexes**; the cheapest fix is to default linear hexes
to C3D8 or refuse linear subdivision hexes, then add transfinite / sweep meshing for sweepable bodies (L). F-2's fix
(project the subdivision nodes onto the CAD, or curve hex2 mid-side nodes) is M and needed for C3D20R on curved parts.
Acceptance: `run.sh quality_export --grep 'quality_export/tie_solver/A06_C3D8I'` and `run.sh mesh_controls --grep
element_types/A05`.

## 6. Shell meshing — C

All 16 shell rows pass (`mesh_controls/element_types/{A01,B02}/{tri,quad}{1,2}/*`): area exact to 1e-15, quad fraction
1.0 with `surface_quad`, S3/S6/S4/S8 in the deck. But the shells are the skin of a solid (all six cube faces), there is
no mid-surface extraction and the deck carries no thickness or `*SHELL SECTION` (no "midsurf" or shell-thickness code in
`services/` or `apps/web/src`). HyperMesh and Ansys (SpaceClaim mid-surface) are used precisely to turn thin solids like
B02 into mid-surface shells with thickness. As a surface mesher this is B; as a thin-wall analysis capability it is C,
and the missing mid-surface workflow is a P3 roadmap item (L).

## 7. Inflation (prism layers) — D

Lane 2B: on A04 and A06 the body-scoped layers are exact (3 of 3 layers; first 0.2 mm, then 0.24, 0.288 — the
requested growth 1.2). Face scope falls back to "graded refinement" that refines nothing (F-20); prisms + face sizing
fail (F-21).

Extra sweep for robustness: 14 single-body parts, body scope, 5 layers, first 0.2 mm, growth 1.2 (defaults), orders 1
and 2 (28 meshes):

| Outcome | Parts | Notes |
| --- | --- | --- |
| All layers, clean | A02, A04, A05, A06, F02 | Prism count is an exact multiple of 5 on every part that extruded (full layer count wherever layers exist). Verdict still FAIL from orphan nodes (C-4) |
| All layers, **pyramids dropped from the deck** | A01 | 40 PYR5 (order 1) / 100 PYR13 (order 2) at the cube's edges; the worker warns "Element types not supported by CalculiX were left out of the .inp" (`mesh_worker.py:624`) and writes a deck with holes: **C-3 (new, P0)** |
| Layers with 4 inverted elements | D01 | verdict FAIL (correctly) |
| PLC error, no mesh | B02, B03, B05 (both orders) | "A segment and a facet intersect"; extends F-21: **C-5 (new, P1)** |
| Layers skipped by the 8 % thickness guard | B01, B04, E01, F04 | `MAX_LAYER_FRACTION = 0.08` (`mesh_worker.py:44`): 5 layers total 1.49 mm > 8 % of the smallest extent (1–10 mm); warned, graded refinement used instead |

So 5 of 14 bodies get clean layers, 1 gets a corrupt deck, 1 inverted elements, 3 fail outright and 4 are skipped.
Ansys Meshing would compress or stair-step the layers locally (layer compression, collision avoidance) instead of
failing or skipping the body, and would not emit pyramids it cannot export. For structural FEA inflation is rarely
needed, so this blocks production only when used, but C-3 is a corrupt deck and must fail the job (S: fail when
`skipped_types` is non-empty, or split pyramids into tets; L: collision-aware layer growth).
Acceptance: `run.sh mesh_controls --grep inflation/A06` (existing) plus an A01 body-prism row (new test to add in Wave 4).

## 8. Proximity capture — C

| Case | Cells across (gap / median wall edge) | Cost | Source |
| --- | --- | --- | --- |
| A04 5 mm wall, off → on | 0.77 → **3.0** (target 3) | 4.9 k → 140 k elements | `mesh_controls/proximity/A04/*` |
| B01 1 mm plate, on (default floor 0.537) | **1.87** thickness, **1.07** across the 0.6 mm slot | 253 k elements, 13–24 s | `mesh_controls/proximity/B01/on/*` (F-22) |
| B01, on, floor off | ≈ 3.3 (median min-edge 0.31 mm; 8 cells crossed on the thickness ray) | **1.19 M C3D10, 54 s** (lane budget 30 s: timeout) | extra run |
| B02 1.5 mm shelled box, on | ≈ 3 (median min-edge 0.50 mm; 9 crossed) | **833 k C3D10, 38.5 s** (lane: timeout) | extra run |

The algorithm reaches the target when nothing caps it, but the default size floor caps it on any wall under ~1.6 mm
(F-22), and on parts that are thin everywhere it refines the whole body (B01 max edge 0.81 mm everywhere). Ansys
behaves the same way on a wholly thin part; an analyst would mesh B01/B02 with shells or a thin sweep. The floor
interaction is the defect: the proximity size should override the size floor locally (the floor's purpose is to ignore
tiny features, not thin walls). Effort S–M. Acceptance: `run.sh mesh_controls --grep proximity/B01`.

## 9. Size floor — C

From `mesh_controls/size_floor/*` (both modes agree within 2 %):

| Part | Floor off | Floor on (default) |
| --- | --- | --- |
| B03 tiny fillet/chamfer | 103 k elements; near-feature edge median 0.22 mm; 33 k elements with an edge under the floor | 57 k (−45 %); median 0.47–0.53 mm; ~2.0 k under the floor |
| B04 pinhole + sliver | 19.4 k; near-feature median 0.27 mm; 5.3 k under | 15.0 k (−23 %); median 0.51 mm; ~0.85 k under |

It does what it promises (coarser mesh near features), but it is a size clamp, not defeaturing: the CAD edges shorter
than the floor are still meshed (global min edge stays 0.05 mm on B03 and 0.02 mm on B04), which is exactly where the
1.15° / 0.46° slivers and the 61 / 148 edge ratios come from. Side effects: it silently caps proximity (F-22) and the
"raise defeature threshold" retry turns a meshable B04 into a failure (F-28). Ansys' defeaturing size removes those
edges from the mesh; HyperMesh would suppress them. Grade C.

## 10. Defeaturing and virtual topology — F

* No geometric feature removal exists; small features are detected and reported (import lane passes) but never removed.
* Virtual topology, the only topology-cleanup control: 90° face pair crashes the server worker (exit −11) and times out
  the PWA (F-18); tangent pair hangs in the high-order optimiser at order 2 (F-19); at order 1 it has no effect: the
  internal edge is still meshed with 5 segments, exactly as without the compound (`mesh_controls/virtual_topology/B05/*`,
  6/6 rows fail or time out). F-42 (all E-pair v2 meshes time out with their canonical settings, which include virtual
  topology) is likely the same cause; lane 3A bisects it.

Ansys virtual topology and defeaturing, and HyperMesh geometry cleanup, are core daily tools for exactly B03/B04/B05.
Grade F because the one control that exists crashes or does nothing.

## 11. Contact and `*TIE` — D

| Case | Result | Source |
| --- | --- | --- |
| Shared topology (conformal, one group) C01, C04 | Faces shared, 0 ties, deck correct | `quality_export/C04/*/no_groups/groups.share_topology` |
| Housing sample, lid in its own group | 1 tie, 2,200 mm², ccx reaction −500 N exact, tie continuity within 5 % | `quality_export/housing/*/groups/*` |
| **C04, blocks in their own group on a larger base face** | **0 tied interfaces, no `*TIE`; ccx max displacement 7e11 mm (singular, blocks float)** | `quality_export/C04/*/groups/*` (F-13, both modes) |
| Any tied assembly | gate verdict FAIL from tie-surface nodes counted as duplicates | F-1 |
| `conformal_assembly=false` | still shares the contact face; interface area 0 | F-14 |
| Edge-only contact (F02) | no interface reported | F-10 |

The tie path works only when the two contact faces are congruent. A small body sitting on a larger face (the most
common bolted/bonded layout) produces an unconnected model with no error. Ansys auto-contact detects and bonds such
partial-overlap pairs by default. Blocks production for any multi-group assembly until F-13 is fixed
(`worker/groups.py:_common_area`, root cause in lane 3A). The ccx tie oracle (`ccx_check.py` reaction balance and
continuity) is ready to serve as the acceptance test: `run.sh quality_export --grep 'quality_export/tie_solver/C04'`.

## 12. Control remap — B

* Mapping reports: 24/24 rows (E01–E04 × re-heal / replace / rescale × 2 modes) list exactly the kept, remapped and
  unmatched controls in the manifest, including the deliberately unmatchable ones (E01 moved hole, E04 four filleted
  references) and the operation remap (split pieces 2). Server and PWA reports are identical (`pwa_parity/remap-parity/*`, 4/4).
* Downstream: meshing v2 with the canonical settings times out in both modes (F-42, 8 rows). Meshing v2 without virtual
  topology works (`mesh_controls/persistence/*/mesh_after_replace`, 8/8).
* **C-8 (new, unconfirmed)**: on E02 the report says sizing "B top" was remapped 8 → 14 (and the oracle confirms face 14
  is the right face on v2), yet the mesh job after the replace warns "Sizing 'B top' refers to entities that no longer
  exist" and "no valid faces" (`mesh_controls/persistence/E02/mesh_after_replace/*`, both modes). Either the remapped
  tag is not the tag the mesh worker sees (operations re-applied in a different order, or body filtering removing the
  face first: `mesh_worker.py:426-462`), or the warning is stale. Not reproduced in this lane; handed to 3A.
  If confirmed it is P1 (a control the report calls kept is silently not applied).

Ansys geometry update keeps scoping by persistent IDs and does not explain losses; mesh0's explicit kept / remapped /
lost report is better than that baseline, hence B despite F-42.

## 13. Performance and scale — C

| Metric | Server | PWA |
| --- | --- | --- |
| End-to-end C3D10 rate, F03 (~0.8 M elements) | 20.6–23.8 k elements/s (`pwa_parity/perf/F03/*/server`) | 11.0–12.1 k elements/s |
| gmsh-only rate, same meshes | 44–53 k elements/s (17–18 s for 0.8 M) | 23–27 k elements/s (30–34 s) |
| Extra run, server, 4 threads | F03 794 k in 14.0 s gmsh, 27.6 s job; small parts 40–97 k C3D10/s, 190–360 k C3D4/s, 120–175 k hex/s | – |
| Largest mesh within budget | **1.97 M** elements, 86 s, RSS 3.1 GB | **895 k**, 75 s, RSS 1.9 GB |
| Failure mode past the envelope | 120 s budget at ~2.9 M target (x0.1 rung), RSS 3.0 GB | x0.15 rung (~1.5 M+) fails post-processing: one IndexedDB value > 127 MiB (F-41) |
| Heap | – | JS heap peak 14–30 MB at every rung; WASM memory is outside the JS heap, so RSS (1.6–3.3 GB) is the real footprint |
| Crashes | none | E02 v1 crashes the renderer (F-30, 4/4) |
| Mode ratio | – | PWA/server mesh time median 2.4× (0.7–3.5×, 30 parts); PWA is single-threaded (lane 3B) |

Sizing responsiveness: on F03 the fineness slider changes the count only ×1.03 between 0.2 and 0.8 and the size factor
0.7 → 0.25 only ×1.11 (805 k → 894 k): curvature sizing on the holes (36° normal angle) sets the size, so "coarse" is
not coarse (F-32). Ansys behaves similarly when curvature size dominates, but its global "resolution" also relaxes the
curvature angle; mesh0's does not.

For the server this is adequate for components up to ~2 M quadratic tets (≈ 8 M DOF) on a 4-core, 16 GB machine.
Ansys and HyperMesh routinely mesh 10 M+ elements, but that is headroom (P3), not a blocker. The PWA's ~0.9 M ceiling
and the E02 crash keep the PWA grade lower than the server's.

## 14. Server vs PWA parity — B−

* Topology (bodies, faces, edges, vertices, volumes, areas, interfaces, gaps, units) is exact on every CAD input
  (`pwa_parity/parity/*`, 32 cases incl. BREP and IGES).
* Element counts: median 0.43 % apart, max 2.4 % (28 CAD cases); deck element types, sets, surfaces and ties identical.
* Quality distributions match within mesh noise (spot check in area 1–3; hex metric equally broken in both, C-1).
* Divergences: verdict flips on 7 borderline parts (F-37: thresholds plus single-threaded PWA meshes, lane 3B G9); STL
  topology and meshes differ (F-17, F-38, F-39, F-40, gmsh version, lane 3B G8); PWA-only crash (F-30), storage limit
  (F-41) and unreadable `.msh` (F-24).

For CAD inputs the two modes produce interchangeable decks; for STL they do not.

---

## New findings from this lane (provisional ids; the coordinator assigns F-numbers)

| Id | Finding | Evidence | Both modes? | Provisional severity (§7) | Fix direction | Effort |
| --- | --- | --- | --- | --- | --- | --- |
| C-1 | Hex Jacobian metric is a constant 0.2327 (gmsh `minSJ` on subdivision hexes), so hex Jacobian gates never fire | 25 server hex meshes + PWA A05/B03/C02; own corner-SJ min 0.0001–0.14 | yes (`quality.py:137`, `quality.ts:142`) | P1 (wrong verdict) | corner scaled Jacobian from the 8 corner triple products | S |
| C-2 | C3D8I on subdivision hexes is 8–11 % too flexible and does not converge (tube 1.104 → 1.112 with 4.4× elements); cause is element distortion, not F-2 | ccx A04 tube, A06 bar | yes (shared deck) | **P0** while C3D8I is the default (refines F-3) | default linear hexes to C3D8 / refuse, then real hex methods | S (default) / L (sweep) |
| C-3 | Body prism layers create pyramids that are dropped from the `.inp`: deck with holes, warning only | A01: 40 PYR5 / 100 PYR13 | yes (`elements.py:23-25`, `elements.ts:21-23`, `mesh_worker.py:624`) | **P0** (corrupt deck) | fail the job when element types are skipped, or split pyramids | S |
| C-4 | Every body prism mesh gets verdict FAIL from 1–35 orphan nodes coincident with used nodes | A01, A02, A04, A05, A06, D01, F02 | yes (`quality.py:267-282`) | P1 (wrong verdict), same family as F-1 | remove orphan nodes after extrusion; exclude them from `duplicate_nodes` | S |
| C-5 | Body prism layers fail with a PLC error on B02, B03, B05 and invert 4 elements on D01 | inflation sweep | server (PWA not swept) | P1 (extends F-21) | collision-aware layer growth / per-face layer reduction | L |
| C-6 | Near-degenerate elements pass with WARN: hex SICN 4.7e-5 (C02), surface triangle aspect 5.3e6 (D04) | default sweep + PWA spot check | yes (`quality.py:248`, `quality.ts:290`) | P1 (wrong verdict) | FAIL below a small positive SICN / Jacobian | S |
| C-7 | Edge-ratio gate flags every prism layer element | A02 13,501 / 16,810 | yes | P3 | exempt layer elements or use a layer-aware limit | S |
| C-8 | E02: remap reports "B top" remapped, mesh job says its faces no longer exist | lane 2B rows | yes | P1 candidate, **unconfirmed** | trace tags between remap and `mesh_worker._run` (3A) | M |

## Severity re-check of existing findings in this lane's scope (§7)

| Finding | Provisional | This lane | Why |
| --- | --- | --- | --- |
| F-2 | P1 | P1 | geometry outside tolerance; C3D20R error stays under 1 % on the tube |
| F-3 | P1 | **P0** (with C-2) | silent 8–11 % stiffness error on the default linear hex, not fixed by refinement |
| F-13 | P0 | P0 | confirmed by ccx (singular, blocks float) |
| F-22 | P1 | P1 | target reachable with the floor off, so it is the floor interaction |
| F-25 | P2 | P2 | linear only; default quadratic is exact |
| F-32 | P2 (triage) | P2 | real but explained by curvature sizing; UX expectation |

## Appendix: extra runs (scratch, not committed)

Environment: this container, 4 cores, 16 GB, gmsh 4.15.2 (server), gmsh-wasm 5.0 (PWA), ccx 2.21; code at `03b08b9`.

1. **Default sweep** (76 meshes, server): for every corpus STEP except A03/F01/F05, create a project, upload, read the
   default settings, patch `global_settings` (`tet2` = defaults; `tet1` = `element_order: 1`; `hex1` =
   `element_type: hexahedral, element_order: 1`), mesh, read `MeshSummary.quality` / `gates`, export `.msh`.
2. **Boundary-node CAD deviation**: nodes of the exported `.msh` skin (2D elements), up to 4,000 sampled with seed 0;
   distance to the closest face of the source STEP via `gmsh.model.getClosestPoint` over all faces.
3. **Corner scaled Jacobian of hexes** (the check behind C-1):

   ```python
   NB = {0: (1, 3, 4), 1: (2, 0, 5), 2: (3, 1, 6), 3: (0, 2, 7), 4: (7, 5, 0), 5: (4, 6, 1), 6: (5, 7, 2), 7: (6, 4, 3)}
   for c, (a, b, d) in NB.items():   # C: (n_hex, 8, 3) corner coordinates in gmsh order
       u, v, w = C[:, a] - C[:, c], C[:, b] - C[:, c], C[:, d] - C[:, c]
       sj[:, c] = np.einsum('ij,ij->i', np.cross(u, v), w) / (norm(u) * norm(v) * norm(w))
   # compare sj.min(axis=1) with gmsh.model.mesh.getElementQualities(tags, 'minSJ')  -> constant 0.232727...
   ```

4. **Inflation sweep**: 14 single-body parts × orders 1/2, `inflation_controls = [{scope: body, entities: [{dim: 3,
   tag: 1}], first_layer_thickness: 0.2, growth_rate: 1.2, num_layers: 5, method: prism_layers}]`.
5. **Proximity**: B01 `capture_proximity` with `size_floor_from_defeature: false`; B02 `capture_proximity`; 300 s
   budget; cells measured with `oracles/mesh_metrics.py` on the manifest's `mesh_expect.proximity_rays`.
6. **Tube cantilever**: A04 decks (`tet2`, `tet1`, `hex1`, `hex2`, `tet2`/`hex1` at fineness 0.9) through
   `ccx_check.run` with `fixed` = plane z = 0, load = 1,000 N along −y on plane z = 200; reference
   PL³/3EI + PL/(kGA), I = π(25⁴ − 20⁴)/4, Cowper's k for a hollow circle (k = 0.541), E 210 GPa, ν 0.3 → 0.07658 mm.
7. **PWA spot check**: lane 1C `pwaDriver`, A05 / B03 / C02 as `tet2` and `hex1`, reading `MeshSummary.quality`.
