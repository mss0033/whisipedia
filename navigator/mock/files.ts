/**
 * The mock's stored files for dev and e2e: PDF fixtures (mock/fixtures/pdf) behind the two routes
 * the API serves PDFs from, each behaving as the real one does.
 *
 * - `/v1/files/<doc id>`: a document's stored original. Sends byte ranges, as Starlette's
 *   FileResponse does (206, Content-Range, Accept-Ranges; 416 past the end).
 * - `/v1/assets/<source>/<generation>/<path>.pdf`: a PDF inside an archive. Read in slices and sent
 *   with ranges, as the asset route does (browse.py `sliced`: 206, Content-Range, Accept-Ranges, an
 *   ETag; one range only, 416 otherwise).
 *   `big-<N>.pdf` is a one-page PDF padded to N MiB, made when asked for, and sent whole whatever
 *   is asked: a server that cannot send pieces, so the view's whole-file path and its size guard run.
 * - `/v1/assets/<source>/<generation>/<path>/<name>` for the recordings of mock/fixtures/media and
 *   the ones made here (`MEDIA`): a tone as a WAV, a short WebM film, captions, and a file that is
 *   no recording under a recording's name. With ranges, as above.
 * - `/v1/files/<doc id>/tiles.json`, `/v1/files/<doc id>/tiles/<z>/<x>/<y>.jpg` and
 *   `/v1/files/<doc id>/preview` for the map sheets of `SHEETS`: the tile pyramid the sheet view
 *   (src/zoom) reads, with the API's bounds and answers (API/tileroutes.py). The pictures are made
 *   here, each tile one flat colour that says which tile it is.
 */
import { readFileSync } from 'node:fs';
import { deflateSync } from 'node:zlib';

const fixture = (name: string): Buffer =>
  readFileSync(new URL(`./fixtures/pdf/${name}`, import.meta.url));

const mediaFixture = (name: string): Buffer =>
  readFileSync(new URL(`./fixtures/media/${name}`, import.meta.url));

/**
 * A real recording made here: `seconds` of a 440 Hz tone, 8-bit mono PCM at 8 kHz in a WAV
 * container (44 bytes of header, then one byte a sample). Twenty seconds are 160 kB.
 */
export function toneWav(seconds: number): Buffer {
  const rate = 8000;
  const n = rate * seconds;
  const out = Buffer.alloc(44 + n);
  out.write('RIFF', 0, 'latin1');
  out.writeUInt32LE(36 + n, 4);
  out.write('WAVEfmt ', 8, 'latin1');
  out.writeUInt32LE(16, 16); // the format chunk's length
  out.writeUInt16LE(1, 20); // PCM
  out.writeUInt16LE(1, 22); // one channel
  out.writeUInt32LE(rate, 24);
  out.writeUInt32LE(rate, 28); // bytes a second
  out.writeUInt16LE(1, 32); // bytes a sample frame
  out.writeUInt16LE(8, 34); // bits a sample
  out.write('data', 36, 'latin1');
  out.writeUInt32LE(n, 40);
  for (let i = 0; i < n; i += 1)
    out[44 + i] = 128 + Math.round(40 * Math.sin((2 * Math.PI * 440 * i) / rate));
  return out;
}

const CAPTIONS = `WEBVTT

00:00:00.000 --> 00:00:04.000
<v Pilot>A test card, and a steady tone.

00:00:04.000 --> 00:00:12.000
The colours <i>move</i>; the tone does not.
`;

/**
 * The mock's recordings by file name: their type, and their bytes when first asked for.
 * `clip.webm` (92 kB, 12 s, 160x120 VP8 with an Opus tone: codecs every Chromium build has) was made
 * once with ffmpeg from its own test sources, nothing recorded:
 *   ffmpeg -f lavfi -i testsrc2=size=160x120:rate=10:duration=12 \
 *     -f lavfi -i sine=frequency=440:sample_rate=48000:duration=12 \
 *     -c:v libvpx -b:v 40k -g 20 -c:a libopus -b:a 16k -ac 1 -map_metadata -1 clip.webm
 */
