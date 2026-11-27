/**
 * The Navigator's own PDF view: pdf.js's page components under the app's toolbar, tokens and
 * keyboard. Loaded on demand (mount.ts); one `mountPdf` serves both ways in, a document's stored
 * original and a PDF an archived page links to.
 */
import '../styles/pdf.css';
import type { PDFDocumentProxy } from 'pdfjs-dist';
import { h } from '../core/dom.ts';
import { formatBytes } from '../core/format.ts';
import type { LinkContext } from '../core/links.ts';
import { EventBus, PDFFindController, PDFLinkService, PDFViewer } from './components.ts';
import { pdfFind } from './find.ts';
import { pdfLinkAttributes } from './links.ts';
import {
  PdfError,
  type PdfFailure,
  type PdfSource,
  probe,
  readWhole,
  wholeFileVerdict,
} from './load.ts';
import { PdfMemory, type PdfPlace } from './memory.ts';
import type { PdfMountOptions } from './mount.ts';
import { type OpenedPdf, openPdf } from './open.ts';
import {
  MAX_PAGES,
  RANGE_FILE_ASK,
  RANGE_FILE_MAX,
  viewerOptions,
  WHOLE_FILE_MAX,
} from './options.ts';
import { type OutlineItem, pdfOutline } from './outline.ts';
import { parsePageEntry, pdfToolbar, type ScaleMode, type Toolbar } from './toolbar.ts';

/** pdf.js's link service, with every outbound link decided by links.ts. */
export class PdfLinks extends PDFLinkService {
  private readonly ctx: Pick<LinkContext, 'sourceId' | 'docId'>;
  constructor(eventBus: EventBus, ctx: Pick<LinkContext, 'sourceId' | 'docId'>) {
    super({ eventBus });
    this.ctx = ctx;
  }
  /** Set by the view: go to a place in the file (see `goTo` there). */
  go: (dest: string | unknown[]) => void = () => undefined;
  override addLinkAttributes(link: HTMLAnchorElement, url: string): void {
    pdfLinkAttributes(link, url, this.ctx);
  }
  /**
   * pdf.js's own version also moves the keyboard focus into the page's text, at once or whenever
   * that page is next redrawn (a zoom much later): the reader's focus would leave the outline or
   * the toolbar by itself. The view scrolls to the place and leaves the focus where it is.
   */
  override async goToDestination(dest: string | unknown[]): Promise<void> {
    this.go(dest);
  }
  /** In-document links act through their click handler; their href goes nowhere. */
  override getAnchorUrl(): string {
    return '#';
  }
}

const SENTENCES: Record<Exclude<PdfFailure, 'stopped'>, string> = {
  worker:
    'The PDF reader could not start its background worker, so the file was not opened here (it is never read on the page itself).',
  missing: 'The library no longer has this file.',
  busy: 'The library is busy sending other files. Try again in a moment.',
  network: 'The file could not be read from the library.',
  damaged: 'This file is damaged or is not a PDF; it cannot be shown here.',
  password: 'This PDF is locked with a password, and none was given.',
  large: 'This PDF is too large to show here.',
};

const ZOOM_MIN = 0.25;
const ZOOM_MAX = 5;

export interface PdfMount {
  /** Ends the view: its document, requests and worker. */
  close(): void;
}

