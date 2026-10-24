# Decisions made on the owner's behalf, and open questions

The brief asked for a sole architect to decide; here is what was decided and why, plus the questions that a
product owner should confirm.

## Decided
| Topic | Decision | Why |
| --- | --- | --- |
| Primary CAD format | **STEP** (AP203/214/242), with IGES, BREP and STL accepted | STEP is the lingua franca of CAD exchange, carries solids and labels, and OpenCASCADE reads it well. STL has no topology; it is re-classified into faces by dihedral angle. |
| Meshing kernel | **gmsh + OpenCASCADE**, isolated worker process per job | Industrial algorithms (HXT, Netgen, Blossom), boundary layers, 2nd order, quality metrics, exporters — all battle-tested. The process isolation is non-negotiable because gmsh keeps global state. gmsh is GPL-2+; it is used as an unmodified separate executable/process, which keeps mesh0's own code proprietary. Confirm with counsel before launch. |
| Hexahedra | Subdivision of tets (all-hex, robust on any CAD) | Mapped/swept hex meshing needs per-body topology recognition; planned. The UI says clearly that subdivided hexes have lower quality than swept hexes. |
| Inflation layers | True prisms only for whole-body selections, grown inward; everything else uses graded near-wall refinement | gmsh's boundary-layer extrusion cannot trim neighbouring faces; an independent review caught the layers being grown outward, so the pipeline now asserts that mesh volume equals CAD volume in its tests. |
| Review process | Six research agents, five adversarial reviewers, verification by test | 63 findings were triaged; the confirmed ones (outward layers, SPA path traversal, billing on unclamped cores, CalculiX line length, local sizes clipped by the global minimum, picking after mode switches) are fixed and covered by tests where possible; remaining items are in the roadmap. |
| Default element | Quadratic tets (C3D10), fineness 50 % (max ≈ 4 % of the diagonal, min = max/20), curvature 36° (10 elements per 2π), growth 1.5; presets Mechanical / Nonlinear / CFD-grade | Ansys: element size 0.05 × diagonal, min 0.01 × size, curvature 18° (CFD) to 70° (Mechanical), growth 1.2–1.85; CalculiX's manual calls C3D10 the element that "behaves very well" and C3D4 "too stiff". |
| Quality metrics | Ansys **Element Quality** (C·V/√(ΣL²)³ with Ansys' constants), SICN (gmsh), gamma, aspect ratio, equivolume skewness with the official Ansys bands, scaled Jacobian / Jacobian ratio | Engineers compare against Ansys numbers, so the Ansys definition is computed exactly; gmsh's SICN is kept because it is what the optimiser uses. Skewness for hexes/prisms is not reported rather than approximated. |
| Pricing | Credits (1 cr = $0.01), meshing 12 cr per core-hour ($0.12, per-second), 1 cr floor, 500 free credits/month, storage 25 cr/GB-month | Research found no incumbent publishes a unit price; raw vCPU cost is ~$0.045/h (AWS on-demand), so $0.12 is a 2.7× markup. A 1 M-element quadratic mesh costs under 1 credit: meshing is effectively free and the honest story is solver time. Numbers live in `config.py`. |
| Frontend stack | React 19 + Vite + Tailwind v4 + react-three-fiber + zustand | Fast to build, huge ecosystem, WebGL2 everywhere; WebGPU can be adopted later without changing the data layer. |
| Persistence | JSON files per project in the prototype | Keeps the prototype dependency-free; `store.py` is the single swap point for Postgres/S3. |
| Multi-body | Fragment on import (conformal, shared faces) by default, switchable | Conformal meshes are what most structural assemblies want; contact-based (non-conformal) workflows can turn it off per project. |

## Open questions for the owner
1. **Pricing numbers** — the rates are placeholders. What is the target gross margin and the infrastructure
   cost per core-hour? Should there be a monthly plan with included credits in addition to pay-as-you-go?
2. **Free tier limits** — element-count cap (prototype: 12 M) and concurrent jobs per workspace?
3. **Solver roadmap** — CalculiX first; is Code_Aster needed for nonlinear/thermal, or is it a market-driven
   choice? This decides the `.med`/`.comm` exporter priority.
4. **Units policy** — assume millimetres for STEP without explicit units (as now) or force the user to confirm?
5. **Data residency / retention** — how long are geometries and meshes kept; EU-only hosting?
6. **Branding** — the "mesh0" name and the cyan/amber dark theme are provisional.
7. **GPL review** — confirm the "gmsh as a separate process" boundary with legal before commercial launch.
