/**
 * TeX in an archived page, as MathML (loaded only for a page that has some: see `typesetSoon`).
 *
 * LibreTexts writes its formulas as `\( … \)` and `\[ … \]` for MathJax to typeset in the browser; no
 * page script runs here, so a Mathematics or Physics page showed about a hundred raw formulas
 * (2026-10-19 audit). Temml turns each into MathML, which the browser draws itself (no fonts, styles
 * or scripts of its own), and the result goes through the same MathML allowlist as a page's own.
 */
import temml from 'temml';
import { sanitizeMath } from './links.ts';

// LibreTexts' own macro: the exercise number its page script filled in (`Exercise \(\PageIndex{55}\)`).
const MACROS: Record<string, string> = { '\\PageIndex': '#1' };
/** Macros a page may bring: ProofWiki's table has about 250. */
export const MAX_PAGE_MACROS = 300;
const MAX_MACRO_BODY = 500;
const MAX_CONFIG = 200_000; // characters of a page's MathJax configuration that are read

/** What `typeset` is told about the page: `dollars` when its source writes TeX between dollar
 * signs (the document's `math`), and the macros of its own MathJax configuration. */
export interface TexOptions {
  dollars?: boolean;
  macros?: Readonly<Record<string, string>>;
}

const STRING = /^(?:'((?:[^'\\\n]|\\.)*)'|"((?:[^"\\\n]|\\.)*)")/;

/** A JavaScript string literal's text (`'\\varnothing'` is `\varnothing`). */
function unescaped(body: string): string {
  return body.replace(/\\(.)/g, (_, c: string) => (c === 'n' || c === 't' || c === 'r' ? ' ' : c));
}

/** A configuration's text with its comments gone and each string literal kept whole, as tokens:
 * a string (its text), or one other character. Stops at a string that never closes. Linear. */
function tokens(src: string): Array<string | { text: string }> {
  const out: Array<string | { text: string }> = [];
  for (let i = 0; i < src.length; i++) {
    const c = src[i]!;
    if (c === '/' && src[i + 1] === '*') {
      const end = src.indexOf('*/', i + 2);
      if (end < 0) break;
      i = end + 1;
    } else if (c === '/' && src[i + 1] === '/') {
      const end = src.indexOf('\n', i);
      if (end < 0) break;
      i = end;
    } else if (c === "'" || c === '"') {
      const m = STRING.exec(src.slice(i, i + MAX_MACRO_BODY * 2 + 2));
      if (!m) break;
      out.push({ text: unescaped(m[1] ?? m[2] ?? '') });
      i += m[0].length - 1;
    } else if (!/\s/.test(c)) out.push(c);
  }
  return out;
}

/**
 * The macros a page's own MathJax configuration defines (`TeX: { Macros: { paren: ['\\left(#1\\right)', 1] } }`
 * in a `<script type="text/x-mathjax-config">`), as Temml takes them. The script itself never runs:
 * its text is read, tolerantly, for the entries of that one table that are a string or
 * `[string, arity]`. Anything else is skipped: an expression, a nested table, an entry with a
 * default argument or an arity its body does not use (it would typeset wrongly without a sign).
 * ProofWiki's formulas use its table throughout (`\paren`, `\ds`), and without it they would stay
 * raw (2026-11-11 verification).
 */
