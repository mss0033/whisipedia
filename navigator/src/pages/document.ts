/**
 * wsp://<source>/<native_id> — a document rendered inside the period page
 * frame, with webring bar, provenance footer, time machine and View Source
 * Data.
 */
import { ApiRequestError } from '../api/client.ts';
import type { DocumentResponse, SearchResults, SourceInfo } from '../api/types.ts';
import { docIdToAddress, makeAddress, searchAddress } from '../core/address.ts';
import { diffLines, diffStats } from '../core/diff.ts';
import { dirOf, isDefaultLanguage, ownDir } from '../core/dir.ts';
import { type Child, h } from '../core/dom.ts';
import { formatDate, formatNumber } from '../core/format.ts';
import {
  allowedImagePath,
  findAnchor,
  type PageSeen,
  replaceBrokenImages,
  sanitizeDocumentHtml,
  watchTableScroll,
} from '../core/links.ts';
import {
  formatLabel,
  mediaKindOf,
  readSkin,
  remember,
  resumeAt,
  writeSkin,
} from '../core/media.ts';
import type { Route } from '../core/router.ts';
import { hasTex, typesetSoon } from '../core/tex.ts';
import { renderPlainText } from '../core/text.ts';
import { translationBar } from '../core/translate.ts';
import { mountPdfView } from '../pdf/mount.ts';
import {
  asOf,
  badge,
  errorPage,
  KIND_LABELS,
  licenseBadge,
  pageHeading,
  wspLink,
} from '../ui/components.ts';
import { mountPageMedia } from '../ui/pagemedia.ts';
import { audioDeck, videoPlayer } from '../ui/player.ts';
import { sheetZoom } from '../zoom/mount.ts';
import { type ArchiveContext, archiveBrowser } from './archive.ts';
import { comicBar, comicView, isComic, looksLikeComic } from './comics.ts';
import { structureOf, structureView } from './crystal.ts';
import { linkCodeSections, parseCase, renderCase } from './legal.ts';
import { isManPage, looksLikeManPage, manPageView } from './manpages.ts';
import { looksLikePlanetMath, planetMathView } from './planetmath.ts';
import { POOL_SOURCE } from './practice.ts';
import { isBook, RESUME_ID, type ReaderContext, renderBook } from './reader.ts';
import { isThread, threadView } from './threads.ts';
import type { AppServices, PageContext, PageResult } from './types.ts';

type DocRoute = Extract<Route, { page: 'document' }>;
type SearchHit = SearchResults['hits'][number];

/**
 * Small LRU so Back/Forward are instant, bounded by entries and by size: forty 1-2 MB articles
 * held 100-160 MB of tab memory (review 2026-10-14).
 */
export class Lru<V> {
  private readonly map = new Map<string, V>();
  private total = 0;
  constructor(
    private readonly max: number,
    private readonly maxSize = Number.POSITIVE_INFINITY,
    private readonly sizeOf: (v: V) => number = () => 0,
  ) {}
  get(k: string): V | undefined {
    const v = this.map.get(k);
    if (v !== undefined) {
      this.map.delete(k);
      this.map.set(k, v);
    }
    return v;
  }
  set(k: string, v: V): void {
    this.delete(k);
    this.map.set(k, v);
    this.total += this.sizeOf(v);
    while (this.map.size > 1 && (this.map.size > this.max || this.total > this.maxSize)) {
      this.delete(this.map.keys().next().value!);
    }
  }
  delete(k: string): void {
    const old = this.map.get(k);
    if (old === undefined) return;
    this.total -= this.sizeOf(old);
    this.map.delete(k);
  }
  get size(): number {
    return this.map.size;
  }
}

/** UTF-16 code units of a document's bodies, about its bytes in the tab. */
function docSize(doc: DocumentResponse): number {
  return 2 * ((doc.html?.length ?? 0) + (doc.text?.length ?? 0)) + 4096;
}

const cache = new Lru<DocumentResponse>(40, 24 * 1024 * 1024, docSize);

/** A document fetched elsewhere (the dictionary's lookup) served by the next visit instead of again. */
export function rememberDocument(id: string, doc: DocumentResponse): void {
  cache.set(`${id}@`, doc);
}

/**
 * A catalog card's "does the library hold this book?" search, remembered by title: Back, Forward
 * and a second visit ran the 2-5 s search again (review 2026-10-14).
 */
const lookups = new Lru<Promise<SearchHit[]>>(200);

function lookupBooks(ctx: PageContext, title: string): Promise<SearchHit[]> {
  const key = title.toLowerCase();
  const hit = ctx.opts.reload ? undefined : lookups.get(key);
  if (hit) return hit;
  const found = ctx.app.api.search({ q: title, kind: 'books', page_size: 10 }).then((r) => r.hits);
  lookups.set(key, found);
  found.catch(() => lookups.delete(key)); // a failure is not remembered
  return found;
}

/** Ids a mistyped or older link may have meant: with a trailing slash, and with the last part's first
 * letter in the other case. At most two extra requests, only after a 404. */
export function nearMisses(id: string): string[] {
  const out: string[] = [];
  if (!id.endsWith('/')) out.push(`${id}/`);
  const cut = id.lastIndexOf('/') + 1;
  const first = id.charAt(cut);
  const flipped = first === first.toLowerCase() ? first.toUpperCase() : first.toLowerCase();
  if (flipped !== first) out.push(id.slice(0, cut) + flipped + id.slice(cut + 1));
  return out;
}

/** `text`: also the plain text of an HTML page (only the diff needs it). */
async function loadDoc(
  ctx: PageContext,
  id: string,
  at?: string,
  text = false,
): Promise<DocumentResponse> {
  const key = `${id}@${at ?? ''}${text ? '+text' : ''}`;
  if (!ctx.opts.reload) {
    const hit = cache.get(key);
    if (hit) return hit;
  }
  let doc: DocumentResponse;
  try {
    doc = await ctx.app.api.document(id, { at, text }, ctx.signal);
  } catch (err) {
    // A link or a typed address that lost a native id's trailing slash (`xkcd.com/935` for
    // `xkcd.com/935/`): one more try with it, as the API's resolver does.
    if (!(err instanceof ApiRequestError && err.status === 404)) throw err;
    // Variants of a near miss, tried in order: the trailing slash some native ids end with
    // (`xkcd.com/935` for `xkcd.com/935/`), then the other case of the last part's first letter
    // (`/Safety` for `/safety`, 2026-10-14 field exam).
    let found: DocumentResponse | null = null;
    for (const variant of nearMisses(id)) {
      found = await ctx.app.api.document(variant, { at, text }, ctx.signal).catch(() => null);
      if (found) break;
    }
    if (!found) throw err;
    doc = found;
  }
  cache.set(key, doc);
  return doc;
}

function asOfText(doc: DocumentResponse): string {
  return doc.timestamp ? formatDate(doc.timestamp) : (doc.generation_id ?? 'an unknown date');
}

export function isPreformatted(doc: Pick<DocumentResponse, 'source_id' | 'kind'>): boolean {
  // the kernel's reStructuredText keeps its layout (indented definitions, code)
  return doc.source_id === 'rfc' || doc.source_id === 'linux-kernel-docs' || doc.kind === 'data';
}

/** The `dir` of a stored page's `<body>`, else of its `<html>`, read from its markup. */
export function storedDir(html: string): 'rtl' | 'ltr' | 'auto' | undefined {
  const of = (tag: string) =>
    ownDir(
      new RegExp(`<${tag}\\b[^>]*?\\sdir\\s*=\\s*["']?([a-z]+)`, 'i').exec(
        html.slice(0, 20_000),
      )?.[1],
    );
  return of('body') ?? of('html');
}

/** The page heading already shows the title: drop a first line that only repeats it. */
export function withoutTitleLine(text: string, title: string): string {
  const m = /^\s*([^\n]*)\n?/.exec(text);
  const norm = (x: string) => x.replace(/\s+/g, ' ').trim().toLowerCase();
  return m && norm(m[1]!) === norm(title) && norm(title) ? text.slice(m[0].length) : text;
}