const MEDIA: Readonly<Record<string, { type: string; make: () => Buffer }>> = {
  'tone.wav': { type: 'audio/wav', make: () => toneWav(20) },
  'clip.webm': { type: 'video/webm', make: () => mediaFixture('clip.webm') },
  'clip.en.vtt': { type: 'text/vtt', make: () => Buffer.from(CAPTIONS, 'utf8') },
  // Held, and no recording: bytes no decoder takes (the "your browser cannot play this" case).
  'noise.mp3': { type: 'audio/mpeg', make: () => Buffer.alloc(4096, 0x5a) },
};
const made = new Map<string, Buffer>();

// What the asset route adds to a file read in slices (browse.py `sliced`).
const ASSET_CACHE = 'public, max-age=31536000, immutable';

/** A file read in slices: whole without a Range, one range with one, 416 for anything else. */
function sliced(
  bytes: Buffer,
  range: string | undefined,
  headers: Record<string, string>,
): FileAnswer {
  const base = { ...headers, 'Accept-Ranges': 'bytes', ETag: `"mock-${bytes.length}"` };
  if (range === undefined)
    return {
      status: 200,
      headers: { ...base, 'Content-Length': String(bytes.length) },
      body: bytes,
    };
  const span = parseRange(range, bytes.length);
  if (!span)
    return { status: 416, headers: { ...base, 'Content-Range': `bytes */${bytes.length}` } };
  const body = bytes.subarray(span[0], span[1] + 1);
  return {
    status: 206,
    headers: {
      ...base,
      'Content-Length': String(body.length),
      'Content-Range': `bytes ${span[0]}-${span[1]}/${bytes.length}`,
    },
    body,
  };
}

/** Stored originals by document id (mock/data.ts gives these documents an `original`). */
export const PDF_ORIGINALS: Readonly<Record<string, string>> = {
  'wsp:openstax/pdf-harbours': 'outline.pdf',
  'wsp:openstax/pdf-tides': 'outline.pdf', // a chapter that starts on the file's second page
  'wsp:openstax/pdf-scans': 'images.pdf',
  'wsp:openstax/pdf-damaged': 'broken.pdf',
  'wsp:openstax/pdf-locked': 'locked.pdf',
};

export interface FileAnswer {
  status: number;
  headers: Record<string, string>;
  body?: Buffer;
  /** A body too large to hold: its pieces in order (used instead of `body`). */
  pieces?: () => Generator<Buffer>;
}

/** The largest padded PDF the mock will make (`big-<N>.pdf`). */
export const BIG_MAX_MIB = 512;
const MIB = 1024 * 1024;

/**
 * One page saying how big the file is, and an unused stream of zeros to make it that big. Returned
 * as its size and its pieces in order, the zeros one MiB at a time from one shared buffer, so a
 * 300 MiB answer the reader refuses on its Content-Length costs the mock nothing.
 */
function bigPdf(mib: number): { size: number; pieces: () => Generator<Buffer> } {
  const padLength = mib * MIB;
  const text = `BT /F1 18 Tf 72 720 Td (A large file: ${mib} MiB.) Tj ET`;
  const small = [
    '<< /Type /Catalog /Pages 2 0 R >>',
    '<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
    '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R ' +
      '/Resources << /Font << /F1 5 0 R >> >> >>',
    `<< /Length ${text.length} >>\nstream\n${text}\nendstream`,
    '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
  ];
  let head = '%PDF-1.7\n';
  const offsets: number[] = [];
  small.forEach((body, i) => {
    offsets.push(head.length);
    head += `${i + 1} 0 obj\n${body}\nendobj\n`;
  });
  offsets.push(head.length);
  head += `6 0 obj\n<< /Length ${padLength} >>\nstream\n`;
  const afterPad = '\nendstream\nendobj\n';
  const xrefAt = head.length + padLength + afterPad.length;
  const rows = offsets.map((o) => `${String(o).padStart(10, '0')} 00000 n \n`).join('');
  const tail =
    `${afterPad}xref\n0 7\n0000000000 65535 f \n${rows}` +
    `trailer\n<< /Size 7 /Root 1 0 R >>\nstartxref\n${xrefAt}\n%%EOF\n`;
  return {
    size: head.length + padLength + tail.length,
    *pieces() {
      yield Buffer.from(head, 'latin1');
      const zeros = Buffer.alloc(MIB);
      for (let i = 0; i < mib; i += 1) yield zeros;
      yield Buffer.from(tail, 'latin1');
    },
  };
}

