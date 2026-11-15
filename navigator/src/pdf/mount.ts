/**
 * The way into the PDF view from the pages (part of the first-page bundle, so it stays small): the
 * view itself, pdf.js and its worker are fetched when a reader asks to see a PDF, never before.
 */
import { h } from '../core/dom.ts';
import type { LinkContext } from '../core/links.ts';
import type { PdfMount } from './pdfview.ts';

export interface PdfMountOptions {
  /** The file's bytes, on our own origin (`/v1/files/…` or `/v1/assets/…`). */
  url: string;
  /** The same file for a new window, with a `#page=N` where the document starts on one. */
  openUrl?: string | undefined;
  title: string;
  /** The file's name, for saving it. */
  name: string;
  /** The page to open at when this session has no place of its own in the file. */
  startPage?: number | undefined;
  /** What the session remembers the reader's place under: the document, or the file's URL. */
  memoryKey: string;
  /** The page's life: when it ends, the document and its worker are destroyed. */
  life: AbortSignal;
  /** Where the PDF's outbound links are resolved from (the app's navigation, never a bare URL). */
  links: Pick<LinkContext, 'sourceId' | 'docId'>;
  /** The browser's own viewer in a frame: offered when this view cannot show the file. */
  fallback: () => HTMLElement;
}

/** Show a PDF in `slot`. Returns at once; the slot says what is happening. */
export function mountPdfView(slot: HTMLElement, opts: PdfMountOptions): { close(): void } {
  let mount: PdfMount | null = null;
  let closed = false;
  // The button the reader pressed is replaced: the placeholder takes the focus it had (the view
  // takes it over in its turn), so the keyboard is never left on nothing.
  const had = slot.contains(document.activeElement);
  const waiting = h(
    'div',
    { class: 'pdfv', 'data-state': 'loading', tabindex: '-1' },
    h('p', { class: 'notice', role: 'status' }, 'Opening the PDF…'),
  );
  slot.replaceChildren(waiting);
  if (had) waiting.focus({ preventScroll: true });
  import('./pdfview.ts').then(
    (m) => {
      if (closed || opts.life.aborted) return;
      mount = m.mountPdf(slot, opts);
    },
    () => {
      if (closed || opts.life.aborted) return;
      // The view's own code did not arrive (the server restarted onto a new build, a dropped
      // connection): say so and offer the browser's viewer, as the view does for its own failures.
      const show = h(
        'button',
        { type: 'button', class: 'btn btn-small' },
        'Show it in the browser’s own viewer',
      );
      show.addEventListener('click', () => {
        const frame = opts.fallback();
        slot.replaceChildren(frame);
        frame.focus();
      });
      const held = slot.contains(document.activeElement);
      slot.replaceChildren(
        h(
          'div',
          { class: 'pdfv', 'data-state': 'error' },
          h(
            'p',
            { class: 'notice notice-warn pdfv-error', role: 'status', 'data-kind': 'code' },
            'The PDF reader could not be loaded. ',
            show,
            ' ',
            h('a', { href: opts.url, download: opts.name }, 'Download it'),
          ),
        ),
      );
      if (held) show.focus();
    },
  );
  return {
    close() {
      closed = true;
      mount?.close();
    },
  };
}