export function pageMacros(html: string): Record<string, string> {
  const out: Record<string, string> = {};
  const mark = html.indexOf('text/x-mathjax-config');
  const open = mark < 0 ? -1 : html.indexOf('>', mark);
  if (open < 0) return out;
  const close = html.indexOf('</script', open);
  const config = html.slice(open + 1, close < 0 ? undefined : close).slice(0, MAX_CONFIG);
  const at = /\bMacros\s{0,20}:\s{0,20}\{/.exec(config);
  if (!at) return out;
  const toks = tokens(config.slice(at.index + at[0].length));
  let i = 0;
  let count = 0;
  /** Past the rest of a value: to the comma that ends it, or to the table's closing brace. */
  const skipValue = (): void => {
    for (let depth = 0; i < toks.length; i++) {
      const k = toks[i]!;
      if (k === '{' || k === '[' || k === '(') depth += 1;
      else if (k === '}' || k === ']' || k === ')') {
        if (depth === 0) return;
        depth -= 1;
      } else if (k === ',' && depth === 0) return;
    }
  };
  while (i < toks.length && count < MAX_PAGE_MACROS) {
    if (toks[i] === ',') {
      i += 1;
      continue;
    }
    if (toks[i] === '}') break; // the table's end
    // A name: a quoted string, or letters.
    let name = '';
    const first = toks[i]!;
    if (typeof first !== 'string') {
      name = first.text;
      i += 1;
    } else
      while (i < toks.length && typeof toks[i] === 'string' && /[A-Za-z]/.test(toks[i] as string)) {
        name += toks[i] as string;
        i += 1;
      }
    if (!/^[A-Za-z]{1,40}$/.test(name) || toks[i] !== ':') {
      skipValue();
      continue;
    }
    i += 1;
    let value: string | null = null;
    const v = toks[i];
    if (v !== undefined && typeof v !== 'string' && (toks[i + 1] === ',' || toks[i + 1] === '}')) {
      value = v.text;
      i += 1;
    } else if (v === '[' && typeof toks[i + 1] === 'object') {
      const body = (toks[i + 1] as { text: string }).text;
      // `[body]` or `[body, n]` with n the highest argument the body uses.
      let j = i + 2;
      let arity = '';
      if (toks[j] === ',') {
        j += 1;
        while (typeof toks[j] === 'string' && /\d/.test(toks[j] as string))
          arity += toks[j++] as string;
      }
      const used = Math.max(0, ...[...body.matchAll(/#(\d)/g)].map((m) => Number(m[1])));
      if (toks[j] === ']' && (arity === '' ? used === 0 : Number(arity) === used)) value = body;
    }
    skipValue();
    if (value === null || !value.trim() || value.length > MAX_MACRO_BODY) continue;
    const key = `\\${name}`;
    if (key in MACROS || key in out) continue;
    // MathJax's `\unicode{x391}` (ProofWiki's capital Greek, its pilcrow) is the character itself.
    out[key] = value.replace(/\\unicode\{x([0-9a-fA-F]{2,6})\}/g, (whole, hex: string) => {
      const code = Number.parseInt(hex, 16);
      const ch = code <= 0x10ffff ? String.fromCodePoint(code) : '';
      return /^[\p{L}\p{S}\p{N}¶§]$/u.test(ch) && !/[\\$%#&^_~{}]/.test(ch) ? ch : whole;
    });
    count += 1;
  }
  return out;
}

const SKIP = new Set(['pre', 'code', 'kbd', 'samp', 'textarea', 'math', 'script', 'style']);
const DELIMITED = /\\\(([\s\S]+?)\\\)|\\\[([\s\S]+?)\\\]/g;
const MAX_TEX = 4000; // characters of one formula: longer is not a formula

function skipped(t: Text, root: Element): boolean {
  for (let e = t.parentElement; e && e !== root; e = e.parentElement)
    if (SKIP.has(e.localName)) return true;
  return false;
}

/** One formula as sanitized MathML, or null when it is not TeX Temml reads (left as written).
 * `macros`: the page's own, beside the built-in ones (which win). */
export function texToMathML(
  tex: string,
  display: boolean,
  macros?: Readonly<Record<string, string>>,
): Element | null {
  if (!tex.trim() || tex.length > MAX_TEX) return null;
  try {
    const markup = temml.renderToString(tex, {
      displayMode: display,
      macros: { ...macros, ...MACROS },
      throwOnError: true,
      trust: false,
    });
    // Without its style attributes: the allowlist drops them anyway, and Chrome reports each one as a
    // CSP violation while merely parsing (E2E-1).
    const unstyled = markup.replace(/\sstyle="[^"]*"/g, '');
    const math = new DOMParser().parseFromString(unstyled, 'text/html').querySelector('math');
    const clean = math ? sanitizeMath(math) : null;
    // A formula that came out with nothing in it (every part of it dropped) is no formula: the
    // source stays on the page rather than an empty box. A blank that is drawn (a rule to fill in,
    // a space) has its element and is kept.
    if (!clean?.firstElementChild) return null;
    clean.setAttribute('alttext', tex.trim());
    return clean;
  } catch {
    return null;
  }
}

// Inline elements a formula may run through: LibreTexts wrapped part of one in a <span> (2026-10-19).
const INLINE = new Set([
  'span',
  'em',
  'i',
  'b',
  'strong',
  'sub',
  'sup',
  'font',
  'small',
  'big',
  'u',
]);
const MAX_RUN = 20; // siblings one formula may span

function plainInline(n: ChildNode): boolean {
  if (n.nodeType === Node.TEXT_NODE) return true;
  if (n.nodeType !== Node.ELEMENT_NODE) return false;
  const el = n as Element;
  return INLINE.has(el.localName) && [...el.children].every((c) => plainInline(c));
}

/** A formula whose text runs through inline elements (`\[ … <span>…</span> … \]`): its opening text
 * node, the siblings up to the one that closes it, joined and typeset as one. */
function typesetAcross(root: Element, macros?: Readonly<Record<string, string>>): number {
  let count = 0;
  const opens: Text[] = [];
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    const t = n as Text;
    if (/\\[([]/.test(t.data) && !skipped(t, root)) opens.push(t);
  }
  for (const first of opens) {
    if (!root.contains(first)) continue; // swallowed by an earlier formula
    const at = Math.max(first.data.lastIndexOf('\\('), first.data.lastIndexOf('\\['));
    if (at < 0) continue;
    const display = first.data[at + 1] === '[';
    const close = display ? '\\]' : '\\)';
    if (first.data.indexOf(close, at) >= 0) continue; // closed in its own node: the first pass's
    const run: ChildNode[] = [];
    let tex = first.data.slice(at + 2);
    let end: Text | null = null;
    for (let n = first.nextSibling; n && run.length < MAX_RUN; n = n.nextSibling) {
      if (!plainInline(n)) break;
      const text = n.textContent ?? '';
      const stop = n.nodeType === Node.TEXT_NODE ? text.indexOf(close) : -1;
      if (stop >= 0) {
        tex += text.slice(0, stop);
        end = n as Text;
        break;
      }
      tex += text;
      run.push(n);
    }
    if (!end) continue;
    const math = texToMathML(tex, display, macros);
    if (!math) continue;
    if (display) math.setAttribute('display', 'block');
    const stop = end.data.indexOf(close);
    end.data = end.data.slice(stop + 2);
    for (const n of run) n.remove();
    first.data = first.data.slice(0, at);
    first.after(math);
    count += 1;
  }
  return count;
}

/**
 * Does the text between two dollar signs read as a formula? A page of a mathematical source still
 * names prices ("costs $5 and $10"), and what is between two prices is prose. TeX shows itself: a
 * command, a script, a brace; failing that, a short expression with no two words in a row.
 */
export function looksLikeTex(body: string): boolean {
  if (/\\[A-Za-z$]|[\^_{}]/.test(body)) return true;
  // No TeX of its own to show for itself: a short expression. Not two words in a row; not a number
  // followed by words ("5 to 10"); not something that opens or ends as a clause does.
  if (body.length > 200 || /[A-Za-z]{2,}[\s,;.]+[A-Za-z]{2,}/.test(body)) return false;
  if (/^\d/.test(body) && /[A-Za-z]{2}/.test(body)) return false;
  if (/^["'“”‘’(,.;:]|["'“”‘’(,/+.\-:;=]$/.test(body)) return false;
  return /[\p{L}\p{N}]/u.test(body);
}

/** The same question of a display body (`$$…$$`). Nobody writes a price between doubled signs, so
 * the rules against a clause's punctuation do not apply (a displayed formula often ends its
 * sentence: `$$f(c) = c.$$`); only running prose is refused, four words in a row, which is what
 * stands between two unrelated pairs of signs. A formula written in words keeps fewer together
 * (`$$O(n log log n)$$`, `$$Net Income = Revenue - Expenses$$`, `$$x = 5 for all n$$`). */
function displayLooksLikeTex(body: string): boolean {
  if (/\\[A-Za-z$]|[\^_{}]/.test(body)) return true;
  // The opening of the body is enough, and keeps the test linear on a long run of letters.
  if (/(?:[A-Za-z]{2,}[\s,;.]+){3}[A-Za-z]{2,}/.test(body.slice(0, 500))) return false;
  // Not what stands between two pairs in brackets ("Cheap ($$) to pricey ($$$$)"): a formula does
  // not open by closing a bracket, nor end by opening one. Nor bare punctuation.
  if (/^\s*[)\]]|[([]\s*$/.test(body)) return false;
  return /[\p{L}\p{N}]/u.test(body);
}

/** The formulas between dollar signs in one run of text: `$$…$$` (display) and `$…$`.
 *
 * Conservative on purpose, as MathJax's own rule is, and then more: the opening sign is not escaped
 * (`\$`), not doubled, not glued to a word or number before it ("US$5"), and is followed by
 * something other than a space; the closing sign follows something other than a space or a
 * backslash and is not followed by a digit ("$5 and $10", "$5-$10"); the body holds no dollar sign
 * and no blank line, and reads as TeX (`looksLikeTex`). A display pair that fails this is passed
 * over whole. */
export function dollarFormulas(
  text: string,
): Array<{ at: number; end: number; tex: string; display: boolean }> {
  const found: Array<{ at: number; end: number; tex: string; display: boolean }> = [];
  let i = 0;
  while (i < text.length) {
    const at = text.indexOf('$', i);
    if (at < 0) break;
    if (at > 0 && text[at - 1] === '\\') {
      i = at + 1;
      continue;
    }
    if (text[at + 1] === '$') {
      // Display: up to the next `$$`, any line breaks inside but no blank line.
      const close = text.indexOf('$$', at + 2);
      if (close < 0) {
        i = at + 2;
        continue;
      }
      const tex = text.slice(at + 2, close);
      // A pair that is not a formula is still a pair: the scan goes on after its closing signs.
      // Were they given a turn as an opening, the prose up to the next formula's opening would be
      // drawn as a formula ("$$a\n\nb$$ Then $$c$$" drew "Then"; 2026-12-02 verification, on real
      // ai and chemistry Stack Exchange pages). Prose between two pairs of signs (a shell's `$$`)
      // is not a formula either.
      if (
        tex.trim() &&
        !tex.includes('$') &&
        !/\n\s*\n/.test(tex) &&
        tex.length <= MAX_TEX &&
        displayLooksLikeTex(tex)
      )
        found.push({ at, end: close + 2, tex, display: true });
      i = close + 2;
      continue;
    }
    const before = at > 0 ? text[at - 1]! : '';
    const first = text[at + 1] ?? '';
    if (/[\p{L}\p{N}]/u.test(before) || !first || /\s/.test(first)) {
      i = at + 1;
      continue;
    }
    // The closing sign: the next one that is not escaped.
    let close = at + 1;
    for (;;) {
      close = text.indexOf('$', close);
      if (close < 0 || text[close - 1] !== '\\') break;
      close += 1;
    }
    const tex = close < 0 ? '' : text.slice(at + 1, close);
    const after = close < 0 ? '' : (text[close + 1] ?? '');
    if (
      close < 0 ||
      tex.length > MAX_TEX ||
      /\s$/.test(tex) ||
      /\n\s*\n/.test(tex) ||
      /\d/.test(after) ||
      after === '$' ||
      !looksLikeTex(tex)
    ) {
      // Not a formula: this sign is a dollar sign. The next sign gets its own turn as an opening.
      i = at + 1;
      continue;
    }
    found.push({ at, end: close + 1, tex, display: false });
    i = close + 1;
  }
  return found;
}

/** Typeset every delimited formula in `root`'s text (not in code); returns how many. `\(…\)` and
 * `\[…\]` always; `$…$` and `$$…$$` only for a page whose source writes them (`opts.dollars`). */
export function typeset(root: Element, opts: TexOptions = {}): number {
  const texts: Text[] = [];
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    const t = n as Text;
    if (
      (t.data.includes('\\(') ||
        t.data.includes('\\[') ||
        (opts.dollars && t.data.includes('$'))) &&
      !skipped(t, root)
    )
      texts.push(t);
  }
  let count = 0;
  for (const t of texts) {
    const text = t.data;
    // Every candidate in the run, in order; one that overlaps an earlier one is dropped.
    const spans: Array<{ at: number; end: number; tex: string; display: boolean }> = [];
    for (const m of text.matchAll(DELIMITED))
      spans.push({
        at: m.index,
        end: m.index + m[0].length,
        tex: m[1] ?? m[2] ?? '',
        display: m[2] !== undefined,
      });
    if (opts.dollars) spans.push(...dollarFormulas(text));
    spans.sort((a, b) => a.at - b.at);
    const out = document.createDocumentFragment();
    let at = 0;
    for (const s of spans) {
      if (s.at < at) continue;
      const math = texToMathML(s.tex, s.display, opts.macros);
      if (!math) continue; // left as written
      out.append(text.slice(at, s.at));
      if (s.display) math.setAttribute('display', 'block');
      out.append(math);
      count += 1;
      at = s.end;
    }
    if (at === 0) continue;
    out.append(text.slice(at));
    t.replaceWith(out);
  }
  return count + typesetAcross(root, opts.macros);
}
