/// <reference types="vitest/config" />
import { defineConfig, type Plugin } from 'vite';
import { API_HEADERS, META_CSP } from './csp.ts';
import { wspMockApi } from './mock/vite-plugin.ts';

function cspMeta(): Plugin {
  return {
    name: 'wsp-csp-meta',
    apply: 'build',
    transformIndexHtml() {
      return [
        {
          tag: 'meta',
          attrs: { 'http-equiv': 'Content-Security-Policy', content: META_CSP },
          injectTo: 'head-prepend',
        },
      ];
    },
  };
}

const useMock = process.env.WSP_MOCK !== '0';
const apiTarget = process.env.WSP_API ?? 'http://127.0.0.1:8737'; // `wsp serve` default

export default defineConfig({
  base: '/',
  plugins: [cspMeta(), ...(useMock ? [wspMockApi()] : [])],
  server: {
    host: '127.0.0.1',
    port: 5173,
    ...(useMock ? {} : { proxy: { '/v1': { target: apiTarget, changeOrigin: false } } }),
  },
  preview: {
    host: '127.0.0.1',
    port: 4173,
    // The API's own headers (csp.ts); the built index.html carries the meta policy as well, so the
    // mock e2e runs under both, as a reader's browser does. The mock's /v1 answers send them too
    // (mock/vite-plugin.ts).
    headers: { ...API_HEADERS },
    ...(useMock ? {} : { proxy: { '/v1': { target: apiTarget, changeOrigin: false } } }),
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    target: 'es2022',
    assetsInlineLimit: 0,
    modulePreload: { polyfill: false },
    sourcemap: false,
    reportCompressedSize: false,
    rolldownOptions: {
      output: {
        // The map code shared by the Atlas and the weather page (MapLibre, the Protomaps styles,
        // the Atlas's style builder) in one chunk with a stable name: it loads only with a map, and
        // scripts/check-bundle.mjs counts it against the map budget.
        codeSplitting: {
          groups: [
            {
              name: 'maplibre',
              test: /node_modules[\\/](maplibre-gl|@protomaps)[\\/]|src[\\/]atlas[\\/]style\.ts/,
            },
          ],
        },
      },
    },
  },
  test: {
    environment: 'jsdom',
    include: ['tests/**/*.test.ts'],
  },
});
