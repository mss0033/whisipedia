/**
 * The mock's stored files for dev and e2e: PDF fixtures (mock/fixtures/pdf) behind the two routes
 * the API serves PDFs from, each behaving as the real one does.
 *
 * - `/v1/files/<doc id>`: a document's stored original. Sends byte ranges, as Starlette's
 *   FileResponse does (206, Content-Range, Accept-Ranges; 416 past the end).
 * - `/v1/assets/<source>/<generation>/<path>.pdf`: a PDF inside an archive. Ignores Range and sends
 *   the whole file (browse.py's asset route), so the view's whole-file path and its size guard run.
 *   `big-<N>.pdf` is a one-page PDF padded to N MiB, made when asked for.
 */
import { readFileSync } from 'node:fs';

const fixture = (name: string): Buffer =>
  readFileSync(new URL(`./fixtures/pdf/${name}`, import.meta.url));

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

/**
 * The answer for a GET of a stored PDF, or null when the path is not one. Where the mock is simpler
 * than the API: several ranges in one request get 416 (Starlette answers them as multipart), and it
 * is never busy (a spec that needs a 503 routes one in).
 */
export function fileBinary(pathname: string, range: string | undefined): FileAnswer | null {
  const stored = /^\/v1\/files\/([^/]+)$/.exec(pathname);
  if (stored) {
    let id: string;
    try {
      id = decodeURIComponent(stored[1]!);
    } catch {
      return null;
    }
    const name = PDF_ORIGINALS[id];
    if (!name) return null;
    const bytes = fixture(name);
    const headers = { ...PDF_HEADERS, 'Accept-Ranges': 'bytes' };
    if (range === undefined)
      return {
        status: 200,
        headers: { ...headers, 'Content-Length': String(bytes.length) },
        body: bytes,
      };
    const span = parseRange(range, bytes.length);
    if (!span)
      return { status: 416, headers: { ...headers, 'Content-Range': `bytes */${bytes.length}` } };
    const body = bytes.subarray(span[0], span[1] + 1);
    return {
      status: 206,
      headers: {
        ...headers,
        'Content-Length': String(body.length),
        'Content-Range': `bytes ${span[0]}-${span[1]}/${bytes.length}`,
      },
      body,
    };
  }
  const asset = /^\/v1\/assets\/[^/]+\/[^/]+\/(?:.*\/)?([^/]+\.pdf)$/.exec(pathname);
  if (asset) {
    const name = asset[1]!;
    const big = /^big-(\d{1,3})\.pdf$/.exec(name);
    // No Accept-Ranges and no 206: the asset route sends the whole entry.
    const headers = (size: number) => ({
      ...PDF_HEADERS,
      'Content-Length': String(size),
      'Content-Disposition': `inline; filename*=UTF-8''${encodeURIComponent(name)}`,
    });
    if (big) {
      const mib = Number(big[1]);
      if (mib < 1 || mib > BIG_MAX_MIB) return null;
      const made = bigPdf(mib);
      return { status: 200, headers: headers(made.size), pieces: made.pieces };
    }
    // The name is one path segment ending .pdf (the pattern above): it cannot leave the directory.
    let bytes: Buffer;
    try {
      bytes = fixture(name);
    } catch {
      return null; // not a fixture: the JSON handler answers 404
    }
    return { status: 200, headers: headers(bytes.length), body: bytes };
  }
  return null;
}
