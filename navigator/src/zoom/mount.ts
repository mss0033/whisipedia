/**
 * The way into the sheet view (deep zoom) from a document's page. Part of the first-page bundle, so
 * it is only the offer: a map sheet's preview with a button under it. The view itself (zoomview.ts,
 * its tiles and its stylesheet) is fetched when a reader presses the button, never before.
 */
import { h } from '../core/dom.ts';
import type { ThemeManager } from '../core/theme.ts';

export interface SheetZoomOptions {
  /** The sheet's pyramid (`original.tiles_url`), a path of the API. */
  tilesUrl: string;
  /** The stored file, for saving it. */
  fileUrl: string;
  name: string;
  title: string;
  /** The catalog line the library holds for the sheet (its date and scale, as far as it has them). */
  text?: string | null | undefined;
  sourceName?: string | undefined;
  license?: string | undefined;
  /** An API path as a URL the page can fetch. */
  urlOf: (path: string) => string;
  /** The page's life: when it ends, the view's requests are cancelled and its tiles freed. */
  life: AbortSignal;
  /** Told when the palette changes, and asked whether the reader wants less motion. */
  theme?: Pick<ThemeManager, 'onChange' | 'reducedMotion'> | undefined;
}

/** What the view is given besides: the preview it stands in for, and how to put it back. */
export interface SheetZoomHost {
  preview: HTMLImageElement;
  /** The view was closed: show the preview and the offer again. */
  restore(): void;
}

/** What opening came to: the view is showing, or a sentence saying why not (`final`: for good). */
export type SheetZoomResult = { open: true } | { open: false; text: string; final: boolean };

/** The preview with the offer to zoom into it. Returns at once; the note says what is happening. */
export function sheetZoom(preview: HTMLAnchorElement, opts: SheetZoomOptions): HTMLElement {
  const open = h('button', { type: 'button', class: 'btn original-zoom' }, 'Zoom into this sheet');
  const note = h('span', { class: 'original-zoom-note', role: 'status' });
  const offer = h('p', { class: 'original-zoom-offer', tabindex: '-1' }, open, ' ', note);
  const slot = h('div', { class: 'original-zoom-slot' }, preview, offer);
  const picture = preview.querySelector('img');
  let busy = false;
  const settle = (result: SheetZoomResult) => {
    busy = false;
    if (opts.life.aborted) return;
    note.textContent = result.open ? '' : result.text;
    if (result.open || !result.final) return;
    // Nothing to zoom into: the button goes, and the keyboard stays on the sentence in its place.
    const had = open === document.activeElement;
    open.remove();
    if (had) offer.focus({ preventScroll: true });
  };
  open.addEventListener('click', () => {
    if (busy || opts.life.aborted || !picture) return;
    busy = true;
    note.textContent = 'Opening the sheet…';
    const restore = () => {
      slot.replaceChildren(preview, offer);
      open.focus({ preventScroll: true });
    };
    import('./zoomview.ts')
      .then((m) => m.openSheet(slot, opts, { preview: picture, restore }))
      .then(settle, () =>
        // The view's own code did not arrive (a new build on the server, a dropped connection).
        // The browser remembers a script that failed for as long as the page lives (Chromium,
        // seen 2026-12-02: a second import() of it fails without asking the server), so the
        // honest advice is the page's Reload, and the button stays for a browser that does ask.
        settle({
          open: false,
          text: 'The sheet viewer could not be loaded. Reload the page to try again.',
          final: false,
        }),
      );
  });
  return slot;
}
