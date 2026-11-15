#!/usr/bin/env node
// Writes the PDF fixtures the mock API serves (mock/files.ts) and e2e/pdf.spec.ts opens. The PDFs are
// committed; run `node mock/fixtures/pdf/make.mjs` to write them again after a change here.
//
//   outline.pdf   three pages of text in a standard font (not embedded: the view must fetch the
//                 standard font data), page labels i, 1, 2, an outline with one nested entry, an
//                 https link and an in-document link on the first page.
//   images.pdf    one page: a JPEG 2000 image (swatch.jp2, made with Pillow 12.3: 32 x 32, red with a
//                 green ramp), a JBIG2 image and a CCITT Group 4 image (both a 16 x 16 black square,
//                 the bits written by hand below), and two Chinese characters in a font that is not
//                 embedded and is encoded through a predefined CMap (UniGB-UCS2-H).
//   broken.pdf    a PDF header and nothing a parser can use.
//   locked.pdf    outline.pdf's first page encrypted with a user password ("reader"), written by
//                 Ghostscript (not by this script): see the command at the end.
import { readFileSync, writeFileSync } from 'node:fs';

const here = (name) => new URL(name, import.meta.url);

/** A PDF from its objects (index 0 is object 1): body, cross-reference table, trailer. */
function pdf(objects, root = 1) {
  const chunks = [Buffer.from('%PDF-1.7\n%\xE2\xE3\xCF\xD3\n', 'latin1')];
  const offsets = [];
  let at = chunks[0].length;
  objects.forEach((obj, i) => {
    const body = Buffer.isBuffer(obj) ? obj : Buffer.from(obj, 'latin1');
    const chunk = Buffer.concat([
      Buffer.from(`${i + 1} 0 obj\n`, 'latin1'),
      body,
      Buffer.from('\nendobj\n', 'latin1'),
    ]);
    offsets.push(at);
    at += chunk.length;
    chunks.push(chunk);
  });
  const xref = [`xref\n0 ${objects.length + 1}\n0000000000 65535 f \n`];
  for (const o of offsets) xref.push(`${String(o).padStart(10, '0')} 00000 n \n`);
  xref.push(
    `trailer\n<< /Size ${objects.length + 1} /Root ${root} 0 R >>\nstartxref\n${at}\n%%EOF\n`,
  );
  chunks.push(Buffer.from(xref.join(''), 'latin1'));
  return Buffer.concat(chunks);
}

/** A stream object: dictionary entries (without /Length) and the bytes. */
function stream(dict, data) {
  const bytes = Buffer.isBuffer(data) ? data : Buffer.from(data, 'latin1');
  return Buffer.concat([
    Buffer.from(`<< ${dict} /Length ${bytes.length} >>\nstream\n`, 'latin1'),
    bytes,
    Buffer.from('\nendstream', 'latin1'),
  ]);
}

/** Lines of text set from the top of a US Letter page. */
function textPage(lines) {
  const out = ['BT /F1 14 Tf 72 720 Td 18 TL'];
  for (const line of lines) out.push(`(${line.replace(/([()\\])/g, '\\$1')}) Tj T*`);
  out.push('ET');
  return out.join('\n');
}

function outlinePdf() {
  const filler = (word) =>
    Array.from({ length: 12 }, (_, i) => `Line ${i + 1}: the ${word} sails past the lighthouse.`);
  const pages = [
    ['Chapter One: Harbours', 'Whisipedia PDF fixture, first page.', ...filler('schooner')],
    ['Chapter Two: Tides', 'Section 2.1 Spring tides', ...filler('ketch')],
    ['Chapter Three: Lights', 'The last page mentions a lighthouse keeper.', ...filler('cutter')],
  ];
  // 1 catalog, 2 pages, 3 font, 4-6 page, 7-9 content, 10 link (uri), 11 link (goto),
  // 12 outlines, 13 ch1, 14 ch2, 15 sec2.1, 16 ch3
  const page = (n, annots = '') =>
    `<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents ${7 + n} 0 R ` +
    `/Resources << /Font << /F1 3 0 R >> >>${annots} >>`;
  return pdf([
    '<< /Type /Catalog /Pages 2 0 R /Outlines 12 0 R /PageMode /UseOutlines ' +
      '/PageLabels << /Nums [0 << /S /r >> 1 << /S /D >>] >> >>',
    '<< /Type /Pages /Kids [4 0 R 5 0 R 6 0 R] /Count 3 >>',
    '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>',
    page(0, ' /Annots [10 0 R 11 0 R]'),
    page(1),
    page(2),
    stream('', textPage([...pages[0], '', 'Outside link: example.org', 'Jump to Chapter Three'])),
    stream('', textPage(pages[1])),
    stream('', textPage(pages[2])),
    // Line 16 and 17 of the first page (720 - 18 * n).
    '<< /Type /Annot /Subtype /Link /Rect [72 444 260 462] /Border [0 0 0] ' +
      '/A << /S /URI /URI (https://example.org/harbours?x=1) >> >>',
    '<< /Type /Annot /Subtype /Link /Rect [72 426 260 444] /Border [0 0 0] ' +
      '/Dest [6 0 R /Fit] >>',
    '<< /Type /Outlines /First 13 0 R /Last 16 0 R /Count 4 >>',
    '<< /Title (Chapter One: Harbours) /Parent 12 0 R /Next 14 0 R /Dest [4 0 R /Fit] >>',
    '<< /Title (Chapter Two: Tides) /Parent 12 0 R /Prev 13 0 R /Next 16 0 R ' +
      '/First 15 0 R /Last 15 0 R /Count 1 /Dest [5 0 R /Fit] >>',
    '<< /Title (Section 2.1 Spring tides) /Parent 14 0 R /Dest [5 0 R /XYZ 72 710 null] >>',
    '<< /Title (Chapter Three: Lights) /Parent 12 0 R /Prev 14 0 R /Dest [6 0 R /Fit] >>',
  ]);
}

