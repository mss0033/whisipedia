// @vitest-environment node
import { describe, expect, it } from 'vitest';
// @ts-expect-error a plain .mjs script without types
import { checkBundle, onDemandClass, PDF_BUDGET } from '../scripts/bundle-rules.mjs';

type File = { rel: string; buf: Buffer };
const file = (rel: string, text: string): File => ({ rel, buf: Buffer.from(text) });
const INDEX = file(
  'index.html',
  '<meta http-equiv="Content-Security-Policy" content="x"><script type="module" src="/assets/index-AAAAAAAA.js"></script>',
);
const errors = (...files: File[]): string[] => checkBundle([INDEX, ...files]).errors;
/** Bytes gzip cannot shrink, to push a class over its budget. */
function noise(n: number): string {
  let s = '';
  let x = 12345;
  while (s.length < n) {
    x = (x * 1103515245 + 12345) & 0x7fffffff;
    s += x.toString(36);
  }
  return s;
}

describe('bundle rules: the PDF view', () => {
  it('sorts the PDF chunks and data into their own classes', () => {
    expect(onDemandClass('assets/pdfview-xQlCs3lA.js')).toBe('pdf');
    expect(onDemandClass('assets/pdfview-2a3_XDBD.css')).toBe('pdf');
    expect(onDemandClass('assets/pdf.worker.min-ClogoeEE.js')).toBe('pdf');
    expect(onDemandClass('pdfjs-6.5.438/wasm/jbig2_nowasm_fallback.js')).toBe('pdf-data');
    expect(onDemandClass('assets/index-AAAAAAAA.js')).toBeNull();
  });

  it('counts the fallback decoders on their own line, not against the first page', () => {
    const big = noise(400 * 1024); // gzips to about 260 KB: over the 150 KB line
    const r = checkBundle([
      INDEX,
      file('assets/index-AAAAAAAA.js', 'let a=1'),
      file('pdfjs-6.5.438/wasm/openjpeg_nowasm_fallback.js', `var x="${big}"`),
    ]);
    expect(r.totals.main.js).toBeLessThan(1024);
    expect(r.totals['pdf-data'].js).toBeGreaterThan(100 * 1024);
    expect(r.errors).toEqual([expect.stringMatching(/^PDF fallback decoders over budget/)]);
  });

  it('holds the PDF chunks to the PDF budget', () => {
    const r = checkBundle([
      INDEX,
      file('assets/pdfview-AAAAAAAA.js', `var x="${noise(PDF_BUDGET.js * 2)}"`),
    ]);
    expect(r.errors).toEqual([expect.stringMatching(/^PDF JS over budget/)]);
  });

  it('lets pdf.js name its inert URLs in PDF chunks only, each matched whole', () => {
    const inert =
      'var a="https://github.com/zloirock/core-js",b="https://foo.bar",c="http://www.xfa.org/schema/xfa-data/1.0/",d="http://ns.adobe.com/xdp/"';
    expect(errors(file('assets/pdfview-AAAAAAAA.js', inert))).toEqual([]);
    expect(errors(file('assets/pdf.worker.min-AAAAAAAA.js', inert))).toEqual([]);
    expect(errors(file('assets/index-AAAAAAAA.js', inert))).toHaveLength(4);
    expect(errors(file('assets/pdfview-AAAAAAAA.js', 'fetch("https://foo.bar/steal")'))).toEqual([
      'assets/pdfview-AAAAAAAA.js: remote URL reference https://foo.bar/steal',
    ]);
    expect(
      errors(file('assets/pdfview-AAAAAAAA.js', 'var u="https://cdn.example.net/pdf.js"')),
    ).toHaveLength(1);
  });

  it('lets through core-js’s unreachable global lookup in PDF chunks, and nothing like it', () => {
    const idiom = 'x=check(globalThis)||(function(){return this})()||Function(`return this`)()';
    expect(errors(file('assets/pdfview-AAAAAAAA.js', idiom))).toEqual([]);
    expect(errors(file('assets/index-AAAAAAAA.js', idiom))).toEqual([
      'assets/index-AAAAAAAA.js: eval/new Function',
    ]);
    for (const bad of [
      'Function("return fetch")()',
      'x||Function("return this.secret")()',
      'new Function("a","return a")',
      'eval("1")',
    ])
      expect(errors(file('assets/pdfview-AAAAAAAA.js', bad)), bad).toEqual([
        'assets/pdfview-AAAAAAAA.js: eval/new Function',
      ]);
    // The decoders in the data directory get no exemption at all.
    expect(errors(file('pdfjs-6.5.438/wasm/jbig2_nowasm_fallback.js', idiom))).toHaveLength(1);
  });

  it('fails when the first page loads an on-demand chunk, named or imported', () => {
    const named = checkBundle([
      file(
        'index.html',
        '<meta http-equiv="Content-Security-Policy" content="x"><link rel="modulepreload" href="/assets/pdfview-AAAAAAAA.js">',
      ),
    ]).errors;
    expect(named).toEqual([
      'index.html: the first page loads assets/pdfview-AAAAAAAA.js, a chunk meant to load on demand',
    ]);
    // What happened on 2026-11-14: the entry script imported a helper out of the PDF chunk.
    const imported = errors(
      file('assets/index-AAAAAAAA.js', 'import{c as e}from"./pdfview-BBBBBBBB.js";e()'),
      file('assets/pdfview-BBBBBBBB.js', 'export const c=()=>1'),
    );
    expect(imported).toEqual([
      'index.html: the first page loads assets/pdfview-BBBBBBBB.js, a chunk meant to load on demand',
    ]);
    // Through a shared chunk too, and the same for the maps.
    expect(
      errors(
        file('assets/index-AAAAAAAA.js', 'import"./shared-CCCCCCCC.js"'),
        file('assets/shared-CCCCCCCC.js', 'export{a}from"./maplibre-DDDDDDDD.js"'),
        file('assets/maplibre-DDDDDDDD.js', 'export const a=1'),
      ),
    ).toHaveLength(1);
    // The on-demand door itself is fine.
    expect(
      errors(
        file('assets/index-AAAAAAAA.js', 'const v=()=>import("./pdfview-BBBBBBBB.js")'),
        file('assets/pdfview-BBBBBBBB.js', 'export const c=()=>1'),
      ),
    ).toEqual([]);
  });

  it('refuses scripts under another name, WebAssembly, and strangers in the PDF data', () => {
    expect(errors(file('assets/pdf.worker.min-AAAAAAAA.mjs', 'let a'))).toHaveLength(1);
    expect(errors(file('pdfjs-6.5.438/wasm/openjpeg.wasm', 'x'))).toEqual([
      'pdfjs-6.5.438/wasm/openjpeg.wasm: WebAssembly cannot run under the policy',
      'pdfjs-6.5.438/wasm/openjpeg.wasm: not a kind of file the PDF data holds',
    ]);
    expect(errors(file('pdfjs-6.5.438/wasm/quickjs-eval.js', 'let a'))).toEqual([
      'pdfjs-6.5.438/wasm/quickjs-eval.js: not a kind of file the PDF data holds',
      'pdfjs-6.5.438/wasm/quickjs-eval.js: only the two fallback decoders may be scripts in the PDF data',
    ]);
    expect(errors(file('pdfjs-6.5.438/cmaps/index.html', '<p>x</p>'))).toHaveLength(1);
    expect(
      errors(
        file('pdfjs-6.5.438/cmaps/UniGB-UCS2-H.bcmap', 'x'),
        file('pdfjs-6.5.438/standard_fonts/FoxitSerif.pfb', 'x'),
        file('pdfjs-6.5.438/standard_fonts/LICENSE_FOXIT', 'x'),
        file('pdfjs-6.5.438/iccs/CGATS001Compat-v2-micro.icc', 'x'),
        file('pdfjs-6.5.438/LICENSE', 'x'),
      ),
    ).toEqual([]);
  });

  it('refuses a PDF stylesheet that loads a file', () => {
    expect(
      errors(file('assets/pdfview-AAAAAAAA.css', '.a{background:url(images/x.svg)}')),
    ).toHaveLength(1);
    expect(errors(file('assets/pdfview-AAAAAAAA.css', '.a{color:var(--link)}'))).toEqual([]);
  });
});

describe('bundle rules: what held before still holds', () => {
  it('remote URLs, eval and inline script fail on the first page', () => {
    expect(
      errors(file('assets/index-AAAAAAAA.js', 'fetch("https://cdn.example.net/x")')),
    ).toHaveLength(1);
    expect(errors(file('assets/index-AAAAAAAA.js', 'eval("1")'))).toHaveLength(1);
    expect(checkBundle([file('index.html', '<script>1</script>')]).errors).toEqual([
      'index.html: inline <script>',
      'index.html: missing CSP meta',
    ]);
  });
  it('MapLibre keeps its own allowances', () => {
    expect(
      errors(
        file(
          'assets/maplibre-AAAAAAAA.js',
          'var u="https://maplibre.org/";if(a){}else globalThis.eval(e)}',
        ),
      ),
    ).toEqual([]);
  });
});
