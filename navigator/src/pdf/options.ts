/**
 * What the PDF view hands to pdf.js, as plain data: no import of the library, so the app can name the
 * limits and tests/pdf-options.test.ts can pin every option without loading 2 MB of parser.
 *
 * Hardening (review of plan B wave 2, F6 item 1), checked against pdfjs-dist 6.5.438's source:
 * - No scripting: the components viewer runs a PDF's JavaScript only when it is given a
 *   `scriptingManager`; `viewerOptions` never has that key (and `isEvalSupported`, which older notes
 *   name, no longer exists in 6.x: pdf.js has no eval path left to switch off).
 * - `enableXfa: false`: XFA forms are a second HTML renderer fed by the file; not needed to read.
 * - `useWasm: false`: the policy forbids compiling WebAssembly (csp.ts). JPEG 2000, JBIG2 and CCITT
 *   images decode through the JavaScript fallbacks the worker imports from `wasmUrl`; ICC colour
 *   conversion (wasm only) is skipped.
 * - `stopAtErrors: false`: a damaged page shows what could be read.
 * - `maxImageSize` and `canvasMaxAreaInBytes` default to "no limit": a hostile or merely huge scan
 *   would allocate without bound in the tab. Both are bounded here.
 * - Annotations are drawn (links work) but forms are not interactive (`annotationMode` 1, not 2).
 */

/** The installed pdfjs-dist version: names the static data directory. Checked against the package
 * by tests/pdf-options.test.ts and by the copy plugin in vite.config.ts. */
export const PDFJS_VERSION = '6.5.438';

/** dist/ directory with the character maps, standard fonts, fallback decoders and ICC profile. */
export const PDF_DATA_DIR = `pdfjs-${PDFJS_VERSION}`;

/** One range request: 256 KiB. A request holds one of the API's 8 transfer slots while it streams. */
export const RANGE_CHUNK = 262144;

/**
 * Largest single image decoded, in pixels (width x height). A larger one is left out of the page
 * (pdf.js draws nothing for it and warns). 128 megapixels is a 600 dpi A2 sheet; map sheets beyond
 * that are shown as the library's own preview picture, not in this view.
 */
export const MAX_IMAGE_PIXELS = 128 * 1024 * 1024;

/**
 * An image larger than this many bytes (4 per pixel: 16 megapixels) is scaled down in the worker
 * before it is drawn, instead of being handed to the page at full size. Must stay under 2^31:
 * pdf.js shifts it as a 32-bit integer.
 */
export const MAX_CANVAS_BYTES = 64 * 1024 * 1024;

/** Largest page canvas on screen, in pixels: beyond it pdf.js zooms with CSS and draws the visible
 * part in a second canvas. (pdf.js's own default is 32 megapixels.) */
export const MAX_PAGE_PIXELS = 16 * 1024 * 1024;

/**
 * A PDF the server cannot send in pieces is read whole into memory. Up to this size it is read
 * without asking; above it the reader is told the size and chooses.
 */
export const WHOLE_FILE_ASK = 32 * 1024 * 1024;

/** Above this the view never reads a whole file: the tab would hold it twice (bytes and parse). */
export const WHOLE_FILE_MAX = 256 * 1024 * 1024;

/**
 * A file read by ranges is never fetched whole, but pdf.js sets memory aside for its full length
 * and, when its cross-reference table is damaged, reads all of it to rebuild one. Above this size
 * the reader is asked first.
 */
export const RANGE_FILE_ASK = 256 * 1024 * 1024;

/** Above this the view does not open a file at all. */
export const RANGE_FILE_MAX = 1024 * 1024 * 1024;

/**
 * Most pages a file may say it has. The view makes a holder for every page before it draws one,
 * and a file can claim any number in a few bytes (a page tree whose `/Count` lies): 200,000 claimed
 * pages took 200 MB, three million hung the tab (verification, 2026-11-27). The longest real
 * documents of the library are a few thousand pages.
 */