/** Bits (a string of 0 and 1) as bytes, the last byte padded with zeros. */
function bits(s) {
  const out = [];
  for (let i = 0; i < s.length; i += 8)
    out.push(Number.parseInt(s.slice(i, i + 8).padEnd(8, '0'), 2));
  return Buffer.from(out);
}

/**
 * A 16 x 16 all-black bitmap in ITU-T T.6 (Group 4, "MMR") coding. The first line against the white
 * reference line: horizontal mode (001), a white run of 0 (00110101), a black run of 16
 * (0000010111). Each of the next 15 lines repeats the line above: two vertical-0 codes (1, 1). Then
 * the end-of-block mark (000000000001 twice).
 */
const G4_BLACK_16 = bits(`00100110101${'0000010111'}${'11'.repeat(15)}000000000001000000000001`);

const u32 = (n) => {
  const b = Buffer.alloc(4);
  b.writeUInt32BE(n);
  return b;
};

/** The same bitmap as an embedded JBIG2 stream (ITU-T T.88): a page information segment and one
 * immediate generic region coded with MMR. */
function jbig2Black16() {
  const segment = (number, type, data) =>
    Buffer.concat([u32(number), Buffer.from([type, 0x00, 0x01]), u32(data.length), data]);
  const pageInfo = Buffer.concat([u32(16), u32(16), u32(0), u32(0), Buffer.from([0, 0, 0])]);
  const region = Buffer.concat([
    u32(16), // width
    u32(16), // height
    u32(0), // x
    u32(0), // y
    Buffer.from([0x00]), // combination operator: OR
    Buffer.from([0x01]), // generic region flags: MMR
    G4_BLACK_16,
  ]);
  return Buffer.concat([segment(0, 48, pageInfo), segment(1, 38, region)]);
}

function imagesPdf() {
  const image = (extra) => `/Type /XObject /Subtype /Image ${extra}`;
  const content = [
    'BT /F1 14 Tf 72 720 Td (JPEG 2000, JBIG2, CCITT, CJK) Tj ET',
    'q 100 0 0 100 72 580 cm /Jpx Do Q',
    'q 100 0 0 100 222 580 cm /Jb2 Do Q',
    'q 100 0 0 100 372 580 cm /Fax Do Q',
    // U+4E2D U+6587 ("Chinese", zhong wen) as UCS-2 through UniGB-UCS2-H.
    'BT /F2 36 Tf 72 500 Td <4E2D6587> Tj ET',
  ].join('\n');
  return pdf([
    '<< /Type /Catalog /Pages 2 0 R >>',
    '<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
    '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << ' +
      '/Font << /F1 5 0 R /F2 6 0 R >> /XObject << /Jpx 9 0 R /Jb2 10 0 R /Fax 11 0 R >> >> >>',
    stream('', content),
    '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>',
    '<< /Type /Font /Subtype /Type0 /BaseFont /STSong-Light /Encoding /UniGB-UCS2-H ' +
      '/DescendantFonts [7 0 R] >>',
    '<< /Type /Font /Subtype /CIDFontType0 /BaseFont /STSong-Light /FontDescriptor 8 0 R ' +
      '/CIDSystemInfo << /Registry (Adobe) /Ordering (GB1) /Supplement 4 >> /DW 1000 >>',
    '<< /Type /FontDescriptor /FontName /STSong-Light /Flags 6 /FontBBox [-25 -254 1000 880] ' +
      '/ItalicAngle 0 /Ascent 880 /Descent -120 /CapHeight 880 /StemV 93 >>',
    stream(
      image('/Width 32 /Height 32 /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /JPXDecode'),
      readFileSync(here('swatch.jp2')),
    ),
    stream(
      image(
        '/Width 16 /Height 16 /ColorSpace /DeviceGray /BitsPerComponent 1 /Filter /JBIG2Decode',
      ),
      jbig2Black16(),
    ),
    stream(
      image(
        '/Width 16 /Height 16 /ColorSpace /DeviceGray /BitsPerComponent 1 ' +
          '/Filter /CCITTFaxDecode /DecodeParms << /K -1 /Columns 16 /Rows 16 >>',
      ),
      G4_BLACK_16,
    ),
  ]);
}

writeFileSync(here('outline.pdf'), outlinePdf());
writeFileSync(here('images.pdf'), imagesPdf());
writeFileSync(
  here('broken.pdf'),
  '%PDF-1.7\nthis file was cut short before any object was written\n',
);
console.log('wrote outline.pdf, images.pdf, broken.pdf');
console.log(
  'locked.pdf: gs -q -dNOPAUSE -dBATCH -sDEVICE=pdfwrite -dFirstPage=1 -dLastPage=1 ' +
    '-sUserPassword=reader -sOwnerPassword=owner -dEncryptionR=3 -dKeyLength=128 ' +
    '-sOutputFile=locked.pdf outline.pdf',
);
