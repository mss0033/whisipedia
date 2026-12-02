import { describe, expect, it } from 'vitest';
import { sanitizeDocumentHtml } from '../src/core/links.ts';
import { hasTex, typesetSoon } from '../src/core/tex.ts';
import { dollarFormulas, looksLikeTex, pageMacros, typeset } from '../src/core/texrender.ts';

const page = (html: string): HTMLElement => {
  const el = document.createElement('div');
  el.innerHTML = html;
  return el;
};
const raw = (el: Element): string => {
  const copy = el.cloneNode(true) as Element;
  for (const m of copy.querySelectorAll('math')) m.remove();
  return copy.textContent ?? '';
};

// ProofWiki's configuration as its pages carry it (cut to the entries used here).
const CONFIG = `<script type="text/x-mathjax-config">
MathJax.Hub.Config({
    tex2jax: { inlineMath: [ ['$','$'], ["\\\\(","\\\\)"] ], displayMath: [ ['$$','$$'] ] },
    TeX: {
      extensions: [ "AMSmath.js" ],
      Macros: {
        /* Wikipedia compatibility: these macros aren't ProofWiki's own */
        empty: '\\\\varnothing',
        paren: ['\\\\left ( {#1} \\\\right )', 1],
        ds: "\\\\displaystyle",
        linebreak: ["", 1, ""],
        bad: someFunction('x'),
        R: '\\\\mathbb R',
        Alpha: '\\\\unicode{x391}',
        P: '\\\\unicode{xb6}',
        hat: '\\\\unicode{x5e}'
      }
    }
});
</script>`;

