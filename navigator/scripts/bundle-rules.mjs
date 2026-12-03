// The bundle budget and offline rules for navigator/dist, as a function of the files: the command
// (check-bundle.mjs) reads dist/ and prints; tests/bundle-rules.test.ts feeds it made-up bundles.
// - JS and CSS gzip totals per class, each under its budget
// - no references to remote origins (CDNs, fonts, analytics)
// - no inline scripts/styles or eval in the shipped HTML/JS (CSP default-src 'self')
// - nothing meant to load on demand is loaded by the first page
import { gzipSync } from 'node:zlib';

export const BUDGET = { js: 150 * 1024, css: 40 * 1024 };
// The maps (MapLibre GL and its worker, the Atlas, the weather page) load only on wsp://atlas and
// wsp://weather: their own budget.
export const MAP_CHUNK = /^assets\/(atlas-map|weather-view|maplibre|maplibre-gl-worker)-/;
export const MAP_BUDGET = { js: 500 * 1024, css: 16 * 1024 };
// TeX typesetting (Temml) loads only for a page with formulas written as TeX: its own budget.
export const TEX_CHUNK = /^assets\/(texrender|temml)-/;
export const TEX_BUDGET = { js: 120 * 1024 };
// The PDF view (src/pdf: pdf.js, its viewer components, the view itself, and the parser's worker)
// loads only when a reader opens a PDF: its own budget. 620 KB: the review's figure (pdf.js 136 +
// worker 378 + components 72 + own code, gzip); the "legacy" builds shipped (src/pdf/lib.ts) measure
// 603 KB once Vite has minified them. The stylesheet is written by hand (styles/pdf.css): 6 KB.
export const PDF_CHUNK = /^assets\/(pdfview|pdf\.worker\.min)-/;
export const PDF_BUDGET = { js: 620 * 1024, css: 6 * 1024 };
// The sheet view (src/zoom: a map sheet's scan panned and zoomed on a canvas, our own code with no
// library under it) loads only when a reader asks to zoom into a sheet: its own budget. 15 KB: the
// review's figure for an own viewer (OpenSeadragon would have been 110 KB, and writes a <style>
// the policy refuses). Its stylesheet is a page of rules.
export const ZOOM_CHUNK = /^assets\/zoomview-/;
export const ZOOM_BUDGET = { js: 15 * 1024, css: 3 * 1024 };
// pdf.js's static data, copied by vite.config.ts to dist/pdfjs-<version>/: character maps, fonts,
// an ICC profile, licences, and exactly two scripts, the JavaScript decoders for JPEG 2000 and
// JBIG2/CCITT images that the worker imports when a page holds such an image (the policy forbids
// compiling the WebAssembly ones). They are fetched per image kind, never by a page without one, so
// they have a line of their own rather than a share of the first page's 150 KB. Everything in the
// directory is still scanned for remote URLs and eval like any other script.
export const PDF_DATA = /^pdfjs-\d+\.\d+\.\d+\//;
export const PDF_DATA_SCRIPTS = /^pdfjs-\d+\.\d+\.\d+\/wasm\/(openjpeg|jbig2)_nowasm_fallback\.js$/;
export const PDF_DATA_BUDGET = { js: 150 * 1024 };
// The data is read with fetch() as bytes, never run or framed. Only these kinds may be there.
export const PDF_DATA_FILES =
  /^pdfjs-\d+\.\d+\.\d+\/(LICENSE|cmaps\/(LICENSE|[\w-]+\.bcmap)|standard_fonts\/(LICENSE_\w+|[\w-]+\.(pfb|ttf))|iccs\/(LICENSE|[\w-]+\.icc)|wasm\/(LICENSE_\w+|(openjpeg|jbig2)_nowasm_fallback\.js))$/;

