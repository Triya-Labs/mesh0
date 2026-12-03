/** Build the PWA (default local backend) for the audit: `node tests/agentic/harness/build_pwa.ts <outDir>`, run with
 * cwd apps/web. Uses apps/web/vite.config.ts unchanged and adds one inline module to index.html that exposes the
 * app's api as window.__mesh0QA.api. Nothing in apps/web is written. */
import { resolve } from 'node:path'
import { importWeb, WEB } from './paths.ts'

const outDir = process.argv[2]
if (!outDir) {
  console.error('usage: build_pwa.ts <outDir>')
  process.exit(2)
}

const { build } = await importWeb<{ build: (config: Record<string, unknown>) => Promise<unknown> }>('vite')

const QA_HOOK = "import { api } from '/src/lib/api.ts'\nwindow.__mesh0QA = { api }\n"

await build({
  root: WEB,
  configFile: resolve(WEB, 'vite.config.ts'),
  logLevel: 'warn',
  build: { outDir: resolve(outDir), emptyOutDir: true },
  plugins: [{
    name: 'mesh0-qa-hook',
    // 'pre': before Vite's own HTML pass, so the inline module is bundled like the app's entry
    transformIndexHtml: { order: 'pre', handler: () => [{ tag: 'script', attrs: { type: 'module' }, children: QA_HOOK, injectTo: 'body' }] },
  }],
})
