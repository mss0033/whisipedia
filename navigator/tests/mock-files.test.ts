// @vitest-environment node
import { readFileSync } from 'node:fs';
import { inflateSync } from 'node:zlib';
import { describe, expect, it } from 'vitest';
import {
  fileBinary,
  PDF_FILE_CSP,
  PDF_ORIGINALS,
  parseRange,
  SHEETS,
  sheetLevels,
  sheetTileColour,
  toneWav,
} from '../mock/files.ts';
import { levelSize, parsePyramid, tilePath, tileRect } from '../src/zoom/maths.ts';

const STORED = '/v1/files/wsp%3Aopenstax%2Fpdf-harbours';

describe('the mock serves PDFs as the API does', () => {
  it('a stored original answers ranges like FileResponse', () => {
    const whole = fileBinary(STORED, undefined)!;
    expect(whole.status).toBe(200);
    expect(whole.headers['Accept-Ranges']).toBe('bytes');
    expect(whole.headers['Content-Type']).toBe('application/pdf');
    const size = whole.body!.length;
    expect(whole.headers['Content-Length']).toBe(String(size));
    expect(whole.body!.subarray(0, 5).toString()).toBe('%PDF-');

    const first = fileBinary(STORED, 'bytes=0-0')!;
    expect(first.status).toBe(206);
    expect(first.headers['Content-Range']).toBe(`bytes 0-0/${size}`);
    expect(first.body!.length).toBe(1);

    const tail = fileBinary(STORED, 'bytes=-10')!;
    expect(tail.headers['Content-Range']).toBe(`bytes ${size - 10}-${size - 1}/${size}`);
    expect(fileBinary(STORED, `bytes=${size}-`)!.status).toBe(416);
    expect(fileBinary(STORED, 'bytes=0-1,5-6')!.status).toBe(416);
  });

  it('an archive’s PDF is sent in ranges, as the asset route sends it', () => {
    const url = '/v1/assets/openstax/1/books/outline.pdf';
    const whole = fileBinary(url, undefined)!;
    expect(whole.status).toBe(200);
    expect(whole.headers['Accept-Ranges']).toBe('bytes');
    expect(whole.headers.ETag).toMatch(/^".+"$/);
    const size = whole.body!.length;
    const first = fileBinary(url, 'bytes=0-0')!;
    expect(first.status).toBe(206);
    expect(first.headers['Content-Range']).toBe(`bytes 0-0/${size}`);
    expect(first.body!.length).toBe(1);
    expect(fileBinary(url, 'bytes=0-1,5-6')!.status).toBe(416);
    // A padded one is from a server that cannot send pieces: whole, whatever is asked.
    const big = fileBinary('/v1/assets/openstax/1/books/big-2.pdf', 'bytes=0-0')!;
    expect(big.status).toBe(200);
    expect(big.headers['Accept-Ranges']).toBeUndefined();
  });

  it('the recordings are real, typed, and sent in ranges', () => {
    const tone = fileBinary('/v1/assets/openstax/1/media/tone.wav', undefined)!;
    expect(tone.headers['Content-Type']).toBe('audio/wav');
    expect(tone.headers['Content-Disposition']).toMatch(/^inline;/);
    expect(tone.body!.length).toBe(44 + 20 * 8000);
    expect(tone.body!.subarray(0, 4).toString('latin1')).toBe('RIFF');
    expect(tone.body!.subarray(8, 16).toString('latin1')).toBe('WAVEfmt ');
    expect(tone.body!.readUInt32LE(4)).toBe(tone.body!.length - 8);
    expect(tone.body!.readUInt32LE(40)).toBe(20 * 8000);
    expect(toneWav(1).length).toBe(44 + 8000);
    const part = fileBinary('/v1/assets/openstax/1/media/tone.wav', 'bytes=44-99')!;
    expect(part.status).toBe(206);
    expect(part.headers['Content-Range']).toBe(`bytes 44-99/${tone.body!.length}`);
    expect(part.body!.equals(tone.body!.subarray(44, 100))).toBe(true);
    const clip = fileBinary('/v1/assets/openstax/1/media/clip.webm', 'bytes=0-3')!;
    expect(clip.headers['Content-Type']).toBe('video/webm');
    expect([...clip.body!]).toEqual([0x1a, 0x45, 0xdf, 0xa3]); // EBML: a Matroska container
    const vtt = fileBinary('/v1/assets/openstax/1/media/clip.en.vtt', 'bytes=0-3')!;
    expect(vtt.status).toBe(200); // text is read whole, and saved rather than shown
    expect(vtt.headers['Content-Disposition']).toMatch(/^attachment;/);
    expect(vtt.body!.toString().startsWith('WEBVTT')).toBe(true);
    // Not held: the JSON handler answers (404).
    expect(fileBinary('/v1/assets/openstax/1/media/missing.mp3', undefined)).toBeNull();
    expect(fileBinary('/v1/assets/openstax/1/media/constructor', undefined)).toBeNull();
  });

  it('a padded PDF is the size its name says, still a PDF, and never held whole', () => {
    const big = fileBinary('/v1/assets/openstax/1/books/big-2.pdf', undefined)!;
    expect(big.body).toBeUndefined();
    const pieces = [...big.pieces!()];
    const bytes = Buffer.concat(pieces);
    expect(bytes.length).toBe(Number(big.headers['Content-Length']));
    expect(bytes.length).toBeGreaterThan(2 * 1024 * 1024);
    expect(bytes.subarray(0, 5).toString()).toBe('%PDF-');
    expect(bytes.subarray(-6).toString()).toBe('%%EOF\n');
    // The cross-reference table points at the objects.
    const xref = Number(/startxref\n(\d+)\n%%EOF/.exec(bytes.subarray(-64).toString('latin1'))![1]);
    expect(bytes.subarray(xref, xref + 4).toString()).toBe('xref');
    // The zeros are one shared buffer, a MiB at a time.
    expect(pieces[1]).toBe(pieces[2]);
    // Asking for 300 MiB builds nothing until the pieces are read.
    const huge = fileBinary('/v1/assets/openstax/1/books/big-300.pdf', undefined)!;
    expect(Number(huge.headers['Content-Length'])).toBeGreaterThan(300 * 1024 * 1024);
    expect(fileBinary('/v1/assets/openstax/1/books/big-999.pdf', undefined)).toBeNull();
    expect(fileBinary('/v1/assets/openstax/1/books/big-0.pdf', undefined)).toBeNull();
  });

  it('anything else is not its business', () => {
    expect(fileBinary('/v1/files/wsp%3Aopenstax%2Fnope', undefined)).toBeNull();
    expect(fileBinary('/v1/assets/openstax/1/books/nope.pdf', undefined)).toBeNull();
    // Encoded or plain, a name cannot climb out of the fixtures (broken.pdf is one of them).
    expect(fileBinary('/v1/assets/openstax/1/..%2Fpdf%2Fbroken.pdf', undefined)).toBeNull();
    expect(fileBinary('/v1/assets/openstax/1/..%2F..%2Fpackage.pdf', undefined)).toBeNull();
    expect(fileBinary('/v1/files/%E0%A4%A', undefined)).toBeNull();
    expect(fileBinary('/v1/sources', undefined)).toBeNull();
    expect(Object.keys(PDF_ORIGINALS)).toHaveLength(5);
  });

  it('a PDF carries the API’s own per-file policy, from either route', () => {
    const py = (file: string) =>
      readFileSync(new URL(`../../packages/wsp-api/src/wsp_api/${file}`, import.meta.url), 'utf8');
    expect(py('security.py')).toContain(`ASSET_PDF_CSP = b"${PDF_FILE_CSP}"`);
    expect(py('originals.py')).toContain(`return b"${PDF_FILE_CSP}"`);
    for (const path of [STORED, '/v1/assets/openstax/1/books/outline.pdf'])
      expect(fileBinary(path, undefined)!.headers['Content-Security-Policy']).toBe(PDF_FILE_CSP);
  });

  it('parses one range strictly', () => {
    expect(parseRange('bytes=5-9', 100)).toEqual([5, 9]);
    expect(parseRange('bytes=90-', 100)).toEqual([90, 99]);
    expect(parseRange('bytes=90-500', 100)).toEqual([90, 99]);
    expect(parseRange('bytes=9-5', 100)).toBeNull();
    expect(parseRange('bytes=-', 100)).toBeNull();
    expect(parseRange('items=0-1', 100)).toBeNull();
  });
});

