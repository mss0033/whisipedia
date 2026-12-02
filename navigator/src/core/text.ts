/**
 * Plain-text documents (RFCs, Gutenberg books): DOM rendering with
 * cross-source autolinks ("RFC 9110", "wsp:gutenberg/1342", URLs).
 */

import { isReadableHost, makeAddress, normalizeAddress } from './address.ts';
import { interwikiAddress } from './interwiki.ts';

const TOKEN_RE =
  /\b(RFC)[ -]?(\d{1,5})\b|\b(wsp:(?:\/\/)?[a-z0-9.-]+\/[^\s<>"')\]]+)|\b((?:https?|ftp):\/\/[^\s<>"')\]]+)/gi;

/** A URL a PDF's line (or table cell) cut short: it ends at the line's end on a path part of one or two
 * characters. FEMA's IS-288.a cites https://en.wikipedia.org/wiki/H|urricane_Harvey across a page
 * break, and the cut link opened the article on the letter H (2026-10-19 audit). Left as text. */
export function cutAtLineEnd(url: string, text: string, at: number): boolean {
  const after = text.slice(at + url.length, at + url.length + 2);
  if (!/^\r?\n/.test(after)) return false;
  const last = url.replace(/\/+$/, '').split('/').pop() ?? '';
  return url.split('/').length > 3 && last.length > 0 && last.length <= 2;
}

/** A token cut at a ``)`` that closes a ``(`` inside it (``wsp:wikipedia-top10/ceb/Pamilya_(biyolohiya)``,
 * ``https://en.wikipedia.org/wiki/Mercury_(planet)``) gets its ``)`` back: the token pattern stops at
 * every ``)`` so that a link in parentheses does not take the bracket (2026-10-20 random walk). */
function withClosingParens(m: RegExpMatchArray, text: string): RegExpMatchArray {
  let token = m[0];
  const end = (m.index ?? 0) + token.length;
  let extra = 0;
  while (
    (token.match(/\(/g)?.length ?? 0) > (token.match(/\)/g)?.length ?? 0) &&
    text[end + extra] === ')'
  ) {
    token += ')';
    extra += 1;
  }
  if (!extra) return m;
  const out = [...m] as unknown as RegExpMatchArray;
  out[0] = token;
  for (let g = 3; g <= 4; g++) if (m[g]) out[g] = m[g] + ')'.repeat(extra);
  out.index = m.index ?? 0;
  return out;
}

export function linkify(text: string): DocumentFragment {
  const f = document.createDocumentFragment();
  let pos = 0;
  for (const found of text.matchAll(TOKEN_RE)) {
    const m = withClosingParens(found, text);
    const i = m.index ?? 0;
    if (i > pos) f.appendChild(document.createTextNode(text.slice(pos, i)));
    if ((m[2] && !isReadableHost('rfc')) || (m[4] && cutAtLineEnd(m[4], text, i))) {
      // The library holds no RFCs: plain text, not a 404. A URL cut by the line: plain text too.
      f.appendChild(document.createTextNode(m[0]));
      pos = i + m[0].length;
      continue;
    }
    const a = document.createElement('a');
    a.textContent = m[0];
    if (m[2]) {
      const addr = makeAddress('rfc', String(Number(m[2])));
      a.href = `#${addr}`;
      a.dataset.wsp = addr;
    } else if (m[3]) {
      const addr = normalizeAddress(m[3]) ?? makeAddress('offline', '', { url: m[3] });
      a.href = `#${addr}`;
      a.dataset.wsp = addr;
    } else if (interwikiAddress(m[4] ?? m[0])) {
      const addr = interwikiAddress(m[4] ?? m[0]) as string; // a Wikimedia page the library holds
      a.href = `#${addr}`;
      a.dataset.wsp = addr;
    } else {
      const addr = makeAddress('offline', '', { url: m[4] ?? m[0] });
      a.href = `#${addr}`;
      a.dataset.wsp = addr;
      a.dataset.missing = m[0];
      a.className = 'broken-link';
      a.title = `Not in library: ${m[0]}`;
    }
    f.appendChild(a);
    pos = i + m[0].length;
  }
  if (pos < text.length) f.appendChild(document.createTextNode(text.slice(pos)));
  return f;
}

/** How the lines of a plain text read (the document's `text_layout`; `wrapped` when it says nothing). */
export type TextLayout = 'wrapped' | 'lines' | 'verse';

/** A fenced block of a Markdown page (three backticks open it, three close it): code, whose lines and
 * indents are its meaning. Split out before any reflow; an unclosed fence is not a fence. */
function fencedParts(text: string): Array<{ code: boolean; text: string }> {
  if (!text.includes('```')) return [{ code: false, text }];
  const parts: Array<{ code: boolean; text: string }> = [];
  let prose: string[] = [];
  let code: string[] | null = null;
  let opener = '';
  for (const raw of text.split('\n')) {
    const line = raw.replace(/\r$/, '');
    // An opening fence is three backticks and at most a language's name: not four, not a line of
    // prose that starts with inline code.
    const fence = code === null ? /^\s*```[\w+#.-]*\s*$/.test(line) : /^\s*```/.test(line);
    if (code === null) {
      if (fence) {
        code = [];
        opener = line;
      } else prose.push(line);
    } else if (fence && line.trim() === '```') {
      if (prose.length) parts.push({ code: false, text: prose.join('\n') });
      parts.push({ code: true, text: code.join('\n') });
      prose = [];
      code = null;
    } else code.push(line);
  }
  if (code !== null) {
    prose.push(opener); // never closed: as written
    for (const line of code) prose.push(line);
  }
  if (prose.length) parts.push({ code: false, text: prose.join('\n') });
  return parts;
}

function codeBlock(text: string): HTMLElement {
  const pre = document.createElement('pre');
  pre.className = 'doc-code';
  const code = document.createElement('code');
  code.textContent = text; // code is never linkified: an address in it is part of the code
  pre.appendChild(code);
  return pre;
}

const PROSE_LINE = 160; // characters: longer than any line of verse

/**
 * A poem: each line of the text is a line, a blank line ends a stanza, an indent is kept. No line is
 * ever a heading here (a short line ending in "?" is a line of the poem).
 *
 * Two stored shapes are read. Ganjoor's and a re-refined ECPA's: lines on single newlines, stanzas a
 * blank line apart. Ben-Yehuda's dump and ECPA as first refined: every line followed by one or more
 * blank lines; then the smallest gap is the line break and only a wider one ends a stanza (the
 * stanzas of such a text cannot be told from its lines, so it is one stanza, which is honest).
 * Returns null for a text that is prose after all (half of Ben-Yehuda's works): most of its lines
 * are longer than a line of verse, and the caller reflows it as paragraphs.
 */
function renderVerse(text: string, autoDir: boolean): HTMLElement | null {
  // `trimEnd`, not a pattern: `/\s+$/` retries from every space of a long run inside a line.
  const lines = text.split('\n').map((l) => l.trimEnd());
  const full = lines.filter((l) => l.trim());
  if (!full.length) return null;
  // Prose after all: most of its characters are in lines longer than any line of verse.
  let chars = 0;
  let long = 0;
  for (const l of full) {
    chars += l.length;
    if (l.length > PROSE_LINE) long += l.length;
  }
  if (long * 2 > chars) return null;
  // The gaps (blank lines) between consecutive lines of text.
  const gaps: number[] = [];
  let gap = -1;
  for (const l of lines) {
    if (!l.trim()) {
      if (gap >= 0) gap += 1;
      continue;
    }
    if (gap >= 0) gaps.push(gap);
    gap = 0;
  }
  // A text with a blank line after (nearly) every line: its smallest gap is the line break. A stray
  // pair of adjacent lines in such a text does not make every other line a stanza of its own.
  let adjacent = 0;
  let least = 0; // the smallest gap that is a gap
  for (const g of gaps) {
    if (g === 0) adjacent += 1;
    else if (!least || g < least) least = g;
  }
  const spaced = full.length >= 3 && least > 0 && adjacent * 10 < gaps.length;
  const stanzaGap = spaced ? least + 1 : 1; // blank lines that end a stanza
  const div = document.createElement('div');
  div.className = 'doc-verse';
  let stanza: HTMLElement | null = null;
  let blanks = 0;
  for (const l of lines) {
    if (!l.trim()) {
      blanks += 1;
      continue;
    }
    if (!stanza || blanks >= stanzaGap) {
      stanza = document.createElement('p');
      stanza.className = 'stanza';
      div.appendChild(stanza);
    } else stanza.append('\n'); // the line break itself, for a copy of the text or a translator
    blanks = 0;
    const line = document.createElement('span');
    line.className = 'verse-line';
    if (autoDir) line.dir = 'auto';
    line.appendChild(linkify(l.replace(/\t/g, '    ')));
    stanza.appendChild(line);
  }
  return div;
}

/** A provision's number alone on its line ("(1)", "(a)", "12.", "3A"): legislation.gov.uk's text
 * has the number in one cell and the words in the next. */
const ENUMERATOR = /^(?:\(\d{1,3}[A-Za-z]{0,2}\)|\([a-z]{1,5}\)|\d{1,3}[A-Z]{0,2}\.?|[a-z]\))$/;
/** A list item as a label or a topic file writes one: a square or a dot, or a hyphen at the line's
 * start. Not an asterisk (a label's footnote mark) nor a dash (a line of dialogue). */
const BULLET = /^(?:[■▪●•◦]\s*|-\s+|-(?=[A-Za-z]))(?=\S)/;
/** A section heading with its number run into it ("1Scheme to transfer assets", "“2BArmed Forces"). */
const NUMBERED_HEAD = /^([“"']?)(\d{1,3}[A-Z]{0,2}?)([A-Z][a-z].*)$/;

function isShouted(t: string): boolean {
  return t.length < 60 && t === t.toUpperCase() && /[A-Z]/.test(t);
}

/**
 * A text whose every line is a unit (a drug label, a health topic, an Act): one paragraph per line,
 * a blank line between blocks. A heading is said only where the line itself shows it: a short
 * question, a short title opening a block of several lines, a title with its number, capitals.
 * A short line ending in ":" is NOT one: on these sources it leads into a list ("The chance is
 * higher if you:"), and a heading there would cut the sentence from its items.
 */
/** Capitals as a heading of a line-per-unit text: words, not a code ("NDC 50804-180-01", "USP",
 * "N/A", a table cell "UK"). */
function isShoutedHeading(t: string): boolean {
  if (!isShouted(t) || /\d/.test(t) || !/\p{Lu}{4}/u.test(t)) return false;
  // Not a sentence in capitals ("KEEP OUT OF REACH OF CHILDREN.", "DO NOT USE IF SEAL IS BROKEN.
  // ASK A DOCTOR"). A title of a few words may end in a full stop ("INDICATIONS AND USAGE.").
  // An abbreviation is no sentence's end ("ST. JOHN'S WORT", "U.S. GOVERNMENT PRINTING OFFICE").
  if (/[,;]$/.test(t) || /\p{Lu}{3,}[.!?]\s/u.test(t)) return false;
  return !/[.!]$/.test(t) || t.split(/\s+/).length <= 3;
}

/** Does the line hold more than one sentence ("Tell your doctor if you are allergic. Are you
 * pregnant?")? A full stop after a whole word and before a capital or an opening "¿". Not an
 * abbreviation ("St. John's wort", "the U.S. dose", "A vs. B") nor a number ("1. What is
 * ibuprofen?"); a colon or a semicolon is no break (a topic's "High blood pressure: Can it be
 * prevented?", an Act's "Power to make regulations; supplementary"). */
function hasSentenceBreak(t: string): boolean {
  return /\p{Ll}{3,}[.!?？]\s+[\p{Lu}¿¡]/u.test(t);
}

function renderLines(text: string, autoDir: boolean): HTMLElement {
  const div = document.createElement('div');
  div.className = 'doc-prose doc-lines';
  // Numbered provisions make the text an Act: only there is "1Scheme to transfer assets" a
  // heading with its number run in (a label's "7Select ibuprofen" is a product's name).
  let provisions = 0;
  for (const l of text.split('\n')) if (ENUMERATOR.test(l.trim())) provisions += 1;
  const put = (el: HTMLElement, first: boolean): HTMLElement => {
    if (autoDir) el.dir = 'auto';
    // `firstElementChild`, not a count: counting the children for every line is quadratic.
    if (first && div.firstElementChild) el.classList.add('block-start');
    div.appendChild(el);
    return el;
  };
  for (const block of text.split(/\n\s*\n/)) {
    const lines = block
      .split('\n')
      .map((l) => l.trim())
      .filter(Boolean);
    let list: HTMLElement | null = null;
    for (let i = 0; i < lines.length; i++) {
      const t = lines[i]!;
      const first = i === 0;
      const bullet = BULLET.exec(t);
      if (bullet) {
        if (!list) {
          // The list runs the way the page does (its marks on the page's side); an item by its own.
          list = document.createElement('ul');
          if (first && div.firstElementChild) list.classList.add('block-start');
          div.appendChild(list);
        }
        const li = document.createElement('li');
        if (autoDir) li.dir = 'auto';
        li.appendChild(linkify(t.slice(bullet[0].length)));
        list.appendChild(li);
        continue;
      }
      list = null;
      const next = lines[i + 1];
      if (ENUMERATOR.test(t) && next !== undefined && !ENUMERATOR.test(next)) {
        const p = put(document.createElement('p'), first);
        p.classList.add('line', 'numbered');
        if (!/^\(?\d/.test(t)) p.classList.add('sub'); // "(a)" under "(1)"
        const no = document.createElement('span');
        no.className = 'line-no';
        no.textContent = t;
        p.append(no, ' ', linkify(next));
        i += 1;
        continue;
      }
      const numbered =
        provisions >= 3 && t.length <= 120 && !/[.;,:—–-]$/.test(t) ? NUMBERED_HEAD.exec(t) : null;
      const title =
        first &&
        lines.length > 1 &&
        t.length <= 60 &&
        /^[\p{Lu}¿¡]/u.test(t) &&
        !/[.,;:!]$/.test(t) &&
        !t.includes(': ') &&
        !hasSentenceBreak(t);
      // A question that is the whole line, not the end of a line of sentences.
      const question = t.length <= 80 && /[?？]$/.test(t) && !hasSentenceBreak(t);
      if (isShoutedHeading(t)) put(document.createElement('h2'), first).appendChild(linkify(t));
      else if (numbered) {
        const h3 = put(document.createElement('h3'), first);
        const no = document.createElement('span');
        no.className = 'line-no';
        no.textContent = numbered[2]!;
        h3.append(numbered[1]!, no, ' ', linkify(numbered[3]!));
      } else if (title || question)
        put(document.createElement('h3'), first).appendChild(linkify(t));
      else {
        const p = put(document.createElement('p'), first);
        p.classList.add('line');
        p.appendChild(linkify(t));
      }
    }
  }
  return div;
}

/** Hard-wrapped prose: paragraphs a blank line apart, the lines inside one joined. */
function renderWrapped(text: string, autoDir: boolean): HTMLElement {
  const div = document.createElement('div');
  div.className = 'doc-prose';
  // Paragraphs are separated by blank lines; a hard-wrapped book also breaks lines inside them. A
  // text with no blank line whose lines are longer than any wrap has one paragraph per line (the
  // Wikipedia text dumps, 2026-10-25: a Chinese article showed as one block of 4,600 characters).
  const lines = text.split('\n');
  const perLine = !/\n\s*\n/.test(text) && lines.length > 1 && lines.some((l) => l.length > 100);
  for (const para of perLine ? lines : text.split(/\n\s*\n/)) {
    const t = para.replace(/\s*\n\s*/g, ' ').trim();
    if (!t) continue;
    const el = document.createElement(isShouted(t) ? 'h2' : 'p');
    if (autoDir) el.dir = 'auto';
    el.appendChild(linkify(t));
    div.appendChild(el);
  }
  return div;
}

/**
 * Fixed-width sources keep their layout; prose is reflowed into paragraphs; a text whose lines are
 * its structure keeps them (`layout`: verse, or one paragraph per line). A fenced block of code is
 * kept as code in every layout. With `autoDir` each paragraph or line takes its direction from its
 * own characters (`dir="auto"`): for a text whose language tag says nothing (a Hebrew text a source
 * tagged "en", `core/dir.ts`).
 */
export function renderPlainText(
  text: string,
  preformatted: boolean,
  opts: { autoDir?: boolean; layout?: TextLayout } = {},
): HTMLElement {
  if (preformatted) {
    const pre = document.createElement('pre');
    pre.className = 'doc-text';
    pre.appendChild(linkify(text));
    return pre;
  }
  const autoDir = opts.autoDir === true;
  const render = (part: string): HTMLElement =>
    opts.layout === 'verse'
      ? (renderVerse(part, autoDir) ?? renderWrapped(part, autoDir))
      : opts.layout === 'lines'
        ? renderLines(part, autoDir)
        : renderWrapped(part, autoDir);
  const parts = fencedParts(text);
  if (parts.length === 1 && !parts[0]!.code) return render(text);
  const out = document.createElement('div');
  out.className = 'doc-parts';
  for (const part of parts) {
    if (part.code) out.appendChild(codeBlock(part.text));
    else if (part.text.trim()) out.appendChild(render(part.text));
  }
  return out;
}