export function renderBody(
  doc: DocumentResponse,
  reader?: ReaderContext,
): { node: HTMLElement; broken: number; seen?: PageSeen } {
  if (reader && isBook(doc) && doc.text?.trim()) {
    return { node: renderBook(doc, withoutTitleLine(doc.text, doc.title), reader), broken: 0 };
  }
  const wrap = h('div', { class: 'doc-body', lang: doc.lang });
  if (doc.format === 'html' && doc.html) {
    const page = rewritePage(doc.html, doc.source_id);
    const { fragment, stats, dir, seen, media } = sanitizeDocumentHtml(page, {
      sourceId: doc.source_id,
      nativeId: doc.native_id,
      docId: doc.doc_id,
      links: doc.links,
      dollars: doc.math === 'dollars',
    });
    // The page's own direction is the authority; else its language's, when that runs right to left.
    // Never "ltr" from a language tag: tags are often a source's default (core/dir.ts).
    // A page rewritten for its view (a thread, a comic, a man page) is its body only by then, and
    // holds words the view added: its direction is read from the page as stored, and the count for
    // the "empty page" notice is not the sanitiser's (the notice parses the stored page instead).
    const rewritten = page !== doc.html;
    const way = dir ?? (rewritten ? storedDir(doc.html) : undefined) ?? dirOf(doc.lang);
    if (way) wrap.dir = way;
    wrap.appendChild(fragment);
    // The recordings and films the page embeds and the library holds: players, from the
    // sanitiser's own list (ui/pagemedia.ts).
    if (media.length) mountPageMedia(media, { life: reader?.signal });
    return rewritten
      ? { node: wrap, broken: stats.broken }
      : { node: wrap, broken: stats.broken, seen };
  }
  // A crystal structure (COD): its summary, a drawing of its cell and its CIF (pages/crystal.ts).
  // Only a COD structure's document: not any text with a CIF file's line (2026-11-06 review).
  const structure = structureOf(doc);
  if (structure) {
    wrap.appendChild(structureView(doc, structure, reader?.signal, reader?.app.theme));
    return { node: wrap, broken: 0 };
  }
  const text = withoutTitleLine(doc.text ?? '', doc.title);
  if (!text.trim() && !doc.original) {
    // e.g. a wiki page built only from templates: the dump's copy has no text of its own.
    wrap.appendChild(
      h(
        'p',
        { class: 'notice' },
        'The library’s copy of this page has no text of its own (upstream it is assembled from other pages). ',
        wspLink(searchAddress(doc.title.replace(/[_/]+/g, ' ')), 'Search the library for it'),
        '.',
      ),
    );
    return { node: wrap, broken: 0 };
  }
  // Court opinions: a caption and paragraphs (pages/legal.ts), not raw text.
  const opinion = doc.kind === 'law' ? parseCase(doc.text ?? '', doc.title) : null;
  // A text in a right-to-left language runs that way as a whole; one whose language tag says
  // nothing (a source's default) lets each paragraph run by its own characters.
  const rtl = dirOf(doc.lang);
  if (rtl) wrap.dir = rtl;
  wrap.appendChild(
    opinion
      ? renderCase(opinion)
      : renderPlainText(text, isPreformatted(doc), {
          autoDir: !rtl && isDefaultLanguage(doc.lang),
          // How the source says its lines read (verse, or a unit per line): absent on a document an
          // older API sent, which reads as wrapped prose, as before.
          layout: doc.text_layout ?? 'wrapped',
        }),
  );
  if (doc.source_id === 'us-code') linkCodeSections(wrap, doc.doc_id, doc.links);
  return { node: wrap, broken: wrap.querySelectorAll('.broken-link').length };
}

/** What a catalog card needs to say where the book is: the book sites, and a lookup among them. */
export interface CatalogHelp {
  /** Ids of the sources whose documents are books. */
  bookSources: ReadonlySet<string>;
  /** The library's books matching a title, best first (a search with `kind=books`). */
  lookup?:
    | ((
        title: string,
      ) => Promise<
        ReadonlyArray<{ doc_id: string; title: string; address: string; source_name: string }>
      >)
    | undefined;
  now?: Date | undefined;
}

/** US public domain: a work published in year Y is free from 1 January of Y + 96 (1930 in 2026). */
export function publicDomainLine(now = new Date()): number {
  return now.getFullYear() - 96;
}

/**
 * Sources of complete, readable books, best first. A Wikisource page named after a work is often a
 * list of its editions: "Moby Dick" sent readers to a disambiguation page while Gutenberg held the
 * novel (2026-10-14 field exam).
 */
const BOOK_SOURCE_RANK = [
  'gutenberg',
  'standard-ebooks',
  'gutenberg-zim',
  'kiwix-wikisource-en-all',
  'wikisource-en',
];

/** The best search hit that is this book: same title (a subtitle or "by" may follow), best source first. */
export function bestBookMatch<
  T extends { title: string; doc_id?: string; source_id?: string | null },
>(hits: readonly T[], key: string): T | undefined {
  const same = hits.filter((hit) => {
    const k = titleKey(hit.title);
    if (/\bdisambiguation\b/.test(k)) return false;
    return (
      k === key ||
      k.startsWith(`${key} by `) ||
      k.startsWith(`${key} or `) ||
      k.startsWith(`${key} a `)
    );
  });
  const rank = (hit: T) => {
    const source = hit.source_id ?? hit.doc_id?.replace(/^wsp:/, '').split('/')[0] ?? '';
    const i = BOOK_SOURCE_RANK.indexOf(source);
    return i === -1 ? BOOK_SOURCE_RANK.length : i;
  };
  return same.sort((a, b) => rank(a) - rank(b))[0];
}

function titleKey(title: string): string {
  return title
    .normalize('NFKD')
    .replace(/[\u0300-\u036f]/g, '')
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, ' ')
    .trim();
}

/** The year a card says the book came out ("First published: 1818", "Published: Lackington, 1818"). */
export function cardYear(text: string): number | null {
  const m = /^(?:First published|Published):[^\n]*?\b(1[5-9]\d\d|20\d\d)\b/m.exec(text);
  return m ? Number(m[1]) : null;
}

const BOOK_LINK_RE = /^wsp:(gutenberg|standard-ebooks|wikisource-en)\/(.+)$/;
const BOOK_SITE_NAMES: Record<string, string> = {
  gutenberg: 'Project Gutenberg',
  'standard-ebooks': 'Standard Ebooks',
  'wikisource-en': 'Wikisource',
};

/**
 * A library catalog card (Open Library): it describes a book the library may not hold. Say where
 * the book is: in the library (a link the card carries resolves to a held book, or a book of the
 * same title turns up), elsewhere (the card names a Project Gutenberg copy the library has not
 * shelved), or nowhere free (published after the public-domain line), with the search as the
 * fallback. The owner asked for "go right to the book" or "why not" (2026-10-13).
 */
