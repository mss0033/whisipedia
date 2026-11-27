// @vitest-environment node
import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import {
  dataUrls,
  documentOptions,
  MAX_CANVAS_BYTES,
  MAX_IMAGE_PIXELS,
  MAX_PAGE_PIXELS,
  PDF_DATA_DIR,
  PDFJS_VERSION,
  viewerOptions,
} from '../src/pdf/options.ts';

const ORIGIN = 'http://127.0.0.1:8737';
const DATA = {
  cMapUrl: `${ORIGIN}/pdfjs-6.5.438/cmaps/`,
  standardFontDataUrl: `${ORIGIN}/pdfjs-6.5.438/standard_fonts/`,
  wasmUrl: `${ORIGIN}/pdfjs-6.5.438/wasm/`,
  iccUrl: `${ORIGIN}/pdfjs-6.5.438/iccs/`,
};
const HARDENING = {
  cMapPacked: true,
  useSystemFonts: true,
  useWasm: false,
  enableXfa: false,
  stopAtErrors: false,
  maxImageSize: MAX_IMAGE_PIXELS,
  canvasMaxAreaInBytes: MAX_CANVAS_BYTES,
  disableWorkerRendering: true,
  enableHWA: false,
  enableWebGPU: false,
  pdfBug: false,
};

describe('what the PDF view hands to pdf.js', () => {
  it('names the installed version, pinned exactly', () => {
    const pkg = JSON.parse(readFileSync(new URL('../package.json', import.meta.url), 'utf8'));
    const installed = JSON.parse(
      readFileSync(new URL('../node_modules/pdfjs-dist/package.json', import.meta.url), 'utf8'),
    );
    expect(pkg.dependencies['pdfjs-dist']).toBe(PDFJS_VERSION); // no ^ or ~
    expect(installed.version).toBe(PDFJS_VERSION);
    expect(installed.license).toBe('Apache-2.0');
    expect(PDF_DATA_DIR).toBe('pdfjs-6.5.438');
  });

  it('reads static data from our own origin only', () => {
    expect(dataUrls(`${ORIGIN}/`)).toEqual(DATA);
    for (const url of Object.values(dataUrls(ORIGIN))) {
      expect(new URL(url).origin).toBe(ORIGIN);
      expect(url.endsWith('/')).toBe(true); // pdf.js throws without the trailing slash
    }
  });

  it('getDocument gets exactly these options for a file read by ranges', () => {
    const worker = { the: 'worker' };
    const range = { the: 'transport' };
    const o = documentOptions({ range }, worker, ORIGIN);
    // pdf.js is never given a URL to fetch by itself: every byte comes through our transport.
    expect('url' in o).toBe(false);
    expect(o).toEqual({
      range,
      rangeChunkSize: 262144,
      disableAutoFetch: true,
      disableStream: true,
      worker,
      ...DATA,
      ...HARDENING,
    });
  });

  it('and exactly these for a file held whole', () => {
    const data = new Uint8Array([1, 2, 3]);
    const worker = { the: 'worker' };
    expect(documentOptions({ data }, worker, ORIGIN)).toEqual({
      data,
      worker,
      ...DATA,
      ...HARDENING,
    });
  });

  it('the limits are finite, and nothing switches on scripting, XFA or wasm', () => {
    const o = documentOptions({ data: new Uint8Array() }, null, ORIGIN) as Record<string, unknown>;
    expect(MAX_IMAGE_PIXELS).toBeGreaterThan(0);
    expect(MAX_CANVAS_BYTES).toBeLessThan(2 ** 31); // pdf.js shifts it as a 32-bit integer
    expect(Number.isInteger(MAX_IMAGE_PIXELS) && Number.isInteger(MAX_CANVAS_BYTES)).toBe(true);
    expect(o.maxImageSize).not.toBe(-1);
    expect(o.canvasMaxAreaInBytes).not.toBe(-1);
    // An option pdf.js 6.x no longer has must not be passed as if it were a control.
    expect('isEvalSupported' in o).toBe(false);
    expect('enableScripting' in o).toBe(false);
    expect('password' in o).toBe(false);
    expect('httpHeaders' in o).toBe(false);
  });

  it('PDFViewer gets exactly these options: no scripting manager, no forms, no editor', () => {
    const parts = { container: 'c', viewer: 'v', eventBus: 'e', linkService: 'l' };
    const o = viewerOptions(parts);
    expect(o).toEqual({
      ...parts,
      textLayerMode: 1,
      annotationMode: 1,
      annotationEditorMode: -1,
      imageResourcesPath: 'data:,',
      maxCanvasPixels: MAX_PAGE_PIXELS,
      enableDetailCanvas: true,
      enableAutoLinking: false,
      enablePermissions: false,
      removePageBorders: true,
      supportsPinchToZoom: false,
      imagesRightClickMinSize: -1,
    });
    // The components viewer runs a file's JavaScript only when it is handed one of these.
    expect('scriptingManager' in o).toBe(false);
    expect('downloadManager' in o).toBe(false);
  });

  it('the constants are pdf.js’s own values in the installed package', () => {
    const lib = readFileSync(
      new URL('../node_modules/pdfjs-dist/legacy/build/pdf.mjs', import.meta.url),
      'utf8',
    );
    const viewer = readFileSync(
      new URL('../node_modules/pdfjs-dist/legacy/web/pdf_viewer.mjs', import.meta.url),
      'utf8',
    );
    expect(lib).toMatch(/const AnnotationMode = \{\s*DISABLE: 0,\s*ENABLE: 1,\s*ENABLE_FORMS: 2,/);
    expect(lib).toMatch(/const AnnotationEditorType = \{\s*DISABLE: -1,/);
    expect(viewer).toMatch(/const TextLayerMode = \{\s*DISABLE: 0,\s*ENABLE: 1,/);
    expect(viewer).toContain('return !!this._scriptingManager;'); // scripting is on only when given one
    expect(lib).not.toContain('isEvalSupported');
    // Every option name passed is one this version's getDocument reads, in getDocument itself.
    const start = lib.indexOf('function getDocument(src = {})');
    const body = lib.slice(start, lib.indexOf('\nfunction ', start + 10));
    expect(start).toBeGreaterThan(-1);
    expect(body.length).toBeGreaterThan(2000);
    const o = documentOptions({ range: {} }, null, ORIGIN);
    for (const name of [...Object.keys(o), 'data'])
      expect(body, name).toMatch(new RegExp(`src\\.${name}\\b`));
    expect(body).not.toMatch(/src\.length\b/); // not an option here, whatever older notes say
  });
});