describe('formulas written between dollar signs (trawl 2026-11-10, F5-2)', () => {
  it('are typeset only on a page whose source writes them so', () => {
    const html = '<p>Let $\\triangle ABC$ be a right triangle with $c$ as the hypotenuse.</p>';
    // Without the flag a dollar sign is a dollar sign, and the renderer is not even loaded.
    expect(hasTex(html)).toBe(false);
    expect(hasTex(html, null)).toBe(false);
    const plain = page(html);
    expect(typeset(plain)).toBe(0);
    expect(plain.querySelector('math')).toBeNull();
    expect(plain.textContent).toContain('$\\triangle ABC$');

    expect(hasTex(html, 'dollars')).toBe(true);
    const math = page(html);
    expect(typeset(math, { dollars: true })).toBe(2);
    expect(math.querySelectorAll('math')).toHaveLength(2);
    expect(raw(math)).toBe('Let  be a right triangle with  as the hypotenuse.');
    expect(math.querySelector('math')!.getAttribute('alttext')).toBe('\\triangle ABC');
  });

  it('never takes money for a formula, even on a mathematical page', () => {
    const prices = [
      'It costs $5 and $10 at the door.',
      'Between $5-$10, or $5/$10, or $5,$10.',
      'A fee of US$5 and then US$6 more.',
      'Storage is $4 including insurance. The $4 min changes the math, over $12K or so.',
      'Paid $20 for the book and $x for nothing',
      'An escaped \\$5 and another \\$6 stay as written.',
      'One sign $ alone, and $ another $ apart.',
      'He paid $5 for the first and the second cost him $7.',
      'Either $5 ($US) or so; vars $i,$j and "$" or "$".',
      'From $5 to 10$ a head, $5/$n for n, and costs $5.$',
    ];
    for (const text of prices) {
      const el = page(`<p>${text}</p>`);
      expect(typeset(el, { dollars: true }), text).toBe(0);
      expect(el.textContent, text).toBe(text);
    }
    // A price and a formula in one paragraph: the price stays, the formula is typeset.
    const mixed = page('<p>The book costs $5 and $10 buys two; here $x^2 + y^2$ is a sum.</p>');
    expect(typeset(mixed, { dollars: true })).toBe(1);
    expect(raw(mixed)).toBe('The book costs $5 and $10 buys two; here  is a sum.');
  });

  it('leaves code, keyboard input and preformatted text alone', () => {
    const el = page(
      '<pre>echo $HOME and $x^2$</pre><p>Run <code>$x_1$</code> or <kbd>$y$</kbd>, then $z_1$.</p>',
    );
    expect(typeset(el, { dollars: true })).toBe(1);
    expect(el.querySelector('pre')!.textContent).toBe('echo $HOME and $x^2$');
    expect(el.querySelector('code')!.textContent).toBe('$x_1$');
    expect(el.querySelector('kbd')!.textContent).toBe('$y$');
    expect(el.querySelectorAll('p > math')).toHaveLength(1);
  });

  it('never joins a sign in one block to a sign in the next', () => {
    const el = page('<p>It costs $5</p><p>and x^2$ is odd</p><ul><li>$a</li><li>b$</li></ul>');
    expect(typeset(el, { dollars: true })).toBe(0);
    expect(el.querySelector('math')).toBeNull();
    // Nor across a blank line inside one run of text.
    expect(dollarFormulas('open $x^2\n\ny^2$ close')).toEqual([]);
  });

  it('sets a display formula on its own line and an inline one in the line', () => {
    const el = page('<p>Thus $$\\frac{1}{\\tan^2 x} < \\frac{1}{x^2}$$ and $n$ is even.</p>');
    expect(typeset(el, { dollars: true })).toBe(2);
    const [display, inline] = [...el.querySelectorAll('math')];
    expect(display!.getAttribute('display')).toBe('block');
    expect(display!.querySelector('mfrac')).not.toBeNull();
    expect(inline!.getAttribute('display')).not.toBe('block');
    expect(raw(el)).toBe('Thus  and  is even.');
  });

  it('keeps the source of a formula it cannot typeset: never an empty box', () => {
    const el = page('<p>Good $a^2$, broken $\\frac{a$ and unknown $\\nosuchcommand{x}^2$.</p>');
    expect(typeset(el, { dollars: true })).toBe(1);
    expect(el.textContent).toContain('broken $\\frac{a$ and unknown $\\nosuchcommand{x}^2$.');
    for (const m of el.querySelectorAll('math')) expect(m.textContent?.trim()).not.toBe('');
  });

  it('still typesets \\( \\) beside the dollar formulas, each once', () => {
    const el = page('<p>Both \\(a_1\\) and $b_1$ and \\[c_1\\]</p>');
    expect(typeset(el, { dollars: true })).toBe(3);
    expect(raw(el)).toBe('Both  and  and ');
  });

  it('keeps the braces of a formula through the sanitiser, which drops a wiki template’s leftovers', () => {
    const ctx = { sourceId: 'kiwix-proofwiki-org-en-all', nativeId: 'X', links: [] };
    const html =
      '<p>Then $2^{{{n}}}$ and $\\frac{{{a}}}{2}$.</p><p>A leftover {{{name}}} here.</p>';
    const shown = (dollars: boolean): HTMLElement => {
      const el = document.createElement('div');
      el.append(sanitizeDocumentHtml(html, { ...ctx, dollars }).fragment);
      return el;
    };
    const math = shown(true);
    expect(math.querySelector('p')!.textContent).toBe('Then $2^{{{n}}}$ and $\\frac{{{a}}}{2}$.');
    expect(math.querySelectorAll('p')[1]!.textContent).toBe('A leftover  here.');
    expect(typeset(math, { dollars: true })).toBe(2);
    // On a page of any other source the leftovers go as before.
    expect(shown(false).querySelector('p')!.textContent).toBe('Then $2^$ and $\\frac{2}$.');
  });

  it('never draws the prose between two display formulas, when the first is not one it reads', () => {
    // Found on real ai and chemistry Stack Exchange pages (2026-12-02 verification): a display
    // formula with a blank line in it was refused, its closing signs then opened a "formula" that
    // ran to the next one's opening, and the sentence between was drawn as mathematics.
    const text = 'So $$a = b\n\nc = d$$ I would really like to know if this is right $$x^2$$ end';
    expect(dollarFormulas(text).map((f) => f.tex)).toEqual(['x^2']);
    const el = page(`<p>${text}</p>`);
    expect(typeset(el, { dollars: true })).toBe(1);
    expect(raw(el)).toContain('I would really like to know if this is right');
    expect(raw(el)).toContain('$$a = b');
    // A sign inside the pair, or nothing in it: the same.
    expect(dollarFormulas('$$a $ b$$ Then $$x^2$$').map((f) => f.tex)).toEqual(['x^2']);
    expect(dollarFormulas('$$$$Then$$x^2$$').map((f) => f.tex)).toEqual(['x^2']);
    // A shell's own process id, twice in a sentence, is not a formula between them.
    expect(dollarFormulas('In bash $$ is the process id and $$ again is the same')).toEqual([]);
    // A display formula with no command in it is still one.
    expect(dollarFormulas('$$x = y + 1$$').map((f) => f.tex)).toEqual(['x = y + 1']);
    expect(dollarFormulas('$$\n a + b = c \n$$')).toHaveLength(1);
    expect(dollarFormulas('Cheap ($$) to pricey ($$$$)')).toEqual([]);
    // Nor does one that ends its sentence, opens with a bracket or names a unit stop being one.
    for (const tex of [
      'f(f(c)) = f(c) = c.',
      'T(n) = 2 T(n/2) + O(n),',
      '(4.78,2.29)',
      '= 16x,',
      'n = 1, 2, 3, ...',
      '10 km = 10000 m',
      'O(n log log n)',
      'Net Income = Revenue - Expenses',
      'x = 5 for all n',
    ])
      expect(dollarFormulas(['so $$', tex, '$$ and'].join('')).map((f) => f.tex)).toEqual([tex]);
  });

  it('knows TeX from prose between two signs', () => {
    for (const tex of [
      'x',
      '4',
      'ABC',
      'a + b = c',
      'n \\geq 1',
      'x_1',
      '\\mu',
      'f(x), g(x)',
      '2n + 1',
      'f(x) = 3x + 2, g(x) = 5x - 7, h(x) = f(g(x))',
    ])
      expect(looksLikeTex(tex), tex).toBe(true);
    for (const prose of [
      '5 for the first and the second cost him',
      'ten dollars',
      'x is big, y is not',
    ])
      expect(looksLikeTex(prose), prose).toBe(false);
  });
});