export function catalogNotice(
  doc: Pick<DocumentResponse, 'title' | 'text' | 'source_id'> &
    Partial<Pick<DocumentResponse, 'links'>>,
  source: Pick<SourceInfo, 'domain'> | undefined,
  help?: CatalogHelp,
): HTMLElement | null {
  if (!source?.domain.includes('catalog')) return null;
  const text = doc.text ?? '';
  const title = doc.title.replace(/\s*[:(].*$/, '').trim() || doc.title; // "Title : subtitle" -> "Title"
  const work = /^Work:\s*(works\/OL\d+W)\s*$/m.exec(text)?.[1];
  const workLink = work
    ? [' · ', wspLink(makeAddress(doc.source_id, work), 'All editions of this work')]
    : null;
  const searchLink = (label: string) => wspLink(searchAddress(title, { kind: 'books' }), label);
  const notice = (...body: Child[]) =>
    h(
      'div',
      { class: 'notice catalog-notice', role: 'note' },
      h('b', null, 'Catalog card. '),
      ...body,
    );
  if (/^Open Library catalog record: author\.$/m.test(text)) {
    return notice(
      'This page describes an author. ',
      searchLink(`Look for books by ${title} in the library`),
      '.',
    );
  }
  const links = doc.links ?? [];
  const held = links.find(
    (l) => l.target && help?.bookSources.has(l.target.replace(/^wsp:/, '').split('/')[0] ?? ''),
  );
  if (held?.target) {
    const m = BOOK_LINK_RE.exec(held.target);
    const where = m
      ? ` (${BOOK_SITE_NAMES[m[1]!] ?? m[1]} ${m[1] === 'gutenberg' ? '#' : ''}${m[2]})`
      : '';
    return notice(
      'The library holds this book: ',
      wspLink(docIdToAddress(held.target), h('b', null, `Read ${title}`)),
      where,
      '.',
      workLink,
    );
  }
  const promised = links
    .map((l) => BOOK_LINK_RE.exec(l.href))
    .find((m) => m && !links.find((l) => l.href === m[0])?.target);
  if (promised) {
    const site = BOOK_SITE_NAMES[promised[1]!] ?? promised[1];
    return notice(
      `${site} has this book (${promised[1] === 'gutenberg' ? '#' : ''}${promised[2]}); the library has not shelved it yet. `,
      searchLink('Look for another edition among the library’s books'),
      '.',
      workLink,
    );
  }
  const year = cardYear(text);
  const line = publicDomainLine(help?.now);
  if (year !== null && year > line) {
    return notice(
      `This page describes a book, not the book itself. Published ${year}, it is still in copyright in the United States, so no free text of it exists; the card is all the library can hold. `,
      searchLink('Look for an older edition among the library’s books'),
      '.',
      workLink,
    );
  }
  const status = h('span', { class: 'catalog-lookup', 'aria-live': 'polite' });
  const el = notice(
    'This page describes a book; it is not the book. ',
    year !== null ? `Published ${year}, it is in the public domain. ` : null,
    status,
    workLink,
  );
  const fallback = () =>
    status.replaceChildren(searchLink(`Look for “${title}” among the library’s books`), '.');
  if (!help?.lookup) {
    fallback();
    return el;
  }
  // The lookup is a search (a second or two): the reader can act at once instead of waiting on a
  // placeholder (field exam 2026-10-14).
  status.replaceChildren(
    'Checking the library’s books for a copy… ',
    searchLink('search them yourself'),
    '.',
  );
  const key = titleKey(title);
  help
    .lookup(title)
    .then((hits) => {
      const match = bestBookMatch(hits, key);
      if (match) {
        status.replaceChildren(
          'The library holds it: ',
          wspLink(match.address, h('b', null, `Read ${match.title}`)),
          ` (${match.source_name}).`,
        );
      } else {
        status.replaceChildren(
          year !== null
            ? 'No transcription of it is in the library yet. '
            : 'The library has no book by this title. ',
          searchLink('Search the library’s books'),
          '.',
        );
      }
    })
    .catch(fallback);
  return el;
}

/**
 * Page kinds rewritten before the sanitiser drops their classes: a question page (Stack Exchange) as
 * a thread, a numbered comic as a comic, a man page with a sections box. A cheap string test first: parsing every 1-2 MB article a
 * second time only to find it is neither cost a full parse per page (review 2026-10-14).
 */
function rewritePage(html: string, source: string): string {
  const thread = html.includes('data-questionid') || html.includes('id="question"');
  const comic = looksLikeComic(html);
  const man = looksLikeManPage(html);
  const planet = looksLikePlanetMath(html);
  const authors = html.includes('data-author-name');
  if (!thread && !comic && !man && !planet && !authors) return html;
  const parsed = new DOMParser().parseFromString(html, 'text/html');
  let changed = false;
  if (authors && authorButtons(parsed.body, source) > 0) changed = true;
  if (thread && isThread(parsed.body)) {
    threadView(parsed.body, source);
    changed = true;
  }
  if (comic && isComic(parsed.body)) {
    comicView(parsed.body, source);
    changed = true;
  }
  if (man && isManPage(parsed.body) && manPageView(parsed.body) > 0) changed = true;
  if (planet && planetMathView(parsed.body) > 0) changed = true;
  return changed ? parsed.body.innerHTML : html;
}

/**
 * The Gutenberg ZIM's author button (`<a class="author-btn" data-author-name="Lewis Carroll">`) opens
 * the author's books with the archive's script, which the Navigator does not run: a search for the
 * author in the same source instead of a link that went nowhere (2026-10-16 field exam).
 */
export function authorButtons(body: HTMLElement, source: string): number {
  let n = 0;
  for (const a of body.querySelectorAll<HTMLAnchorElement>('a[data-author-name]:not([href])')) {
    const name = a.dataset.authorName?.trim();
    if (!name) continue;
    a.setAttribute('href', searchAddress(name, { source }));
    a.title = `Books by ${name}`;
    n++;
  }
  return n;
}

/** Below this many characters a page's own text is a stub: its other copy is the place to read it. */
export const STUB_TEXT_CHARS = 1500;

/**
 * Other copies of the same work (the API's `copies`): the illustrated edition of a Gutenberg text, the
 * complete Wikisource rendering of an empty transclusion. A page with almost no text of its own says
 * so first (2026-10-14 field exam: readers landed on the stub and never saw the complete copy).
 */
export function copiesNotice(
  doc: Pick<DocumentResponse, 'copies' | 'text' | 'html'>,
  names: ReadonlyMap<string, string>,
): HTMLElement | null {
  const copies = doc.copies ?? [];
  if (copies.length === 0) return null;
  const stub = !doc.html && (doc.text ?? '').trim().length < STUB_TEXT_CHARS;
  // The link names the copy, not the site: "Project Gutenberg (Kiwix ZIM)" as link text read as a
  // link to that site's front page, which the page's other links with that name are (2026-10-16 field exam).
  const items = copies.map((c, i) => [
    i ? ' · ' : null,
    wspLink(c.address, h('b', null, c.why)),
    ` (${names.get(c.source_id) ?? c.source_id})`,
  ]);
  return h(
    'div',
    { class: 'notice copies-notice', role: 'note' },
    stub ? 'This page has little text here. Read it in ' : 'Also in the library: ',
    ...items,
    '.',
  );
}

/**
 * A document read in parts (the API's `parts`: a long PDF's chapters). A chapter leads to its whole and
 * to its neighbours; the whole lists its chapters (2026-10-18 audit: a chapter of a 3,311-page book had
 * no way to the book or the next chapter). `where` is "top" or "bottom": the bottom bar has no contents.
 */
export function partsNav(
  doc: Pick<DocumentResponse, 'parts'>,
  where: 'top' | 'bottom' = 'top',
): HTMLElement | null {
  const p = doc.parts;
  if (!p || p.parts.length === 0) return null;
  const i = p.index;
  const contents = h(
    'details',
    { class: 'reader-toc parts-toc', open: i === null ? true : undefined },
    h('summary', null, `Contents (${p.parts.length} parts)`),
    h(
      'ol',
      null,
      ...p.parts.map((part, n) =>
        h(
          'li',
          { class: n === i ? 'is-current' : undefined },
          n === i ? part.title : wspLink(part.address, part.title),
          part.first_page ? h('span', { class: 'fineprint' }, ` p. ${part.first_page}`) : null,
        ),
      ),
    ),
  );
  if (i === null)
    return where === 'top'
      ? h('nav', { class: 'parts-nav', 'aria-label': 'Parts' }, contents)
      : null;
  const prev = i > 0 ? p.parts[i - 1] : undefined;
  const next = i < p.parts.length - 1 ? p.parts[i + 1] : undefined;
  return h(
    'nav',
    {
      class: `parts-nav parts-nav-${where}`,
      'aria-label': where === 'top' ? 'Parts' : 'Parts (end)',
    },
    h(
      'p',
      { class: 'parts-where' },
      `Part ${i + 1} of ${p.parts.length} of `,
      wspLink(p.whole.address, h('b', null, p.whole.title)),
    ),
    h(
      'p',
      { class: 'reader-nav parts-steps' },
      prev ? wspLink(prev.address, `‹ Previous: ${prev.title}`) : null,
      prev && next ? ' · ' : null,
      next ? wspLink(next.address, `Next: ${next.title} ›`) : null,
    ),
    where === 'top' ? contents : null,
  );
}

/** A web archive's placeholder for an embedded player it did not capture (`youtube.fuzzy.replayweb.page/embed/…`): the page reads "YouTube" and nothing else (field exam 2026-10-14). Same rule as wsp_core.listing.REPLAY_STUB. */
export const REPLAY_STUB =
  /(?:^|\/)(?:[^/]*\.fuzzy\.replayweb\.page\/|(?:www\.)?google\.[a-z.]+\/maps(?:\/d)?\/embed|(?:www\.)?youtube(?:-nocookie)?\.com\/embed\/|player\.vimeo\.com\/video\/)/;

export function replayStubNotice(doc: Pick<DocumentResponse, 'native_id'>): HTMLElement | null {
  if (!REPLAY_STUB.test(doc.native_id)) return null;
  return h(
    'div',
    { class: 'notice replay-stub-notice', role: 'note' },
    h('b', null, 'Not captured. '),
    'This was an embedded player (a video or a map) on the original site. The archive kept only its frame; the video or map itself is not in the library.',
  );
}

/** A question pool reads better as a drill: offer the Exam Practice Hall. */
export function practiceNotice(
  doc: Pick<DocumentResponse, 'source_id' | 'native_id' | 'title'>,
): HTMLElement | null {
  if (doc.source_id !== POOL_SOURCE || /diagrams?/i.test(doc.title)) return null;
  return h(
    'div',
    { class: 'notice practice-notice', role: 'note' },
    h('b', null, 'Question pool. '),
    wspLink(makeAddress('practice', doc.native_id), 'Practice it in the Exam Practice Hall'),
    ': one question at a time with the answer shown, or a mock exam drawn like the real one.',
  );
}

const MAX_LISTED_LINKS = 60;

/**
 * The outbound links of a plain-text document (a Gutenberg book's illustrated edition, a PubMed
 * record's DOI and MeSH links). HTML pages carry theirs in the page; text has nowhere else to show them.
 * Pages the library holds come first; the rest are shown as broken links (not fetched, offline).
 */
export function linksList(
  doc: Pick<DocumentResponse, 'format' | 'html' | 'links'>,
): HTMLElement | null {
  if ((doc.format === 'html' && doc.html) || doc.links.length === 0) return null;
  const held = doc.links.filter((l) => l.target);
  const elsewhere = doc.links.filter((l) => !l.target);
  const items = [...held, ...elsewhere].slice(0, MAX_LISTED_LINKS).map((l) => {
    if (l.target) {
      const addr = docIdToAddress(l.target);
      const m = /^wsp:([^/]+)\/(.+)$/.exec(l.target);
      const label = m ? m[2]!.replace(/_/g, ' ') : l.target;
      return h(
        'li',
        null,
        wspLink(addr, label),
        m ? h('span', { class: 'fineprint' }, ` (${m[1]})`) : null,
      );
    }
    const addr = makeAddress('offline', '', { url: l.href });
    return h(
      'li',
      null,
      h(
        'a',
        {
          href: `#${addr}`,
          dataset: { wsp: addr, missing: l.href }, // like every link that leads out of the library
          class: 'broken-link',
          title: `Not in library: ${l.href}`,
        },
        l.href,
      ),
    );
  });
  const more = doc.links.length - items.length;
  return h(
    'section',
    { class: 'doc-links', 'aria-label': 'Links' },
    h('h2', null, held.length ? 'Also in the library' : 'Links'),
    h('ul', null, ...items),
    more > 0 ? h('p', { class: 'fineprint' }, `…and ${more} more.`) : null,
  );
}

function webring(source: SourceInfo | undefined, everything: SourceInfo[]): HTMLElement | null {
  // Only sites with something to read: a planned source is never a neighbour on the ring.
  const all = everything.filter((s) => s.readable || s.id === source?.id);
  if (!source || all.length === 0) return null;
  const i = all.findIndex((s) => s.id === source.id);
  const prev = all[(i - 1 + all.length) % all.length]!;
  const next = all[(i + 1) % all.length]!;
  const related = source.related
    .map((id) => all.find((s) => s.id === id))
    .filter((s): s is SourceInfo => !!s);
  return h(
    'nav',
    { class: 'webring', 'aria-label': 'Webring' },
    h('span', { class: 'webring-title' }, 'Whisipedia Ring:'),
    ' [ ',
    wspLink(makeAddress(prev.id), `« ${prev.name}`),
    ' | ',
    wspLink(makeAddress('random', '', { source: source.id }), 'Random page here'),
    ' | ',
    wspLink(makeAddress('random'), 'Random site'),
    ' | ',
    wspLink(makeAddress(next.id), `${next.name} »`),
    ' ]',
    related.length
      ? h(
          'span',
          { class: 'webring-related' },
          ' Related: ',
          ...related.flatMap((r, k) => [k ? ', ' : '', wspLink(makeAddress(r.id), r.name)]),
        )
      : null,
  );
}

/**
 * Reader warning for historical, superseded or rescinded editions (PLAN D13):
 * shown above the text, never instead of it. The server decides the wording.
 */
export function documentWarning(
  doc: Pick<DocumentResponse, 'banner' | 'currency'>,
): HTMLElement | null {
  if (!doc.banner) return null;
  return h(
    'div',
    { class: `doc-warning doc-warning-${doc.currency ?? 'note'}`, role: 'note' },
    h('span', { class: 'doc-warning-icon', 'aria-hidden': 'true' }, '⚠'),
    ' ',
    h('strong', null, 'Notice: '),
    doc.banner,
  );
}

/** "PDF document", "TIFF image"…: what the stored file is, in words. */
function fileKind(media: string, name: string): string {
  if (media === 'application/pdf') return 'PDF document';
  if (media.startsWith('image/')) return `${media.slice(6).toUpperCase()} image`;
  const ext = name.includes('.') ? name.slice(name.lastIndexOf('.') + 1).toUpperCase() : '';
  return ext ? `${ext} file` : 'file';
}

/**
 * The stored original a collection document was refined from (a PDF, a
 * scanned map, an archive): shown above the extracted text, so a map is a
 * picture and a handbook keeps its figures. PDFs open in the Navigator's own
 * view (src/pdf); map scans show a server-made JPEG preview, and a sheet with a
 * tile pyramid can be zoomed into (src/zoom).
 */
/** What a media original needs from the app: the viewer's skin and playback memory. */
export interface MediaContext {
  app: Pick<AppServices, 'storage' | 'theme'>;
  docId: string;
  address: string;
}

/** What the PDF view needs from the page: its life, and where the file's links resolve from. */
export interface PdfContext {
  life: AbortSignal;
  sourceId: string;
  docId?: string | undefined;
}

/**
 * A PDF in a maps source is a map sheet when it has almost no text of its own: a scanned USGS sheet
 * carries only the library's catalog line (about 180 characters), while the NOAA Coast Pilots in the
 * same kind of source run to two million (measured 2026-10-14). Sheets show as a picture; anything
 * with more text than this opens in the viewer like every other PDF.
 */
export const MAP_SHEET_MAX_TEXT = 2000;

/**
 * The page a chapter of a long PDF starts on (its ``url_native`` ends ``#page=N``), as a fragment for
 * the whole file: the chapter opens there, not at the book's first page (LIII is 3,311 pages).
 */
export function pageFragment(urlNative: string | null | undefined): string {
  const m = /#page=(\d+)$/.exec(urlNative ?? '');
  return m ? `#page=${m[1]}` : '';
}

export function originalPanel(
  doc: Pick<DocumentResponse, 'original' | 'title' | 'kind'> &
    Partial<Pick<DocumentResponse, 'text' | 'url_native' | 'source_name' | 'license'>>,
  urlOf: (path: string) => string = (path) => path,
  media?: MediaContext,
  archive?: ArchiveContext,
  pdfs?: PdfContext,
): HTMLElement | null {
  const o = doc.original;
  if (!o) return null;
  const url = urlOf(o.url);
  const playable = mediaKindOf(o.media_type, o.name);
  if (playable && media) return mediaPanel(doc, o, url, playable, media);
  const kind = fileKind(o.media_type, o.name);
  const pdf = o.media_type === 'application/pdf';
  const at = pdf ? url + pageFragment(doc.url_native) : url;
  const links = h(
    'p',
    { class: 'original-links' },
    h('b', null, 'Original file: '),
    h('code', null, o.name),
    ` (${kind}) · `,
    o.inline || o.preview_url
      ? [h('a', { href: at, target: '_blank', rel: 'noopener' }, 'Open in a new window'), ' · ']
      : null,
    h('a', { href: url, download: o.name }, 'Download'),
  );
  // A map is a picture: show the rendered sheet (it opens the full file); other PDFs read in the viewer.
  const sheet = doc.kind === 'maps' && (doc.text ?? '').length <= MAP_SHEET_MAX_TEXT;
  const picture = o.preview_url && (!pdf || sheet);
  let view: HTMLElement | null = null;
  if (picture && o.preview_url) {
    const preview = h(
      'a',
      { class: 'original-preview', href: url, target: '_blank', rel: 'noopener' },
      h('img', { src: urlOf(o.preview_url), alt: `Preview of ${doc.title}`, loading: 'lazy' }),
    );
    // A sheet the library can cut into tiles: the preview shows at once, as before, with the offer
    // to zoom into its detail (src/zoom, loaded on the reader's word). It needs a page life to end
    // its requests with.
    view =
      o.tiles_url && pdfs
        ? sheetZoom(preview, {
            tilesUrl: o.tiles_url,
            fileUrl: url,
            name: o.name,
            title: doc.title,
            text: doc.text,
            sourceName: doc.source_name,
            license: doc.license,
            urlOf,
            life: pdfs.life,
            theme: media?.app.theme,
          })
        : preview;
  } else if (o.media_type === 'application/pdf') {
    // Loaded when asked for, not with the page: the whole-file cost (13 MB for one chapter's page)
    // is the reader's choice, and so is the 600 KB of PDF reader. The Navigator's own view
    // (src/pdf) opens in place; the browser's viewer in a frame is what it offers when it cannot
    // show the file, and what a caller without a page life (a test, an old embed) still gets.
    // Chrome's viewer takes the keyboard when it opens some PDFs (NGA's Sailing Directions,
    // 2026-10-22) and the page cannot take it back: one more reason it is not the first choice.
    const frame = () =>
      h('iframe', { class: 'original-frame', src: at, title: `${doc.title} (${kind})` });
    const show = h(
      'button',
      { type: 'button', class: 'btn original-show' },
      `Show the original ${kind} here`,
    );
    const slot = h('div', { class: 'original-frame-slot' }, show);
    view = slot;
    show.addEventListener('click', () => {
      if (!pdfs) {
        slot.replaceChildren(frame());
        return;
      }
      const page = /#page=(\d+)$/.exec(at);
      mountPdfView(slot, {
        url,
        openUrl: at,
        title: doc.title,
        name: o.name,
        startPage: page ? Number(page[1]) : undefined,
        memoryKey: pdfs.docId ?? url,
        life: pdfs.life,
        links: { sourceId: pdfs.sourceId, docId: pdfs.docId },
        fallback: frame,
      });
    });
  } else if (o.archive_url && archive) {
    // A zip is browsed in place: its folders, files and metadata (2026-11-05, gNATSGO's 117 GB zip).
    view = archiveBrowser(archive);
  }
  // A text file is shown below as it is: no "cannot show" (every RFC said so, 2026-10-17 field exam).
  const text = o.media_type.startsWith('text/plain');
  return h(
    'section',
    { class: 'original', 'aria-label': 'Original file' },
    links,
    view,
    view || text
      ? null
      : h(
          'p',
          { class: 'fineprint' },
          'Your browser cannot show this kind of file here; download it to open it.',
        ),
    h(
      'h2',
      { class: 'original-text-heading' },
      text
        ? 'Text of the file'
        : o.archive_url
          ? 'Text the library read from the archive'
          : 'Text extracted from the file',
    ),
  );
}

/** Where a PDF's frame goes: below the paragraph or heading holding its link, else at the end of
 * the list item or table cell holding it, else right after the link. */
const PDF_BLOCK = 'p, h1, h2, h3, h4, h5, h6, blockquote, figcaption, pre';
const PDF_CELL = 'li, dd, dt, td, th';

/**
 * PDFs an archived page links to (`a[data-pdf]`, core/links.ts) open in the same view as a stored
 * original's PDF, below the link, on a plain click; a second click closes it. A modified or middle
 * click still opens a new tab, and the frame's bar keeps the download. Loaded on the reader's word,
 * as the original's frame is: Chrome's PDF viewer takes the keyboard (2026-10-22). Each "view"
 * saved a file to Downloads before (Tom Lehrer's lyrics and scores, FAS's handbooks; 2026-11-05
 * deep dive). Returns how many links it wired.
 */
export function pdfLinks(
  content: HTMLElement,
  urlOf: (path: string) => string = (p) => p,
  pdfs?: PdfContext,
): number {
  const links = [...content.querySelectorAll<HTMLAnchorElement>('a[data-pdf]')];
  const open = new Map<HTMLAnchorElement, { slot: HTMLElement; close: () => void }>();
  const shut = (a: HTMLAnchorElement) => {
    const shown = open.get(a);
    if (!shown) return;
    shown.close(); // the document and its worker go with the panel
    shown.slot.remove();
    open.delete(a);
    a.setAttribute('aria-expanded', 'false');
  };
  for (const a of links) {
    a.setAttribute('aria-expanded', 'false');
    a.addEventListener('click', (ev) => {
      if (ev.button !== 0 || ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.altKey) return;
      ev.preventDefault();
      if (open.has(a)) {
        shut(a);
        return;
      }
      // One at a time with the Navigator's view: each open PDF is a parser of its own and, for a
      // large file, the file in memory. (Frames, without a page life, stay as they were.)
      if (pdfs) for (const other of [...open.keys()]) shut(other);
      const path = a.getAttribute('href') ?? '';
      const name = a.dataset.pdf ?? 'file.pdf';
      const url = urlOf(path);
      const label = a.textContent?.trim() || name;
      const frame = () =>
        h('iframe', { class: 'original-frame', src: url, title: `${label} (PDF document)` });
      const holder = h('div', { class: 'original-frame-slot' }, pdfs ? null : frame());
      const slot = h(
        'div',
        { class: 'original pdf-inline' },
        h(
          'p',
          { class: 'original-links' },
          h('b', null, 'PDF: '),
          h('code', null, name),
          ' · ',
          h('a', { href: url, target: '_blank', rel: 'noopener' }, 'Open in a new window'),
          ' · ',
          h('a', { href: url, download: name }, 'Download'),
        ),
        holder,
      );
      // The Navigator's own view, as for a stored original; without a page life, the frame.
      const mounted = pdfs
        ? mountPdfView(holder, {
            url,
            title: label,
            name,
            memoryKey: url,
            life: pdfs.life,
            links: { sourceId: pdfs.sourceId, docId: pdfs.docId },
            fallback: frame,
          })
        : null;
      const block = a.closest<HTMLElement>(PDF_BLOCK);
      const cell = a.closest<HTMLElement>(PDF_CELL);
      if (block && block !== content && content.contains(block)) block.after(slot);
      else if (cell && cell !== content && content.contains(cell)) cell.append(slot);
      else a.after(slot);
      open.set(a, { slot, close: () => mounted?.close() });
      a.setAttribute('aria-expanded', 'true');
    });
  }
  return links.length;
}

/** A film or a recording: the Screening Room's player, then the download and the text as usual. */
function mediaPanel(
  doc: Pick<DocumentResponse, 'title'>,
  o: NonNullable<DocumentResponse['original']>,
  url: string,
  kind: 'video' | 'audio',
  media: MediaContext,
): HTMLElement {
  const { storage, theme } = media.app;
  const make = kind === 'video' ? videoPlayer : audioDeck;
  const player = make({
    src: url,
    title: doc.title,
    mediaType: o.media_type,
    fileName: o.name,
    startAt: resumeAt(storage, media.docId) ?? undefined,
    skin: readSkin(storage, theme.current.theme),
    onSkin: (skin) => writeSkin(storage, skin),
    onProgress: (at, duration) =>
      remember(storage, {
        docId: media.docId,
        address: media.address,
        title: doc.title,
        kind,
        at,
        duration,
      }),
    downloadHref: url,
  });
  return h(
    'section',
    { class: 'original original-media', 'aria-label': kind === 'video' ? 'Film' : 'Recording' },
    player.el,
    h(
      'p',
      { class: 'original-links' },
      h('b', null, 'Original file: '),
      h('code', null, o.name),
      ` (${formatLabel(o.media_type, o.name)} ${kind}) · `,
      h('a', { href: url, download: o.name }, 'Download'),
      ' · ',
      wspLink(makeAddress('screening-room'), 'Screening Room'),
    ),
    h('h2', { class: 'original-text-heading' }, 'Text that came with the file'),
  );
}

function siteBanner(doc: DocumentResponse): HTMLElement {
  return h(
    'div',
    { class: `site-banner site-${doc.kind}` },
    wspLink(makeAddress(doc.source_id), h('span', { class: 'site-name' }, doc.source_name)),
    h(
      'span',
      { class: 'site-meta' },
      badge(KIND_LABELS[doc.kind], 'badge-kind'),
      ' ',
      licenseBadge(doc.license),
      ' ',
      asOf(doc.timestamp),
    ),
  );
}

const TIME_MACHINE = 'time-machine';

/** A page with earlier versions says so at the top: the Time Machine box sits at the end, closed, under
 * the list of links, and readers looking for older versions never found it (2026-10-16 field exam). */
export function versionsNotice(
  doc: Pick<DocumentResponse, 'has_history'>,
  here: string,
  route: Pick<DocRoute, 'at'>,
): HTMLElement | null {
  if (!doc.has_history || route.at !== undefined) return null;
  return h(
    'p',
    { class: 'notice versions-notice', role: 'note' },
    'This page has earlier versions: ',
    wspLink(`${here}#${TIME_MACHINE}`, 'open the Time Machine'),
    ' to read the page as of an earlier date or to see what changed.',
  );
}

function timeMachine(ctx: PageContext, doc: DocumentResponse, route: DocRoute): HTMLElement {
  const list = h('div', { class: 'tm-list' }, 'Loading versions…');
  const details = h(
    'details',
    {
      class: 'time-machine',
      id: `doc-${TIME_MACHINE}`,
      open: route.at !== undefined || route.fragment === TIME_MACHINE,
    },
    h('summary', null, 'Time Machine: see this page as of an earlier date'),
    list,
  );
  let loaded = false;
  const load = () => {
    if (loaded) return;
    loaded = true;
    ctx.app.api
      .history(doc.doc_id, ctx.life)
      .then((hist) => {
        const here = makeAddress(doc.source_id, doc.native_id);
        list.replaceChildren(
          h(
            'table',
            { class: 'tm-table' },
            h(
              'thead',
              null,
              h(
                'tr',
                null,
                h('th', null, 'As of'),
                h('th', null, 'Revision'),
                h('th', null, 'Change'),
                h('th', null, ''),
              ),
            ),
            h(
              'tbody',
              null,
              ...[...hist.items].reverse().map((v, i) => {
                const at = v.generation_id;
                const label = v.timestamp ? formatDate(v.timestamp) : at;
                return h(
                  'tr',
                  { class: v.content_hash === doc.content_hash ? 'tm-current' : '' },
                  h(
                    'td',
                    null,
                    i === 0
                      ? wspLink(here, label)
                      : wspLink(makeAddress(doc.source_id, doc.native_id, { at }), label),
                  ),
                  h('td', null, h('code', null, v.revision ?? at)),
                  h('td', null, v.kind === 'added' ? 'added' : 'modified'),
                  h(
                    'td',
                    null,
                    i === 0
                      ? '(current)'
                      : wspLink(
                          makeAddress(doc.source_id, doc.native_id, { at, diff: 1 }),
                          'diff vs current',
                        ),
                  ),
                );
              }),
            ),
          ),
        );
      })
      .catch((err: unknown) => {
        list.replaceChildren(
          err instanceof ApiRequestError && err.isBusy
            ? 'The library is busy; reload the page to see the versions.'
            : err instanceof ApiRequestError && err.isUnavailable
              ? 'This source keeps no history.'
              : `Could not load history: ${String(err)}`,
        );
      });
  };
  if (!doc.has_history && route.at === undefined) {
    list.replaceChildren('This page has a single version in the library.');
    loaded = true;
  }
  details.addEventListener('toggle', () => {
    if (details.open) load();
  });
  if (details.open) load();
  return details;
}

function renderDiff(oldDoc: DocumentResponse, cur: DocumentResponse): HTMLElement {
  const ops = diffLines(oldDoc.text ?? '', cur.text ?? '');
  if (!ops) return h('p', { class: 'notice' }, 'This page is too large to compare in the browser.');
  const st = diffStats(ops);
  return h(
    'div',
    { class: 'diff' },
    h(
      'p',
      { class: 'diff-stats' },
      `${st.added} line(s) added, ${st.removed} line(s) removed between ${asOfText(oldDoc)} and ${asOfText(cur)}.`,
    ),
    h(
      'pre',
      { class: 'diff-body' },
      ...ops.map((o) =>
        o.op === 'eq'
          ? h('span', { class: 'diff-eq' }, `  ${o.text}\n`)
          : o.op === 'add'
            ? h('ins', { class: 'diff-add' }, `+ ${o.text}\n`)
            : h('del', { class: 'diff-del' }, `- ${o.text}\n`),
      ),
    ),
  );
}

function footer(app: AppServices, doc: DocumentResponse, address: string): HTMLElement {
  const bookmark = h(
    'button',
    { type: 'button', class: 'btn btn-small' },
    app.hotlist.has(address) ? 'In Hotlist ✓' : 'Add to Hotlist',
  );
  bookmark.addEventListener('click', () => {
    app.hotlist.add(address, doc.title);
    bookmark.textContent = 'In Hotlist ✓';
    app.status(`Added “${doc.title}” to the Hotlist.`);
  });
  const vsd = h(
    'button',
    { type: 'button', class: 'btn btn-small', 'aria-keyshortcuts': 'Control+U' },
    'View Source Data',
  );
  vsd.addEventListener('click', () => app.openSourceData(doc));
  return h(
    'footer',
    { class: 'doc-footer' },
    h('hr'),
    h(
      'p',
      null,
      'From ',
      wspLink(makeAddress(doc.source_id), doc.source_name),
      ` · revision ${doc.revision ?? doc.generation_id ?? 'unknown'} · `,
      asOf(doc.timestamp),
      ' · license ',
      licenseBadge(doc.license),
    ),
    doc.url_native
      ? h(
          'p',
          { class: 'fineprint' },
          'Original address (not fetched, offline): ',
          // A long address breaks anywhere: at phone width it pushed the page sideways.
          h('code', { class: 'wrap' }, doc.url_native),
        )
      : null,
    h('p', { class: 'doc-actions' }, vsd, ' ', bookmark),
  );
}

/** Fewer links into its own site than this on a site's front page: it is no way in. */
export const DEAD_END_LINKS = 3;

/**
 * A site's front page that links to almost none of its pages (the archive kept the page but not its
 * links: AoPS's "Popular Topics" are plain text) points to the site's shelves and a random page
 * (2026-10-17 field exam: "the only way in is Random page").
 */
export function deadEndNotice(
  doc: Pick<DocumentResponse, 'doc_id' | 'source_id'>,
  source: Pick<SourceInfo, 'id' | 'home_doc_id' | 'domain' | 'doc_count'> | undefined,
  content: Element,
): HTMLElement | null {
  if (!source || source.home_doc_id !== doc.doc_id || !source.domain[0]) return null;
  const own = [...content.querySelectorAll<HTMLAnchorElement>('a[data-wsp]')].filter((a) =>
    (a.dataset.wsp ?? '').startsWith(`wsp://${doc.source_id}/`),
  );
  if (new Set(own.map((a) => a.dataset.wsp)).size >= DEAD_END_LINKS) return null;
  return h(
    'p',
    { class: 'notice dead-end-notice', role: 'note' },
    source.doc_count
      ? `This front page links to few of the site’s ${formatNumber(source.doc_count)} pages. `
      : 'This front page links to few of the site’s pages. ',
    wspLink(makeAddress('directory', `${source.domain[0]}/${source.id}`), 'Browse this site'),
    ' · ',
    wspLink(makeAddress('random', '', { source: source.id }), 'Random page'),
  );
}

/** The page's title heading: its first `<h1>` with words in it. A site's logo heading (Milne Open
 * Textbooks) or one its scripts filled in (Fretmap, the CDC Yellow Book) is empty here, and taking it
 * for the title left those pages with none (2026-10-19 audit). */
export function titleHeading(root: ParentNode): HTMLHeadingElement | null {
  for (const h1 of root.querySelectorAll('h1')) if ((h1.textContent ?? '').trim()) return h1;
  return null;
}

/** A page's words, pictures, frames and canvases, for a caller with no sanitised copy at hand. */
function seenByParsing(html: string): PageSeen {
  const page = new DOMParser().parseFromString(html, 'text/html');
  for (const el of page.querySelectorAll('script, style, noscript, template, title, h1'))
    el.remove();
  return {
    text: (page.body?.textContent ?? '').replace(/\s+/g, ' ').trim(),
    frames: page.querySelectorAll('iframe').length,
    images: [...page.querySelectorAll('img')].filter((i) =>
      allowedImagePath(i.getAttribute('src') ?? ''),
    ).length,
    canvas: page.querySelectorAll('canvas').length,
    recordings: [...page.querySelectorAll('audio, video')].filter((m) =>
      [m, ...m.querySelectorAll('source')].some((x) =>
        allowedImagePath(x.getAttribute('src') ?? ''),
      ),
    ).length,
  };
}

/** A page whose archived HTML holds no text of its own: the crawler saved a script that would have
 * loaded it (LibreTexts' empty "Exercises"), or a bot check in place of the page (an AWS WAF
 * challenge saved as the FAS medical handbook, a Cloudflare challenge). Said so, with the address it
 * came from, rather than shown as a blank page (2026-10-19 audit). */
export function emptyPageNotice(
  html: string,
  title: string,
  original: string | null,
  /** What the sanitiser counted while it walked the page: the page is not parsed a second time. */
  counted?: PageSeen,
): HTMLElement | null {
  // The bot check is told from the page as it was stored: its markers are in scripts and ids.
  const challenge = /awswaf\.com|challenge-platform|cf-challenge|id="challenge-container"/i.test(
    html,
  );
  const seen = counted ?? seenByParsing(html);
  const words = seen.text;
  // Only what the reader shows counts: it drops svg, object and embed, recordings and pictures not
  // in the library (Ghost's admin shell, only its loading animation; Instagram's, only a data: splash
  // logo, 2026-10-21).
  const media = seen.frames > 0 || seen.images > 0 || (seen.recordings ?? 0) > 0;
  // A page that is only a canvas and its scripts is a program (ncase.me's polygon games): nothing of
  // it shows here, where page scripts never run.
  const program = !media && seen.canvas > 0;
  if (!challenge && !program && (words.replace(title, '').trim().length >= 40 || media))
    return null;
  return h(
    'p',
    { class: 'notice empty-page-notice', role: 'note' },
    challenge
      ? 'The site’s archive holds a bot check in place of this page: the crawler was refused it. '
      : program
        ? 'This page is an interactive program that runs only with its own scripts, which the library does not run. '
        : 'This page is empty in the site’s archive: its content was loaded by a script when the site was crawled. ',
    original ? ['The original address: ', h('code', null, original), '. '] : null,
    wspLink(searchAddress(title), `Search the library for “${title}”`),
  );
}

/** Most links on 32 archived sites that opened Not Found (2026-10-19 audit) went to pages the site's
 * own archive never captured: its "contact" page, a wiki's Talk: pages, a search. Once the page is
 * shown, the library is asked which of its links it holds no page for, and those are marked as the
 * links to websites it does not hold are. `data-links-checked` says the answer is in. */
const LINK_CHECK_BATCH = 100;
const LINK_CHECK_MAX = 2000; // after the page is shown: explainxkcd's front page has more than 500
const LINK_CHECK_ROUNDS = 6; // under a long ingest, a page of Wikipedia links took four rounds (2026-10-22)
const LINK_CHECK_PAUSE_MS = 3000;

/** Waits `ms`; false when the page was left meanwhile. */
function pause(ms: number, signal: AbortSignal): Promise<boolean> {
  return new Promise((done) => {
    if (signal.aborted) return done(false);
    const t = setTimeout(() => done(!signal.aborted), ms);
    const stop = () => {
      clearTimeout(t);
      done(false);
    };
    signal.addEventListener('abort', stop, { once: true });
  });
}

export async function markUncaptured(
  ctx: Pick<PageContext, 'app' | 'life'>,
  content: HTMLElement,
  note: HTMLElement,
): Promise<void> {
  const byAddress = new Map<string, HTMLAnchorElement[]>();
  for (const a of content.querySelectorAll<HTMLAnchorElement>('a[data-wsp]:not([data-missing])')) {
    if (a.closest('.reader-nav, .reader-toc, .parts-nav')) continue; // the Navigator's own links
    // The page, without the Navigator's own query (`?ch=1`) or a fragment: a native id's `?` and `#`
    // are escaped (%3F, %23). The reader's "Next chapter" was marked missing (2026-10-19 audit).
    const at = (a.dataset.wsp ?? '').split(/[?#]/)[0] ?? '';
    if (at.startsWith('wsp://')) byAddress.set(at, [...(byAddress.get(at) ?? []), a]);
  }
  // A hundred at a time, each answered within the library's five seconds: one request for a page's
  // 200 links on a cold archive ran out of time before the one that leads nowhere (2026-10-19).
  // Links the library had no time for, or could not answer while busy, are asked about again: at
  // once, then after a pause, a few times (a busy library left a Talk: link unmarked, 2026-10-21).
  let pending = [...byAddress.keys()].slice(0, LINK_CHECK_MAX);
  let marked = 0;
  for (let round = 0; pending.length && round < LINK_CHECK_ROUNDS; round++) {
    if (round > 1 && !(await pause(LINK_CHECK_PAUSE_MS * (round - 1), ctx.life))) return;
    const later: string[] = [];
    for (let i = 0; i < pending.length; i += LINK_CHECK_BATCH) {
      const batch = pending.slice(i, i + LINK_CHECK_BATCH);
      const { missing, unchecked } = await ctx.app.api.missingLinks(batch, ctx.life);
      if (ctx.life.aborted) return;
      later.push(...unchecked);
      for (const at of missing) {
        for (const a of byAddress.get(at) ?? []) {
          a.dataset.missing = at;
          a.classList.add('broken-link', 'uncaptured-link');
          a.setAttribute('title', `Not in library: ${at}`);
          marked += 1;
        }
      }
    }
    pending = later;
  }
  // Still unanswered after every round: the library was too busy to say. Not marked missing (it may
  // be there), but known unchecked, so nothing takes them for checked and found (2026-10-24: a
  // LibreTexts link to a page the archive lacks went unmarked while the NAS was saturated).
  for (const at of pending) for (const a of byAddress.get(at) ?? []) a.dataset.unchecked = '1';
  if (marked) {
    note.textContent = `${marked} link(s) on this page go to pages the library does not hold: this site’s archive did not capture them. They are marked.`;
    note.hidden = false;
  }
  content.dataset.linksChecked = '1';
}

/** The web address a page of an archived website had (`www.nhs.uk/contact/` → https://…), or null
 * when its id is not a web path (a wiki title). */
export function originalWebAddress(nativeId: string): string | null {
  const host = nativeId.split('/')[0] ?? '';
  return /^[a-z0-9-]+(\.[a-z0-9-]+)+$/i.test(host) && /[a-z]/i.test(host.split('.').pop() ?? '')
    ? `https://${nativeId}`
    : null;
}

/**
 * The Navigator's heading for a document that brings none: the title in its own direction, right
 * to left for a language written so, else by its characters (a Hebrew title of a text tagged "en").
 */
function docHeading(doc: Pick<DocumentResponse, 'title' | 'lang'>): HTMLHeadingElement {
  const heading = pageHeading(doc.title);
  heading.dir = dirOf(doc.lang) ?? 'auto';
  if (doc.lang) heading.lang = doc.lang;
  return heading;
}

/**
 * The id of the element an address's `#section` (or a section redirect's section) names on the page:
 * the Time Machine box is the Navigator's own, every other place is one of the page's, whose ids
 * the sanitiser keeps under its prefix (`core/links.ts`). Undefined when the page has no such place.
 */
export function sectionId(body: ParentNode, section: string): string | undefined {
  if (section === TIME_MACHINE) return `doc-${TIME_MACHINE}`;
  return findAnchor(body, section)?.id;
}

export async function render(ctx: PageContext): Promise<PageResult> {
  const route = ctx.route as DocRoute;
  let doc: DocumentResponse;
  try {
    doc = await loadDoc(ctx, route.docId, route.at, Boolean(route.at && route.diff));
  } catch (err) {
    if (err instanceof ApiRequestError && err.status === 404) {
      const words = route.nativeId.replace(/[_/]+/g, ' ');
      // A link led here but the library lacks the page: tell the gap miner (PLAN §5.3). Not for an
      // old version (`?at=`): the page exists, only that version does not.
      if (!route.at)
        void ctx.app.api.reportGap({ href: ctx.address, from_doc_id: ctx.app.lastDocId() });
      const site = (await ctx.app.sources()).find((s) => s.id === route.source);
      return {
        status: 'error',
        title: '404 Not Found',
        body: errorPage({
          title: 'Not Found',
          heading: 'Not Found',
          message: route.at
            ? `The library holds no version of this page as of ${route.at}.`
            : originalWebAddress(route.nativeId)
              ? `The library does not hold this page: its site’s archive did not capture ${originalWebAddress(route.nativeId)}.`
              : `The requested page was not found in the library. It may not have been mirrored yet, or it was removed upstream.`,
          address: ctx.address,
          suggestions: [
            route.at
              ? wspLink(makeAddress(route.source, route.nativeId), 'View the current page')
              : null,
            wspLink(searchAddress(words), `Search the library for “${words}”`),
            site ? wspLink(makeAddress(site.id), `Go to ${site.name}`) : null,
            wspLink(makeAddress('home'), 'Go to the Start Page'),
          ].filter((x): x is HTMLAnchorElement => x !== null),
        }),
      };
    }
    throw err;
  }
  ctx.app.setCurrentDocument(doc);
  const sources = await ctx.app.sources();
  const source = sources.find((s) => s.id === doc.source_id);

  let content: HTMLElement;
  let broken = 0;
  let seen: PageSeen | undefined;
  let tmBanner: HTMLElement | null = null;
  const here = makeAddress(doc.source_id, doc.native_id);
  if (route.at) {
    tmBanner = h(
      'p',
      { class: 'notice notice-tm', role: 'note' },
      h('b', null, 'Time Machine: '),
      `you are viewing this page as of ${asOfText(doc)} (generation ${doc.generation_id ?? route.at}). `,
      wspLink(here, 'View the current page'),
      route.diff
        ? null
        : [
            ' · ',
            wspLink(
              makeAddress(doc.source_id, doc.native_id, { at: route.at, diff: 1 }),
              'Show changes since',
            ),
          ],
    );
  }
  if (route.at && route.diff) {
    const current = await loadDoc(ctx, route.docId, undefined, true);
    content = renderDiff(doc, current);
  } else {
    const r = renderBody(doc, {
      app: ctx.app,
      chapter: route.chapter,
      address: here,
      signal: ctx.life, // what the page does once shown ends with the page, not with the load
    });
    content = r.node;
    broken = r.broken;
    seen = r.seen;
  }
  const uncapturedNote = h('p', { class: 'fineprint uncaptured-note', hidden: true });
  // English machine translation on request (ADR-0013): the current page only, not a diff or a code page.
  let titleOf: () => HTMLElement | null = () => null;
  const translation =
    route.at || route.diff || isPreformatted(doc)
      ? null
      : translationBar(ctx.app.api, doc, content, {
          legal: source?.domain.includes('law') ?? false,
          heading: () => titleOf(),
          signal: ctx.life,
        });

  const body = h(
    'article',
    { class: `page page-document doc-kind-${doc.kind}`, 'aria-labelledby': 'doc-title' },
    siteBanner(doc),
    webring(source, sources),
    tmBanner,
    documentWarning(doc),
    translation,
    catalogNotice(doc, source, {
      bookSources: new Set(sources.filter((s) => s.kind === 'books').map((s) => s.id)),
      lookup: (q) => lookupBooks(ctx, q),
    }),
    practiceNotice(doc),
    doc.format === 'html' && doc.html && !route.at
      ? emptyPageNotice(doc.html, doc.title, doc.url_native ?? null, seen)
      : null,
    replayStubNotice(doc),
    route.at ? null : deadEndNotice(doc, source, content),
    copiesNotice(doc, new Map(sources.map((s) => [s.id, s.name]))),
    versionsNotice(doc, here, route),
    doc.format === 'html' && doc.html && looksLikeComic(doc.html) && !route.at
      ? comicBar(doc.source_id, doc.native_id, (a) => ctx.app.navigate(a))
      : null,
    // Original pages (ZIM HTML) carry their own <h1>; don't print the title twice.
    content instanceof Element && titleHeading(content) ? null : docHeading(doc),
    partsNav(doc),
    route.at
      ? null
      : originalPanel(
          doc,
          (path) => ctx.app.api.url(path),
          { app: ctx.app, docId: doc.doc_id, address: here },
          { api: ctx.app.api, docId: doc.doc_id, signal: ctx.life },
          { life: ctx.life, sourceId: doc.source_id, docId: doc.doc_id },
        ),
    content,
    partsNav(doc, 'bottom'),
    broken
      ? h(
          'p',
          { class: 'fineprint broken-note' },
          `${broken} link(s) on this page go to websites the library does not hold offline. They are marked, and opening one explains what is missing.`,
        )
      : null,
    uncapturedNote,
    route.diff ? null : linksList(doc),
    timeMachine(ctx, doc, route),
    footer(ctx.app, doc, here),
  );
  if (route.at || route.diff) content.dataset.linksChecked = '1';
  else void markUncaptured(ctx, content, uncapturedNote);
  // Formulas written as TeX: `\(…\)` on any page, `$…$` only where the document says its source
  // writes them so (`math`); the page as stored is handed over for its own macros.
  if (doc.format === 'html' && doc.html && hasTex(doc.html, doc.math))
    typesetSoon(content, { dollars: doc.math === 'dollars', html: doc.html });
  replaceBrokenImages(content);
  watchTableScroll(content, ctx.life);
  pdfLinks(content, (path) => ctx.app.api.url(path), {
    life: ctx.life,
    sourceId: doc.source_id,
    docId: doc.doc_id,
  });
  titleOf = () => titleHeading(body);
  const title = titleHeading(body);
  if (title) {
    // The page's own id for its heading stays a place to land: TruePrepper's "Skip to content"
    // points at <h1 id="main"> (2026-10-16 crawl).
    if (title.id && title.id !== 'doc-title') title.before(h('span', { id: title.id }));
    title.setAttribute('id', 'doc-title');
  }
  const section = route.fragment || doc.section;
  return {
    title: route.at ? `${doc.title} (as of ${asOfText(doc)})` : doc.title,
    body,
    // A section redirect (IPv6_stateless_address_autoconfiguration) is served as its page: open at the section.
    scrollTo: section
      ? sectionId(body, section)
      : body.querySelector(`#${RESUME_ID}`)
        ? RESUME_ID
        : undefined,
  };
}
