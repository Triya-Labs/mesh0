# Lane 2B: mesh controls

Every mesh control of mesh0 exercised on the synthetic corpus in both modes (server: FastAPI + native gmsh; pwa:
in-browser gmsh-wasm through the app's own `api`), graded by measurement, never by eye. Results:
`docs/qa-audit/raw/mesh_controls.json`; failing rows also leave a JSON under `docs/qa-audit/evidence/mesh_controls/`.

```bash
tests/agentic/run.sh mesh_controls                         # everything, both modes (about 1 h)
MESH0_QA_MODES=server tests/agentic/run.sh mesh_controls   # one mode
tests/agentic/run.sh mesh_controls --grep sizing/B05        # one test (every row has its rerun command)
apps/web/node_modules/.bin/tsc -p tests/agentic/suites/mesh_controls   # type-check
```

| File | Rows (`mesh_controls/<area>/<geometry>/<variant>/<mode>`) | Oracle |
| --- | --- | --- |
| `element_types.test.ts` | tet / hex × order 1 / 2 on A01–A06 (+ tet on B02), shell tri / quad × order 1 / 2 on A01, B02; `msh_export/A06`. On the server `hex1` / `hex2` grade the swept mesher: all hexahedra, C3D8I / C3D20R, corner scaled Jacobian min ≥ 0.35 and median ≥ 0.85 where the manifest's sweep class is swept (one-to-one, stacked, revolve: A05 is revolved), tetrahedra with a reason per body elsewhere; `hex1_legacy` / `hex2_legacy` keep the subdivision mesher | `inp_validate` (CalculiX types, order, C3D8 / C3D20R defaults (C3D8I only on request), winding, mid-side nodes, isoparametric volume vs manifest `mesh_volume_rel`); shells: Gauss area of the surface mesh vs manifest area (1e-3), quad share ≥ 90 %; `.msh` readable by 64-bit gmsh |
| `sizing.test.ts` | body / face / edge / edge-divisions / vertex sizing (A06, B05), saved-selection-scoped sizing (client-resolved, and sent straight to the API), named selections in the deck, virtual topology (tangent pair quadratic and linear, a 90° pair) | `probe.py entity_h`: median corner-edge length of the elements classified on the target entity within [0.6, 1.4] × h, p90 ≤ 2 h, default mesh shown alongside; deck sets via `inp_parse`; virtual topology: no mesh node on the internal CAD edge |
| `inflation.test.ts` | prism layers on whole bodies (A06, A04; B02/B03/B05/D01 from PR-11: all layers, or left out with a warning naming why), prism + face sizing, face-scoped prisms (documented fallback to graded), graded refinement, sphere / box regions (A01), body suppression (C04) | `probe.py ray` (strict point location along a ray normal to the wall): leading prism runs = layer count, run lengths = layer thicknesses (10 %); graded: face median edge ≈ first layer; regions: same band as sizing inside, ≥ 1.5 h far outside; suppression: no deck node inside the suppressed body |
| `proximity_floor.test.ts` | proximity on / off (B01 thickness + slot, also on with the size floor off; B02, A04), size floor on / off / manual min size below the floor (B03, B04) | cells across = gap / median edge on the two walls, ≥ 0.75 × 3 with proximity on, fewer when off; the manifest's `mesh_metrics` rays are reported, not graded (a segment through one tet layer crosses 2–3 tets); floor: median edge near a curved small feature ≥ 0.6 × floor when on, < floor when off, more elements when off |
| `persistence.test.ts` | re-heal, replace v1 → v2, mesh after replace, rescale × 2 (E01–E04) | mapping report item by item vs the settings file's `expect` / `truth.remap` (found = kept or remapped), report counts, every found reference re-located by its locator on the new geometry (× 2 for the rescale), unmatched ones kept in `unresolved` with the control outdated |

`common.ts` holds the shared plumbing (drivers kept per test file, corpus import cached per mode and geometry,
locator → EntityRef with the app's own fingerprint, meshing with `.inp` and binary `.msh` on disk under `.cache/`).
`probe.py` is the lane's local measurement tool (`python3 -m tests.agentic.suites.mesh_controls.probe`, JSON in and
out); whole-mesh grading stays with the shared oracles.

Notes for readers of the rows:

* The harness's `exportText` decodes as text, which corrupts mesh0's binary `.msh`; the lane fetches the bytes itself
  (`common.ts:exportBinary`).
* The PWA's `.msh` declares a 4-byte `size_t` (gmsh-wasm is 32-bit) and 64-bit gmsh refuses it (`msh_export` rows). To
  measure PWA meshes the lane re-writes the file as ASCII with gmsh-wasm in Node; the original is kept next to it as
  `*.wasm32.msh`.
* The regions rows report the manifest's `local_h_max_inside` without grading it: it is stricter than any gmsh size
  control reaches (body sizing h = 3 gives a volume-edge p90 of 1.7 h), so regions use the same band as sizing.
* Physics presets belong to lane 2D.
