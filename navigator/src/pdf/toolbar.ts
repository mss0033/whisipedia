/**
 * The PDF view's toolbar: the Navigator's own buttons (tokens only), one tab stop with arrow keys
 * between the controls, every control named. Plain DOM: no pdf.js here, so it is tested in jsdom.
 */
import { h } from '../core/dom.ts';

export type ScaleMode = 'page-width' | 'page-fit' | 'custom';

export interface ToolbarState {
  /** 1-based page on screen. */
  page: number;
  pages: number;
  /** The page's printed label ("iv", "A-3") when the file names its pages, else null. */
  label: string | null;
  /** Zoom, 1 = 100 %. */
  scale: number;
  mode: ScaleMode;
}

export interface ToolbarActions {
  previous(): void;
  next(): void;
  /** Go to what the reader typed in the page field; false when it names no page. */
  goTo(text: string): boolean;
  zoomOut(): void;
  zoomIn(): void;
  fitWidth(): void;
  fitPage(): void;
  rotate(): void;
}

export interface ToolbarOptions {
  /** What the toolbar is for, read out with its role: "PDF: Handbook". */
  label: string;
  /** The original file, to save. */
  downloadUrl: string;
  downloadName: string;
  /** The original file in the browser's own viewer (a new window): also how it is printed. */
  openUrl: string;
  actions: ToolbarActions;
}

export interface Toolbar {
  el: HTMLElement;
  /** Polite live region: "Page 3 of 12". */
  live: HTMLElement;
  update(state: ToolbarState): void;
  /** Add a control (a button, a link, a field) before the file group; it joins the arrow keys. */
  add(...controls: HTMLElement[]): void;
}

/**
 * The page a reader means by what they typed: a printed label first ("iv"), then a page number
 * ("3"), then "3 of 12". Null when it names no page.
 */
export function parsePageEntry(
  text: string,
  pages: number,
  labels: readonly string[] | null,
): number | null {
  const typed = text.trim();
  if (!typed) return null;
  if (labels) {
    const exact = labels.indexOf(typed);
    if (exact >= 0) return exact + 1;
    const folded = labels.findIndex((l) => l.toLowerCase() === typed.toLowerCase());
    if (folded >= 0) return folded + 1;
  }
  const m = /^(\d{1,9})(?:\s*(?:of|\/)\s*\d+)?$/i.exec(typed);
  if (!m) return null;
  const n = Number(m[1]);
  return n >= 1 && n <= pages ? n : null;
}

/** "Page iv (4 of 12)" or "Page 4 of 12": the live region's words. */
export function pageAnnouncement(state: Pick<ToolbarState, 'page' | 'pages' | 'label'>): string {
  return state.label && state.label !== String(state.page)
    ? `Page ${state.label} (${state.page} of ${state.pages})`
    : `Page ${state.page} of ${state.pages}`;
}

const FOCUSABLE = 'button:not([disabled]), input:not([disabled]), a[href]';

