# Wave D implementation plan: mid-surface shells, shell decks, fasteners and connections

Status: **approved by Shubham on 2026-12-09 06:43 UTC** ("Approve as recommended": decisions D1 to D5 as recommended,
corpus tier J and the frontal-quad default shell mesher with them; plan-first gate of the commercial-parity program, 3/4/6/5 to
7/8/8/8; the scorecard stands at 5.5 / 5.5 / 7.5 / 7 after Wave C). Decisions D1 to D5 are in section 8.
Baseline `main` = `a0b9daf` (Wave C closed at 17 of 19 gate rows, PRs 88 to 96). This PR changes documents only.

Scope stays server-first: `services/mesher/`, `tests/`, and `apps/web/` outside the frozen folders.
`apps/web/src/engine/` and `apps/web/src/local/` stay frozen at `a2251b8`; no WASM work, no `pwa_parity`.

Carried into Wave D as **gates**, as decided on 2026-12-09 ("Approve, carry misses forward"):

| carried item | finding | what the gate asks |
|---|---|---|
| Pilot, solvable models | C8-5 | at least 90 % of the 62 models import, mesh, export a valid deck that CalculiX solves (87.1 % with the wrap accepted, 75.8 % with default settings today); the reading with the new steps of this wave is decision D3 |
| "Never worse" | C8-10 | the row goes in reworded; the wording is decision D4 |

Still open from `WAVE_C_RESULTS.md` section 9 and carried here as decision D5: the solver rule of the pilot's quick
check (point 3) and the job time limit on large assemblies (point 4). The review card settled points 1 and 2 only.

Read before writing this: the mission text, `CAPABILITY_REVIEW.md`, `WAVE_A_PLAN.md` to `WAVE_C_PLAN.md`,
`WAVE_C_RESULTS.md` (findings C8-1 to C8-11), and the code under `services/mesher/mesh0_mesher/`.

## 1. What Wave D must deliver

| # | Deliverable (mission text, shortened) | Hard gate |
|---|---|---|
| 1 | Mid-surface extractor in the OCP kernel: opposite parallel or concentric face pairs within a thickness threshold, mid-surfaces by offset or analytical midpoint, extended and trimmed at T and L junctions into one stitched shell, thickness stored per face | **a sheet-metal enclosure, a ribbed bracket and a cylindrical shell of the corpus give connected mid-surfaces with no user step** |
| 2 | Quad-dominant shell mesher (Algorithm 11, feature edges kept) and a valid CalculiX deck: S8R / S4R, `*SHELL SECTION` with per-region or variable thickness, automatic shell-to-solid `*TIE` / `*COUPLING` | **those three parts solve in CalculiX within 2 % of the solid reference in displacement and stress** (reading in decision D1) |
| 3 | Fastener and connection manager: bolts, nuts and washers recognised from geometry; one click turns a bolt into a beam shank with `*COUPLING` and `*PRE-TENSION SECTION`; detected interfaces become `*CONTACT PAIR` or `*TIE` | **a bolted flange assembly: bolts found automatically, a beam + coupling + preload deck written, and it runs cleanly in CalculiX** (reading in decision D2) |
| carried | the two rows above | as stated above |
| all | | zero regression on the corpus and the server tests; CalculiX oracle and the new Wave D tests pass before each merge |

## 2. How the numbers were taken

* Cloud container, 4 vCPU, 15 GB, Python 3.13, gmsh 4.15.2 (OCCT 7.8.1), cadquery-ocp-novtk 8.0.1.1, mmgpy 0.18.0,
  ccx 2.21, `main` = `a0b9daf`. Nothing in the repository was changed. No new dependency is needed for this wave.
* Seven throwaway spikes (`d1` to `d7`), kept with their raw results in the project files (`wave-d/spikes/`, README
  inside). They are evidence for this plan, not product code. They call OCP, gmsh and ccx directly; the product's
  job manager was not used, and no spike result was written back into the product.
* Three gate candidates were built for the spikes as STEP solids: **J01** enclosure (open box 120 x 80 x 40, wall
  1.5), **J02** ribbed bracket (base 100 x 60 x 3, upright 60 x 80 x 3, one triangular rib 3 thick), **J03**
  cylindrical shell (radius 50, wall 2, length 200).
* Solver comparisons: steel, one end clamped, gravity as the load, linear static. Displacements and nodal stresses
  are read from the `.frd`, shells written with `OUTPUT=3D` so that their surface nodes can be compared with the
  solid's surface nodes. Gravity was the quickest load to write; the gate uses face loads (decision D1).
* Pilot files at their pinned sha256 (`fetch_pilot_corpus.py`, 62 models).

## 3. Findings

### 3.1 Where shells and connections stand today

* `surface_tri` and `surface_quad` mesh the **skin** of a solid and write S3 / S6 / S4 / S8 elements with no
  thickness and no `*SHELL SECTION`. There is no mid-surface, no thickness report, no shell method per body.
* `inp_writer.py` writes nodes, elements, sets, element surfaces, `*TIE` and `*EQUATION`. It has no sections, beams,
  couplings, pre-tension or contact pairs. The deck ends with "Material, steps and boundary conditions are appended
  by the solver setup"; the pilot's quick check adds a material and a gravity step itself.
* Interfaces between bodies are detected (`Interface`: contact or overlap, with faces and area) and become shared
  faces or `*TIE` between body groups. Nothing recognises a fastener; the STEPCAF reader already gives product names.
* A thin-wall list exists only inside the wrap (`repair/wrap.py`, to warn before wrapping).
* The eight pilot models that are not through (C8-5) are three bolted assemblies, three sheet-metal ducts and two
  "castings". The two castings (`fc_kfl08`, `fc_kp08`) are **bearing units of 35 bodies each**: housing, rings, 7 balls
  (one spherical face each), two cage halves in 14 pieces, 7 rivets. They are assemblies with point contacts, not
  single cast parts (spike d1).

