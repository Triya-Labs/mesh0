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
| Default element | Quadratic tets (C3D10), fineness 50 % (max ≈ 4 % of the diagonal, min = max/20), curvature 36° (10 elements per 2π), growth 1.5; presets Mechanical / Nonlinear / CFD-grade. Automatic curvature angle (PR-20, F-25/F-32, server): 18° linear / 36° quadratic × 2^(1 − 2·fineness), clamped 3–90°, and the minimum size gets the same factor; turning Auto off uses the angle as set. Jobs with prism inflation layers mesh on one thread with Delaunay (M2-N3) and keep the set angle and min = max/20 (layer stacks fold on finer facets, PR-11 L) | Ansys: element size 0.05 × diagonal, min 0.01 × size, curvature 18° (CFD) to 70° (Mechanical), growth 1.2–1.85; CalculiX's manual calls C3D10 the element that "behaves very well" and C3D4 "too stiff". |
| Quality metrics | Ansys **Element Quality** (C·V/√(ΣL²)³ with Ansys' constants), SICN (gmsh), gamma, aspect ratio, equivolume skewness with the official Ansys bands, scaled Jacobian / Jacobian ratio | Engineers compare against Ansys numbers, so the Ansys definition is computed exactly; gmsh's SICN is kept because it is what the optimiser uses. Skewness for hexes/prisms is not reported rather than approximated. |
| Pricing | Credits (1 cr = $0.01), meshing 12 cr per core-hour ($0.12, per-second), 1 cr floor, 500 free credits/month, storage 25 cr/GB-month | Research found no incumbent publishes a unit price; raw vCPU cost is ~$0.045/h (AWS on-demand), so $0.12 is a 2.7× markup. A 1 M-element quadratic mesh costs under 1 credit: meshing is effectively free and the honest story is solver time. Numbers live in `config.py`. |
| Frontend stack | React 19 + Vite + Tailwind v4 + react-three-fiber + zustand | Fast to build, huge ecosystem, WebGL2 everywhere; WebGPU can be adopted later without changing the data layer. |
| Persistence | JSON files per project in the prototype | Keeps the prototype dependency-free; `store.py` is the single swap point for Postgres/S3. |
| Multi-body | Fragment on import (conformal, shared faces) by default, switchable | Conformal meshes are what most structural assemblies want; contact-based (non-conformal) workflows can turn it off per project. |

| Delivery | **PWA without a backend** is the default build: the Python workers are ported to TypeScript (`apps/web/src/engine`) on gmsh-wasm, projects live in IndexedDB, a service worker makes it offline-capable; `VITE_BACKEND=server` keeps the FastAPI service as an option | The owner asked to ship the app with WASM. The spike in `spikes/gmsh-wasm` showed every gmsh/OCC call the workers make works in WASM with identical topology and statistically equal meshes; the engine tests keep the two implementations in lockstep. |
| Pricing in the PWA | Local meshing is **free**: no credits, no meter; the UI shows run time and memory instead of cost, and the ledger records runs at 0 credits | There is nothing to meter when the user's CPU does the work, and any client-side counter can be bypassed. The service keeps its pricing for cloud jobs. |
| HXT in the browser | Single browser thread; HXT result with near-degenerate tets (gamma < 0.01) is re-meshed with Delaunay; HXT failures retry with Delaunay (also fixed in the service) | gmsh-wasm's OpenMP threads give no speed-up and its HXT sometimes leaves slivers that native gmsh does not (spike). |
| In-browser limits | 2.5 M elements, 200 MB uploads | wasm32 caps a module at 4 GB; measured browser memory is ~2.5–4 KB per element. |
| Geometry kernel (Wave A, 2026-12-06) | **`cadquery-ocp-novtk==8.0.1.1.0`** (OpenCASCADE 8.0.1, Apache-2.0 wrapper over LGPL-2.1 OCCT) as the first of three server engines (kernel, gmsh, MMG). Opt-in through `healing.kernel = "ocp"`; the default import stays gmsh's own, unchanged. All OCP imports in `geometry_kernel/_ocp.py`, loaded only inside workers | gmsh's OCC wrapper has no assembly tree, no history-preserving defeaturing and no topology surgery. The `-novtk` build is the same bindings without the 146 MB VTK wheel. Pinned exactly because OCP renames API between releases. This reverses the earlier "no OCP" decision (owner, 2026-12-06). |
| Kernel to gmsh exchange | ASCII BREP file plus a tag map that is verified on every hand-off (volume / area / length and centre of every body, face, edge and vertex within 1e-9); a mismatch stops the import | gmsh bundles OpenCASCADE 7.8.1, so shapes cannot be passed by pointer between the two libraries. gmsh numbering imported entities in OpenCASCADE's exploration order is observed behaviour, not an API promise, so it is proven each time instead of assumed. |
| Geometry check on the kernel path | `BRepCheck_Analyzer` per body **and** a self-interference check (`BRepAlgoAPI_Check`) under a 20 s budget; bodies not reached are reported as not checked | `BRepCheck` alone passes corpus part F01 (faces passing through each other in a well-formed B-Rep); only the self-interference check flags it. |
| IGES and the kernel path | IGES stays on gmsh's importer in Wave A; asking for the kernel on an IGES file is answered with a reason and a warning | An IGES of trimmed surfaces that has been through a BREP file (also one gmsh wrote itself) makes gmsh's small-edge fix throw (corpus D01), and sewing surfaces into solids is still gmsh's job. |
| Prep Recipe | Versioned JSON (`mesh0.prep-recipe`, version 1), steps `split`, `defeature`, `merge_faces`, `collapse_edges`, `instancing`; targets referenced by signature with the tag only as a hint; unknown step kinds, unknown fields and other versions are rejected | Recipes must replay on revised CAD and must never be half-understood by an older server. |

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
8. **GPL and the PWA (blocking for a proprietary launch)** — the PWA distributes gmsh-wasm, a GPL-2.0-or-later
   binary with gmsh and OpenCASCADE statically linked, to every visitor, and the app's code calls it in the same
   page. The separate-process argument does not obviously apply. Options: publish the web app under the GPL, buy
   gmsh's commercial licence from its authors, or get counsel's opinion that the Web Worker + message-passing
   boundary is sufficient.
9. **Business model of the PWA** — local meshing cannot be billed per second. Licence/subscription for the app,
   free local meshing with paid cloud solving, or a hybrid (local up to N elements, cloud beyond)?
10. **gmsh-wasm supply chain** — the WASM build is a third-party package (`@loumalouomega/gmsh-wasm` 0.4.0, gmsh
    5.0 dev, pinned). Own the build (pin gmsh + OCCT, fix OpenMP threading and the typed-array marshalling) before
    relying on it in production.
