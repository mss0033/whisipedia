// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { flatPng } from '../mock/files.ts';
import { pictureSize } from '../src/zoom/picture.ts';

const bytes = (...parts: Array<number[] | Uint8Array>): Uint8Array =>
  Uint8Array.from(parts.flatMap((p) => [...p]));
/** A JPEG segment: its marker, then a length that counts itself, then its body. */
const segment = (marker: number, body: number[]): number[] => [
  0xff,
  marker,
  (body.length + 2) >> 8,
  (body.length + 2) & 0xff,
  ...body,
];
const SOI = [0xff, 0xd8];
const APP0 = segment(0xe0, [0x4a, 0x46, 0x49, 0x46, 0, 1, 1, 0, 0, 1, 0, 1, 0, 0]);
const DQT = segment(0xdb, [0, ...Array.from({ length: 64 }, () => 1)]);
/** A frame header: 8 bits, height, width, three components. */
const frame = (marker: number, w: number, h: number): number[] =>
  segment(marker, [8, h >> 8, h & 0xff, w >> 8, w & 0xff, 3, 1, 0x11, 0, 2, 0x11, 0, 3, 0x11, 0]);

describe('the size a picture declares, read without decoding it', () => {
  it('reads a baseline JPEG and a progressive one, past the segments before the frame', () => {
    expect(pictureSize(bytes(SOI, APP0, DQT, frame(0xc0, 512, 512)))).toEqual({ w: 512, h: 512 });
    expect(pictureSize(bytes(SOI, APP0, DQT, DQT, frame(0xc2, 392, 468)))).toEqual({
      w: 392,
      h: 468,
    });
    // Extended sequential, and padding bytes before a marker.
    expect(pictureSize(bytes(SOI, [0xff], frame(0xc1, 30_000, 20_000)))).toEqual({
      w: 30_000,
      h: 20_000,
    });
    // A thumbnail's frame inside an application segment is not the picture's: it is skipped whole.
    const exif = segment(0xe1, frame(0xc0, 160, 120));
    expect(pictureSize(bytes(SOI, exif, frame(0xc0, 512, 512)))).toEqual({ w: 512, h: 512 });
  });

  it('reads a PNG', () => {
    expect(pictureSize(flatPng(392, 468, [9, 9, 9]))).toEqual({ w: 392, h: 468 });
    expect(pictureSize(flatPng(1, 1, [0, 0, 0]))).toEqual({ w: 1, h: 1 });
  });

  it('gives nothing for bytes that stop short', () => {
    const whole = bytes(SOI, APP0, DQT, frame(0xc0, 512, 512));
    for (let cut = 0; cut < whole.length - 10; cut += 1)
      expect(pictureSize(whole.subarray(0, cut)), `cut at ${cut}`).toBeNull();
    const png = flatPng(8, 8, [1, 2, 3]);
    for (const cut of [0, 4, 8, 16, 23]) expect(pictureSize(png.subarray(0, cut))).toBeNull();
  });

  it('gives nothing for what is no picture, or no size', () => {
    expect(pictureSize(new Uint8Array(0))).toBeNull();
    expect(pictureSize(new TextEncoder().encode('<html>503 busy</html>'))).toBeNull();
    expect(pictureSize(new TextEncoder().encode('GIF89a\x10\x00\x10\x00'))).toBeNull();
    // A JPEG whose scan comes with no frame before it, one that ends at once, one with a
    // segment too short to be one, one of no width.
    expect(pictureSize(bytes(SOI, segment(0xda, [1, 2, 3]), frame(0xc0, 512, 512)))).toBeNull();
    expect(pictureSize(bytes(SOI, [0xff, 0xd9], frame(0xc0, 512, 512)))).toBeNull();
    expect(pictureSize(bytes(SOI, [0xff, 0xe0, 0, 1], frame(0xc0, 512, 512)))).toBeNull();
    expect(pictureSize(bytes(SOI, frame(0xc0, 0, 512)))).toBeNull();
    expect(pictureSize(bytes(SOI, [0x00, 0x11], frame(0xc0, 512, 512)))).toBeNull();
    // A PNG whose first chunk is not its header.
    const png = Uint8Array.from(flatPng(8, 8, [1, 2, 3]));
    png[12] = 0x74;
    expect(pictureSize(png)).toBeNull();
  });

  it('refuses a JPEG that hides its real frame behind bytes a decoder throws away', () => {
    // FF 00 is no segment: a decoder discards it and reads on, to a frame of 30,000 by 30,000.
    // Stepped over as a segment (by the "length" that follows) it hid that frame, and a second
    // one of 512 by 512 after the end of the image was read instead.
    const frame = (w: number, h: number) => [
      0xff,
      0xc0,
      0x00,
      0x0b,
      8,
      h >> 8,
      h & 255,
      w >> 8,
      w & 255,
      1,
      1,
      0x11,
      0,
    ];
    const real = [...frame(30000, 30000), 0xff, 0xda, 0x00, 0x02, 0x00, 0x00, 0xff, 0xd9];
    const lying = new Uint8Array([
      0xff,
      0xd8,
      0xff,
      0x00,
      0x00,
      real.length + 2,
      ...real,
      ...frame(512, 512),
    ]);
    expect(pictureSize(lying)).toBeNull();
    // Nor is anything else stepped over that is not a table or application data.
    for (const marker of [0xd8, 0xd0, 0xd7, 0x01, 0xdc, 0xde, 0xdf, 0xf0, 0xc8, 0x02]) {
      const odd = new Uint8Array([0xff, 0xd8, 0xff, marker, 0x00, 0x02, ...frame(512, 512)]);
      expect(pictureSize(odd), `marker ${marker.toString(16)}`).toBeNull();
    }
    // What a real file holds before its frame is still read past.
    const plain = new Uint8Array([
      ...[0xff, 0xd8, 0xff, 0xe0, 0x00, 0x04, 1, 2, 0xff, 0xfe, 0x00, 0x03, 9],
      ...[0xff, 0xdb, 0x00, 0x03, 0, 0xff, 0xc4, 0x00, 0x03, 0, 0xff, 0xdd, 0x00, 0x04, 0, 8],
      ...frame(512, 304),
    ]);
    expect(pictureSize(plain)).toEqual({ w: 512, h: 304 });
  });
});
