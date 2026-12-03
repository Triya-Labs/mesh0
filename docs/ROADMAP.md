# Roadmap

## Done in this prototype
- Geometry import (STEP/IGES/BREP/STL), healing with visible options, conformal assemblies, topology report,
  small-feature detection, display tessellation.
- Global + local meshing controls (sizing, curvature, growth, inflation layers, regions, named selections,
  virtual topology, body suppression), tet/hex/shell, linear/quadratic.
- Quality metrics, histograms, worst elements, interior section cuts.
- CalculiX `.inp` with sets and surfaces (node ordering verified), msh/vtk/unv/bdf.
- Transparent pricing: published rates, pre-run estimate, metered receipt, ledger.
- Dashboard, workspace UI, live job logs, tests, Docker packaging.
- **PWA without a backend**: the workers ported to TypeScript on gmsh-wasm, IndexedDB persistence, service worker
  (offline, installable, cross-origin isolation on any static host), parity tests against the Python workers,
  Chromium end-to-end test online and offline.

## Next (PWA)
1. **Own the gmsh-wasm build**: pin gmsh 4.15/5.x + OCCT, fix OpenMP threading (no speed-up today, native gets
   2.6x on 4 cores) and return typed arrays instead of JS arrays (6–9x slower than native on large meshes, doubles
   memory).
2. Keep one warm engine worker between jobs (module start ~0.5 s) and stream large M0B buffers.
3. STEP labels: gmsh-wasm returns no XCAF names (`getEntityName` is empty), so named STEP bodies show as `Body N`.
4. Optional cloud fallback for meshes beyond the in-browser limit (2.5 M elements) through the existing service.

## Next (mesher)
1. **Virtual topology UI**: merge small faces / short edges from the Issues tab in one click (backend
   `setCompound` already wired), with a preview of the merged face.
2. **Proximity capture**: shipped as gap / cells-across refinement on whole faces of narrow face pairs.
   Next: restrict the refinement to the narrow region of large faces (medial-axis approximation).
3. **Mapped / swept hex meshing** on sweepable bodies (gmsh transfinite + extrude) and hex-dominant
   recombination with quality guards, as an alternative to subdivision hexes.
4. **Partial-face prism layers** with proper trimming of adjacent faces (today: graded refinement fallback),
   and layers on assembly interface faces.
5. **Mesh-based named selections** (select element faces by angle/flood on the mesh) and mesh-only
   workflows for STL input (remesh with mmg).
6. **Mesh convergence helper**: generate 3 fineness levels, report element counts and cost, hand the set to the
   solver stage.
7. Large-model path: chunked buffer streaming, server-side section cuts, level-of-detail skin.
8. Unit conversion on import/export (the STEP unit is detected and shown today; `Geometry.OCCTargetUnit` for scaling).
9. Service: persistent job queue with recovery, credit holds at job start, storage metering and the monthly
   free-credit grant (published on the rate card as planned), a global memory budget for concurrent jobs.

## Platform
- Accounts, OIDC login, workspaces, Stripe credit purchases, monthly free credits, budget caps.
- Queue + worker pool (Kubernetes jobs or Nomad), per-job resource limits, autoscaling on queue depth.
- Solver stage: CalculiX run service with the same estimate → run → receipt pattern; results viewer
  (deformation, stress) reusing the viewport; Code_Aster adapter writing `.med` + `.comm` from the same mesh.
- Collaboration: share links, comments on faces/meshes, versioned mesh settings.
