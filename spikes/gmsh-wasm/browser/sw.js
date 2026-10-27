// Cache-first service worker: everything the spike needs (incl. the 41 MB wasm) is precached, so the
// mesher runs with the network off. COOP/COEP headers are kept because cached responses are replayed as is.
const CACHE = 'gmsh-spike-v1'
const DIST = '../node_modules/@loumalouomega/gmsh-wasm/dist/'
const ASSETS = [
  './', 'index.html', 'worker.mjs', 'manifest.webmanifest', '../replay.mjs',
  ...['gmsh.mjs', 'gmsh-core.mjs', 'gmsh-core.wasm', 'gmsh-descriptor.mjs', 'runtime.mjs'].map((f) => DIST + f),
  '../../../services/mesher/samples/bracket.step', '../out/native-mesh/trace.json', '../out/native-geometry/trace.json',
]

self.addEventListener('install', (e) => e.waitUntil(caches.open(CACHE).then((c) => c.addAll(ASSETS)).then(() => self.skipWaiting())))
self.addEventListener('activate', (e) => e.waitUntil(self.clients.claim()))
self.addEventListener('fetch', (e) => {
  e.respondWith(caches.match(e.request, { ignoreSearch: true }).then((hit) => hit ?? fetch(e.request)))
})
