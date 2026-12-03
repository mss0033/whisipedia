/**
 * How large a picture says it is, read from its first bytes without decoding it. A JPEG of a few
 * kilobytes can declare 30,000 pixels a side, and decoding it to find out would take the gigabytes
 * it claims; the sheet view reads the claim here first and decodes only a tile of the size its
 * pyramid promised (tiles.ts). JPEG (the library's tiles) and PNG (the mock library's) are read;
 * anything else has no size, and is refused.
 */
import type { Size } from './maths.ts';

const PNG = [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a];

const u16 = (b: Uint8Array, at: number): number => (b[at]! << 8) | b[at + 1]!;
const u32 = (b: Uint8Array, at: number): number =>
  b[at]! * 0x1000000 + ((b[at + 1]! << 16) | (b[at + 2]! << 8) | b[at + 3]!);

/** The width and height a JPEG or PNG declares, or null when the bytes are neither or stop short. */
export function pictureSize(bytes: Uint8Array): Size | null {
  if (PNG.every((v, i) => bytes[i] === v)) {
    // The header chunk comes first: its length (13), "IHDR", then width and height.
    if (bytes.length < 24 || u32(bytes, 12) !== 0x49484452) return null;
    const size = { w: u32(bytes, 16), h: u32(bytes, 20) };
    return size.w > 0 && size.h > 0 ? size : null;
  }
  if (bytes[0] !== 0xff || bytes[1] !== 0xd8) return null;
  // A JPEG is a run of segments, each `FF`, a marker, and (for most) a two-byte length that counts
  // itself. The frame header (a "start of frame" marker) holds the size.
  let at = 2;
  while (at + 4 <= bytes.length) {
    if (bytes[at] !== 0xff) return null;
    const marker = bytes[at + 1]!;
    if (marker === 0xff) {
      at += 1; // padding before a marker
      continue;
    }
    const length = u16(bytes, at + 2);
    if (length < 2) return null;
    // Start of frame: C0 to CF, except the tables that share the range (C4, C8, CC).
    if (marker >= 0xc0 && marker <= 0xcf && marker !== 0xc4 && marker !== 0xc8 && marker !== 0xcc) {
      if (length < 7 || at + 9 > bytes.length) return null;
      const size = { w: u16(bytes, at + 7), h: u16(bytes, at + 5) };
      return size.w > 0 && size.h > 0 ? size : null;
    }
    // Before the frame header only these segments are stepped over, by their length: application
    // data (E0-EF), a comment (FE), quantisation (DB), Huffman (C4) and arithmetic (CC) tables, the
    // restart interval (DD). Anything else is refused: a second start of image, the scan, a restart,
    // and above all `FF 00`, which this loop would step over as a segment while a decoder throws
    // it away and reads on. A file built on that difference showed a frame of 512 by 512 here and
    // one of 30,000 by 30,000 to the decoder (2026-12-03 review).
    const skippable =
      (marker >= 0xe0 && marker <= 0xef) ||
      marker === 0xfe ||
      marker === 0xdb ||
      marker === 0xc4 ||
      marker === 0xcc ||
      marker === 0xdd;
    if (!skippable) return null;
    at += 2 + length;
  }
  return null;
}
