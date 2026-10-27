import { createHash } from 'node:crypto'
import { readFileSync, readdirSync } from 'node:fs'
import { resolve } from 'node:path'
import { defineConfig, loadEnv, type Plugin } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

const GMSH_DIST = resolve(import.meta.dirname, 'node_modules/@loumalouomega/gmsh-wasm/dist')
const GMSH_FILES = ['gmsh.mjs', 'gmsh-core.mjs', 'gmsh-core.wasm', 'gmsh-descriptor.mjs', 'runtime.mjs']
const SAMPLES_DIR = resolve(import.meta.dirname, '../../services/mesher/samples')
const SAMPLES = readdirSync(SAMPLES_DIR).filter((f) => f.endsWith('.step'))

/** gmsh-wasm needs SharedArrayBuffer (pthreads build), so every page must be cross-origin isolated. */
const ISOLATION = { 'Cross-Origin-Opener-Policy': 'same-origin', 'Cross-Origin-Embedder-Policy': 'require-corp' }

const TYPES: Record<string, string> = { '.mjs': 'text/javascript', '.wasm': 'application/wasm', '.step': 'application/octet-stream' }
const typeOf = (f: string) => TYPES[f.slice(f.lastIndexOf('.'))] ?? 'application/octet-stream'

const PUBLIC_DIR = resolve(import.meta.dirname, 'public')
function publicFiles(dir = PUBLIC_DIR, prefix = ''): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((e) => (e.isDirectory() ? publicFiles(resolve(dir, e.name), `${prefix}${e.name}/`) : [`${prefix}${e.name}`]))
}

/**
 * Local (in-browser) backend assets: gmsh-wasm is shipped untouched under <base>/gmsh/ (its pthread workers and
 * .wasm resolve relative to gmsh-core.mjs, which a bundler would break), the sample parts under <base>/samples/, and
 * a service worker that precaches the whole app for offline use.
 */
function localBackend(enabled: boolean): Plugin {
  return {
    name: 'mesh0-local-backend',
    apply: () => enabled,
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        const url = (req.url ?? '').split('?')[0]
        const m = /^(?:.*\/)?(gmsh|samples)\/([\w.-]+)$/.exec(url)
        const file = m && (m[1] === 'gmsh' ? (GMSH_FILES.includes(m[2]) ? resolve(GMSH_DIST, m[2]) : null) : SAMPLES.includes(m[2]) ? resolve(SAMPLES_DIR, m[2]) : null)
        if (!file) return next()
        res.setHeader('Content-Type', typeOf(file))
        for (const [k, v] of Object.entries(ISOLATION)) res.setHeader(k, v)
        res.end(readFileSync(file))
      })
    },
    generateBundle(_, bundle) {
      for (const f of GMSH_FILES) this.emitFile({ type: 'asset', fileName: `gmsh/${f}`, source: readFileSync(resolve(GMSH_DIST, f)) })
      for (const f of SAMPLES) this.emitFile({ type: 'asset', fileName: `samples/${f}`, source: readFileSync(resolve(SAMPLES_DIR, f)) })
      // service worker: precache everything the app needs, versioned by the content of the build
      const files = [...Object.keys(bundle), ...publicFiles(), ...GMSH_FILES.map((f) => `gmsh/${f}`), ...SAMPLES.map((f) => `samples/${f}`)]
        .filter((f) => !f.endsWith('.map') && !f.endsWith('.woff') && f !== 'sw.js' && f !== '_headers') // every target browser uses .woff2
      // version = content of everything precached: bundle file names carry content hashes, the rest is hashed here
      const hash = createHash('sha256')
      for (const f of Object.keys(bundle).sort()) hash.update(f)
      for (const f of GMSH_FILES) hash.update(readFileSync(resolve(GMSH_DIST, f)))
      for (const f of SAMPLES) hash.update(readFileSync(resolve(SAMPLES_DIR, f)))
      for (const f of publicFiles().sort()) hash.update(f).update(readFileSync(resolve(PUBLIC_DIR, f)))
      const sw = readFileSync(resolve(import.meta.dirname, 'src/sw.js'), 'utf8')
        .replace('__VERSION__', hash.digest('hex').slice(0, 12))
        .replace('__PRECACHE__', JSON.stringify(['./', ...files.filter((f) => f !== 'index.html')]))
        .replace('__ISOLATION__', JSON.stringify(ISOLATION))
      this.emitFile({ type: 'asset', fileName: 'sw.js', source: sw })
    },
  }
}

// VITE_BACKEND=server builds the client of the FastAPI service (no WASM, no service worker); the default is the PWA
export default defineConfig(({ mode }) => ({
  plugins: [react(), tailwindcss(), localBackend(loadEnv(mode, import.meta.dirname).VITE_BACKEND !== 'server')],
  server: {
    port: 5173,
    host: true,
    headers: ISOLATION,
    proxy: {
      '/api': { target: process.env.MESH0_API ?? 'http://127.0.0.1:8000', changeOrigin: true },
    },
  },
  preview: { headers: ISOLATION },
  worker: { format: 'es' },
  build: {
    chunkSizeWarningLimit: 2000,
  },
}))