// The API gives a PDF from either route its own policy in place of the page's (security.py
// `asset_csp`, originals.py `files_csp`): no subresources, and only our own pages may frame it.
// Without it here the mock's page policy (frame-ancestors 'none') would refuse the browser's own
// viewer in a frame, which production allows.
export const PDF_FILE_CSP = "default-src 'none'; frame-ancestors 'self'";
const PDF_HEADERS = {
  'Content-Type': 'application/pdf',
  'Cache-Control': 'no-store',
  'Content-Security-Policy': PDF_FILE_CSP,
};

/** A single `bytes=a-b` range of a file of `size` bytes: [start, end] inclusive, or null. */
export function parseRange(header: string, size: number): [number, number] | null {
  const m = /^bytes=(\d*)-(\d*)$/.exec(header.trim());
  if (!m || (m[1] === '' && m[2] === '')) return null;
  let start: number;
  let end: number;
  if (m[1] === '') {
    start = Math.max(0, size - Number(m[2]));
    end = size - 1;
  } else {
    start = Number(m[1]);
    end = m[2] === '' ? size - 1 : Math.min(Number(m[2]), size - 1);
  }
  return start <= end && start < size ? [start, end] : null;
}

// ------------------------------ map sheets (the sheet view) ------------------------------

export const SHEET_TILE = 512;
/** The version every tile address of the mock carries (`?v=`), as the API's carry the file's. */
export const SHEET_VERSION = 'mock';

/**
 * The mock's map sheets by document id: the pixels of the scan at full detail, or null for a file
 * that has a preview but turns out not to be a one-page sheet (its tiles.json answers 404
 * `no_tiles`). 5000 by 6100 pixels is five levels, the largest ten tiles by twelve with a narrow
 * last column (392 pixels) and row (468).
 */
export const SHEETS: Readonly<
  Record<string, { width: number; height: number; dpi: number } | null>
> = {
  'wsp:usgs-topo/HI_Puako_349899_1928_62500': { width: 5000, height: 6100, dpi: 576 },
  'wsp:usgs-topo/HI_Kohala_349880_1913_62500': null,
};

/** How many levels a sheet has: level 0 is the first that fits one tile (API/tiles.py). */
export function sheetLevels(width: number, height: number): number {
  let levels = 1;
  while (Math.max(width, height) > SHEET_TILE * 2 ** (levels - 1)) levels += 1;
  return levels;
}

/** The colour of tile `z`/`x`/`y`: different for every tile, so a test that reads a pixel of the
 * view knows which tile was drawn there. */
export function sheetTileColour(z: number, x: number, y: number): [number, number, number] {
  return [60 + 35 * z, 40 + 20 * x, 40 + 16 * y];
}

/** The preview's colour: a tile's is never this. */
export const SHEET_PREVIEW_COLOUR: [number, number, number] = [222, 204, 160];

const CRC = new Uint32Array(256).map((_, n) => {
  let c = n;
  for (let k = 0; k < 8; k += 1) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
  return c >>> 0;
});

function pngChunk(type: string, data: Buffer): Buffer {
  const body = Buffer.concat([Buffer.from(type, 'latin1'), data]);
  let crc = 0xffffffff;
  for (const byte of body) crc = CRC[(crc ^ byte) & 0xff]! ^ (crc >>> 8);
  const out = Buffer.alloc(body.length + 8);
  out.writeUInt32BE(data.length, 0);
  body.copy(out, 4);
  out.writeUInt32BE((crc ^ 0xffffffff) >>> 0, body.length + 4);
  return out;
}

/**
 * A PNG of one colour with a darker line round its edge (so tiles can be told apart by eye): 8-bit
 * RGB, every row unfiltered. A 512 pixel tile is under 2 kB. The API's tiles are JPEGs; the view
 * decodes whatever picture it is sent, and the mock says honestly what it sends (`image/png`).
 */
