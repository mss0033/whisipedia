/// <reference types="vitest/config" />
import { cpSync, createReadStream, existsSync, mkdirSync, readFileSync, statSync } from 'node:fs';
import { join, normalize, resolve, sep } from 'node:path';
import { defineConfig, type Plugin } from 'vite';
import { API_HEADERS, META_CSP } from './csp.ts';
import { wspMockApi } from './mock/vite-plugin.ts';
import { PDF_DATA_DIR, PDFJS_VERSION } from './src/pdf/options.ts';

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

/**
 * pdf.js reads its static data by URL when a PDF needs it: character maps (CJK text), the standard
 * 14 fonts' stand-ins, the JavaScript decoders for JPEG 2000 and JBIG2/CCITT images (the policy
 * forbids compiling the WebAssembly ones, csp.ts) and one ICC profile. They ship from our own
 * origin under a directory named for the pdf.js version, so a new version never reads an old
 * version's cached file: dist/pdfjs-<version>/. The .wasm files and the scripting sandbox
 * (quickjs-eval) are not copied: nothing here may run them. Licence files travel with the data.
 */
const PDFJS_ROOT = new URL('./node_modules/pdfjs-dist/', import.meta.url).pathname;
const PDF_DATA: ReadonlyArray<{ from: string; keep: (name: string) => boolean }> = [
  { from: 'cmaps', keep: () => true },
  { from: 'standard_fonts', keep: () => true },
  { from: 'iccs', keep: () => true },
  {
    from: 'wasm',
    keep: (name) => /_nowasm_fallback\.js$|^LICENSE_(PDFJS_)?(JBIG2|OPENJPEG)$/.test(name),
  },
];

/** The file under node_modules a `/pdfjs-<version>/…` path names, or null (never outside it). */
function pdfDataFile(urlPath: string): string | null {
  const prefix = `/${PDF_DATA_DIR}/`;
  if (!urlPath.startsWith(prefix)) return null;
  let rel: string;
  try {
    rel = normalize(decodeURIComponent(urlPath.slice(prefix.length)));
  } catch {
    return null; // a malformed escape names no file
  }
  const [dir, name, ...deeper] = rel.split(sep);
  const group = PDF_DATA.find((g) => g.from === dir);
  if (!group || !dir || !name || deeper.length || !group.keep(name)) return null;
  const file = join(PDFJS_ROOT, dir, name);
  return existsSync(file) && statSync(file).isFile() ? file : null;
}

function pdfStaticData(): Plugin {
  const installed = JSON.parse(readFileSync(join(PDFJS_ROOT, 'package.json'), 'utf8')).version;
  if (installed !== PDFJS_VERSION)
    throw new Error(
      `pdfjs-dist ${installed} is installed but src/pdf/options.ts says ${PDFJS_VERSION}: the data directory would carry the wrong name`,
    );
  let outDir = 'dist';
  return {
    name: 'wsp-pdf-static-data',
    configResolved(config) {
      outDir = resolve(config.root, config.build.outDir);
    },
    // The dev server (`vite`) has no dist/: serve the same paths from the package.
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        const file = pdfDataFile(new URL(req.url ?? '/', 'http://dev.invalid').pathname);
        if (!file) return next();
        res.setHeader(
          'Content-Type',
          file.endsWith('.js') ? 'text/javascript' : 'application/octet-stream',
        );
        createReadStream(file).pipe(res);
      });
    },
    closeBundle() {
      if (this.meta.watchMode) return; // `vite build --watch` is not used; the dev server serves the data itself
      const to = join(outDir, PDF_DATA_DIR);
      mkdirSync(to, { recursive: true });
      for (const group of PDF_DATA)
        cpSync(join(PDFJS_ROOT, group.from), join(to, group.from), {
          recursive: true,
          filter: (src) => statSync(src).isDirectory() || group.keep(src.split(sep).pop() ?? ''),
        });
      cpSync(join(PDFJS_ROOT, 'LICENSE'), join(to, 'LICENSE'));
    },
  };
}

const useMock = process.env.WSP_MOCK !== '0';
const apiTarget = process.env.WSP_API ?? 'http://127.0.0.1:8737'; // `wsp serve` default

export default defineConfig({
  base: '/',
  plugins: [cspMeta(), pdfStaticData(), ...(useMock ? [wspMockApi()] : [])],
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
        // pdf.js gets no group: it is imported only by src/pdf/pdfview.ts, so it lands in that
        // on-demand chunk (assets/pdfview-*.js) by itself. A group pulled Vite's preload helper,
        // which pdf.js and the first page share, into the PDF chunk, and every page then loaded
        // 600 KB of PDF reader (caught 2026-11-14; scripts/check-bundle.mjs now fails on it).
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