### 3.2 Wall pairs can be found by rays, quickly and on real parts (spike d1)

For every face, points on the exact surface are sent inwards along the normal; the first hit gives the opposite face
and the wall thickness, and a hit counts when the two normals are opposite within 20 degrees.

| model | bodies | what the pairing reports | time after reading the file |
|---|---|---|---|
| the 8 pilot ducts (FreeCAD library) | 25 | **15 sheet bodies with one wall of 2.0 or 3.0 mm** (0.12 to 0.6 % of the body's diagonal, thickness spread 0.0 %, 87 to 100 % of the area paired) and 10 thick frames and flange rings (25.4 mm and more) | 0.1 to 1.8 s per file |
| corpus B01 plate, B02 shelled box | 1 each | 1.000 mm and 1.500 mm, 97 % and 99 % paired | under 0.1 s |
| corpus A04 tube, H05 ribbed plate, H03 L-bracket | 1 each | 5.0 mm (98 %), 5.0 mm (86 %), 8.0 mm (81 %): walls of 2 to 7 % of the diagonal, thick for a shell | under 0.1 s |
| corpus A06 bar | 1 | 20 mm on a 20 x 20 section: not a wall (volume is 0.48 of area x wall / 2) | under 0.1 s |

* Every duct is **a sheet body welded to thick frames**: a shell model of a duct needs shell-to-solid coupling, or
  the frames as thicker shells.
* Two rules the spike needed: the ray must start on the exact surface, not on the display triangle (on the inside
  of a tube the triangle lies in the void: 54 % paired before, 98 % after), and a pair is a wall only when the
  distance is small against its own faces (otherwise the two ends of a tube pair up over 200 mm).

### 3.3 A mid-surface from pairs, junction strips and one boolean (spike d2)

Method: the smaller face of each pair is offset by half the wall. Where an edge of that face lies on a face of
another pair (a concave L or T junction), the mid edge is moved along that neighbour's inward normal by half the
neighbour's wall, which lands it exactly on the neighbour's mid-surface; a small patch closes each corner where two
such strips meet. One general fuse joins and imprints everything, then coplanar pieces are merged.

| part | pairs, wall | strips and patches | result | area x wall against the solid's volume | time |
|---|---|---|---|---|---|
| J01 enclosure | 5, 1.5 mm | 16 and 12 | **one connected shell**, 13 faces, the only free edges are the open rim | 0.99991 | 0.1 s |
| J02 ribbed bracket | 3, 3.0 mm | 10 and 5 | **one connected shell**, 9 faces, the rib joined to base and upright along edges shared by three faces | 1.0128 (the junction volumes are counted twice) | 0.06 s |
| J03 cylindrical shell | 1, 2.0 mm | none | one face at radius 50 | 1.000000 | 0.04 s |
| 15 sheet bodies of the pilot ducts | | | **9 complete** (bodies with one face pair, area x wall = volume to 1e-4); 2 with every strip built but **crossing strips where walls meet at an angle** (rectangular reducer, chamfered bend); **4 not joined**, because 3 to 12 strips next to a curved neighbour were skipped | 0.9955 to 1.0019 where one thickness | under 1 s each |

* The three gate parts come out automatically. All their junctions are planar and at 90 degrees, which is the only
  case the spike's strip rule is exact for.
* Real ducts need the general rule: the mid face is extended **in its own surface** until it meets the neighbour's
  mid-surface. That is not spiked. It is PR-D2.
* A mid-surface model is heavier than the solid at T junctions (1.3 % on the bracket). The product must report this
  mass delta on every shell body, as the mission asks for every simplification.

### 3.4 Shell decks against solid references (spikes d3, d3b, d3c)

S8R elements on the extracted mid-surfaces, `*SHELL SECTION` with the wall found by the pairing.

| part | reference | shell mesh | deflection: max, two probe points | stress at two gauge points |
|---|---|---|---|---|
| J03 tube | C3D20R structured, 20,480 elements (113,664 nodes) | 18,932 S8R (Algorithm 11) | +0.10 %, +0.09 %, +0.09 % | -0.75 %, -0.17 % |
| | | 5,139 S8R + 4 S6 (frontal quads, Blossom) | +0.03 %, +0.03 %, +0.03 % | +0.02 %, -0.78 % |
| | | 4,938 S8R (Algorithm 11, coarser) | +0.05 %, +0.05 %, +0.05 % | -1.39 %, -0.32 % |
| J01 enclosure | C3D10, 226,117 nodes | 4,323 S8R + 8 S6 (frontal quads, Blossom) | +0.67 %, +0.98 %, **-2.09 %** | **+2.37 %**, +0.85 % |
| | | 28,415 S8R (Algorithm 11) | +1.27 %, +1.00 %, **-2.07 %** | +1.62 %, **-2.24 %** |
| J02 ribbed bracket | C3D10, 160,405 nodes | 2,197 S8R + 30 S6 (frontal quads, Blossom) | +1.82 %, +1.82 %, +1.81 % | +1.17 %, **+2.50 %** (a point at 2 % of the peak stress) |
| | | 12,430 S8R (Algorithm 11) | **+2.16 %**, **+2.16 %**, **+2.16 %** | +1.84 %, **+5.14 %** (the same low-stress point) |

Reading:

* **The tube is inside 2 % with margin. The enclosure and the bracket sit on the line**, with single points outside
  it. Two causes are known. The bracket's shell model is 1.28 % heavier than the solid and the load was gravity, so
  about 1.3 points of its +1.8 to +2.2 % are load, not stiffness (with the mass matched it is about +0.5 to +0.9 %,
  by scaling, not by a run). The enclosure's -2.1 % is at the free corner of the rim, the same on all four shell
  meshes, so it belongs to the model there and not to the mesh. So the gate is **not shown** as the mission words
  it; decision D1 says how it should be read and loaded.
* **A C3D10 mesh is not automatically a reference for a thin wall.** On the tube, the C3D10 mesh with 55,856 nodes
  agrees with the hex reference to 0.1 %, and the finer one with 142,591 nodes is 4.4 % and 2.9 % off at the two
  probes and 5.4 % in stress, with one tetrahedron across the 2 mm wall. The two hex densities agree within 0.5 % in
  maximum deflection and 0.15 % in the two stresses (one probe of the coarser hex mesh is 6.8 % off; not traced).
  The reference has to be shown converged before a 2 % row means anything. The enclosure and bracket references
  moved by 0.35 % and 0.16 % between their last two sizes.
* **Algorithm 11 is the wrong default for shells.** On one thread with the size map off it still made 5 to 9 times
  the elements asked for and took 10 to 55 s on the enclosure, against 0.1 to 0.3 s for frontal quads with Blossom,
  which leave a few triangles (8 to 30 S6). Full-quad recombination fails on short strips and on periodic faces.
  The results are equally close either way. Wave B's source ladder (`worker/quad_source.py`) already holds these
  rules for sweep sources.
* A shell deck of the enclosure solves in 1 to 5 s where its C3D10 reference takes 56 s and 226,117 nodes.

### 3.5 Duct bodies as shells, and shell to solid (spikes d6, d7)

* The duct sheet bodies whose mid-surface is complete give S8R decks that CalculiX solves in 0.1 to 7 s (2,937 S8R on
  the round bend, 4,188 on the rectangular reducer). No solid reference exists for them: a 2 mm wall on a body 0.5 to
  1.7 m across is exactly where the tetrahedral path stops today. The bodies that did not join in 3.3 move as loose
  pieces, as expected.
* A 25.4 mm flange ring offered to the shell path gave "nonpositive jacobian" in CalculiX, which expands shells into
  solids: a wall is a shell only when it is thin against its own curve radius too.
* **Shell edge tied to a solid face** (`*TIE`, the shell's edge faces S3 to S6 as slave): a 100 x 40 x 3 strip, 30 %
  solid and 70 % shell, deflects **+1.16 %** against the all-solid strip (all-shell: -0.20 %). The mechanism the
  mission names works in ccx 2.21.

### 3.6 Fasteners: names are good evidence, shape alone is not (spike d5)

A first shape rule (a shank and a wider head on one axis is a bolt; a short ring is a washer or a nut), judged once
per distinct shape, against the product names the files carry:

| assembly | bodies (distinct shapes) | named as fastener in the file | shape rule hits | named ones found by shape | shape hits that are not fasteners | named ones missed |
|---|---|---|---|---|---|---|
| corpus G01 | 19 (4) | 12 bolts | 12 | **12 of 12** | 0 | 0 |
| `so101_assembly` | 266 (78) | 75 (screws, 2 nuts) | 86 | 73 of 75 | 13 (motor parts, a servo horn, a socket) | 2 nuts |
| `odri_biped_6dof` | 355 (58) | 167 (cap screws, flat heads, washers, lock nuts) | 233 | 145 of 167 | **88** (42 bearings, shafts, pulleys, belts, a code wheel) | 22 (20 washers, 2 lock nuts) |
| `krc_actuator` | 1,607 (278) | 11 inserts, and about 20 screws named only by size ("M3_17_21mm") | 200 | the screws | **about 157** copper vias and pads of the circuit boards, and one chip | 11 inserts |

* The files name their fasteners well where they come from a standard-part library, and not at all on a circuit
  board. A shape rule alone would idealise bearings, shafts and copper vias.
* What separates a bolt from a shaft is **context**: the shank passes through coaxial holes of at least two other
  bodies (or one body and a nut), and the head or a washer bears on a face. That test is not spiked. It is PR-D5,
  and it is why an idealisation is offered as a list to confirm, never applied silently.

### 3.7 The bolt as a beam in CalculiX 2.21 (spike d4)

Two 40 x 40 x 8 plates with a 9 mm hole (C3D10), one B31 beam between two reference nodes, each node coupled to its
bearing ring, 10 kN of preload on the beam by `*PRE-TENSION SECTION, ELEMENT=`.

| variant | result |
|---|---|
| `*COUPLING` + `*KINEMATIC` (dofs 1 to 3), plates tied | **runs**, linear and with `NLGEOM`: reaction at the pre-tension node 10,000.00 N, the interface under the head in compression (-43.5 MPa mean), the two bearing rings 0.0039 mm closer |
| the same with `*KINEMATIC` dofs 1 to 6 | refused: `*KINEMATIC` takes dofs 1 to 3 only |
| `*DISTRIBUTING` instead of `*KINEMATIC` | finishes with zero force and zero displacement: no load passes |
| B32 instead of B31 | refused: "ERROR reading PRE-TENSION SECTION" |
| plates in **contact** (`*CONTACT PAIR`, surface to surface, linear overclosure), with and without friction, with the upper plate also held in its plane, with the beam ends also held | **"matrix found to be singular" in the second iteration, in all five settings** |
| the same with a prescribed shortening instead of a force | 65 iterations in 300 s, not finished |

So the formula the mission names (beam shank, coupling, pre-tension section) works in this solver **with tied
flanges**. With a contact pair between the flanges, which is what a bolted joint is, it does not converge as tried,
and the cause is not traced. This is the main open risk of the wave (R1) and decision D2.

### 3.8 What is proven and what is not

| gate or capability | evidence | status |
|---|---|---|
| wall pairs on real sheet metal | 15 sheet bodies of 8 ducts, wall exact, under 2 s per file | **shown in a spike** |
| connected mid-surface of the three gate parts, no user step | J01, J02, J03 | **shown in a spike** (planar junctions at 90 degrees) |
| mid-surface with oblique or curved junctions | 6 of 15 duct bodies not joined or with crossing strips | **not shown** |
| variable thickness, tapered walls, more than one wall per body | not spiked | **not shown** |
| S8R deck with `*SHELL SECTION` that CalculiX solves | 3 gate parts, 7 duct bodies | **shown in a spike** |
| within 2 % of the solid reference | tube: yes with margin. Enclosure and bracket: 0.1 to 2.2 % in deflection, single stress points to 2.5 % (5.1 % at a low-stress point), under gravity and with the bracket 1.3 % heavier | **not shown as worded**; in reach under decision D1 |
| a solid reference worth comparing with | a C3D10 mesh of the tube was 4.4 % off | **shown that it must be proven converged** |
| shell-to-solid `*TIE` | +1.16 % on a strip | **shown in a spike**; not on a duct with its frames |
| named selections, sizing controls and quality gates on a mid-surface | not spiked | **not shown** |
| fasteners recognised | names: 12 of 12, 75, 167 found in three files; shape rule: 88 false hits in one assembly, 157 in another | **shown that names and context are needed**; the context test is not spiked |
| beam + coupling + preload deck | runs with tied plates, preload reaction exact | **shown with tied flanges** |
| the same with contact between the flanges | singular matrix in five settings | **not shown** |
| `*CONTACT PAIR` written from a detected interface | not spiked (the product writes `*TIE` today) | **not shown** |
| pilot at 90 % solvable | 54 of 62 today; 56 needed. The eight left are 3 ducts, 3 assemblies, 2 bearing units; none of them was brought through in a spike | **not shown** |

### 3.9 Repository facts that shape the design

* Everything after meshing reads the gmsh model, and Waves A to C already write meshes onto model entities that gmsh
  did not generate. A mid-surface is a new **geometry**: it is handed to gmsh like a defeatured shape (BREP
  hand-over, `geometry_kernel/handoff.py`) and meshed there, so sizing controls, curvature and the quad rules keep
  working. Each mid face keeps the two solid faces it came from, so selections and controls on the solid resolve.
* Wave B has the pattern for "a method per body, with a reason when refused" (`hex_methods`, `sweep_report`), and
  Wave C for "an offer on a card, never a silent step" (the wrap). Shells and fasteners follow both.
* The kernel analyses run once per prototype in an instanced import and under a time budget (`sweep` analysis:
  "not_analysed" beyond it). Wall and fastener analysis do the same.
* The deck has no material today. A beam needs a section and a section needs a material, and a contact pair needs a
  surface interaction. Wave E owns materials and steps; Wave D writes only what a connection cannot exist without,
  under names that say so (decision D2).
* Server tests today: 865 pytest tests in 748 s on 4 vCPU against a 20 minute CI limit (62 %); Wave A, B and C files
  take 114, about 111 and 101 s.

## 4. Architecture

```
services/mesher/mesh0_mesher/geometry_kernel/        KERNEL_API 4
  thinwall.py      wall pairs by rays on the exact surface; exact distance for plane / cylinder / cone / sphere pairs;
                   per body: class (sheet, mixed, solid), walls with thickness and spread, paired share, reasons
  midsurface.py    mid face per pair (offset of the pairs' overlap); junctions: extension in the face's own surface
                   to the neighbour's mid-surface, trim, corner patches; one general fuse; stitched-shell check;
                   thickness per mid face (and per vertex where a wall tapers); origin faces; mass and area delta
  fasteners.py     candidates by shape and by name; context test (coaxial holes of other bodies, bearing faces,
                   threaded end or nut); groups: bolt + washers + nut + clamped bodies, with axis, shank radius,
                   grip length and bearing rings
  recipe.py        step kinds `midsurface` and `connections`, with their outcome
services/mesher/mesh0_mesher/worker/
  shell_mesh.py    meshes the mid-surface model: quad rules (mapped, frontal quads + Blossom, Algorithm 11 on request),
                   quadratic nodes on the mid-surface, consistent normals, quality gates for quads and triangles
  connections.py   turns accepted fastener groups and interface choices into deck entities: beam elements, reference
                   nodes, coupling surfaces, pre-tension nodes, contact pairs, ties; removes the fastener bodies
  inp_writer.py    `*SHELL SECTION` (per region, OFFSET, `*NODAL THICKNESS`), `*BEAM SECTION`, `*COUPLING` +
                   `*KINEMATIC`, `*PRE-TENSION SECTION`, `*SURFACE INTERACTION` + `*CONTACT PAIR`
  mesh_worker.py   method per body: solid (today), shell, or left out as an idealised fastener
tests/agentic/oracles/
  inp_validate.py  shell, beam, coupling, pre-tension and contact checks
  ccx_check.py     shell-against-solid specs (reference proven converged), bolt preload balance
```

Rules:

* **Nothing changes by default.** Shells, fastener idealisation and contact are offered and accepted per body, per
  group and per interface (API fields and one click in the UI). With none of them set, every deck is bit for bit the
  deck of `main`. Interfaces stay `*TIE` unless contact is chosen.
* **Offered with evidence, refused with a reason.** The import reports per body whether it is a sheet (walls,
  thickness, paired share) and proposes "Shell"; a body that is not a thin wall, or whose mid-surface does not come
  out as one stitched shell, is refused by name with the reason, and stays a solid. No partial shell is written.
* **Every simplification reports its delta** (mission rule): per shell body the mass delta (area x thickness against
  the solid's volume), the thickness table and any face that found no partner; per idealised fastener the bodies
  removed, their volume and mass, and the beam that replaces them. The deck header carries the same lines.
* **Three engines, one direction** (unchanged): the kernel makes the mid-surface and the fastener groups, gmsh
  meshes, the repair engine is not involved. A shell mesh is graded by the same quality code as surface meshes
  today; `worker/quality.py` is not changed.
* **Thickness is the measured one.** It comes from the pair's exact distance for analytic faces and from the rays
  otherwise; a wall whose thickness varies by more than 1 % gets nodal thickness, never an average.
* **A fastener is never idealised unasked.** Candidates are listed with their evidence (name, shape, context); the
  ones that pass the context test are pre-selected; one click accepts the list. The recipe records the accepted
  groups by geometric signature, so a changed CAD file replays them.
* **Connections are deck entities, not geometry.** Beam nodes, reference nodes and pre-tension nodes are numbered
  after the mesh nodes; coupling surfaces are element faces of the bearing rings found by the kernel.
* **Recipe.** `midsurface` (bodies, walls, outcome, deltas) and `connections` (groups, interface choices, preload) are
  recorded and replayed like `defeature`. Wave A to C recipes must still parse.
* **Determinism.** Rays use a fixed lattice, not random points; the general fuse is ordered by face index;
  `deterministic: true` stays repeatable end to end.

## 5. PR split

Order: **PR-D1, PR-D5 and PR-D7 in parallel** (merge order D1, D5, D7), then **PR-D2, PR-D3 and PR-D6 in parallel**
(merge order D3, D2, D6), then **PR-D4**, then **PR-D8**. One project thread per PR. PR-D5 and PR-D7 need nothing
from PR-D1. PR-D6 needs PR-D5 and starts with its posted spike. New corpus parts are appended last in `GEOMETRIES`.

### PR-D1: wall analysis and mid-surface foundation (size L)

* `thinwall.py`: pairs, exact thickness, body class, reasons; reported in the topology (`BodyInfo.thin_wall`, a
  summary in `GeometryTopology`), once per prototype, under a time budget.
* `midsurface.py` for **bodies with one wall thickness and planar junctions at 90 degrees**, plus bodies with one
  face pair of any surface type: offset, junction strips, corner patches, fuse, stitched-shell check, origin faces,
  deltas. Anything else is refused with a named reason (PR-D2 lifts those).
* Recipe step `midsurface`; `GlobalMeshSettings.body_methods` (schema only: "solid" or "shell" per body).
* New corpus tier **J**: **J01** sheet-metal enclosure (open box with a flange lip and two holes), **J02** ribbed
  bracket (L-bracket with two ribs and holes), **J03** cylindrical shell (tube with a welded end plate), each with
  closed-form mid-surface area, wall, and free-edge count in `truth.midsurface`.
* `tests/agentic/pilot/bench_wave_d.py` (sub-commands `mid`, `shell`, `conn`; through the job manager).
* Files: `geometry_kernel/{thinwall,midsurface}.py` (new), `geometry_kernel/{__init__,_ocp,recipe}.py`,
  `worker/geometry_worker.py`, `models.py`, `apps/web/src/lib/types.ts`, `tests/corpus/generate_corpus.py`, docs.
* Tests (`test_wd1_midsurface.py`):
  1. Pairs: B01 1.000, B02 1.500, J01, J02, J03 at their truth to 1e-9; A06 and A03 report "solid"; the two ends of
     A04 are not a pair.
  2. J01, J02, J03: one stitched shell; free edges equal the truth; every mid face names its two origin faces;
     area within 1e-6 of the truth; thickness per face exact.
  3. Mass delta: reported, and equal to the closed form (J02's junction overlap).
  4. Refusals by name: H03 (wall 6.5 % of the diagonal: "thick"), A05 torus ("no wall pair"), a body with an oblique
     junction ("junction not supported yet", until PR-D2).
  5. Deterministic: two runs give the same BREP hash; G01's 12 instances are analysed once.
  6. `midsurface` recipe step round-trips and replays on E04; every Wave A, B and C recipe fixture still parses.
  7. With no shell body chosen, the decks of A06, C04 and G01 are bit for bit the decks of `main`.

### PR-D2: general junctions and real sheet metal (size L)

* Junctions where walls meet at any angle and where the neighbour is curved: extension in the face's own surface to
  the neighbour's mid-surface, intersection, trim. Bodies with more than one wall thickness (a thickness per mid
  face). Tapered walls (thickness per vertex). Free-form walls where the offset exists.
* The "thin against its own curve" rule (section 3.5) and the reasons that go with it.
* Starts with a **time-boxed spike, posted before the build continues**: the four duct bodies that did not join and
  the two with crossing strips (section 3.3). If they cannot be joined, the thread stops and reports.
* New corpus parts **J04** (plate with a tapered wall and a step in thickness: nodal and per-region thickness, closed
  form) and **J05** (hopper: four walls meeting at 60 to 120 degrees and a round collar).
* Tests (`test_wd2_junctions.py`): J04 thickness field against the closed form; J05 one stitched shell with the
  mass delta of its closed form; an oblique T junction and a rib on a cylinder join; a wall thicker than a fifth of
  its curve radius is refused by name. Benchmark (not on the PR gate): the 15 sheet bodies of the pilot ducts.

### PR-D3: shell mesher and shell deck (size L)

* `shell_mesh.py`: the mid-surface model meshed in gmsh with the existing sizing controls; quad rules in the order
  mapped, frontal quads with Blossom, Algorithm 11 only when asked (one thread, size map off); quadratic nodes on
  the mid-surface; normals made consistent over each stitched shell.
* Deck: S8R by default for quadratic and S4 for linear (S4R on request), S6 / S3 for the triangles left;
  `*SHELL SECTION` per thickness region; `*NODAL THICKNESS` where a wall tapers; sets and surfaces for named
  selections through the origin faces (a face of the solid gives the shell face, a wall-edge face gives shell edges).
* `inp_validate`: every shell element in exactly one section, thickness positive, normals consistent, no shell
  thicker than its smallest curve radius. `ccx_check`: shell-against-solid specs with the reference rule of D1.
* UI: "Shell" per body in the mesh panel with the wall table and the mass delta, shown only when the import offers
  it; the viewer draws shell elements with their thickness.
* Tests (`test_wd3_shell_deck.py`):
  1. J01, J02, J03: deck passes `inp_validate`; at least 90 % quadrilaterals; no inverted element.
  2. **CalculiX oracle:** B01 as a shell cantilever within 1.5 % of beam theory; J03 against its structured C3D20R
     reference within 2 % (deflection and gauge stress).
  3. Named selections of J01 (a face, a wall edge, a hole rim) resolve on the shell deck.
  4. J04 (from PR-D2, when merged): nodal thickness in the deck equals the field; before that, a planted taper.
  5. Algorithm 11 on request is bounded in time and falls back with a reason.
  6. UI lane (server): J01 offered as shell, meshed, wall table and mass delta shown, screenshot.
* Benchmark rows (not on the PR gate): J01 and J02 against converged solid references, 5 normal + 1 deterministic.

### PR-D4: mixed models: shells with solids, shells in assemblies (size M to L)

* A model with shell bodies and solid bodies: shell edge to solid face (`*TIE`, edge faces as slave), shell face on
  solid face, shell edge to shell face between bodies; chosen from the detected interfaces, with the reason when an
  interface cannot be tied.
* Thin bodies are no longer offered the wrap; they are offered shells (finding C8-6).
* New corpus part **J06**: a thin plate welded to a thick boss and to a frame (shell to solid on an edge and on a
  face), with an all-solid reference.
* Tests (`test_wd4_mixed.py`): J06 within 2 % of its all-solid reference; ties are continuous (the existing tie
  oracle); C04 with one body as shell; instanced shell bodies (a plate placed four times) meshed once.
  Benchmark: the eight pilot ducts, sheet bodies as shells and frames as solids.

### PR-D5: fastener recognition (size M)

* `fasteners.py`: candidates by shape (bolt, nut, washer, pin, threaded insert) and by name; the context test; groups
  with axis, shank radius, grip length, bearing rings and clamped bodies; evidence per candidate; once per prototype.
* Reported in the topology (`GeometryTopology.fasteners`), listed in a new "Connections" panel (read only in this PR).
* New corpus part **J07**: bolted flange pair (two flanges with hubs, 8 bolts with nuts and 16 washers, one stud in
  a blind threaded hole), with the groups in `truth.fasteners`. A committed name list for the pilot assemblies is the
  ground truth for the benchmark.
* Tests (`test_wd5_fasteners.py`): J07 9 of 9 groups with their parts, axis and grip; G01 12 of 12; a shaft in two
  bearings, a dowel pin and a via through a board are **not** groups; turned-over and mirrored bolts are found.
  Benchmark: recall and precision on `so101_assembly`, `odri_biped_6dof` and `krc_actuator`.

### PR-D6: connection manager and deck (size L)

* Starts with a **time-boxed spike, posted before the build continues**: the beam bolt with a contact pair between
  the flanges (section 3.7). Candidates: a rotational link between the beam ends and their couplings, `*RIGID BODY`
  in place of `*COUPLING`, node-to-surface contact, friction with stick slope, a tied ring under the head. If no
  beam variant converges, the thread stops and reports, and decision D2's fallback applies.
* `connections.py`: accepted groups become a B31 beam between two reference nodes, `*COUPLING` + `*KINEMATIC` to the
  bearing rings (or to the wall of a threaded hole), `*PRE-TENSION SECTION` with a node for the preload; the bolt,
  nut and washer bodies leave the mesh. Interfaces: `*TIE` (as today) or `*CONTACT PAIR` with a named
  `*SURFACE INTERACTION` (penalty, optional friction), per interface or for all.
* The deck's connection block carries the minimum it cannot run without: a section for the beams with a material
  named `MESH0_FASTENER_STEEL` and a comment that it is a placeholder for the solver setup (Wave E).
* UI: the Connections panel becomes active: fastener list with evidence, pre-selected groups, "Idealise selected",
  preload per size class, interface table (tie, contact, none).
* `inp_validate`: beams have a section and two distinct nodes, every coupling surface exists and is not empty,
  every pre-tension node is used once, contact pairs name two different surfaces.
* Tests (`test_wd6_connections.py`): J07 idealised: 9 beams, 18 couplings, 9 pre-tension nodes, 26 bodies left out
  by name; **CalculiX oracle:** preload step, then a load step: reaction at each pre-tension node equals the preload
  within 1 %, the force through the flange interface equals the sum of the preloads within 1 %, no zero pivot; C01
  with contact chosen solves; the recipe replays the groups on J07 with one bolt moved; with nothing accepted the
  decks of G01 and C04 are bit for bit the decks of `main`. UI lane: J07, list, one click, deck, screenshot.

### PR-D7: items carried from Wave C (size M)

* "Never worse" as worded in decision D4: the benchmark and the test of PR-C2 grade the new wording; the old
  wording stays as a reported column.
* The pilot's quick solver check and the job time limit per decision D5.
* Wrap follow-ups: the wrap stage inside the containment ladder (C8-4); a wrap that keeps less than 90 % of the
  source's volume is refused with the reason instead of written (C8-6); a finer size is proposed when the default
  wrap is outside 1 %, and the largest distance is reported in element sizes (C8-7).
* `fc_duct_circular_bend_reduction`: the cause of the import crash in 4 of 9 runs (C8-3).
  `fc_duct_square_round_transition`: the cause of "Unknown model region with tag 1" at import.
* The krc bench control row pinned to `repair: "off"` (C8-11).
* Tests (`test_wd7_carried.py`): the reworded row on the 34 corpus parts; solver choice by element type and
  estimated memory; the time limit of an instanced job; the wrap refusal on C01 (an assembly) and on B01.

### PR-D8: gate run, results and scorecard (size S)

* `bench_wave_d.py` on `main`, the pilot suite with and without the offered steps, the 8-model pilot with
  screenshots, full audit lanes, `docs/qa-audit/WAVE_D_RESULTS.md` with the gate table and the Scorecard Delta Table
  from 5.5 / 5.5 / 7.5 / 7. No production code except fixes the gate run finds. Stop for review before any Wave E
  planning.

## 6. Exact benchmarks and gates

Machine: the cloud container used for every pilot so far (4 vCPU, 15 GB), one job at a time. Every job goes through
the job manager; 5 normal runs and 1 deterministic run per part unless stated.

### D-MID (deliverable 1)

| gate | pass when |
|---|---|
| extraction | J01, J02 and J03, with no user step beyond choosing "Shell": one stitched shell, free edges equal the truth, thickness per face equal to the truth, in 6 of 6 runs |
| general junctions | J04 and J05 the same, with the thickness field of J04 within 1e-6 of its closed form |
| honesty | every shell body reports its walls, its mass delta and every face without a partner; a body that is not a thin wall is refused by name; no partial shell is written |
| selections | every named selection on J01 and J02 resolves on the shell or is reported |

Reported, not gated: the 15 sheet bodies of the pilot ducts (complete, mass delta, reason when refused).

### D-SHELL (deliverable 2)

| gate | pass when |
|---|---|
| accuracy | J01, J02, J03 as S8R: deflection at the stated probes and stress at the stated gauge sections **within 2 % of the solid reference**, 6 of 6 runs (reading, load and reference rule in decision D1) |
| mesh | at least 90 % quadrilaterals, no inverted element, quality verdict PASS or WARN |
| deck | `inp_validate` passes with the new shell checks; CalculiX solves |
| thickness | J04: per-region and nodal thickness in the deck equal the field; deflection within 2 % of its closed form |
| shell to solid | J06: within 2 % of its all-solid reference; the tie oracle passes |
| oracle | B01 as a shell cantilever within 1.5 % of beam theory |

### D-CONN (deliverable 3)

| gate | pass when |
|---|---|
| recognition, corpus | J07: 9 of 9 groups with every part, no false group; G01: 12 of 12 |
| recognition, real assemblies | `so101_assembly` and `odri_biped_6dof`: at least 95 % of the bodies the file names as screws or bolts are in a pre-selected group, and at most 5 % of the pre-selected groups hold a body that is not a fastener by name |
| deck | J07 after one click: beams, couplings and pre-tension sections written, the fastener bodies left out by name, `inp_validate` passes |
| runs cleanly | CalculiX solves the preload step and a load step; each bolt carries its preload within 1 %; the flange interface carries the sum within 1 %; no zero-pivot or singular-matrix message (flange interface per decision D2) |
| interfaces | C01 and J07 with contact chosen: `*CONTACT PAIR` written, deck valid, solved; with nothing chosen the deck is the deck of `main` |

Reported, not gated: `krc_actuator` (recognition only), J07 against a reference with solid bolts.

### Carried rows

| gate | pass when |
|---|---|
| pilot, solvable (C8-5) | **at least 90 % of the 62 models** import, mesh, export a deck that passes `inp_validate` and that CalculiX solves, counted per decision D3; the default-settings number is reported beside it |
| pilot, FAIL rate | stays at most 5 % (0 % today) |
| never worse (C8-10) | the wording of decision D4 holds on the 7 benchmark parts, every corpus part that meshes both ways and the 12 repaired pilot models |

### Regression gate

* `services/mesher`: all 865 existing pytest tests pass, plus the new files. New Wave D test files: at most 120 s in
  total on 4 vCPU (suggested share: D1 20, D2 15, D3 25, D4 15, D5 15, D6 20, D7 10); anything slower lives in the
  benchmark and the nightly. The pytest job is at 62 % of its 20 minutes today; if Wave D takes it over 80 %,
  PR-D8 splits the job in two and says so.
* Server audit lanes (`MESH0_QA_MODES=server`): no row that passes on `a0b9daf` fails. **No existing row changes
  meaning in this wave**: shells, fasteners and contact are off unless chosen. New rows are added for tier J.
* Corpus: the 44 existing geometries stay byte for byte; J01 to J07 are generated last.
* Pilot: default verdicts of the first 8 models no worse.
* Frozen folders and the gate constants of `worker/quality.py`: no difference to `a0b9daf`.

## 7. Risks

| # | risk | likelihood | what we do |
|---|---|---|---|
| R1 | **The beam bolt does not converge with contact between the flanges** (singular matrix in five settings) | high as tried | Posted spike first in PR-D6 with five named candidates. If no beam variant converges in ccx 2.21, the fallback of decision D2 is taken and the results say which path ran. |
| R2 | **The 2 % gate is on the line for the enclosure and the bracket** (single points at 2.1 to 2.5 %) | medium | Face loads instead of gravity, gauge sections away from junctions, a reference proven converged (decision D1). If a part still misses, it is reported as measured. |
| R3 | **General junctions are not spiked**: 6 of 15 real duct bodies did not join or joined wrongly | medium-high | PR-D2 starts with a posted spike on exactly those bodies. A body that does not stitch is refused by name and stays a solid; nothing partial is written. |
| R4 | **The carried 90 % row may miss again.** Two more models are needed; the eight left need general junctions plus shell-to-solid (ducts), fastener idealisation on files of 266 to 1,607 bodies (assemblies) or contact between balls and rings (bearing units), and two of the ducts fail at import | high | Nothing here promises it. PR-D7 traces the two import failures first; PR-D4 and PR-D6 run the ducts and assemblies in their benchmarks; the gate run reports both readings. |
| R5 | Shape rules idealise things that are not fasteners (bearings, shafts, vias) | certain without the context test | Context test, evidence per candidate, pre-selection only for groups that pass it, a list to confirm, never a silent step. |
| R6 | A mid-surface model has a different mass and stiffness at junctions (1.3 % heavier on the bracket) | certain | Reported per body and in the deck header; the gate reads mass delta separately from the 2 % row. |
| R7 | OCCT offsets and the general fuse fail on free-form walls or tangent junctions | medium | Named refusal per body; the solid path is untouched. The fuse runs under a time budget in a child process, as the defeature step does. |
| R8 | Named selections and sizing controls on faces that no longer exist (a wall edge becomes a shell edge) | medium | Origin faces are kept per mid face and per shell edge; a selection that cannot be carried is reported, as after defeaturing. |
| R9 | CalculiX expands shells into solids: T junctions become knots, thick shells on tight curves give negative Jacobians | certain | The "thin against its own curve" rule refuses such walls before the deck; `inp_validate` checks it again. |
| R10 | Algorithm 11 is slow and ignores sizes on shells | certain | Not the default; frontal quads with Blossom are, with mapped faces first. Stated as a deviation from the mission text. |
| R11 | The deck gains keywords the mesh-only deck never had (sections, a placeholder material, contact) | certain | Written only when a shell, a fastener or a contact is chosen; named and commented as placeholders; Wave E replaces them. |
| R12 | Test time: four waves of tests against a 20 minute CI job | medium | 120 s budget; a second pytest job if the total passes 80 %. |
| R13 | Wall and fastener analysis on 1,607 bodies at import | medium | Once per prototype, time budget, "not analysed" beyond it; the krc import time is a reported row. |

## 8. Decisions needed

| # | question | recommendation | alternative |
|---|---|---|---|
| D1 | How is "within 2 % of the C3D10 solid reference" read? | **Against a solid reference that is proven converged**: C3D20R swept by Wave B's engine where the part sweeps, C3D10 otherwise, at two sizes that agree within 0.5 %; a row whose reference does not converge is not graded and says so. **Deflection** at named probe points, **stress** at named gauge sections at least three wall thicknesses from junctions, clamps and loads. Loads are face loads, not gravity; the mass delta of the shell model is reported in its own row. The gate parts are the new corpus parts J01, J02 and J03. | Literal: C3D10 at one default size, maximum values anywhere. The spike's C3D10 mesh of the tube was itself 4.4 % off, and peak values at a junction compare a knot with a fillet. |
| D2 | What is the bolt idealisation, and what does "runs cleanly" mean? | **B31 beam, `*COUPLING` + `*KINEMATIC` to the bearing rings, `*PRE-TENSION SECTION` on the beam, flanges in contact with friction.** Runs cleanly = preload step and load step solve, each bolt carries its preload within 1 %, the interface carries the sum within 1 %, no singular-matrix message. The gate assembly is the new corpus part J07; real assemblies are graded on recognition. The beams get a placeholder section and material until Wave E. **If the posted spike of PR-D6 finds no beam variant that converges with contact**, the fallback is a plain cylinder shank meshed as a solid with a surface pre-tension, in place of the beam, and the results say which path ran. | (a) Accept tied flanges for the gate (works today, but a tied joint cannot open). (b) No fallback: stop the wave at that point for your call. |
| D3 | What counts as solvable in the pilot, now that shells and fasteners exist? | **A model counts when its deck comes from steps the product itself offers and one click accepts**: the wrap (as decided in Wave C), "Shell" for bodies the import classifies as sheets, "Idealise" for pre-selected fastener groups. A shell body counts only with a mass delta under 1 %, as a wrap counts only under 1 % volume. A body classified as a sheet is no longer offered the wrap. Both numbers are always shown: default settings, and with the offers accepted. | Count default settings only (75.8 % today; the gate is then out of reach for this wave), or keep the Wave C reading and count no shell deck. |
| D4 | The wording of "never worse". | **"With repair, the number of failing elements is never higher, and the number of failing plus warned elements is never higher, except where the loop's last operator (the finer re-mesh) takes a mesh from FAIL to not FAIL; the verdict is never worse."** This is what the loop enforces: 53 of 53 comparisons today, with the two uses of the exception listed (C02, the FreeCAD blower). | Verdict only: "failing never higher and the verdict never worse" (53 of 53, no exception clause, but it would also pass a mesh whose warned count doubles). |
| D5 | The two open points of Wave C's review. (a) The pilot's quick check waits 300 s on the iterative solver for most large tetrahedral decks. (b) `krc_actuator` needs 17 to 24 of the 30 minutes a job may take. | (a) **The quick check tries the direct solver first on tetrahedral decks while its estimated memory is under 12 GB, the iterative one otherwise, and the other one when the first gives no answer**; decision D4 (b) of Wave C stays as it is for the oracle. (b) **The job limit stays 30 minutes for parts and becomes 30 minutes plus 4 s per distinct body in an instanced job, capped at 2 hours**; `MESH0_JOB_TIMEOUT_S` still overrides it. | (a) leave it; (b) leave it and report krc as it is. |

Approved with the plan, as in earlier waves: the new corpus tier J (J01 to J07, section 5), and frontal quads with
Blossom as the default shell mesher with Algorithm 11 on request (section 3.4), which deviates from the mission text.

## 9. What this plan does not claim

* No mid-surface went through the product: the spikes call OCP, gmsh and ccx directly. Named selections, sizing
  controls, instances, the quality verdict and the viewer on a mid-surface are not shown.
* The mid-surface method is shown only for planar junctions at 90 degrees and for bodies with one face pair. Oblique
  and curved junctions, several thicknesses in one body and tapered walls are not shown; 6 of 15 real duct bodies
  did not come out as one shell.
* The 2 % gate is met with margin on the tube only. On the enclosure and the bracket the spike's numbers are 0.1 to
  2.2 % in deflection with single stress points to 2.5 %, under a load (gravity) the gate will not use.
* The spike's gate parts are plain versions of J01 to J03; the corpus parts will have holes, a lip, two ribs and an
  end plate, and may behave differently.
* The beam bolt runs only with tied flanges. With contact it did not converge in any setting tried, and the cause is
  not traced. The fallback of decision D2 is not spiked either.
* Fasteners were found by name and by a shape rule. The context test that makes the shape rule usable is not
  spiked. No fastener was idealised in a real assembly.
* No pilot model that is not through today was brought through. The carried 90 % row is not in reach by evidence.
* No `*CONTACT PAIR` was written from a detected interface of the product.
* No score in the 5.5 / 5.5 / 7.5 / 7 table moves until `WAVE_D_RESULTS.md` shows the passing tests and oracle runs.