export function flatPng(width: number, height: number, rgb: readonly number[], edge = 3): Buffer {
  const dark = rgb.map((v) => Math.round(v * 0.6));
  const raw = Buffer.alloc((width * 3 + 1) * height);
  for (let y = 0; y < height; y += 1) {
    const row = y * (width * 3 + 1) + 1; // after the row's filter byte (0: none)
    for (let x = 0; x < width; x += 1) {
      const onEdge = x < edge || y < edge || x >= width - edge || y >= height - edge;
      const c = onEdge ? dark : rgb;
      raw[row + x * 3] = c[0]!;
      raw[row + x * 3 + 1] = c[1]!;
      raw[row + x * 3 + 2] = c[2]!;
    }
  }
  const head = Buffer.alloc(13);
  head.writeUInt32BE(width, 0);
  head.writeUInt32BE(height, 4);
  head.set([8, 2, 0, 0, 0], 8); // 8 bits a channel, RGB, no interlace
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    pngChunk('IHDR', head),
    pngChunk('IDAT', deflateSync(raw)),
    pngChunk('IEND', Buffer.alloc(0)),
  ]);
}

const jsonAnswer = (status: number, json: unknown, headers: Record<string, string> = {}) => ({
  status,
  headers: {
    'Content-Type': 'application/json; charset=utf-8',
    'Cache-Control': 'no-store',
    ...headers,
  },
  body: Buffer.from(JSON.stringify(json), 'utf8'),
});
const apiError = (status: number, code: string, message: string) =>
  jsonAnswer(status, { error: { code, message } });

/** The pictures made so far, by address: a tile is drawn once. */
const sheetPictures = new Map<string, Buffer>();

/**
 * The answer for a map sheet's pyramid, one of its tiles or its preview; null when the path is none
 * of those or the document is not one of `SHEETS`. As the API: a level is the sheet halved and
 * rounded up, the last column and row are narrower, a tile outside the pyramid is 404 `no_tile`,
 * and a level, column or row that is not a plain number of one or two digits is 422. `search` is
 * the request's query (`?v=…`). Simpler than
 * the API: never busy (a spec that needs a 503 routes one in), and no 304 for a held tile.
 */
export function sheetAnswer(pathname: string, search = ''): FileAnswer | null {
  const m = /^\/v1\/files\/([^/]+)\/(preview|tiles\.json|tiles\/(.+))$/.exec(pathname);
  if (!m) return null;
  let id: string;
  try {
    id = decodeURIComponent(m[1]!);
  } catch {
    return null;
  }
  if (!Object.hasOwn(SHEETS, id)) return null;
  const sheet = SHEETS[id]!;
  const picture = (key: string, make: () => Buffer, headers: Record<string, string>) => {
    let bytes = sheetPictures.get(key);
    if (!bytes) {
      bytes = make();
      sheetPictures.set(key, bytes);
    }
    return {
      status: 200,
      headers: { 'Content-Type': 'image/png', 'Content-Length': String(bytes.length), ...headers },
      body: bytes,
    };
  };
  if (m[2] === 'preview')
    return picture('preview', () => flatPng(410, 500, SHEET_PREVIEW_COLOUR, 6), {
      'Cache-Control': 'private, max-age=86400',
    });
  if (!sheet) return apiError(404, 'no_tiles', 'only a one-page map sheet has tiles');
  const levels = sheetLevels(sheet.width, sheet.height);
  if (m[2] === 'tiles.json')
    return jsonAnswer(
      200,
      {
        width: sheet.width,
        height: sheet.height,
        tile_size: SHEET_TILE,
        levels,
        dpi: sheet.dpi,
        url_template: `/v1/files/${m[1]}/tiles/{z}/{x}/{y}.jpg?v=${SHEET_VERSION}`,
      },
      { 'Cache-Control': 'private, max-age=86400' },
    );
  const tile = /^([0-9])\/(0|[1-9][0-9]?)\/(0|[1-9][0-9]?)\.jpg$/.exec(m[3] ?? '');
  if (!tile) return apiError(422, 'invalid_request', 'not a tile address');
  const [z, x, y] = [Number(tile[1]), Number(tile[2]), Number(tile[3])];
  const by = 2 ** (levels - 1 - z);
  const w = Math.ceil(sheet.width / by);
  const h = Math.ceil(sheet.height / by);
  if (z >= levels || x * SHEET_TILE >= w || y * SHEET_TILE >= h)
    return apiError(404, 'no_tile', 'the sheet has no such tile');
  // The address the pyramid gave, whole: its version too. (The API answers any version with the
  // tile of the file it has now; the mock is stricter, so a view that rebuilt the address itself
  // or kept one from an older description gets nothing.)
  if (new URLSearchParams(search).get('v') !== SHEET_VERSION)
    return apiError(404, 'no_tile', 'the sheet has no tile of that version');
  const key = `${z}/${x}/${y}`;
  return picture(
    key,
    () =>
      flatPng(
        Math.min(SHEET_TILE, w - x * SHEET_TILE),
        Math.min(SHEET_TILE, h - y * SHEET_TILE),
        sheetTileColour(z, x, y),
      ),
    { 'Cache-Control': 'private, max-age=604800', ETag: `"mock-${key}"` },
  );
}

