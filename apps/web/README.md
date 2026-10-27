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
```

| Path | What |
| --- | --- |
| `src/engine/` | TypeScript twin of `services/mesher/mesh0_mesher/worker` (geometry, sizing, mesh, quality, `.inp`, M0B) and the job worker |
| `src/local/` | the in-browser backend: the service's API on IndexedDB + engine workers, pricing for local runs |
| `src/lib/api.ts` | picks the local backend or the HTTP client (`VITE_BACKEND`) |
| `src/sw.js` | service worker template; `vite.config.ts` fills in the precache list and version |
| `public/_headers` | COOP/COEP for Netlify / Cloudflare Pages |

Hosting needs `Cross-Origin-Opener-Policy: same-origin` and `Cross-Origin-Embedder-Policy: require-corp` (gmsh-wasm
uses SharedArrayBuffer); without them the service worker adds the headers and the app reloads once on first visit.
