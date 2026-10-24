# Decisions made on the owner's behalf, and open questions

The brief asked for a sole architect to decide; here is what was decided and why, plus the questions that a
product owner should confirm.

## Decided
| Topic | Decision | Why |
| --- | --- | --- |
| Primary CAD format | **STEP** (AP203/214/242), with IGES, BREP and STL accepted | STEP is the lingua franca of CAD exchange, carries solids and labels, and OpenCASCADE reads it well. STL has no topology; it is re-classified into faces by dihedral angle. |
| Meshing kernel | **gmsh + OpenCASCADE**, isolated worker process per job | Industrial algorithms (HXT, Netgen, Blossom), boundary layers, 2nd order, quality metrics, exporters — all battle-tested. The process isolation is non-negotiable because gmsh keeps global state. gmsh is GPL-2+; it is used as an unmodified separate executable/process, which keeps mesh0's own code proprietary. Confirm with counsel before launch. |
| Hexahedra | Subdivision of tets (all-hex, robust on any CAD) | Mapped/swept hex meshing needs per-body topology recognition; planned. The UI says clearly that subdivided hexes have lower quality than swept hexes. |
| Default element | Quadratic tets (C3D10), fineness 50 %, curvature 18° (20 elements per 2π), growth 1.2 | Matches Ansys defaults and CalculiX guidance (linear tets are too stiff for structural work). |
| Quality metrics | SICN (gmsh's native), gamma, aspect ratio (edge-length ratio), equivolume skewness for simplices, scaled Jacobian / Jacobian ratio | Ansys "Element quality" is not identical to SICN; the labels say which definition is used. Skewness for hexes/prisms is not reported rather than approximated. |
| Pricing | Credits (1 cr = $0.10), meshing 0.004 cr per core-second ($1.44/core-h), 0.05 cr floor, 50 free credits/month, storage 2 cr/GB-month | Simple, published, recomputable by hand; priced so a 1 M-element quadratic mesh costs about 1 credit. Numbers are placeholders in `config.py` — set them from real infrastructure cost. |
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