export function mountPdf(slot: HTMLElement, opts: PdfMountOptions): PdfMount {
  const memory = new PdfMemory();
  const ac = new AbortController();
  const life = ac.signal;
  const end = () => {
    opts.life.removeEventListener('abort', end);
    ac.abort();
  };
  opts.life.addEventListener('abort', end, { once: true });
  if (opts.life.aborted) end();

  const status = h('div', { class: 'pdfv-status', role: 'status' });
  const stage = h('div', { class: 'pdfv-stage' });
  /** The outline panel (when a document is showing) beside the pages. */
  const body = h('div', { class: 'pdfv-body' }, stage);
  const root = h(
    'div',
    {
      class: 'pdfv',
      'data-state': 'loading',
      role: 'group',
      'aria-label': `${opts.title} (PDF)`,
      tabindex: '-1',
    },
    status,
    body,
  );
  /**
   * Change what the view shows without dropping the reader's focus on the floor: when the control
   * that had it is replaced (the Show button, Try again, a password form), the view itself takes it.
   */
  const keepFocus = (change: () => void, within: Element = root) => {
    const had = within.contains(document.activeElement);
    change();
    if (had && !root.contains(document.activeElement) && root.isConnected)
      root.focus({ preventScroll: true });
  };
  keepFocus(() => slot.replaceChildren(root), slot);
  const setState = (state: 'loading' | 'ready' | 'error' | 'ask') => {
    root.dataset.state = state;
  };

  const say = (...content: Array<Node | string>) => {
    keepFocus(() => status.replaceChildren(h('p', { class: 'notice' }, ...content)));
  };
  const action = (text: string, act: () => void) => {
    const b = h('button', { type: 'button', class: 'btn btn-small' }, text);
    b.addEventListener('click', act);
    return b;
  };
  const download = () => h('a', { href: opts.url, download: opts.name }, 'Download it');
  /** The browser's own viewer, as before this view existed: the reader's choice, never silent. */
  const ownViewer = () =>
    action('Show it in the browser’s own viewer', () => {
      end();
      const frame = opts.fallback();
      slot.replaceChildren(frame);
      frame.focus();
    });

  let opened: OpenedPdf | null = null;
  let viewer: PDFViewer | null = null;
  let observer: ResizeObserver | null = null;
  /** Ends what one showing of a document set up: its key handler, pdf.js's own listeners. */
  let showing: AbortController | null = null;
  /** Page requests still on their way: the document is closed after them (see tearDown). */
  const inFlight = new Set<Promise<unknown>>();
  const tearDown = () => {
    showing?.abort();
    showing = null;
    observer?.disconnect();
    observer = null;
    try {
      viewer?.setDocument(null as unknown as PDFDocumentProxy);
      viewer?.cleanup();
    } catch {
      /* already taken apart */
    }
    viewer = null;
    const pdf = opened;
    opened = null;
    // The toolbar of a document that is gone would be buttons that do nothing.
    keepFocus(() => {
      stage.replaceChildren();
      body.replaceChildren(stage);
      root.replaceChildren(status, body);
    });
    if (!pdf) return;
    // pdf.js writes an error to the console for every page it was still fetching when its document
    // is destroyed. Let those few requests land first (they are quick), then end the document and
    // its worker; never wait long.
    const pending = [...inFlight];
    inFlight.clear();
    void Promise.race([
      Promise.allSettled(pending),
      new Promise((resolve) => setTimeout(resolve, 2000)),
    ]).then(() => pdf.close());
  };
  life.addEventListener('abort', tearDown, { once: true });

  const fail = (err: unknown) => {
    let e = err instanceof PdfError ? err : new PdfError('damaged', String(err));
    tearDown();
    if (life.aborted) return;
    // "Stopped" while the page is still here is pdf.js giving up on a request: an error to show,
    // not a silence under "Opening the PDF…".
    if (e.kind === 'stopped') e = new PdfError('network', e.message);
    setState('error');
    // A locked file left closed can be asked for again (the reader finds the password later).
    const retry =
      e.kind === 'busy' || e.kind === 'network' || e.kind === 'worker' || e.kind === 'password';
    const kind = e.kind as Exclude<PdfFailure, 'stopped'>;
    keepFocus(() =>
      status.replaceChildren(
        h(
          'p',
          { class: 'notice notice-warn pdfv-error', 'data-kind': e.kind, 'data-detail': e.message },
          SENTENCES[kind],
          ' ',
          retry ? action('Try again', () => void run()) : null,
          ' ',
          e.kind === 'missing' ? null : ownViewer(),
          ' ',
          e.kind === 'missing' ? null : download(),
        ),
      ),
    );
  };

  /** Ask for the password in the page, as a form: null when the reader gives up. */
  const askPassword = (again: boolean): Promise<string | null> =>
    new Promise((resolve) => {
      setState('ask');
      const input = h('input', {
        type: 'password',
        class: 'pdfv-password',
        autocomplete: 'off',
        'aria-label': 'Password for this PDF',
      });
      const gone = () => resolve(null);
      life.addEventListener('abort', gone, { once: true });
      const form = h(
        'form',
        { class: 'notice pdfv-locked' },
        h(
          'p',
          null,
          again
            ? 'That password did not open the file. '
            : 'This PDF is locked with a password. The library does not hold it; if you know it, type it here. ',
        ),
        h('label', null, 'Password: ', input),
        ' ',
        h('button', { type: 'submit', class: 'btn btn-small' }, 'Open'),
        ' ',
        action('Leave it closed', () => {
          life.removeEventListener('abort', gone);
          resolve(null);
        }),
        ' ',
        download(),
      );
      form.addEventListener('submit', (ev) => {
        ev.preventDefault();
        setState('loading');
        waiting('Opening the PDF…');
        resolve(input.value);
      });
      form.addEventListener('submit', () => life.removeEventListener('abort', gone));
      const had = root.contains(document.activeElement);
      status.replaceChildren(form);
      // The reader who asked for the file (or just typed a wrong password) lands in the box.
      if (had || again) input.focus();
    });

  /** The bytes: ranges where the server sends them, else the whole file within the size guard. */
  const source = async (whole: boolean, life: AbortSignal): Promise<PdfSource | null> => {
    const found = await probe(opts.url, life);
    if (found.kind === 'range') {
      // Read in pieces, but pdf.js reserves memory for the file's whole length, and a damaged file
      // makes it read every piece: above a size the reader is asked, above another it is refused.
      const refuse = found.length > RANGE_FILE_MAX;
      if (refuse || (found.length > RANGE_FILE_ASK && !whole)) {
        setState('ask');
        keepFocus(() =>
          status.replaceChildren(
            h(
              'p',
              { class: 'notice pdfv-large', 'data-kind': refuse ? 'refuse' : 'ask' },
              h('b', null, 'Large document. '),
              `This PDF is ${formatBytes(found.length)}. `,
              refuse
                ? `That is more than the ${formatBytes(RANGE_FILE_MAX)} this view will open. `
                : 'It is read a part at a time, but the view sets memory aside for all of it. ',
              refuse ? null : action('Show it here anyway', () => void run(true)),
              ' ',
              download(),
            ),
          ),
        );
        return null;
      }
      return { url: opts.url, length: found.length };
    }
    const verdict = whole ? 'read' : wholeFileVerdict(found.length);
    const size = found.length === null ? 'of unknown size' : formatBytes(found.length);
    if (verdict !== 'read' || (found.length ?? 0) > WHOLE_FILE_MAX) {
      found.stop();
      setState('ask');
      const refuse = verdict === 'refuse' || (found.length ?? 0) > WHOLE_FILE_MAX;
      keepFocus(() =>
        status.replaceChildren(
          h(
            'p',
            { class: 'notice pdfv-large', 'data-kind': refuse ? 'refuse' : 'ask' },
            h('b', null, 'Large document. '),
            `This PDF is ${size}, and this part of the library can only send it whole. `,
            refuse
              ? `That is more than the ${formatBytes(WHOLE_FILE_MAX)} this view will hold in memory. `
              : 'Showing it here loads all of it into memory first. ',
            refuse ? null : action('Show it here anyway', () => void run(true)),
            ' ',
            download(),
          ),
        ),
      );
      return null;
    }
    let told = Date.now();
    try {
      const data = await readWhole(
        found.response,
        WHOLE_FILE_MAX,
        (loaded) => {
          // Once a second at most: every chunk would be a new announcement to a screen reader.
          const now = Date.now();
          if (now - told < 1000) return;
          told = now;
          waiting(
            found.length
              ? `Loading the PDF: ${formatBytes(loaded)} of ${formatBytes(found.length)}…`
              : `Loading the PDF: ${formatBytes(loaded)}…`,
          );
        },
        life,
        found.length,
      );
      return { data };
    } finally {
      found.stop(); // the answer is read (or given up): forget the page's life
    }
  };

  const show = async (pdf: OpenedPdf) => {
    const doc = pdf.doc;
    const getPage = doc.getPage.bind(doc);
    doc.getPage = (n: number) => {
      const asked = getPage(n);
      inFlight.add(asked);
      asked.then(
        () => inFlight.delete(asked),
        () => inFlight.delete(asked),
      );
      return asked;
    };
    const shown = new AbortController();
    showing = shown;
    const eventBus = new EventBus();
    const links = new PdfLinks(eventBus, opts.links);
    const pages = h('div', { class: 'pdfViewer' });
    const scroller = h(
      'div',
      {
        class: 'pdfv-scroll',
        tabindex: '0',
        role: 'document',
        'aria-label': `Pages of ${opts.title}`,
      },
      pages,
    );
    stage.replaceChildren(scroller);
    const view = new PDFViewer(
      viewerOptions({
        container: scroller,
        viewer: pages,
        eventBus,
        linkService: links,
        // Find in the document (find.ts drives it over the event bus).
        // No wait of its own: find.ts already waits for the typing to pause.
        findController: new PDFFindController({ linkService: links, eventBus, delay: 0 }),
        // pdf.js's own scroll, resize and selection listeners end with this showing.
        abortSignal: shown.signal,
      }),
    );
    viewer = view;
    links.setViewer(view);

    let labels: string[] | null = null;
    let mode: ScaleMode = 'page-width';
    let ready = false;
    const state = () => ({
      page: view.currentPageNumber,
      pages: doc.numPages,
      label: labels?.[view.currentPageNumber - 1] ?? null,
      scale: view.currentScale,
      mode,
    });
    const remember = () => {
      if (!ready) return;
      const place: PdfPlace = {
        page: view.currentPageNumber,
        scale: mode === 'custom' ? Math.round(view.currentScale * 1000) / 1000 : mode,
        rotation: ((view.pagesRotation % 360) + 360) % 360,
      };
      memory.set(opts.memoryKey, place);
    };
    const zoom = (factor: number) => {
      mode = 'custom';
      view.currentScale = Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, view.currentScale * factor));
    };
    const fitTo = (to: 'page-width' | 'page-fit') => {
      mode = to;
      view.currentScaleValue = to;
      refresh();
    };
    const toolbar: Toolbar = pdfToolbar({
      label: `PDF: ${opts.title}`,
      downloadUrl: opts.url,
      downloadName: opts.name,
      openUrl: opts.openUrl ?? opts.url,
      actions: {
        previous: () => void view.previousPage(),
        next: () => void view.nextPage(),
        goTo: (text) => {
          const n = parsePageEntry(text, doc.numPages, labels);
          if (n === null) return false;
          view.currentPageNumber = n;
          return true;
        },
        zoomOut: () => zoom(1 / 1.25),
        zoomIn: () => zoom(1.25),
        fitWidth: () => fitTo('page-width'),
        fitPage: () => fitTo('page-fit'),
        rotate: () => {
          view.pagesRotation = (view.pagesRotation + 90) % 360;
        },
      },
    });
    const refresh = () => {
      toolbar.update(state());
      remember();
    };
    eventBus.on('pagechanging', refresh);
    eventBus.on('scalechanging', refresh);
    eventBus.on('rotationchanging', refresh);
    eventBus.on('pagesinit', () => {
      const place = memory.get(opts.memoryKey);
      const start = opts.startPage && opts.startPage <= doc.numPages ? opts.startPage : 1;
      if (place && place.page <= doc.numPages) {
        if (place.rotation) view.pagesRotation = place.rotation;
        if (typeof place.scale === 'number') {
          mode = 'custom';
          view.currentScale = place.scale;
        } else {
          mode = place.scale;
          view.currentScaleValue = place.scale;
        }
        view.currentPageNumber = place.page;
      } else {
        view.currentScaleValue = 'page-width';
        view.currentPageNumber = start;
      }
      ready = true;
      setState('ready');
      keepFocus(() => status.replaceChildren());
      refresh();
    });

    // Keys act only while focus is inside the view, and stop there: `+`, `-` and `0` are the app's
    // text-size keys with Ctrl, and a page of the library must not also react (review item 8).
    /** Scroll to a place in the file (an outline entry, a link inside the document), keeping the
     * reader's zoom and focus. A place that does not resolve is not gone to. */
    const goTo = (dest: string | unknown[]) => {
      void (async () => {
        const explicit = typeof dest === 'string' ? await doc.getDestination(dest) : dest;
        if (!Array.isArray(explicit) || viewer !== view) return;
        const ref: unknown = explicit[0];
        let pageNumber: number | null = null;
        if (typeof ref === 'number' && Number.isInteger(ref)) pageNumber = ref + 1;
        else if (ref && typeof ref === 'object')
          pageNumber = (await doc.getPageIndex(ref as Parameters<typeof doc.getPageIndex>[0])) + 1;
        if (!pageNumber || pageNumber < 1 || pageNumber > doc.numPages || viewer !== view) return;
        view.scrollPageIntoView({ pageNumber, destArray: explicit, ignoreDestinationZoom: true });
      })().catch(() => undefined); // a place the file names wrongly, or a document just closed
    };
    links.go = goTo;
    const find = pdfFind(eventBus, opts.title);
    const outline = pdfOutline({
      title: opts.title,
      go: (dest) => goTo(dest),
      outside: (a, url) => pdfLinkAttributes(a, url, opts.links),
    });
    toolbar.add(find.button, outline.button);
    const onKey = (ev: KeyboardEvent) => {
      if (!ready) return;
      // Ctrl+F while focus is in the view finds in the PDF, and goes no further.
      // By the key's place on the keyboard too: on a Greek or Cyrillic layout `key` is not "f".
      const isF = ev.code === 'KeyF' || ev.key.toLowerCase() === 'f';
      const altGr = ev.getModifierState?.('AltGraph') === true;
      if ((ev.ctrlKey || ev.metaKey) && !altGr && !ev.altKey && !ev.shiftKey && isF) {
        ev.preventDefault();
        ev.stopPropagation();
        find.open();
        return;
      }
      if (ev.ctrlKey || ev.metaKey || ev.altKey) return;
      const t = ev.target as HTMLElement;
      if (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT') return;
      if (ev.key === '+' || ev.key === '=') zoom(1.25);
      else if (ev.key === '-') zoom(1 / 1.25);
      else if (ev.key === '0') fitTo('page-width');
      else return;
      ev.preventDefault();
      ev.stopPropagation();
    };
    root.addEventListener('keydown', onKey, { signal: shown.signal });

    // A fit follows the width of the view (the window resized, a sidebar opened).
    let width = scroller.clientWidth;
    observer = new ResizeObserver(() => {
      if (scroller.clientWidth === width) return;
      width = scroller.clientWidth;
      if (ready && mode !== 'custom') view.currentScaleValue = mode;
    });
    observer.observe(scroller);

    body.replaceChildren(outline.panel, stage);
    // The toolbar and the find row stay in sight while the pages (taller than most windows) and a
    // match scrolled to move the Navigator's own page under them.
    const head = h('div', { class: 'pdfv-head' }, toolbar.el, find.bar);
    keepFocus(() => root.replaceChildren(head, status, body, toolbar.live));
    view.setDocument(doc);
    links.setDocument(doc);
    // A first page that cannot be read leaves pdf.js silent (it only logs): say so instead of
    // waiting for ever under "Opening the PDF…".
    const broke = (err: unknown) => {
      if (viewer === view) fail(err);
    };
    view.firstPagePromise?.catch(broke);
    view.pagesPromise?.catch(broke);
    void doc.getOutline().then(
      (items) => {
        if (!life.aborted && viewer === view) outline.set(items as OutlineItem[] | null);
      },
      () => undefined, // a file whose outline cannot be read has none to show
    );
    void doc.getPageLabels().then(
      (found) => {
        if (life.aborted || !found || viewer !== view) return;
        // Labels that only repeat the page numbers say nothing more.
        if (found.every((l, i) => l === String(i + 1))) return;
        labels = found;
        view.setPageLabels(found);
        if (ready) refresh();
      },
      () => undefined,
    );
  };

  /** The attempt to open that is under way: superseded by the next, ended by Stop or the page. */
  let attempt: AbortController | null = null;
  /** "Opening…", with a way out: a file that keeps the parser busy for good must not hold the reader. */
  function waiting(text: string): void {
    say(
      text,
      ' ',
      action('Stop', () => {
        attempt?.abort();
        attempt = null;
        fail(new PdfError('network', 'stopped by the reader'));
      }),
      ' ',
      download(),
    );
  }

  const run = async (whole = false): Promise<void> => {
    attempt?.abort();
    const mine = new AbortController();
    attempt = mine;
    const current = () => attempt === mine && !life.aborted;
    const stopMine = () => mine.abort();
    life.addEventListener('abort', stopMine, { once: true });
    tearDown();
    if (life.aborted) return;
    setState('loading');
    waiting('Opening the PDF…');
    try {
      const src = await source(whole, mine.signal);
      if (!src || !current()) return;
      // While the document is opening, Stop or the page going away ends it at once. Once it is
      // open, the view closes it itself (tearDown), after the page requests already on their way.
      const pdf = await openPdf(src, { life: mine.signal, password: askPassword });
      if (!current()) {
        void pdf.close();
        return;
      }
      // Before a holder is made for each page: a file may claim millions in a few bytes.
      const claimed = pdf.doc.numPages;
      if (!(Number.isInteger(claimed) && claimed >= 1 && claimed <= MAX_PAGES)) {
        void pdf.close();
        fail(
          claimed > MAX_PAGES
            ? new PdfError('large', `the file says it has ${claimed} pages`)
            : new PdfError('damaged', `the file says it has ${claimed} pages`),
        );
        return;
      }
      opened = pdf;
      // A fault of this document only: one that arrives after it was replaced is not the view's.
      pdf.failed.catch((err: unknown) => {
        if (opened === pdf) fail(err);
      });
      await show(pdf);
    } catch (err) {
      if (current()) fail(err);
    } finally {
      life.removeEventListener('abort', stopMine);
    }
  };
  void run();

  return { close: end };
}