// XML namespace identifiers are not fetched.
export const ALLOWED_URLS = [/^http:\/\/www\.w3\.org\//];
// MapLibre's inert strings: licence and issue references in comments, the `.invalid` base it parses
// relative URLs against, an error message's help link, and its default attribution link (the Atlas
// replaces it). None is fetched.
export const MAP_ALLOWED_URLS = [
  /^https:\/\/github\.com\/(maplibre|mapbox)\/[\w.-]+\/(blob|issues)\//,
  /^https:\/\/maplibre\.invalid\//,
  /^https:\/\/wiki\.openstreetmap\.org\/wiki\/This_map_requires_WebGL/,
  /^https:\/\/maplibre\.org\/$/,
];
// MapLibre's importScriptInWorkers() falls back to eval; the Atlas never calls it.
export const MAP_ALLOWED_EVAL = /else globalThis\.eval\(\w\)\}/;
// pdf.js's inert strings, each matched whole. None is fetched:
export const PDF_ALLOWED_URLS = [
  // core-js (the legacy build's fill-ins) records its version, source and licence in a table.
  /^https:\/\/github\.com\/zloirock\/core-js(\/blob\/v\d+\.\d+\.\d+\/LICENSE)?$/,
  // Bases pdf.js parses a possibly relative URL against, to read its parts.
  /^https:\/\/foo\.bar\/?$/,
  /^http:\/\/example\.com\/?$/,
  // XML namespace identifiers: XUL (a Firefox check), XFA forms, XMP metadata, XFDF.
  /^http:\/\/www\.mozilla\.org\/keymaster\/gatekeeper\/there\.is\.only\.xul$/,
  /^http:\/\/www\.xfa\.org\/schema\/[\w./-]+$/,
  /^http:\/\/ns\.adobe\.com\/(xmpmeta|xfdf|xdp)\/[\w./-]*$/,
];
// core-js finds the global object with `check(globalThis) || … || (function(){return this})() ||
// Function('return this')()`. `globalThis` exists in every browser that can load a module, so the
// chain stops at its first link; were the last link ever reached, the policy would refuse it (no
// 'unsafe-eval') rather than run it. Only this exact idiom is let through, and only in PDF chunks.
export const PDF_ALLOWED_EVAL = /\|\|Function\((["'`])return this\1\)\(\)/g;
// eval(…), new Function(…), and Function("…") called on a string without `new`.
export const EVAL = /\beval\s*\(|new\s+Function\s*\(|\bFunction\s*\(\s*["'`]/;

const kb = (n) => `${(n / 1024).toFixed(1)} KB`;

/** Which on-demand class a dist path belongs to, or null for the first page's own. */
export function onDemandClass(rel) {
  if (MAP_CHUNK.test(rel)) return 'map';
  if (TEX_CHUNK.test(rel)) return 'tex';
  if (PDF_CHUNK.test(rel)) return 'pdf';
  if (PDF_DATA.test(rel)) return 'pdf-data';
  if (ZOOM_CHUNK.test(rel)) return 'zoom';
  return null;
}

/**
 * Check a bundle. `files` is [{ rel, buf }] with `rel` relative to dist/ (forward slashes);
 * `whole` says they are a complete build, which must then hold every chunk meant to be apart.
 * Returns the errors, the gzip totals per class and a row per file.
 */
export function checkBundle(files, { whole = false } = {}) {
  const errors = [];
  const totals = {
    main: { js: 0, css: 0 },
    map: { js: 0, css: 0 },
    tex: { js: 0, css: 0 },
    pdf: { js: 0, css: 0 },
    'pdf-data': { js: 0, css: 0 },
    zoom: { js: 0, css: 0 },
  };
  const rows = [];
  const texts = new Map();

  for (const { rel, buf } of files) {
    const ext = rel.split('.').pop();
    const gz = gzipSync(buf, { level: 9 }).length;
    const cls = onDemandClass(rel);
    const sums = totals[cls ?? 'main'];
    if (ext === 'js') sums.js += gz;
    if (ext === 'css') sums.css += gz;
    rows.push([rel, buf.length, gz]);

    // A script under another extension would be neither counted nor scanned; WebAssembly cannot
    // run under the policy, so shipping it would be dead weight or a sign the policy was loosened.
    if (ext === 'mjs' || ext === 'cjs')
      errors.push(`${rel}: a script that is not .js is not counted or scanned; emit it as .js`);
    if (ext === 'wasm') errors.push(`${rel}: WebAssembly cannot run under the policy`);
    if (cls === 'pdf-data') {
      if (!PDF_DATA_FILES.test(rel)) errors.push(`${rel}: not a kind of file the PDF data holds`);
      if (ext === 'js' && !PDF_DATA_SCRIPTS.test(rel))
        errors.push(`${rel}: only the two fallback decoders may be scripts in the PDF data`);
    }

    if (['js', 'css', 'html', 'svg', 'json'].includes(ext)) {
      const text = buf.toString('utf8');
      texts.set(rel, text);
      const pdf = cls === 'pdf' || cls === 'pdf-data';
      for (const m of text.matchAll(/\b(?:https?:)?\/\/[a-z0-9.-]+\.[a-z]{2,}[^\s"'`)]*/gi)) {
        const url = m[0];
        if (!/^https?:/i.test(url)) continue;
        if (ALLOWED_URLS.some((re) => re.test(url))) continue;
        if (cls === 'map' && MAP_ALLOWED_URLS.some((re) => re.test(url))) continue;
        if (pdf && PDF_ALLOWED_URLS.some((re) => re.test(url))) continue;
        // Fixture/example text in mock data never ships; anything else is a leak.
        errors.push(`${rel}: remote URL reference ${url}`);
      }
      if (ext === 'css' && /@import\s+url\(\s*['"]?https?:/i.test(text))
        errors.push(`${rel}: remote @import`);
      if (ext === 'css' && pdf && /url\(/i.test(text))
        errors.push(`${rel}: the PDF stylesheet loads a file (url(…)); it is written to need none`);
      if (ext === 'css' && cls === 'zoom' && /url\(/i.test(text))
        errors.push(`${rel}: the sheet view's stylesheet loads a file (url(…)); it needs none`);
      if (ext === 'js') {
        let code = text;
        if (cls === 'map') code = code.replace(MAP_ALLOWED_EVAL, '');
        if (cls === 'pdf') code = code.replace(PDF_ALLOWED_EVAL, '');
        if (EVAL.test(code)) errors.push(`${rel}: eval/new Function`);
      }
      if (ext === 'html') {
        for (const m of text.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script>/gi)) {
          if (!/\bsrc=/.test(m[1]) || m[2].trim()) errors.push(`${rel}: inline <script>`);
        }
        if (/<style\b/i.test(text)) errors.push(`${rel}: inline <style>`);
        if (/\sstyle=/i.test(text)) errors.push(`${rel}: inline style attribute`);
        if (/\son[a-z]+=/i.test(text)) errors.push(`${rel}: inline event handler`);
        if (rel === 'index.html' && !/Content-Security-Policy/.test(text))
          errors.push(`${rel}: missing CSP meta`);
      }
    }
  }

  // The map, TeX, PDF and sheet-view chunks load only with a map, a formula, a PDF or a sheet the
  // reader zooms into. If the first page names
  // one, a module the whole app needs was bundled into it (2026-11-13: the place rows' imports went
  // into the MapLibre chunk, and every page loaded 1.1 MB before it could start). The same when a
  // script the first page loads imports one statically (2026-11-14: Vite's preload helper went into
  // the PDF chunk and the entry script imported it from there; index.html never named it).
  const index = texts.get('index.html');
  if (index !== undefined) {
    const first = [...index.matchAll(/(?:src|href)="\/?(assets\/[^"]+)"/g)].map((m) => m[1]);
    const seen = new Set();
    const queue = [...first];
    while (queue.length) {
      const rel = queue.shift();
      if (seen.has(rel)) continue;
      seen.add(rel);
      if (onDemandClass(rel)) {
        errors.push(`index.html: the first page loads ${rel}, a chunk meant to load on demand`);
        continue;
      }
      const text = rel.endsWith('.js') ? texts.get(rel) : undefined;
      if (text === undefined) continue;
      // Static imports and re-exports only: `import("./x.js")` is the on-demand door itself.
      for (const m of text.matchAll(
        /(?:\bimport\s*(?:[\w*${}\s,]+from\s*)?|\bexport\s*(?:\*(?:\s*as\s+[\w$]+\s*)?|\{[^}]*\})\s*from\s*)["'](\.\/[^"']+)["']/g,
      ))
        queue.push(`assets/${m[1].slice(2)}`);
    }
  }

  const over = (label, got, budget) => {
    if (got > budget) errors.push(`${label} over budget: ${kb(got)} > ${kb(budget)}`);
  };
  over('JS', totals.main.js, BUDGET.js);
  over('CSS', totals.main.css, BUDGET.css);
  over('TeX JS', totals.tex.js, TEX_BUDGET.js);
  over('map JS', totals.map.js, MAP_BUDGET.js);
  over('map CSS', totals.map.css, MAP_BUDGET.css);
  over('PDF JS', totals.pdf.js, PDF_BUDGET.js);
  over('PDF CSS', totals.pdf.css, PDF_BUDGET.css);
  over('PDF fallback decoders', totals['pdf-data'].js, PDF_DATA_BUDGET.js);
  over('sheet view JS', totals.zoom.js, ZOOM_BUDGET.js);
  over('sheet view CSS', totals.zoom.css, ZOOM_BUDGET.css);
  // A TeX chunk has no stylesheet of its own and the PDF data has none: either would be uncounted.
  if (totals.tex.css) errors.push('TeX CSS: a stylesheet no budget counts');
  if (totals['pdf-data'].css) errors.push('PDF data CSS: a stylesheet no budget counts');

  // A whole build (the command's dist/, not a test's handful of files) must hold the sheet view
  // as a chunk of its own: were it folded into the first page's script, nothing above would
  // notice, and every page would carry it.
  if (whole && !files.some(({ rel }) => ZOOM_CHUNK.test(rel) && rel.endsWith('.js')))
    errors.push('no assets/zoomview-*.js: the sheet view is not a chunk of its own');

  rows.sort((a, b) => b[2] - a[2]);
  return { errors, totals, rows };
}

/** The report the command prints: the files (data files summed per directory), then the totals. */
export function report({ totals, rows }) {
  const lines = [];
  const data = new Map();
  for (const [rel, raw, gz] of rows) {
    const dir =
      PDF_DATA.test(rel) && !rel.endsWith('.js') ? rel.split('/').slice(0, -1).join('/') : null;
    if (dir) {
      const sum = data.get(dir) ?? [0, 0, 0];
      data.set(dir, [sum[0] + raw, sum[1] + gz, sum[2] + 1]);
    } else
      lines.push(`${rel.padEnd(48)} ${String(raw).padStart(8)} B  ${String(gz).padStart(7)} B gz`);
  }
  for (const [dir, [raw, gz, n]] of data)
    lines.push(
      `${`${dir}/ (${n} data files)`.padEnd(48)} ${String(raw).padStart(8)} B  ${String(gz).padStart(7)} B gz`,
    );
  lines.push('');
  lines.push(`JS  total ${kb(totals.main.js)} gz (budget ${kb(BUDGET.js)})`);
  lines.push(`CSS total ${kb(totals.main.css)} gz (budget ${kb(BUDGET.css)})`);
  lines.push(`TeX JS ${kb(totals.tex.js)} gz (budget ${kb(TEX_BUDGET.js)})`);
  lines.push(
    `Map JS ${kb(totals.map.js)} gz (budget ${kb(MAP_BUDGET.js)}), CSS ${kb(totals.map.css)} gz (budget ${kb(MAP_BUDGET.css)})`,
  );
  lines.push(
    `PDF JS ${kb(totals.pdf.js)} gz (budget ${kb(PDF_BUDGET.js)}), CSS ${kb(totals.pdf.css)} gz (budget ${kb(PDF_BUDGET.css)}), fallback decoders ${kb(totals['pdf-data'].js)} gz (budget ${kb(PDF_DATA_BUDGET.js)})`,
  );
  lines.push(
    `Sheet view JS ${kb(totals.zoom.js)} gz (budget ${kb(ZOOM_BUDGET.js)}), CSS ${kb(totals.zoom.css)} gz (budget ${kb(ZOOM_BUDGET.css)})`,
  );
  return lines.join('\n');
}
