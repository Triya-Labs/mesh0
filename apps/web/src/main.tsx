import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import '@fontsource/inter/400.css'
import '@fontsource/inter/500.css'
import '@fontsource/inter/600.css'
import '@fontsource/inter/700.css'
import '@fontsource/jetbrains-mono/400.css'
import '@fontsource/jetbrains-mono/500.css'
import './index.css'
import App from './App.tsx'
import { api } from './lib/api'
import { recoverInterrupted } from './local/localApi'

if (api.mode === 'local') {
  void recoverInterrupted().catch(() => undefined)
  if (import.meta.env.PROD && 'serviceWorker' in navigator) {
    // The service worker makes the app installable and offline-capable, and adds the cross-origin isolation headers
    // gmsh-wasm needs. On a host that does not send them itself, the first visit is not isolated yet: reload once
    // the worker controls the page.
    void navigator.serviceWorker.register(`${import.meta.env.BASE_URL}sw.js`).then(async () => {
      if (self.crossOriginIsolated) return
      await navigator.serviceWorker.ready
      const key = 'mesh0-coi-reload'
      if (!sessionStorage.getItem(key)) {
        sessionStorage.setItem(key, '1')
        location.reload()
      }
    }).catch(() => undefined)
  }
}

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
)
