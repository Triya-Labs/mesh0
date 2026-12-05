# mesh0 web app

React + TypeScript + Vite. By default it is a **PWA with no backend**: gmsh and OpenCASCADE run in the browser as
WebAssembly (`@loumalouomega/gmsh-wasm`), one Web Worker per job, with projects in IndexedDB.

```bash
npm install
npm run dev            # http://localhost:5173 (cross-origin isolated dev server)
npm run build          # PWA: static files in dist/ (gmsh-wasm under dist/gmsh, service worker dist/sw.js)
npm run build:server   # client of the FastAPI meshing service instead (VITE_BACKEND=server)
npm test               # engine tests on gmsh-wasm; parity tests also run the Python workers if python3 + gmsh are installed
npm run test:e2e       # after npm run build: the PWA in headless Chromium, online and offline
npm run docs:screenshots  # re-capture the Help guide's screenshots (server mode, see below)
```

| Path | What |
| --- | --- |
| `src/engine/` | TypeScript twin of `services/mesher/mesh0_mesher/worker` (geometry, sizing, mesh, quality, `.inp`, M0B) and the job worker |
| `src/local/` | the in-browser backend: the service's API on IndexedDB + engine workers, pricing for local runs |
| `src/lib/api.ts` | picks the local backend or the HTTP client (`VITE_BACKEND`) |
| `src/sw.js` | service worker template; `vite.config.ts` fills in the precache list and version |
| `public/_headers` | COOP/COEP for Netlify / Cloudflare Pages |
| `src/components/help/` | the in-app Help & User Guide: `chapters.ts` (chapter list, screenshots, shortcut table from `lib/shortcuts.ts`), `HelpContent.tsx` (the text), `HelpView.tsx` (layout). Opens over the workspace with `?help=<chapter>` (top-bar Help button, the shortcut dialog's Full guide link) and standalone at `/help` |
| `public/docs/` | Help screenshots (1440×900 palette PNGs, ≤ 350 KB each, ≤ 2.5 MB total, not precached by the service worker), written by `scripts/capture_help_screenshots.ts` |

Hosting needs `Cross-Origin-Opener-Policy: same-origin` and `Cross-Origin-Embedder-Policy: require-corp` (gmsh-wasm
uses SharedArrayBuffer); without them the service worker adds the headers and the app reloads once on first visit.

## Help screenshots

`npm run docs:screenshots` starts a fresh FastAPI service and Vite dev server through `tests/agentic` (`openUi('server')`,
so run `tests/agentic/setup_env.sh` once), imports the corpus parts C04, B05, A01 and F01, drives the UI by
`data-testid`, waits for a still camera, and writes the seven PNGs to `public/docs/` through a 256-colour quantiser
(`scripts/png_quantize.ts`). `npm run docs:screenshots -- 04 05` re-captures only those. When the UI changes, re-run
it and check the text in `HelpContent.tsx` still matches; `tests/help.test.ts` checks the size budget.
