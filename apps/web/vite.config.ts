import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    port: 5173,
    host: true,
    proxy: {
      '/api': { target: process.env.MESH0_API ?? 'http://127.0.0.1:8000', changeOrigin: true },
    },
  },
  worker: { format: 'es' },
  build: {
    chunkSizeWarningLimit: 2000,
  },
})