describe('the mock serves a map sheet’s tiles as the API does', () => {
  const ID = 'wsp%3Ausgs-topo%2FHI_Puako_349899_1928_62500';
  const get = (rest: string, search = '?v=mock') =>
    fileBinary(`/v1/files/${ID}/${rest}`, undefined, search)!;
  const json = (rest: string) => JSON.parse(get(rest).body!.toString('utf8'));
  /** A PNG's size and the colour of its middle pixel (8-bit RGB, rows unfiltered). */
  const png = (bytes: Buffer) => {
    expect(bytes.subarray(1, 4).toString('latin1')).toBe('PNG');
    const width = bytes.readUInt32BE(16);
    const height = bytes.readUInt32BE(20);
    const length = bytes.readUInt32BE(33);
    const raw = inflateSync(bytes.subarray(41, 41 + length));
    const at = Math.floor(height / 2) * (width * 3 + 1) + 1 + Math.floor(width / 2) * 3;
    return { width, height, middle: [raw[at], raw[at + 1], raw[at + 2]] };
  };

  it('describes the pyramid as the view reads it', () => {
    const answer = get('tiles.json');
    expect(answer.status).toBe(200);
    expect(answer.headers['Content-Type']).toMatch(/^application\/json/);
    const p = parsePyramid(json('tiles.json'), `/v1/files/${ID}/tiles.json`)!;
    expect(p).toMatchObject({ width: 5000, height: 6100, tileSize: 512, levels: 5, dpi: 576 });
    expect(sheetLevels(9432, 11448)).toBe(6); // a real sheet's count, by the API's rule
    expect(sheetLevels(512, 512)).toBe(1);
    expect(levelSize(p, 0).w).toBeLessThanOrEqual(512);
    expect(tilePath(p, { z: 4, x: 9, y: 11 })).toBe(`/v1/files/${ID}/tiles/4/9/11.jpg?v=mock`);
  });

  it('sends each tile as a picture of its own colour, the last column and row narrower', () => {
    const p = parsePyramid(json('tiles.json'), `/v1/files/${ID}/tiles.json`)!;
    for (const t of [
      { z: 0, x: 0, y: 0 },
      { z: 2, x: 1, y: 2 },
      { z: 4, x: 9, y: 11 },
    ]) {
      const answer = get(`tiles/${t.z}/${t.x}/${t.y}.jpg`);
      expect(answer.status).toBe(200);
      expect(answer.headers['Content-Type']).toBe('image/png'); // what the bytes are
      expect(answer.headers['Cache-Control']).toBe('private, max-age=604800');
      expect(answer.headers.ETag).toMatch(/^".+"$/);
      const picture = png(answer.body!);
      const level = levelSize(p, t.z);
      expect(picture.width).toBe(Math.min(512, level.w - t.x * 512));
      expect(picture.height).toBe(Math.min(512, level.h - t.y * 512));
      expect(picture.middle).toEqual(sheetTileColour(t.z, t.x, t.y));
      expect(tileRect(p, t)).not.toBeNull();
    }
    expect(png(get('tiles/4/9/11.jpg').body!)).toMatchObject({ width: 392, height: 468 });
    expect(png(get('preview').body!)).toMatchObject({ width: 410, height: 500 });
    expect(get('preview').headers['Content-Type']).toBe('image/png');
  });

  it('answers 404 outside the pyramid and 422 for an address that is no tile’s', () => {
    for (const outside of ['5/0/0', '4/10/0', '4/0/12', '0/1/0', '9/0/0']) {
      const answer = get(`tiles/${outside}.jpg`);
      expect(answer.status, outside).toBe(404);
      expect(JSON.parse(answer.body!.toString()).error.code).toBe('no_tile');
    }
    // The address as the pyramid gave it, version and all: without it, or with another, no tile.
    expect(get('tiles/0/0/0.jpg').status).toBe(200);
    expect(get('tiles/0/0/0.jpg', '').status).toBe(404);
    expect(get('tiles/0/0/0.jpg', '?v=older').status).toBe(404);
    for (const malformed of [
      '4/x/0.jpg',
      '4/01/0.jpg',
      '10/0/0.jpg',
      '4/0/100.jpg',
      '4/0/0.png',
      '4/-1/0.jpg',
      '4/0.jpg',
    ])
      expect(get(`tiles/${malformed}`).status, malformed).toBe(422);
  });

  it('answers 404 no_tiles for a file that is not a one-page sheet, which still has a preview', () => {
    const other = 'wsp%3Ausgs-topo%2FHI_Kohala_349880_1913_62500';
    expect(SHEETS[decodeURIComponent(other)]).toBeNull();
    const answer = fileBinary(`/v1/files/${other}/tiles.json`, undefined)!;
    expect(answer.status).toBe(404);
    expect(JSON.parse(answer.body!.toString()).error.code).toBe('no_tiles');
    expect(fileBinary(`/v1/files/${other}/preview`, undefined)!.status).toBe(200);
    // A document that is no sheet at all is not this route's.
    expect(fileBinary('/v1/files/wsp%3Aopenstax%2Fpdf-harbours/tiles.json', undefined)).toBeNull();
  });
});