describe("a page's own macros (ProofWiki's \\paren and \\ds)", () => {
  it('are read from its MathJax configuration, which is never run', () => {
    const macros = pageMacros(`<html><head>${CONFIG}</head><body></body></html>`);
    expect(macros).toEqual({
      '\\empty': '\\varnothing',
      '\\paren': '\\left ( {#1} \\right )',
      '\\ds': '\\displaystyle',
      '\\R': '\\mathbb R',
      // MathJax's \\unicode{…} is the character itself; one that TeX would read as syntax is left.
      '\\Alpha': 'Α',
      '\\P': '¶',
      '\\hat': '\\unicode{x5e}',
    });
    expect(pageMacros('<p>no configuration</p>')).toEqual({});
    // A table of thousands is cut off, and no entry is a formula of its own.
    const many = Array.from(
      { length: 900 },
      (_, i) =>
        `m${'a'.repeat(1 + (i % 30))}${String.fromCharCode(97 + (i % 26))}${String.fromCharCode(97 + (((i / 26) | 0) % 26))}: 'x'`,
    );
    const big = pageMacros(
      `<script type="text/x-mathjax-config">Macros: { ${many.join(', ')} }</script>`,
    );
    expect(Object.keys(big).length).toBeLessThanOrEqual(300);
    expect(Object.keys(big).length).toBeGreaterThan(100);
  });

  it('reach the typesetter from the page as stored, when the page is shown', async () => {
    const stored = `<html><head>${CONFIG}</head><body><p>$\\ds \\paren {a + b}^2$ and $5 or $6.</p></body></html>`;
    const shown = page('<p>$\\ds \\paren {a + b}^2$ and $5 or $6.</p>');
    typesetSoon(shown, { dollars: true, html: stored });
    await expect.poll(() => shown.dataset.formulas, { timeout: 10_000 }).toBe('1');
    expect(shown.dataset.typesetting).toBeUndefined();
    expect(raw(shown)).toBe(' and $5 or $6.');
    // The same page from a source that does not write formulas so: nothing is typeset.
    const plain = page('<p>$\\ds \\paren {a + b}^2$ and $5 or $6.</p>');
    typesetSoon(plain, { dollars: false, html: stored });
    await expect.poll(() => plain.dataset.formulas, { timeout: 10_000 }).toBe('0');
    expect(plain.querySelector('math')).toBeNull();
  });

  it('takes only the entries of the one table that it can read for certain', () => {
    const config = (table: string, after = '') =>
      `<script type="text/x-mathjax-config">MathJax.Hub.Config({ TeX: { Macros: {${table}} }${after} });</script>`;
    // A comment with an apostrophe or a brace ends nothing; what follows the table is not of it.
    expect(
      pageMacros(config("a: 'A', // don't } stop\n b: 'B'", ", styles: { left: '0px' }, c: 'C'")),
    ).toEqual({ '\\a': 'A', '\\b': 'B' });
    // An expression, a nested table, a default argument, an arity the body does not use: skipped.
    expect(
      pageMacros(
        config(
          "g: cond ? 'G' : 'H', n: { inner: 'X' }, d: ['\\\\left[#1\\\\right]#2', 2, 'dflt'], w: ['gone', 1], ok: ['{#1}^{#2}', 2], s: ['plain']",
        ),
      ),
    ).toEqual({ '\\ok': '{#1}^{#2}', '\\s': 'plain' });
    // A hostile configuration is read in linear time.
    const started = performance.now();
    pageMacros(config(' '.repeat(190_000)));
    pageMacros('<script '.repeat(25_000) + config("a: 'A'"));
    pageMacros(config(`a: '${'x'.repeat(100_000)}`));
    expect(performance.now() - started).toBeLessThan(1500);
  });

  it('draws a blank that is meant to be drawn, as it did before', () => {
    // A fill-in rule and a space have no text of their own: they are still formulas.
    const el = page('<p>Fill in \\(\\underline{\\hspace{2em}}\\) and \\(\\quad\\) here.</p>');
    expect(typeset(el)).toBe(2);
    expect(el.querySelectorAll('math')).toHaveLength(2);
    expect(el.textContent).not.toContain('\\underline');
  });

  it('make a formula that uses them typeset, where without them it stays raw', () => {
    const html = '<dl><dd>$\\ds \\paren {a + b}^2 = \\empty$</dd></dl>';
    const without = page(html);
    expect(typeset(without, { dollars: true })).toBe(0);
    expect(without.textContent).toBe('$\\ds \\paren {a + b}^2 = \\empty$');
    const withThem = page(html);
    expect(typeset(withThem, { dollars: true, macros: pageMacros(CONFIG) })).toBe(1);
    expect(withThem.querySelector('math')).not.toBeNull();
    expect(raw(withThem)).toBe('');
    // A page's macro cannot bring in a link or a style: the MathML allowlist still applies.
    const styled = page('<p>$\\evil{x}$</p>');
    expect(typeset(styled, { dollars: true, macros: { '\\evil': '\\color{red}{#1} + y' } })).toBe(
      1,
    );
    expect(styled.innerHTML).not.toMatch(/style=|red/);
    const linked = page('<p>$\\evil{x}$</p>');
    expect(
      typeset(linked, { dollars: true, macros: { '\\evil': '\\href{https://example.com}{#1}' } }),
    ).toBe(0);
    expect(linked.innerHTML).not.toMatch(/href|example\.com/);
    expect(linked.textContent).toBe('$\\evil{x}$');
  });
});
