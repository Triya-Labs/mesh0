// Static server for the spike: serves the repo root with the cross-origin isolation headers that
// gmsh-wasm's pthreads (SharedArrayBuffer) require. Any static host that can set headers works the same.
import { createServer } from 'node:http'
import { readFile } from 'node:fs/promises'
import { extname, join, normalize, resolve } from 'node:path'

const ROOT = resolve(import.meta.dirname, '../..')
const TYPES = {
  '.html': 'text/html', '.mjs': 'text/javascript', '.js': 'text/javascript', '.json': 'application/json',
  '.wasm': 'application/wasm', '.webmanifest': 'application/manifest+json', '.svg': 'image/svg+xml', '.step': 'application/octet-stream',
}

export function serve(port = 8123) {
  const server = createServer(async (req, res) => {
    const path = normalize(decodeURIComponent(new URL(req.url, 'http://x').pathname))
    const file = join(ROOT, path.endsWith('/') ? path + 'index.html' : path)
    if (!file.startsWith(ROOT)) { res.writeHead(403).end(); return }
    try {
      const body = await readFile(file)
      res.writeHead(200, {
        'Content-Type': TYPES[extname(file)] ?? 'application/octet-stream',
        'Cross-Origin-Opener-Policy': 'same-origin',
        'Cross-Origin-Embedder-Policy': 'require-corp',
        'Cache-Control': 'no-store',
      })
      res.end(body)
    } catch {
      res.writeHead(404).end()
    }
  })
  return new Promise((ok) => server.listen(port, '127.0.0.1', () => ok(server)))
}

if (import.meta.url === `file://${process.argv[1]}`) {
  await serve(Number(process.argv[2] ?? 8123))
  console.log('http://127.0.0.1:8123/spikes/gmsh-wasm/browser/index.html')
}