export function pdfToolbar(opts: ToolbarOptions): Toolbar {
  const { actions } = opts;
  const button = (text: string, name: string, act: () => void, keys?: string) => {
    const b = h(
      'button',
      {
        type: 'button',
        class: 'btn btn-small pdfv-btn',
        'aria-label': name,
        title: keys ? `${name} (${keys})` : name,
        'aria-keyshortcuts': keys,
      },
      text,
    );
    b.addEventListener('click', act);
    return b;
  };
  const previous = button('Previous', 'Previous page', actions.previous);
  const next = button('Next', 'Next page', actions.next);
  const field = h('input', {
    type: 'text',
    class: 'pdfv-page',
    inputmode: 'numeric',
    autocomplete: 'off',
    spellcheck: 'false',
    size: '4',
    'aria-label': 'Page',
  });
  const count = h('span', { class: 'pdfv-count' });
  const zoomOut = button('−', 'Zoom out', actions.zoomOut, '-');
  const zoomIn = button('+', 'Zoom in', actions.zoomIn, '+');
  const percent = h('output', { class: 'pdfv-zoom', 'aria-label': 'Zoom' });
  // Named by the words on them (a longer aria-label that drops those words fails speech input).
  const fitWidth = button('Fit width', 'Fit width', actions.fitWidth, '0');
  const fitPage = button('Fit page', 'Fit page', actions.fitPage);
  const rotate = button('Rotate', 'Rotate the pages a quarter turn', actions.rotate);
  fitWidth.setAttribute('aria-pressed', 'false');
  fitPage.setAttribute('aria-pressed', 'false');
  const extras = h('span', { class: 'pdfv-group pdfv-extras' });
  const files = h(
    'span',
    { class: 'pdfv-group pdfv-files' },
    h(
      'a',
      { class: 'btn-like btn-small pdfv-btn', href: opts.downloadUrl, download: opts.downloadName },
      'Download',
    ),
    // The browser's own viewer shows and prints the file itself, not this view's drawing of it.
    h(
      'a',
      {
        class: 'btn-like btn-small pdfv-btn',
        href: opts.openUrl,
        target: '_blank',
        rel: 'noopener',
        title: 'Open the original file in a new window; print it from there',
      },
      'Open original / print',
    ),
  );
  const el = h(
    'div',
    {
      class: 'pdfv-toolbar',
      role: 'toolbar',
      'aria-label': opts.label,
      'aria-orientation': 'horizontal',
    },
    h('span', { class: 'pdfv-group' }, previous, next),
    h('label', { class: 'pdfv-group pdfv-pagebox' }, h('span', null, 'Page'), field, count),
    h('span', { class: 'pdfv-group' }, zoomOut, percent, zoomIn, fitWidth, fitPage, rotate),
    extras,
    files,
  );
  const live = h('div', { class: 'visually-hidden', role: 'status', 'aria-live': 'polite' });

  // One tab stop: the control last used keeps tabindex 0, arrows move between them.
  const controls = () => [...el.querySelectorAll<HTMLElement>(FOCUSABLE)];
  const setStop = (to: HTMLElement) => {
    for (const c of el.querySelectorAll<HTMLElement>('button, input, a[href]'))
      c.tabIndex = c === to ? 0 : -1;
  };
  const ensureStop = () => {
    // Exactly one control is in the tab order (a button is by default: all of them were).
    const stops = controls().filter((c) => c.getAttribute('tabindex') === '0');
    const keep = stops[0] ?? controls()[0];
    if (keep) setStop(keep);
  };
  el.addEventListener('focusin', (ev) => {
    if (ev.target instanceof HTMLElement && ev.target.matches(FOCUSABLE)) setStop(ev.target);
  });
  el.addEventListener('keydown', (ev) => {
    if (ev.ctrlKey || ev.metaKey || ev.altKey || ev.shiftKey) return;
    const all = controls();
    const at = all.indexOf(ev.target as HTMLElement);
    if (at < 0) return;
    const rtl = getComputedStyle(el).direction === 'rtl';
    const forward = rtl ? 'ArrowLeft' : 'ArrowRight';
    const back = rtl ? 'ArrowRight' : 'ArrowLeft';
    let to = -1;
    if (ev.target === field) {
      // In the field the arrows move the caret; they leave it only from its ends.
      const start = field.selectionStart === 0 && field.selectionEnd === 0;
      const end = field.selectionStart === field.value.length;
      if (ev.key === 'ArrowRight' && end) to = at + (rtl ? -1 : 1);
      else if (ev.key === 'ArrowLeft' && start) to = at + (rtl ? 1 : -1);
      else return;
    } else if (ev.key === forward) to = at + 1;
    else if (ev.key === back) to = at - 1;
    else if (ev.key === 'Home') to = 0;
    else if (ev.key === 'End') to = all.length - 1;
    else return;
    ev.preventDefault();
    ev.stopPropagation();
    const target = all[(to + all.length) % all.length];
    if (target) {
      setStop(target);
      target.focus();
    }
  });

  ensureStop(); // one tab stop from the start, before the first state arrives

  let shown: ToolbarState | null = null;
  const showPage = () => {
    if (shown) field.value = shown.label ?? String(shown.page);
    field.removeAttribute('aria-invalid');
  };
  field.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter') {
      ev.preventDefault();
      if (actions.goTo(field.value)) showPage();
      else field.setAttribute('aria-invalid', 'true');
      field.select();
    } else if (ev.key === 'Escape') {
      ev.stopPropagation();
      showPage();
    }
  });
  field.addEventListener('blur', showPage);
  field.addEventListener('focus', () => field.select());

  let announce: ReturnType<typeof setTimeout> | undefined;
  return {
    el,
    live,
    add(...more) {
      extras.append(...more);
      ensureStop();
    },
    update(state) {
      const moved = !shown || shown.page !== state.page || shown.pages !== state.pages;
      shown = state;
      if (document.activeElement !== field) showPage();
      count.textContent =
        state.label && state.label !== String(state.page)
          ? `(${state.page} of ${state.pages})`
          : `of ${state.pages}`;
      // A disabled control cannot hold focus: keep it focusable and say it is unavailable.
      previous.setAttribute('aria-disabled', String(state.page <= 1));
      next.setAttribute('aria-disabled', String(state.page >= state.pages));
      percent.textContent = `${Math.round(state.scale * 100)}%`;
      fitWidth.setAttribute('aria-pressed', String(state.mode === 'page-width'));
      fitPage.setAttribute('aria-pressed', String(state.mode === 'page-fit'));
      ensureStop();
      if (moved) {
        clearTimeout(announce);
        // After the scroll settles: one announcement, not one per page passed.
        announce = setTimeout(() => {
          live.textContent = pageAnnouncement(state);
        }, 400);
      }
    },
  };
}