/**
 * The answer for a GET of a stored PDF, or null when the path is not one. Where the mock is simpler
 * than the API: several ranges in one request get 416 (Starlette answers them as multipart), and it
 * is never busy (a spec that needs a 503 routes one in).
 */
export function fileBinary(
  pathname: string,
  range: string | undefined,
  search = '',
): FileAnswer | null {
  const sheet = sheetAnswer(pathname, search);
  if (sheet) return sheet;
  const stored = /^\/v1\/files\/([^/]+)$/.exec(pathname);
  if (stored) {
    let id: string;
    try {
      id = decodeURIComponent(stored[1]!);
    } catch {
      return null;
    }
    // A map sheet's own file: any PDF serves, the sheet view never reads the file itself.
    const name = Object.hasOwn(SHEETS, id) ? 'outline.pdf' : PDF_ORIGINALS[id];
    if (!name) return null;
    // Starlette's FileResponse: ranges, and its own validator.
    return sliced(fixture(name), range, PDF_HEADERS);
  }
  const asset = /^\/v1\/assets\/[^/]+\/[^/]+\/(?:.*\/)?([^/]+\.pdf)$/.exec(pathname);
  if (asset) {
    const name = asset[1]!;
    const big = /^big-(\d{1,3})\.pdf$/.exec(name);
    const headers = {
      ...PDF_HEADERS,
      'Content-Disposition': `inline; filename*=UTF-8''${encodeURIComponent(name)}`,
    };
    if (big) {
      // No Accept-Ranges and no 206: a server that sends the whole file whatever is asked.
      const mib = Number(big[1]);
      if (mib < 1 || mib > BIG_MAX_MIB) return null;
      const padded = bigPdf(mib);
      return {
        status: 200,
        headers: { ...headers, 'Content-Length': String(padded.size) },
        pieces: padded.pieces,
      };
    }
    // The name is one path segment ending .pdf (the pattern above): it cannot leave the directory.
    let bytes: Buffer;
    try {
      bytes = fixture(name);
    } catch {
      return null; // not a fixture: the JSON handler answers 404
    }
    return sliced(bytes, range, { ...headers, 'Cache-Control': ASSET_CACHE });
  }
  const recording = /^\/v1\/assets\/[^/]+\/[^/]+\/(?:.*\/)?([^/]+)$/.exec(pathname);
  const held = recording && Object.hasOwn(MEDIA, recording[1]!) ? MEDIA[recording[1]!]! : null;
  if (recording && held) {
    const name = recording[1]!;
    let bytes = made.get(name);
    if (!bytes) {
      bytes = held.make();
      made.set(name, bytes);
    }
    const playable = held.type.startsWith('audio/') || held.type.startsWith('video/');
    const headers = {
      'Content-Type': held.type,
      'Cache-Control': ASSET_CACHE,
      'Content-Disposition': `${playable ? 'inline' : 'attachment'}; filename*=UTF-8''${encodeURIComponent(name)}`,
    };
    // Captions are text: read whole, as the asset route reads what is not a recording.
    if (!playable)
      return {
        status: 200,
        headers: { ...headers, 'Content-Length': String(bytes.length) },
        body: bytes,
      };
    return sliced(bytes, range, headers);
  }
  return null;
}
