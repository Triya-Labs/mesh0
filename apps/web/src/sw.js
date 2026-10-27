/* mesh0 service worker (template: vite.config.ts fills in the build version and the precache list).
 * - precaches the app shell, gmsh-wasm (~41 MB) and the sample parts so meshing works offline
 * - adds the cross-origin isolation headers gmsh-wasm needs to every response it serves, so the app also works on
 *   static hosts that cannot set headers (after the first load, see main.tsx) */
const VERSION = '__VERSION__'
const PRECACHE = __PRECACHE__
const ISOLATION = __ISOLATION__
const CACHE = `mesh0-${VERSION}`
const SCOPE = self.registration.scope

self.addEventListener('install', (event) => {
  // cache: 'reload' bypasses the HTTP cache, so a host caching index.html or gmsh/*.mjs cannot seed a new version with stale files
  event.waitUntil(caches.open(CACHE).then((c) => c.addAll(PRECACHE.map((p) => new Request(new URL(p, SCOPE).href, { cache: 'reload' })))).then(() => self.skipWaiting()))
})

self.addEventListener('activate', (event) => {
  event.waitUntil((async () => {
    for (const k of await caches.keys()) if (k.startsWith('mesh0-') && k !== CACHE) await caches.delete(k)
    await self.clients.claim()
  })())
})

function isolate(res) {
  if (!res || res.type === 'opaque' || res.status === 0) return res
  const headers = new Headers(res.headers)
  for (const [k, v] of Object.entries(ISOLATION)) headers.set(k, v)
  headers.set('Cross-Origin-Resource-Policy', 'same-origin')
  return new Response(res.body, { status: res.status, statusText: res.statusText, headers })
}

self.addEventListener('fetch', (event) => {
  const req = event.request
  const url = new URL(req.url)
  if (req.method !== 'GET' || url.origin !== self.location.origin || url.pathname.includes('/api/')) return
  if (req.mode === 'navigate') {
    // network first so a new deployment is picked up; the precached shell when offline (SPA routes included)
    event.respondWith(fetch(req).then(isolate).catch(async () => isolate(await caches.match(new URL('./', SCOPE).href, { ignoreVary: true }))))
    return
  }
  event.respondWith((async () => {
    // ignoreVary: module scripts are CORS requests while the precache was filled without an Origin header
    const hit = await caches.match(req, { ignoreSearch: true, ignoreVary: true })
    if (hit) return isolate(hit)
    return isolate(await fetch(req))
  })())
})
