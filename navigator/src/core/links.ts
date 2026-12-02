/**
 * Document HTML → safe DOM inside the offline web.
 *
 * 1. Sanitize with an allowlist (no scripts, no styles, no event handlers,
 *    no remote resources), so arbitrary upstream HTML (ZIM, EPUB) can never
 *    execute, phone home, or trip the CSP.
 * 2. Rewrite every link to a `wsp://` address. Links the library cannot
 *    satisfy become period "broken links" pointing at wsp://offline.
 */
import type { DocumentLink } from '../api/types.ts';
import { docIdToAddress, encodePath, makeAddress, normalizeAddress } from './address.ts';
import { ownDir } from './dir.ts';
import { interwikiAddress } from './interwiki.ts';

export type LinkTarget =
  | { kind: 'local'; address: string }
  | { kind: 'anchor'; id: string }
  | { kind: 'missing'; original: string; address: string }
  /** A link that goes nowhere upstream either (`href="#"`, `javascript:void(0)`): plain text here. */
  | { kind: 'none' }
  /** A file of the archive to save, not a page (a Gutenberg book's EPUB): `/v1/assets/…`. */
  | { kind: 'download'; path: string; name: string; view: boolean };

/** Upstream placeholders for "no link": the xkcd front page's "Next >" is `href="#"` (field exam 2026-10-14). */
const NOWHERE = /^(?:#|javascript:\s*(?:void\s*\(\s*0\s*\)\s*;?)?)$/i;

export interface LinkContext {
  sourceId: string;
  nativeId: string;
  /** The document's id, carried into "not in library" addresses for the gap report. */
  docId?: string | undefined;
  /** Resolution table from the API (`DocumentResponse.links`). */
  links?: readonly DocumentLink[] | undefined;
  /**
   * Show Wikipedia's own MathML in place of its formula image, where the copy loses nothing
   * (`copyMath`). Off: Chromium draws MathML Core only and no math font is bundled, so the swap
   * waits for the screenshot comparison of the formula fixtures (review of plan B, F2 items 1-2).
   * Until then the image stays and is drawn as ink.
   */
  mathSwap?: boolean | undefined;
  /** The page writes TeX between dollar signs (the document's `math`): its braces are formulas'. */
  dollars?: boolean | undefined;
}

const SCHEME_RE = /^([a-z][a-z0-9+.-]*):/i;
// A page's own ids live under a prefix the Navigator never uses for its own: with "doc-", an
// archived page's id="title" became "doc-title", the Navigator's heading (2026-10-26 review #116).
const ANCHOR_PREFIX = 'pg-';

function missing(original: string, ctx?: LinkContext): LinkTarget {
  const address = makeAddress('offline', '', { url: original, from: ctx?.docId });
  return { kind: 'missing', original, address };
}

/** Files a browser shows by itself (the asset route serves these inline). */
const VIEWABLE = /\.(png|jpe?g|gif|webp|avif|bmp|svg|ico|pdf)$/i;
/**
 * A PDF the archive holds: the asset route serves it inline and the document page shows it in the
 * reader's PDF frame on a click (`pdfLinks` in pages/document.ts). Song lyrics and scores, FAS's
 * military-medicine handbooks: the page's content is its PDFs, and each "view" saved a file to
 * Downloads (2026-11-05 deep dive).
 */
export const PDF_FILE = /\.pdf$/i;

export function anchorId(id: string): string {
  return ANCHOR_PREFIX + id;
}

/**
 * The ways one place in a page is written: an address carries a fragment decoded (`Café`,
 * `Early life`), a link carries it as its page wrote it (`#Caf%C3%A9`), and the id in the page is
 * either. In order: as given, decoded, each with spaces as `_` (wiki headings), percent-encoded.
 */
export function anchorCandidates(fragment: string): string[] {
  const out = [fragment];
  let decoded = fragment;
  try {
    decoded = decodeURIComponent(fragment);
  } catch {
    /* not percent-encoded: a plain `%` */
  }
  out.push(decoded, fragment.replace(/ /g, '_'), decoded.replace(/ /g, '_'));
  out.push(encodeURIComponent(decoded), encodeURIComponent(decoded.replace(/ /g, '_')));
  return [...new Set(out)].filter((id) => id !== '');
}

/** The id a page's fragment lands on, among the ids present (`has`), or null: the one lookup for
 * an address's `#section`, a link inside the page and the check that a link has a target. */
export function resolveAnchor(fragment: string, has: (id: string) => boolean): string | null {
  for (const c of anchorCandidates(fragment)) if (has(anchorId(c))) return anchorId(c);
  return null;
}

/** The page's own name for a place, from the id a rewritten link carries (`data-anchor`). */
export function anchorName(id: string): string {
  return id.startsWith(ANCHOR_PREFIX) ? id.slice(ANCHOR_PREFIX.length) : id;
}

/** The element of a sanitised page (under `root`) that a fragment of the page names. `fragment`
 * is the page's own name for it, never a prefixed id: Gutenberg's pages have `id="pg-footer"`. */
export function findAnchor(root: ParentNode, fragment: string): HTMLElement | null {
  const name = fragment;
  const byId = (id: string): HTMLElement | null =>
    /[\n\r\f]/.test(id)
      ? null
      : root.querySelector<HTMLElement>(`[id="${id.replace(/["\\]/g, '\\$&')}"]`);
  let found: HTMLElement | null = null;
  resolveAnchor(name, (id) => {
    found = byId(id);
    return found !== null;
  });
  return found;
}

/**
 * The Atlas address of a `geo:` URI (RFC 5870: `geo:46.6833,7.85`, `geo:46.68,7.85,560;u=30`; the
 * common `?z=12` zoom too), pinned, or null when it holds no coordinates.
 */
export function geoAddress(uri: string): string | null {
  const m =
    /^geo:(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)(?:,-?\d+(?:\.\d+)?)?(?:;[^?]*)?(?:\?(.*))?$/i.exec(
      uri.trim(),
    );
  if (!m) return null;
  const lat = Number(m[1]);
  const lon = Number(m[2]);
  if (!Number.isFinite(lat) || !Number.isFinite(lon) || Math.abs(lat) > 90 || Math.abs(lon) > 180)
    return null;
  if (lat === 0 && lon === 0 && m[3]) return null; // geo:0,0?q=place: a search, not a point
  const z = Number(new URLSearchParams(m[3] ?? '').get('z'));
  const zoom = Number.isFinite(z) && z >= 1 && z <= 21 ? z : 13;
  const r = (v: number) => String(Number(v.toFixed(6)));
  return `wsp://atlas/@${r(lat)},${r(lon)},${zoom}z?pin=${r(lat)},${r(lon)}`;
}

/** Resolve one href from a document into the offline web. */
// Control characters and the marks that reorder text (U+202E turns "gpj.exe" into "exe.jpg" on
// screen): never part of a file name shown to a person or offered to save under.
const NAME_NOISE = /[\p{Cc}\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]/gu;

/**
 * A path segment as a person reads it: percent-decoded when it decodes (a stray "%" is kept as
 * written: `decodeURIComponent` throws on "%zz", and one such link in an archived page stopped the
 * whole page from being drawn), without control or text-reordering characters.
 */
export function decodedName(segment: string): string {
  let name = segment;
  try {
    name = decodeURIComponent(segment);
  } catch {
    // a stray "%": the name as written
  }
  return name.replace(NAME_NOISE, '').trim();
}

export function resolveHref(rawHref: string, ctx: LinkContext): LinkTarget {
  const href = rawHref.trim();
  if (!href || NOWHERE.test(href)) return { kind: 'none' };

  if (href.startsWith('/v1/assets/')) {
    // The server writes a link to a file in an archive (EPUB, PDF, a picture, sheet music) as its
    // asset URL. A picture or a PDF opens to look at; anything else is saved.
    const path = allowedImagePath(href);
    if (!path) return missing(href, ctx);
    const name = decodedName(path.split('?')[0]!.split('/').pop() ?? '') || 'download';
    return { kind: 'download', path, name, view: VIEWABLE.test(name) };
  }

  const known = ctx.links?.find((l) => l.href === href);
  if (known)
    return known.target
      ? { kind: 'local', address: docIdToAddress(known.target) }
      : missing(href, ctx);

  if (href.startsWith('#')) {
    const id = href.slice(1);
    return id ? { kind: 'anchor', id } : missing(href, ctx);
  }

  const scheme = SCHEME_RE.exec(href)?.[1]?.toLowerCase();
  if (scheme === 'wsp') {
    const n = normalizeAddress(href);
    return n ? { kind: 'local', address: n } : missing(href, ctx);
  }
  if (scheme === 'geo') {
    // Coordinates (RFC 5870): every Wikipedia article's "Coordinates" link. The Atlas shows them.
    const at = geoAddress(href);
    return at ? { kind: 'local', address: at } : missing(href, ctx);
  }
  if (scheme === 'http' || scheme === 'https') {
    const mirrored = interwikiAddress(href); // a Wikimedia page the library holds
    if (mirrored) return { kind: 'local', address: mirrored };
  }
  if (scheme) return missing(href, ctx); // http, mailto, javascript, data, ...
  if (href.startsWith('//')) return missing(href, ctx); // protocol-relative = remote

  // Relative link inside the same source "site" (ZIM-style ./Article).
  const base = new URL(`wsp-rel://site/${encodePath(ctx.nativeId)}`);
  let resolved: URL;
  try {
    resolved = new URL(href, base);
  } catch {
    return missing(href, ctx);
  }
  let path: string;
  try {
    path = decodeURIComponent(resolved.pathname.replace(/^\/+/, ''));
  } catch {
    path = resolved.pathname.replace(/^\/+/, '');
  }
  if (!path) return missing(href, ctx);
  const fragment = resolved.hash.replace(/^#/, '');
  const addr = makeAddress(ctx.sourceId, path);
  return { kind: 'local', address: fragment ? `${addr}#${fragment}` : addr };
}

/* --------------------------- sanitizer ----------------------------- */

/** Elements dropped together with their contents. */
const DROP = new Set([
  'script',
  'style',
  'link',
  'meta',
  'base',
  'iframe',
  'frame',
  'frameset',
  'object',
  'embed',
  'applet',
  // A <form> is unwrapped, not dropped: its headings and labels are the page (Bootstrap's sign-in
  // example was empty, 2026-10-21; ASP.NET sites wrap whole pages in one). Its controls still go.
  'input',
  'button',
  'select',
  'textarea',
  'noscript',
  'template',
  'svg',
  'video',
  'audio',
  'source',
  'track',
  'canvas',
  'head',
  'title',
]);

/** Elements kept (with filtered attributes). Others are unwrapped. */
const KEEP = new Set([
  'a',
  'abbr',
  'address',
  'article',
  'aside',
  'b',
  'bdi',
  'bdo',
  'blockquote',
  'br',
  'caption',
  'cite',
  'code',
  'col',
  'colgroup',
  'dd',
  'del',
  'details',
  'dfn',
  'div',
  'dl',
  'dt',
  'em',
  'figcaption',
  'figure',
  'h1',
  'h2',
  'h3',
  'h4',
  'h5',
  'h6',
  'hr',
  'i',
  'img',
  'ins',
  'kbd',
  'li',
  'mark',
  'ol',
  'p',
  'pre',
  'q',
  'rp',
  'rt',
  'ruby',
  's',
  'samp',
  'section',
  'small',
  'span',
  'strong',
  'sub',
  'summary',
  'sup',
  'table',
  'tbody',
  'td',
  'tfoot',
  'th',
  'thead',
  'time',
  'tr',
  'u',
  'ul',
  'var',
  'wbr',
]);

const GLOBAL_ATTRS = new Set(['id', 'title', 'lang', 'dir']);
/** The one data attribute kept: rewrites mark what they added (classes are dropped). */
export const ROLE_ATTR = 'data-wsp-role';
/**
 * Roles only the sanitiser gives: a page that writes one itself does not get it (a forged
 * `data-wsp-role="media"` must never be taken for a player the sanitiser checked; 2026-11 review X3).
 */
export const MEDIA_ROLE = 'media';
/** The contents box built from a long page's headings, and the box an article's infobox sits in. */
export const CONTENTS_ROLE = 'contents';
export const INFOBOX_ROLE = 'infobox';
const OWN_ROLES = new Set([MEDIA_ROLE, CONTENTS_ROLE, INFOBOX_ROLE]);
const TAG_ATTRS: Record<string, Set<string>> = {
  a: new Set(['href']),
  img: new Set(['src', 'alt', 'width', 'height']),
  td: new Set(['colspan', 'rowspan']),
  th: new Set(['colspan', 'rowspan', 'scope']),
  ol: new Set(['start', 'reversed', 'type']),
  li: new Set(['value']),
  time: new Set(['datetime']),
  abbr: new Set(['title']),
  blockquote: new Set(['cite']),
  details: new Set(['open']),
};

/** Only same-origin API assets may load (CSP would block anything else anyway). */
/**
 * Images come only from the library's asset and file routes. Any other `/v1/` path would let an
 * upstream page make every viewer's browser run a search or a random pick per image (review
 * 2026-10-14 #9).
 */
export function isAllowedImageSrc(src: string): boolean {
  return allowedImagePath(src) !== null;
}

/**
 * The path an image source (or a download link) resolves to when it is one of the library's assets, else null. Checked
 * after resolving: `/v1/assets/../search` or `%2e%2e` would pass a check of the raw string and then
 * load `/v1/search` (review 2026-10-14 B). Sanitised pages never need `/v1/files/` (whole originals).
 */
export function allowedImagePath(src: string): string | null {
  if (!src.startsWith('/') || src.startsWith('//') || /[\s\\]/.test(src)) return null;
  let url: URL;
  let origin: string;
  try {
    url = new URL(src, document.baseURI);
    origin = new URL(document.baseURI).origin;
  } catch {
    return null;
  }
  if (url.origin !== origin) return null;
  if (!url.pathname.startsWith('/v1/assets/') || /%2e|%2f|%5c/i.test(url.pathname)) return null;
  return url.pathname + url.search;
}

export interface SanitizeStats {
  links: number;
  broken: number;
  removed: number;
}

/**
 * What the page held, counted in the sanitiser's one walk for the "this page is empty" notice
 * (`emptyPageNotice`): the page's own words (not the ones the sanitiser adds, not its `<h1>`),
 * the pictures the library holds, frames and canvases. Elements the reader drops are counted too,
 * as the notice always did; scripts, styles, `noscript` and templates never were.
 */
export interface PageSeen {
  /** The page's text, whitespace collapsed, up to `SEEN_TEXT_CAP` characters. */
  text: string;
  images: number;
  frames: number;
  canvas: number;
  /** Recordings and films the library holds, which get a player. */
  recordings?: number;
}
const SEEN_TEXT_CAP = 4000;
const SEEN_RAW_CAP = 40_000; // before whitespace is collapsed
const UNSEEN = new Set(['script', 'style', 'noscript', 'template', 'title', 'head']);

/** A drawing in one ink on no background: a formula image, a diagram a wiki marks for inverting.
 * Drawn in the page's ink in dark palettes (`--ink-filter`, styles/themes.css). */
export const INK_ROLE = 'ink';
/** The box around a table, which scrolls sideways when the table is wider than the page. */
export const TABLE_SCROLL_ROLE = 'table-scroll';
const MATH_FALLBACK = /(?:^|\s)mwe-math-fallback-image-/;
/** Wikipedia marks what to invert in its night mode mostly on a wrapper, not on the image. */
const INVERT_WRAPPERS = '.mw-invert, .skin-invert, .skin-invert-image';

const MATHML_NS = 'http://www.w3.org/1998/Math/MathML';
/** Presentation MathML kept (rebuilt in the MathML namespace): PlanetMath's formulas are MathML only,
 * and dropping `math` left "Let be a complete metric space" (2026-10-16 field exam). */
const MATH_TAGS = new Set([
  'math',
  'mrow',
  'mi',
  'mn',
  'mo',
  'ms',
  'mtext',
  'mspace',
  'msup',
  'msub',
  'msubsup',
  'mfrac',
  'msqrt',
  'mroot',
  'mover',
  'munder',
  'munderover',
  'mtable',
  'mtr',
  'mtd',
  'mstyle',
  'mpadded',
  'mphantom',
  'menclose',
  'mfenced',
  'semantics',
]);
const MATH_ATTRS = new Set([
  'display',
  'mathvariant',
  'stretchy',
  'fence',
  'separator',
  'lspace',
  'rspace',
  'accent',
  'accentunder',
  'linethickness',
  'columnalign',
  'rowalign',
  'displaystyle',
  'scriptlevel',
  'form',
  'largeop',
  'movablelimits',
  'symmetric',
  'minsize',
  'maxsize',
  'width',
  'height',
  'depth',
  'notation',
  'open',
  'close',
  'separators',
  'alttext',
]);

/** Elements whose loss changes nothing a reader sees. */
const MATH_ANNOTATIONS = new Set(['annotation', 'annotation-xml']);
/** Attributes whose loss changes nothing a reader sees. */
const MATH_NEUTRAL_ATTR = /^(?:xmlns(?::.*)?|class|id|xref|data-.*)$/;
/** Kept, but MathML Core (Chromium) draws no brackets for `mfenced` and no strike or box for `menclose`. */
const MATH_NOT_CORE = new Set(['mfenced', 'menclose']);

/**
 * A formula as MathML (allowlisted elements and attributes, no links). An element not on the list
 * goes with everything in it, so `lossless` says whether the copy shows all the source did: false
 * when anything but an annotation was dropped (`mmultiscripts`, `mlabeledtr`, …), when an attribute
 * that changes the drawing was (`mathcolor`, `columnspacing`), or when the formula needs what
 * MathML Core does not draw. Only a lossless copy may stand in for the formula's image.
 */
export function copyMath(el: Element): { math: Element | null; lossless: boolean } {
  let lossless = true;
  const copy = (src: Element): Element | null => {
    const tag = src.localName.toLowerCase();
    if (!MATH_TAGS.has(tag)) {
      if (!MATH_ANNOTATIONS.has(tag)) lossless = false; // maction, mmultiscripts, unknown
      return null;
    }
    if (MATH_NOT_CORE.has(tag)) lossless = false;
    const out = document.createElementNS(MATHML_NS, tag);
    for (const attr of Array.from(src.attributes)) {
      const name = attr.name.toLowerCase();
      if (MATH_ATTRS.has(name)) {
        out.setAttribute(name, attr.value);
        // Kept, but MathML Core draws neither: `mathvariant` only as "normal" (a double-struck R
        // would show as an italic R), and no column or row alignment.
        if (
          (name === 'mathvariant' && attr.value.trim().toLowerCase() !== 'normal') ||
          name === 'columnalign' ||
          name === 'rowalign'
        )
          lossless = false;
      } else if (!MATH_NEUTRAL_ATTR.test(name)) lossless = false;
    }
    let first = true;
    for (const child of Array.from(src.childNodes)) {
      if (child.nodeType === Node.TEXT_NODE)
        out.appendChild(document.createTextNode(child.textContent ?? ''));
      else if (child.nodeType === Node.ELEMENT_NODE) {
        if (tag === 'semantics' && !first) {
          // Its first child is the presentation; the rest are annotations, and anything else is lost.
          if (!MATH_ANNOTATIONS.has((child as Element).localName.toLowerCase())) lossless = false;
          continue;
        }
        first = false;
        const c = copy(child as Element);
        if (c) out.appendChild(c);
      }
    }
    return out;
  };
  const math = copy(el);
  return { math, lossless: lossless && math !== null };
}

/** A formula as MathML, or null to drop it. */
export function sanitizeMath(el: Element): Element | null {
  // Wikipedia's hidden accessible copy: its fallback image is the formula on screen.
  if (el.closest('[class*="mwe-math-mathml"]')) return null;
  return copyMath(el).math;
}

/** The formula image of Wikipedia's hidden MathML copy `el`, when it follows it in the same formula. */
function fallbackImageOf(el: Element): Element | null {
  const formula = el.closest('.mwe-math-element');
  const img = formula?.querySelector('img[class*="mwe-math-fallback-image-"]') ?? null;
  return img && el.compareDocumentPosition(img) & Node.DOCUMENT_POSITION_FOLLOWING ? img : null;
}

/**
 * Classes whose elements the page's own site hides. The API strips every `style` attribute and the
 * sanitiser every class, so what upstream hid would otherwise show: Wikipedia's citation
 * maintenance messages ("{{cite journal}}: CS1 maint: unflagged free DOI", 2026-10-19 audit), its
 * empty elements. By class only, never by a removed style: a block a page hides to reveal by script
 * (a collapsed table, a tab) is content. `noprint` is not here: it is hidden on paper, not on
 * screen. Nor `nomobile`: Wikipedia's sidebars carry it, and those are kept, folded
 * (`isNavigationBlock`).
 */
const HIDDEN_CLASSES = [
  'cs1-maint',
  'cs1-hidden-error',
  'hiddenStructure',
  'mw-empty-elt', // hidden by the page's own `mw-hide-empty-elt`
];
/** Microformat classes of a date. Never hidden by the class alone: hCalendar pages show the date in
 * the very element (`<abbr class="dtstart" title="2007-10-05">October 5</abbr>`). */
const MICROFORMAT_CLASSES = ['bday', 'dday', 'dtstart', 'dtend'];
const MACHINE_DATE = /^\d{4}(?:-\d{2}){0,2}(?:[T ][\d:.,Z+-]+)?$/;

/** A machine-readable date in its hidden wrapper, as the API sends Wikipedia's once the style is
 * gone: `<span>(<span class="bday">1879-03-14</span>)</span>`, which read "Born (1879-03-14)14
 * March 1879" (2026-11-10 trawl). Only this shape: an opening bracket, one `<span>` of a date
 * class whose text is a date written for machines, a closing bracket, and nothing else. The
 * brackets go with it. A date with no brackets round it, or in an `<abbr>` or a `<time>`, is one a
 * page shows (an hCalendar event's "2007-10-05"), and stays. */
function hiddenDateWrapper(el: Element, tag: string): boolean {
  if (tag !== 'span' || el.children.length !== 1) return false;
  const only = el.children[0]!;
  if (only.localName !== 'span') return false;
  if (!MICROFORMAT_CLASSES.some((c) => only.classList.contains(c))) return false;
  if (!MACHINE_DATE.test((only.textContent ?? '').trim())) return false;
  let before = '';
  let after = '';
  // Text nodes only: the date's element is the one child, and a comment is not text.
  for (let n = only.previousSibling; n; n = n.previousSibling)
    if (n.nodeType === Node.TEXT_NODE) before = (n.textContent ?? '') + before;
  for (let n = only.nextSibling; n; n = n.nextSibling)
    if (n.nodeType === Node.TEXT_NODE) after += n.textContent ?? '';
  return before.trim() === '(' && after.trim() === ')';
}

/** How many headings make a page long enough for a contents box, and how many it lists. */
export const CONTENTS_MIN = 4;
const CONTENTS_MAX = 250;
const CONTENTS_MIN_TEXT = 2500; // characters of page text
const CONTENTS_END = 'toc-end';

/**
 * A contents box for a long page, from its own `h2` and `h3`: a navigation landmark holding a folded
 * list (one tab stop until it is opened), with a link past itself. Placed before the first heading.
 * Each heading is named by the id it has, or is given one in the sanitiser's namespace (`pg-toc-N`,
 * never one the page already uses). Not built when the page brings its own (a man page's Sections
 * box, a wiki's own `#toc`), nor for headings inside a box of the reader's own or a table.
 */
function addContents(out: DocumentFragment): void {
  // The page's own: a man page's Sections box, a wiki's table of contents (a list of links, not a
  // bare `<a name="toc">`). A question page is a thread of posts, not sections of one text.
  const own = out.querySelector(`#${anchorId('toc')}`);
  if (own && own.querySelectorAll('a[href]').length >= 2) return;
  if (out.querySelector(`#${anchorId('man-sections')}, [${ROLE_ATTR}^="thread-"]`)) return;
  // A heading's name: its text without a wiki's "[edit]" link, which is part of that text once
  // its class is gone. Only that link's own words: "Sources [Edition of 1902]" is a title.
  const nameOf = (hd: Element): string =>
    (hd.textContent ?? '')
      .replace(/\s+/g, ' ')
      .replace(/\s*\[\s*edit(?:\s+source)?(?:\s*\|\s*edit(?:\s+source)?)?\s*\]\s*$/i, '')
      .trim();
  // A heading with no name (empty, or nothing but its "[edit]" link) gets no entry.
  const headings = Array.from(out.querySelectorAll<HTMLElement>('h2, h3'))
    .filter((hd) => !hd.closest(`[${ROLE_ATTR}], table`) && nameOf(hd))
    .slice(0, CONTENTS_MAX);
  if (headings.length < CONTENTS_MIN) return;
  // A page of a few lines needs no list of them (a dictionary entry of four short senses).
  if ((out.textContent ?? '').length < CONTENTS_MIN_TEXT) return;
  // The first element of each id: a heading that shares its id with an earlier element (two
  // "History" sections), or has an empty one, cannot be reached by it and is given its own.
  const firstOf = new Map<string, Element>();
  for (const e of out.querySelectorAll('[id]')) if (!firstOf.has(e.id)) firstOf.set(e.id, e);
  let n = 0;
  const list = document.createElement('ol');
  let sub: HTMLElement | null = null;
  let last: HTMLElement | null = null;
  for (const hd of headings) {
    if (!hd.id || hd.id === anchorId('') || firstOf.get(hd.id) !== hd) {
      do n += 1;
      while (firstOf.has(anchorId(`toc-${n}`)));
      hd.id = anchorId(`toc-${n}`);
      firstOf.set(hd.id, hd);
    }
    const a = document.createElement('a');
    a.setAttribute('href', `#${hd.id}`);
    a.dataset.anchor = hd.id;
    a.dir = 'auto';
    // Cut by characters, never through one (an emoji is two code units).
    a.textContent = Array.from(nameOf(hd)).slice(0, 160).join('');
    const li = document.createElement('li');
    li.appendChild(a);
    if (hd.localName === 'h3' && last) {
      if (!sub) {
        sub = document.createElement('ol');
        last.appendChild(sub);
      }
      sub.appendChild(li);
    } else {
      list.appendChild(li);
      // Only a section holds subsections: an h3 before any h2 stands beside the ones after it.
      if (hd.localName === 'h2') last = li;
      sub = null;
    }
  }
  const nav = document.createElement('nav');
  nav.setAttribute(ROLE_ATTR, CONTENTS_ROLE);
  nav.setAttribute('aria-label', 'Contents');
  // The reader's own words, in English whatever the page's language: not the page's to translate
  // (`core/translate.ts` leaves `[data-mt]` alone), and kept whole in a right-to-left page.
  nav.setAttribute('data-mt', 'ui');
  const ours = (text: string): HTMLElement => {
    const b = document.createElement('bdi');
    b.lang = 'en';
    b.textContent = text;
    return b;
  };
  const box = document.createElement('details');
  const summary = document.createElement('summary');
  summary.appendChild(ours(`Contents (${headings.length} sections)`));
  let endId = anchorId(CONTENTS_END);
  for (let i = 2; firstOf.has(endId); i++) endId = anchorId(`${CONTENTS_END}-${i}`);
  const skip = document.createElement('a');
  skip.setAttribute('href', `#${endId}`);
  skip.dataset.anchor = endId;
  skip.appendChild(ours('Skip the contents'));
  const skipLine = document.createElement('p');
  skipLine.appendChild(skip);
  box.append(summary, skipLine, list);
  nav.appendChild(box);
  const end = document.createElement('span');
  end.id = endId;
  // Before the first heading: outside a link, a list or a quotation that holds it, and before the
  // folded section it is the title of (a box inside a link would follow the link when opened).
  let at: Element = headings[0]!;
  for (let p = at.parentElement; p; p = p.parentElement)
    if (/^(?:a|li|ul|ol|dl|dd|dt|details|summary|blockquote)$/.test(p.localName)) at = p;
  at.before(nav, end);
}

/** The first infobox of an article sits after its lead paragraph, not before it: on a narrow screen
 * the reader meets the subject before a screen of facts, and on a wide one the box floats beside
 * the text that follows (the wrapper floats, never the table). A move in the page, done once here. */
function infoboxAfterLead(box: Element | undefined): void {
  if (!box) return;
  const isLead = (e: Element): boolean =>
    e.localName === 'p' && (e.textContent ?? '').trim().length >= 40;
  // Only a box that stands before the lead moves. One the page already put after a paragraph, or
  // in a later section, is where its author wanted it (it moved one paragraph further down).
  // The page's own title (`<h1>`) above the box opens no section.
  for (let b = box.previousElementSibling; b; b = b.previousElementSibling)
    if (isLead(b) || /^h[2-6]$/.test(b.localName)) return;
  let n = box.nextElementSibling;
  for (let i = 0; n && i < 12; i++, n = n.nextElementSibling) {
    // Never past a heading, a folded section, a list or a block that holds a section: the lead is
    // the paragraph right after the box (a hatnote, as a `<div>` or a `<dl>`, or a picture between
    // them at most).
    if (
      /^(?:h[1-6]|details|nav|table|ul|ol)$/.test(n.localName) ||
      n.hasAttribute(ROLE_ATTR) ||
      n.querySelector('h1, h2, h3, h4, h5, h6')
    )
      return;
    if (isLead(n)) {
      n.after(box);
      return;
    }
  }
}

/** Open every folded section (`<details>`) around a place in the page, so that landing on it
 * shows it: wiki archives fold each section with its heading as the summary. */
export function revealAnchor(el: Element): void {
  for (let d = el.closest('details'); d; d = d.parentElement?.closest('details') ?? null) {
    // A heading that is its section's own summary is visible folded; its section opens all the same.
    (d as HTMLDetailsElement).open = true;
  }
}

/** Wiki template leftovers in a page's text: a parameter never filled in (`{{{name}}}`), and a category
 * or file link with no name (`[[Category:]]`, `[[File:|thumb|]]`, an unsigned comment's `[[User:|]]`
 * and `[[Special:Contributions/|]]` on explain xkcd), a magic word (`{{PAGENAME}}`,
 * Energypedia's file pages), a link to a template (`[[Template:Pub Tag Improved Cookstoves}]]`,
 * Energypedia, 2026-10-21 audit). Never a page's words: Gardenology
 * and Appropedia pages showed them in place of the values their templates lacked (2026-10-19 audit).
 * Text in code blocks is left alone. */
const TEMPLATE_LEFTOVERS =
  /\[\[\s*(?:\{\{\{[^{}]{1,40}\}\}\}|[A-Z][A-Za-z]{1,20}(?:[ _][A-Za-z]{1,20})?\s*:\s*(?:[A-Z][A-Za-z]{1,30}\/)?(?:\|[^[\]|]{0,40})*|Template\s*:[^[\]]{1,80})\s*\]\]|\{\{\{[\w -]{1,40}(?:\|[^{}]{0,40})?\}\}\}|\{\{(?:FULL|BASE|SUB)?PAGENAMEE?\}\}|\{\{(?:SITENAME|NAMESPACE)\}\}/g;
const LEFTOVER_MARK = '\uE000'; // private use: a page's text has it only from an icon font, if ever
const EMPTIED_BRACKETS = /\(\s*\uE000[\s\uE000]*\)/g;
const CODE_TAGS = new Set(['pre', 'code', 'kbd', 'samp', 'textarea']);

/** The page a `<frame>` or `<iframe>` showed: its source rewritten to the archive's asset route
 * (`/v1/assets/<source>/<generation>/<path>.html`), as the address of that page. */
function framePage(el: Element): { address: string; name: string } | null {
  const m = /^\/v1\/assets\/([^/]+)\/[^/]+\/([^?#]+\.html?)$/i.exec(el.getAttribute('src') ?? '');
  if (!m) return null;
  let path: string;
  try {
    path = decodeURIComponent(m[2]!);
  } catch {
    return null;
  }
  const name = (
    el.getAttribute('title') ||
    el.getAttribute('name') ||
    path.split('/').pop() ||
    path
  ).trim();
  return { address: makeAddress(m[1]!, path), name };
}

export function withoutTemplateLeftovers(text: string): string {
  let t = text;
  let marked = false;
  // Again until nothing changes: [[Image:{{{range_map}}}|{{{width}}}|]] is a nameless image link
  // once its parameters are gone (Gardenology, 2026-10-20 audit).
  for (let i = 0; i < 3 && (t.includes('[[') || t.includes('{{')); i++) {
    const next = t
      // A removed link leaves a mark, so the brackets it alone filled go too (below).
      .replace(TEMPLATE_LEFTOVERS, (m) => {
        if (!m.startsWith('[[')) return '';
        marked = true;
        return LEFTOVER_MARK;
      })
      .replace(BROKEN_TEMPLATE, '$1')
      .replace(UNCLOSED_TEMPLATE, unclosedTemplate)
      .replace(UNCLOSED_BOX, '')
      .replace(PARAM_TEMPLATE, '')
      .replace(CUT_LINK, '')
      .replace(TEMPLATE_OPENER, '');
    if (next === t) break;
    t = next;
  }
  // `([[User talk:{{{1}}}|talk]])` is `()` once its link is gone (explain xkcd's unsigned comments,
  // 2026-10-22 audit); parentheses a page writes itself (`main()`) never held a mark.
  if (marked) t = t.replace(EMPTIED_BRACKETS, '').replaceAll(LEFTOVER_MARK, '');
  if (t.includes('[['))
    t = t.replace(UNLINKED, (_m, title: string, label?: string) => label ?? title);
  return t.includes('&') ? t.replace(ESCAPED_TWICE, (e) => UNESCAPE[e] ?? e) : t;
}

/** A template a translation broke, so the wiki printed it (Gentoo's handbook in Chinese and Japanese:
 * `{{Package|net-wireless/wpa_supplicant} }`): its argument, the words it would have shown. */
const BROKEN_TEMPLATE = /\{\{[A-Z][A-Za-z]{1,20}\|([^{}|]{1,100})\}\s+\}/g;

/** A template the wiki left open and printed at the end of its text: LibrePathology's references
 * `{{Ref HospAuto|` (2026-10-20 audit) and `{{Ref APBR|344 Q2` (2026-10-24). What it would have shown
 * stays: its arguments, after the cited work's abbreviation for a `Ref` template ("APBR 344 Q2");
 * one with no arguments goes. */
const UNCLOSED_TEMPLATE = /\{\{([A-Z][\w ]{0,30})\|([^{}\n]{0,80})$/;

function unclosedTemplate(_m: string, name: string, args: string): string {
  const rest = args.trim().replace(/\s*\|\s*/g, ', ');
  if (!rest) return '';
  const work = name.startsWith('Ref ') ? name.slice(4).trim() : '';
  return work ? `${work} ${rest}` : rest;
}

/** A notice box a translation opened and never closed, its words after it: Gentoo's French and Italian
 * handbooks show `{{Tip|Une liste commentée…` and `{{Warning|Normalmente…` with no `}}` anywhere on
 * the page (2026-10-23 audit). Only the opening goes; one the text closes (`{{Tip|x}}`) is left. */
const UNCLOSED_BOX =
  /\{\{(?:Tip|Note|Notice|Warning|Important|Caution|Info|Hint|Attention|Todo)\|(?![^{}]*\}\})/g;

/** A template with named parameters the wiki printed instead of expanding: Gentoo's outdated
 * translations show `{{Talk|open|date=28 mars, 2017}}`, Energypedia's upload summaries
 * `{{Information |Description =  |Source =  }}` (2026-10-21), and the opening of a code box whose end
 * comes lines later, `{{CodeBox|title=Eksempel|lang=text|1=` (2026-10-20 audit). A named parameter
 * (`key=`) marks them: a template a page writes about has none. */
const PARAM_TEMPLATE =
  /\{\{[A-Z][A-Za-z]{1,20} ?(?:\|[^{}|\n]*)*\|\s*[A-Za-z][A-Za-z0-9_ ]{0,30}=[^{}|\n]*(?:\|[^{}|\n]*)*\}\}/g;
/** A category or file link the wiki cut short in a summary ("[[Category:MENA_(Middle_East_and_N..."):
 * Energypedia's file history, 2026-10-21 audit. */
const CUT_LINK = /\[\[(?:Category|File|Image):[^\]\n]{0,200}\.\.\.(?!\])/g;
const TEMPLATE_OPENER = /\{\{[A-Z][A-Za-z]{1,20}\|(?:[a-z0-9_]+=[^|\n{}]*\|)+(?:1=)?/g;

/** A wiki link the wiki never turned into one: `[[Colsterworth]]`, `[[Main Page|home]]` (OpenStreetMap
 * wiki, 2026-10-19 audit), shown as its words. A title starts with a capital and has no comma: a
 * chemical name (`[[2,2′-...]]`) or a list comprehension (`[[y for x in xs]]`) is not one. */
const UNLINKED = /\[\[([A-Z][^[\]|,{}]{0,80})(?:\|([^[\]|{}]{1,80}))?\]\]/g;

/** Entities escaped twice upstream, so the page shows `&quot;` (The World Factbook: "or
 * &quot;Mountain of Mercy,&quot; lies Persepolis", 2026-10-19 audit). Outside code only. */
const ESCAPED_TWICE = /&(?:quot|apos|amp|nbsp|#0*39|#0*34);/g;
const UNESCAPE: Record<string, string> = {
  '&quot;': '"',
  '&apos;': "'",
  '&#39;': "'",
  '&#039;': "'",
  '&#34;': '"',
  '&#034;': '"',
  '&amp;': '&',
  '&nbsp;': '\u00a0',
};

/** Classes of navigation-only blocks: a field's sidebar, the navboxes at the end of an article. */
const NAVIGATION_CLASSES = ['sidebar', 'vertical-navbox', 'navbox'];

function isNavigationBlock(el: Element, tag: string): boolean {
  return (
    (tag === 'table' || tag === 'div') && NAVIGATION_CLASSES.some((c) => el.classList.contains(c))
  );
}

function navigationTitle(el: Element): string {
  const head = el.querySelector('.sidebar-title, .navbox-title, caption, th');
  const text = (head?.textContent ?? '').replace(/\s+/g, ' ').trim();
  return text.length > 0 && text.length <= 80 ? text : 'Navigation';
}

/** One way to fetch a recording: a library asset path and the type the page gave it ('' if none). */
export interface MediaSource {
  path: string;
  type: string;
}

/** Captions or subtitles for a recording, held in the library. */
export interface MediaTrack {
  path: string;
  kind: 'captions' | 'subtitles';
  label: string;
  lang: string;
}

/**
 * A recording or film the page embeds and the library holds: where the player goes (`el`, on the
 * page with a plain download link in it until `ui/pagemedia.ts` builds the player) and what it
 * plays. Every path has passed `allowedImagePath`; nothing else of the page's element is kept
 * (no autoplay, no loop, no handlers, no remote address).
 */
export interface MediaSlot {
  el: HTMLElement;
  kind: 'audio' | 'video';
  sources: MediaSource[];
  tracks: MediaTrack[];
  /** A film's still picture, when the library holds it. */
  poster: string | null;
  /** The file's name, for the label and the download link. */
  name: string;
}

/** Sources and tracks read from one element at most: a page cannot make a player of a thousand. */
const MEDIA_SOURCES_MAX = 6;
const MEDIA_TRACKS_MAX = 8;
const MEDIA_TYPE_RE =
  /^[a-z0-9][\w.+-]{0,40}\/[a-z0-9][\w.+-]{0,60}(?:;\s*codecs="?[\w.,\s-]{1,80}"?)?$/i;

/** The file name at the end of an asset path, as a person would read it. */
export function assetName(path: string): string {
  const name = decodedName(path.split('?')[0]!.split('/').pop() ?? '');
  // An entry named for its query string ("song.mp3?_=1", WordPress players) is still song.mp3.
  return name.split('?')[0]!.trim() || 'recording';
}

function mediaSlot(el: Element, tag: 'audio' | 'video'): MediaSlot | null {
  const sources: MediaSource[] = [];
  const seenPaths = new Set<string>();
  const add = (src: string | null, type: string | null): void => {
    const path = src ? allowedImagePath(src.trim()) : null;
    if (!path || seenPaths.has(path) || sources.length >= MEDIA_SOURCES_MAX) return;
    seenPaths.add(path);
    const kind = (type ?? '').trim();
    sources.push({ path, type: MEDIA_TYPE_RE.test(kind) ? kind : '' });
  };
  add(el.getAttribute('src'), el.getAttribute('type'));
  const children = Array.from(el.children);
  for (const c of children)
    if (c.localName === 'source') add(c.getAttribute('src'), c.getAttribute('type'));
  if (!sources.length) return null;
  const tracks: MediaTrack[] = [];
  for (const c of children) {
    if (c.localName !== 'track' || tracks.length >= MEDIA_TRACKS_MAX) continue;
    const kind = (c.getAttribute('kind') ?? 'subtitles').toLowerCase();
    const path = allowedImagePath((c.getAttribute('src') ?? '').trim());
    if (!path || (kind !== 'captions' && kind !== 'subtitles')) continue;
    const lang = (c.getAttribute('srclang') ?? '').trim();
    tracks.push({
      path,
      kind,
      lang: /^[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*$/.test(lang) ? lang : '',
      label: (c.getAttribute('label') ?? '').replace(/\s+/g, ' ').trim().slice(0, 60),
    });
  }
  const poster =
    tag === 'video' ? allowedImagePath((el.getAttribute('poster') ?? '').trim()) : null;
  const name = assetName(sources[0]!.path);
  // Until the player is built (or where none is: a view that does not build players), the file is
  // a plain link to save it.
  const link = document.createElement('a');
  link.setAttribute('href', sources[0]!.path);
  link.setAttribute('download', name);
  link.textContent = name;
  const box = document.createElement('div');
  box.setAttribute(ROLE_ATTR, MEDIA_ROLE);
  box.append(tag === 'video' ? 'Film: ' : 'Recording: ', link);
  return { el: box, kind: tag, sources, tracks, poster, name };
}

export function sanitizeDocumentHtml(
  html: string,
  ctx: LinkContext,
): {
  fragment: DocumentFragment;
  stats: SanitizeStats;
  /** The page's own direction (`<body dir>`, else `<html dir>`): the authority, above its language tag. */
  dir: 'rtl' | 'ltr' | 'auto' | undefined;
  seen: PageSeen;
  /** The recordings and films kept, in page order: the players are built from this list, never
   * from a search of the page for elements that look like one. */
  media: MediaSlot[];
} {
  const parsed = new DOMParser().parseFromString(html, 'text/html');
  const out = document.createDocumentFragment();
  const stats: SanitizeStats = { links: 0, broken: 0, removed: 0 };
  const seen: PageSeen = { text: '', images: 0, frames: 0, canvas: 0 };
  const media: MediaSlot[] = [];
  const see = (text: string | null): void => {
    // Kept as written and collapsed once at the end, as the text of the whole page was: collapsed
    // node by node, the indentation of pretty-printed markup counted as words.
    if (!text || seen.text.length >= SEEN_RAW_CAP) return;
    if (/\S/.test(text)) seen.text += text;
    else if (!/\s$/.test(seen.text)) seen.text += ' ';
  };
  /** An element the reader drops whole still counted for what it held. */
  const seeDropped = (el: Element, tag: string): void => {
    if (UNSEEN.has(tag)) return;
    const hidden = el.cloneNode(true) as Element;
    for (const x of hidden.querySelectorAll('script, style, noscript, template, title, h1'))
      x.remove();
    if (!inHeading) see(hidden.textContent);
    seen.frames += (tag === 'iframe' ? 1 : 0) + hidden.querySelectorAll('iframe').length;
    seen.canvas += (tag === 'canvas' ? 1 : 0) + hidden.querySelectorAll('canvas').length;
    for (const img of hidden.querySelectorAll('img'))
      if (allowedImagePath(img.getAttribute('src') ?? '')) seen.images += 1;
  };
  let inHeading = 0; // inside the page's <h1>: its title, not its words
  let inTable = 0;
  /** Formula images whose MathML is shown in their place (`mathSwap`). */
  const swapped = new Set<Element>();
  // Navigation blocks, folded: expanded in place, a field's sidebar filled the first screen before
  // the lead (Gibbs free energy, Arrow's theorem: 2026-10-16 field exam). Inner ones stay as they are.
  let inNavigation = 0;
  let inCode = 0;
  let emptied = 0; // text nodes that were only template leftovers
  /** The infoboxes kept, in page order: the layout pass works from this list, not from a search. */
  const infoboxes: Element[] = [];

  const walk = (src: Node, dest: Node): void => {
    for (const child of Array.from(src.childNodes)) {
      if (child.nodeType === Node.TEXT_NODE) {
        const text = child.textContent ?? '';
        if (!inHeading) see(text);
        // TeX is not a wiki template: `2^{{{n}}}` keeps its braces (the typesetter reads this text
        // next; with them gone the formula was a different formula).
        const tex =
          text.includes('\\(') ||
          text.includes('\\[') ||
          (ctx.dollars === true && text.includes('$'));
        const clean = inCode || tex ? text : withoutTemplateLeftovers(text);
        if (clean !== text && !clean.trim()) emptied += 1;
        dest.appendChild(document.createTextNode(clean));
        continue;
      }
      if (child.nodeType !== Node.ELEMENT_NODE) continue; // comments, PIs
      const el = child as Element;
      const tag = el.tagName.toLowerCase();
      if (tag === 'noframes') {
        // A frameset page's text for browsers without frames, which the parser keeps as raw text
        // (Javadoc's "Frame Alert … Non-frame version", shown as markup: 2026-10-19 audit).
        walk(new DOMParser().parseFromString(el.textContent ?? '', 'text/html').body, dest);
        continue;
      }
      if ((tag === 'frame' || tag === 'iframe') && framePage(el)) {
        // A frame is never loaded here: a link to the page it showed, when the archive holds it.
        const { address, name } = framePage(el)!;
        if (tag === 'iframe') seen.frames += 1;
        const p = document.createElement('p');
        const a = document.createElement('a');
        a.setAttribute('href', `#${address}`);
        a.dataset.wsp = address;
        a.textContent = name;
        p.append('Frame: ', a);
        dest.appendChild(p);
        stats.links += 1;
        continue;
      }
      if (
        (tag === 'audio' || tag === 'video') &&
        !HIDDEN_CLASSES.some((c) => el.classList.contains(c))
      ) {
        // A recording or film the library holds gets a player (ui/pagemedia.ts); one it does not
        // hold (a remote address, a blob, nothing) is dropped as before.
        const slot = mediaSlot(el, tag);
        if (slot) {
          media.push(slot);
          if (!inHeading) seen.recordings = (seen.recordings ?? 0) + 1;
          dest.appendChild(slot.el);
          continue;
        }
      }
      if (
        DROP.has(tag) ||
        HIDDEN_CLASSES.some((c) => el.classList.contains(c)) ||
        hiddenDateWrapper(el, tag)
      ) {
        seeDropped(el, tag);
        stats.removed += 1;
        // A hidden element can still be a place links lead to (`<span class="mw-empty-elt" id>`).
        const id = DROP.has(tag) ? null : el.getAttribute('id');
        if (id)
          dest.appendChild(Object.assign(document.createElement('span'), { id: anchorId(id) }));
        continue;
      }
      if (tag === 'math') {
        if (!inHeading) see(el.textContent);
        let math = sanitizeMath(el);
        if (!math && ctx.mathSwap) {
          // Wikipedia's hidden copy stands in for its image only when it shows all the image does.
          const img = fallbackImageOf(el);
          const own = img ? copyMath(el) : null;
          if (img && own?.lossless) {
            math = own.math;
            swapped.add(img);
          }
        }
        if (math) dest.appendChild(math);
        else stats.removed += 1;
        continue;
      }
      if (inNavigation === 0 && isNavigationBlock(el, tag)) {
        const box = document.createElement('details');
        box.setAttribute(ROLE_ATTR, 'navigation');
        const summary = document.createElement('summary');
        summary.textContent = navigationTitle(el);
        box.appendChild(summary);
        inNavigation += 1;
        walk({ childNodes: [el] } as unknown as Node, box);
        inNavigation -= 1;
        dest.appendChild(box);
        continue;
      }
      if (!KEEP.has(tag)) {
        // Unwrap unknown wrappers (font, center, main, custom tags, ...), keeping an id as a place to
        // land: "Skip to content" and contents links pointed at a <main id> that was gone (2026-10-16).
        const id = el.getAttribute('id');
        if (id)
          dest.appendChild(Object.assign(document.createElement('span'), { id: anchorId(id) }));
        walk(el, dest);
        continue;
      }
      if (tag === 'img') {
        if (!inHeading && allowedImagePath(el.getAttribute('src') ?? '')) seen.images += 1;
        if (swapped.has(el)) continue; // its MathML is on the page
        dest.appendChild(sanitizeImage(el, stats));
        continue;
      }
      const copy = document.createElement(tag);
      const allowed = TAG_ATTRS[tag];
      for (const attr of Array.from(el.attributes)) {
        const name = attr.name.toLowerCase();
        if (name === 'href') continue;
        if (name === ROLE_ATTR) {
          // A styling hook set by the page rewrites (threads): a short word, never read aloud.
          if (/^[a-z-]{1,32}$/.test(attr.value) && !OWN_ROLES.has(attr.value))
            copy.setAttribute(ROLE_ATTR, attr.value);
          continue;
        }
        if (!GLOBAL_ATTRS.has(name) && !allowed?.has(name)) continue;
        if (name === 'id') copy.setAttribute('id', anchorId(attr.value));
        else copy.setAttribute(name, attr.value);
      }
      if (tag === 'a') {
        // `<a name="x">` is a place to land, the usual form on old sites, man pages and Gutenberg
        // HTML: kept as an id when the element has none.
        const name = el.getAttribute('name');
        if (name && !copy.hasAttribute('id')) copy.setAttribute('id', anchorId(name));
        const href = el.getAttribute('href');
        if (href !== null) rewriteAnchor(copy as HTMLAnchorElement, href, ctx, stats);
      }
      const code = CODE_TAGS.has(tag);
      if (code) inCode += 1;
      if (tag === 'h1') inHeading += 1;
      if (tag === 'table') inTable += 1;
      const emptiedBefore = emptied;
      walk(el, copy);
      if (code) inCode -= 1;
      if (tag === 'h1') inHeading -= 1;
      if (tag === 'table') inTable -= 1;
      if (
        tag === 'li' &&
        emptied > emptiedBefore &&
        !copy.textContent?.trim() &&
        !copy.querySelector('img, svg, math')
      ) {
        // A list item that held only a template leftover is not an empty bullet (Energypedia's
        // `[[Template:Pub Tag …}]]`, 2026-10-21 audit).
        stats.removed += 1;
        continue;
      }
      if (
        tag === 'a' &&
        copy.hasAttribute('href') &&
        !copy.textContent?.trim() &&
        !copy.querySelector('img')
      ) {
        // An icon-font link (`<i class="fa fa-download">`) is empty once classes go: name it by its
        // title (the Gutenberg cover page's EPUB and HTML links were invisible, 2026-10-16 field exam).
        // A page of the library with no name is named by its address; a link out of the library
        // with no name (a share button, a social icon) is left out: there is nothing to see or follow.
        const label =
          el.getAttribute('title')?.trim() ||
          el.getAttribute('aria-label')?.trim() ||
          copy.getAttribute('download') ||
          (copy.dataset.wsp && !copy.dataset.missing ? addressLabel(copy.dataset.wsp) : '');
        if (!label) {
          stats.removed += 1;
          continue;
        }
        copy.textContent = label;
      }
      if (tag === 'table' && inTable === 0 && inNavigation === 0) {
        // A table wider than the page scrolls in its own box, not the page (a phone showed a third
        // of a wide table and the whole page slid sideways). Not a table inside a table, nor one in
        // a folded navigation box.
        const box = document.createElement('div');
        box.setAttribute(ROLE_ATTR, TABLE_SCROLL_ROLE);
        box.appendChild(copy);
        if (el.classList.contains('infobox')) {
          // An article's box of facts: its own wrapper around the scroll box, which is what the
          // page styles lay out (classes are gone by now).
          const info = document.createElement('div');
          info.setAttribute(ROLE_ATTR, INFOBOX_ROLE);
          info.appendChild(box);
          infoboxes.push(info);
          dest.appendChild(info);
          continue;
        }
        dest.appendChild(box);
        continue;
      }
      dest.appendChild(copy);
    }
  };
  walk(parsed.body, out);
  // A frameset page's <noframes> follows its <frameset>, outside the body the parser gives it.
  if (parsed.body?.localName === 'frameset')
    for (const nf of Array.from(parsed.documentElement.children))
      if (nf.localName === 'noframes') walk({ childNodes: [nf] } as unknown as Node, out);
  // A wiki's blank lines are empty paragraphs (`<p><br></p>`): a run of them is one blank line, not a
  // screen of white (Energypedia: twelve in a row closing an article, 2026-10-21 audit).
  const blank = (n: Node | null): boolean =>
    n instanceof Element &&
    n.localName === 'p' &&
    !n.textContent?.trim() &&
    [...n.children].every((c) => c.localName === 'br');
  for (const p of Array.from(out.querySelectorAll('p'))) {
    let before = p.previousSibling;
    while (before?.nodeType === Node.TEXT_NODE && !before.textContent?.trim())
      before = before.previousSibling;
    if (blank(p) && blank(before)) p.remove();
  }
  infoboxAfterLead(infoboxes[0]);
  addContents(out);
  // A link to a place in the page that is not there (a dropped navigation bar) is plain text.
  const ids = new Set([...out.querySelectorAll('[id]')].map((e) => e.id));
  for (const a of out.querySelectorAll<HTMLAnchorElement>('a[data-anchor]')) {
    // The link names its target as its page wrote it (`#Caf%C3%A9` for id="Café"): it is given
    // the id that is there.
    const id = resolveAnchor(anchorName(a.dataset.anchor!), (x) => ids.has(x));
    if (id) {
      a.dataset.anchor = id;
      a.setAttribute('href', `#${id}`);
    } else {
      a.removeAttribute('href');
      delete a.dataset.anchor;
    }
  }
  seen.text = seen.text.replace(/\s+/g, ' ').trim().slice(0, SEEN_TEXT_CAP);
  const dir =
    ownDir(parsed.body?.getAttribute('dir')) ?? ownDir(parsed.documentElement?.getAttribute('dir'));
  return { fragment: out, stats, dir, seen, media };
}

/**
 * A table's scroll box is a tab stop and a named region only while its table is wider than it:
 * a stop on every table would be dozens on an article, and the whole page on a site laid out as one
 * table. Named from the table's caption.
 */
export function updateTableScroll(box: HTMLElement): void {
  if (box.scrollWidth > box.clientWidth + 1) {
    const caption = (box.querySelector('caption')?.textContent ?? '').replace(/\s+/g, ' ').trim();
    box.setAttribute('tabindex', '0');
    box.setAttribute('role', 'region');
    box.setAttribute('aria-label', caption ? `Table: ${caption.slice(0, 80)}` : 'Table');
  } else {
    box.removeAttribute('tabindex');
    box.removeAttribute('role');
    box.removeAttribute('aria-label');
  }
}

/** Keeps every table scroll box under `root` right as the layout changes, for the page's life. */
export function watchTableScroll(root: ParentNode, life: AbortSignal): void {
  if (typeof ResizeObserver !== 'function' || life.aborted) return;
  const boxes = root.querySelectorAll<HTMLElement>(`[${ROLE_ATTR}="${TABLE_SCROLL_ROLE}"]`);
  if (!boxes.length) return;
  const watcher = new ResizeObserver((entries) => {
    const changed = new Set<HTMLElement>();
    for (const e of entries) {
      const box = (e.target as Element).closest<HTMLElement>(
        `[${ROLE_ATTR}="${TABLE_SCROLL_ROLE}"]`,
      );
      if (box) changed.add(box);
    }
    for (const box of changed) updateTableScroll(box);
  });
  for (const box of boxes) {
    watcher.observe(box); // the page got narrower
    if (box.firstElementChild) watcher.observe(box.firstElementChild); // the table got wider
  }
  life.addEventListener('abort', () => watcher.disconnect(), { once: true });
}

/** "wsp://site/a/b_c%20d" -> "b c d": a name for a link that has none. */
function addressLabel(address: string): string {
  const tail =
    address
      .replace(/[?#].*$/, '')
      .replace(/\/+$/, '')
      .split('/')
      .pop() ?? '';
  let name = tail;
  try {
    name = decodeURIComponent(tail);
  } catch {
    /* keep it as written */
  }
  return name.replace(/[_]+/g, ' ').trim() || address;
}

function sanitizeImage(el: Element, stats: SanitizeStats): Node {
  const src = el.getAttribute('src') ?? '';
  const alt = el.getAttribute('alt') ?? '';
  const path = allowedImagePath(src);
  if (path !== null) {
    const img = document.createElement('img');
    img.src = path;
    img.alt = alt;
    if (MATH_FALLBACK.test(el.getAttribute('class') ?? '') || el.closest(INVERT_WRAPPERS))
      img.setAttribute(ROLE_ATTR, INK_ROLE);
    img.loading = 'lazy';
    img.decoding = 'async';
    for (const a of ['width', 'height']) {
      const v = el.getAttribute(a);
      if (v && /^\d{1,4}$/.test(v)) img.setAttribute(a, v);
    }
    const title = el.getAttribute('title');
    if (title) img.title = title; // plain text; a comic's hover text lives here
    // High-density variants, each checked like src: `a.png 2x, b.png 3x`.
    const srcset = (el.getAttribute('srcset') ?? '')
      .split(',')
      .map((item) => item.trim().split(/\s+/))
      .filter(([u, d]) => u && (!d || /^\d+(\.\d+)?[xw]$/.test(d)))
      .map(([u, d]) => [allowedImagePath(u!), d] as const)
      .filter(([u]) => u !== null)
      .map(([u, d]) => (d ? `${u} ${d}` : u!));
    if (srcset.length) img.setAttribute('srcset', srcset.join(', '));
    return img;
  }
  stats.removed += 1;
  return imagePlaceholder(alt);
}

export function imagePlaceholder(alt: string): HTMLElement {
  const span = document.createElement('span');
  span.className = 'broken-image';
  span.setAttribute('role', 'img');
  span.setAttribute('aria-label', alt ? `Image not in library: ${alt}` : 'Image not in library');
  span.textContent = alt ? `[IMAGE: ${alt}]` : '[IMAGE]';
  return span;
}

const IMAGE_BUSY_TRIES = 4;

/** An image the archive answers with no picture (an HTML error page the crawl saved under a .png
 * name, a file it never got: LibreTexts, 2026-10-19 audit) becomes the placeholder of an image the
 * library does not hold, with its caption, instead of a broken-image icon. A busy library (503) is
 * not an answer: the image is asked for again after the Retry-After the library gave, a few times
 * (explain xkcd's maps were "not in library" while the lanes restarted, 2026-10-21 audit). */
export function replaceBrokenImages(root: ParentNode): void {
  for (const img of root.querySelectorAll('img')) {
    let tries = 0;
    const swap = () => img.replaceWith(imagePlaceholder(img.getAttribute('alt')?.trim() ?? ''));
    const failed = async () => {
      const url = img.currentSrc || img.src;
      let wait = 0;
      if (tries < IMAGE_BUSY_TRIES && url) {
        try {
          const res = await fetch(url, { cache: 'no-store' });
          if (res.status === 503) wait = Number(res.headers.get('Retry-After')) || 5;
          // An empty answer is the archive's own empty file (MDWiki's rabies chart is 0 bytes in its
          // ZIM, 2026-10-24 audit): no picture to wait for.
          else if (res.ok && res.headers.get('Content-Length') !== '0') wait = 1; // it came this time
        } catch {
          wait = 0; // the library itself is gone: nothing to wait for
        }
      }
      if (!img.isConnected) return; // the reader moved on
      if (!wait) {
        img.removeEventListener('error', failed);
        swap();
        return;
      }
      tries += 1;
      setTimeout(() => {
        if (!img.isConnected) return;
        const srcset = img.getAttribute('srcset');
        if (srcset !== null) img.setAttribute('srcset', srcset);
        img.setAttribute('src', img.getAttribute('src') ?? ''); // setting src loads it again
      }, Math.min(wait, 30) * 1000);
    };
    img.addEventListener('error', failed); // listening before the page is shown
  }
}

export function rewriteAnchor(
  a: HTMLAnchorElement,
  href: string,
  ctx: LinkContext,
  stats?: SanitizeStats,
): LinkTarget {
  const target = resolveHref(href, ctx);
  if (stats) stats.links += 1;
  switch (target.kind) {
    case 'local':
      a.setAttribute('href', `#${target.address}`);
      a.dataset.wsp = target.address;
      break;
    case 'anchor':
      a.setAttribute('href', `#${anchorId(target.id)}`);
      a.dataset.anchor = anchorId(target.id);
      break;
    case 'none':
      a.removeAttribute('href');
      break;
    case 'download':
      a.setAttribute('href', target.path);
      if (target.view) {
        a.setAttribute('target', '_blank');
        a.setAttribute('rel', 'noopener');
        if (PDF_FILE.test(target.name)) a.dataset.pdf = target.name;
      } else a.setAttribute('download', target.name);
      break;
    case 'missing':
      if (stats) stats.broken += 1;
      a.setAttribute('href', `#${target.address}`);
      a.dataset.wsp = target.address;
      a.dataset.missing = target.original;
      a.classList.add('broken-link');
      a.setAttribute('title', `Not in library: ${target.original}`);
      break;
  }
  return target;
}
