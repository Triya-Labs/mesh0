# Browser engine (gmsh-wasm): frozen

**Frozen at `a2251b8` (end of Milestone 2, 2026-12-04).** The production mesher is the FastAPI service with native
gmsh in `services/mesher/`. This folder is the in-browser twin, kept as a reference for the offline PWA.

* Do not change this folder (or `src/local/`) without an explicit decision from the project owner.
* Server-side changes no longer need a TypeScript twin, and the server may diverge from this engine.
* The Python ↔ TypeScript parity tests in `apps/web/tests` are skipped by default. Run them against this snapshot with
  `MESH0_WASM_PARITY=1 npm test` (needs `python3` with gmsh, numpy and pydantic); expect failures once the server has
  moved on.
* The `pwa_parity` audit lane and PWA-only findings are out of scope from Milestone 3 on
  (`docs/qa-audit/MILESTONE_3_PLAN.md`).