export const MAX_PAGES = 20000;

export interface PdfDataUrls {
  cMapUrl: string;
  standardFontDataUrl: string;
  wasmUrl: string;
  iccUrl: string;
}

/** Where the static data lives: absolute URLs on our own origin (the worker resolves them). */
export function dataUrls(origin: string): PdfDataUrls {
  const base = `${origin.replace(/\/+$/, '')}/${PDF_DATA_DIR}/`;
  return {
    cMapUrl: `${base}cmaps/`,
    standardFontDataUrl: `${base}standard_fonts/`,
    wasmUrl: `${base}wasm/`,
    iccUrl: `${base}iccs/`,
  };
}

/**
 * The exact options for `getDocument`. The bytes come from `range` (a PDFDataRangeTransport fed by
 * our own checked requests, load.ts) or from `data`; never from a URL pdf.js would fetch by itself.
 * `worker` is the explicit PDFWorker (never pdf.js's own).
 */
export function documentOptions<W>(
  source: { range: object } | { data: Uint8Array },
  worker: W,
  origin: string,
) {
  return {
    ...source,
    ...('range' in source
      ? {
          rangeChunkSize: RANGE_CHUNK,
          // Only what a page needs is asked for: no read-ahead through the rest of the file.
          disableAutoFetch: true,
          disableStream: true,
        }
      : {}),
    worker,
    ...dataUrls(origin),
    cMapPacked: true,
    // A font the file does not carry is drawn with an installed one where there is a match, else
    // with the stand-in under standardFontDataUrl (our origin). Off, a CJK font that is not
    // embedded has nothing to be drawn with: no stand-ins ship for those.
    useSystemFonts: true,
    useWasm: false,
    enableXfa: false,
    stopAtErrors: false,
    maxImageSize: MAX_IMAGE_PIXELS,
    canvasMaxAreaInBytes: MAX_CANVAS_BYTES,
    // Pages are drawn on the page's own thread. pdf.js 6.5 can draw in a second worker, but only
    // when given that worker's script; none is shipped, and this says so rather than relying on it.
    disableWorkerRendering: true,
    // No hardware or WebGPU paths, no debugger hooks: defaults, stated so a change shows in review.
    enableHWA: false,
    enableWebGPU: false,
    pdfBug: false,
  };
}

/** pdf.js constants the viewer options use (pdfjs-dist `AnnotationMode`, viewer `TextLayerMode`). */
export const ANNOTATION_MODE_ENABLE = 1; // drawn, links live; 2 would make form fields editable
export const TEXT_LAYER_ENABLE = 1;
export const ANNOTATION_EDITOR_DISABLE = -1;

/** The exact options for the components `PDFViewer`, less the DOM nodes and services. */
export function viewerOptions<T extends object>(parts: T) {
  return {
    ...parts,
    textLayerMode: TEXT_LAYER_ENABLE,
    annotationMode: ANNOTATION_MODE_ENABLE,
    annotationEditorMode: ANNOTATION_EDITOR_DISABLE,
    // pdf.js makes an <img> for a note without a drawing of its own, at this prefix + a name the
    // file chooses: with '' that was a request to any path of our origin the file cared to name
    // (`/Name /..#2Fv1#2Fsearch…`), although the note itself is hidden. As a `data:` address it is
    // an empty picture and no request at all.
    imageResourcesPath: 'data:,',
    maxCanvasPixels: MAX_PAGE_PIXELS,
    enableDetailCanvas: true,
    // Text that looks like a URL is not turned into a link: only the file's own link annotations
    // are links, and those go through the app (PdfLinks).
    enableAutoLinking: false,
    // The document's "no copying" flag is not ours to enforce on a public file.
    enablePermissions: false,
    removePageBorders: true,
    supportsPinchToZoom: false,
    imagesRightClickMinSize: -1,
  };
}
