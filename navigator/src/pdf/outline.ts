/**
 * A PDF's outline (its bookmarks): a panel beside the pages, a nested list whose entries jump to
 * their place. Plain DOM; the outline and the jump are handed in. Titles come from the file and are
 * only ever set as text.
 */
import { h, uid } from '../core/dom.ts';

/** One outline entry as pdf.js gives it (`PDFDocumentProxy.getOutline`). */
export interface OutlineItem {
  title: string;
  /** A named or explicit destination in the file. */
  dest: string | unknown[] | null;
  /** An outside address instead of a place in the file. */
  url?: string | null | undefined;
  items: OutlineItem[];
}

/** Entries shown at most, at any depth together: a hostile file cannot make a million buttons. */
export const OUTLINE_MAX_ITEMS = 2000;
/** Deepest nesting shown. */
export const OUTLINE_MAX_DEPTH = 12;
/** Longest title shown, in characters. */
export const OUTLINE_MAX_TITLE = 300;

export interface OutlineOptions {
  title: string;
  /** Go to a place in the file. */
  go(dest: string | unknown[]): void;
  /** Make `a` a link for an outside address, through the app (never a bare web address). */
  outside(a: HTMLAnchorElement, url: string): void;
}

export interface PdfOutline {
  /** The toolbar's Outline button. */
  button: HTMLButtonElement;
  /** The panel, hidden until asked for. */
  panel: HTMLElement;
  /** Fill the panel; null or empty means the file has no outline. */
  set(items: readonly OutlineItem[] | null): void;
}

function clean(title: string): string {
  const text = String(title ?? '')
    .replace(/\p{Cc}+/gu, ' ')
    .trim();
  if (!text) return '(untitled)';
  return text.length > OUTLINE_MAX_TITLE ? `${text.slice(0, OUTLINE_MAX_TITLE)}…` : text;
}

export function pdfOutline(opts: OutlineOptions): PdfOutline {
  const id = uid('pdf-outline');
  const button = h(
    'button',
    {
      type: 'button',
      class: 'btn btn-small pdfv-btn',
      'aria-expanded': 'false',
      'aria-controls': id,
      'aria-disabled': 'true',
      title: 'The outline of this PDF is being read',
    },
    'Outline',
  );
  const panel = h('nav', {
    id,
    class: 'pdfv-outline',
    'aria-label': `Outline of ${opts.title}`,
    hidden: '',
  });
  let has = false;
  const show = (on: boolean) => {
    panel.hidden = !on;
    button.setAttribute('aria-expanded', String(on));
  };
  button.addEventListener('click', () => {
    if (has) show(panel.hidden === true);
  });
  panel.addEventListener('keydown', (ev) => {
    if (ev.key !== 'Escape') return;
    ev.preventDefault();
    ev.stopPropagation();
    show(false);
    button.focus();
  });

  return {
    button,
    panel,
    set(items) {
      let left = OUTLINE_MAX_ITEMS;
      let cut = false;
      const list = (entries: readonly OutlineItem[], depth: number): HTMLUListElement | null => {
        if (!Array.isArray(entries) || depth > OUTLINE_MAX_DEPTH) return null;
        const ul = h('ul', { class: 'pdfv-outline-list' });
        for (const item of entries) {
          if (left <= 0) {
            cut = true;
            break;
          }
          left -= 1;
          const title = clean(item.title);
          let entry: HTMLElement;
          if (typeof item.dest === 'string' || Array.isArray(item.dest)) {
            const dest = item.dest;
            entry = h('button', { type: 'button', class: 'pdfv-outline-item' }, title);
            entry.addEventListener('click', () => opts.go(dest));
          } else if (typeof item.url === 'string' && item.url) {
            const a = h('a', { class: 'pdfv-outline-item' }, title);
            opts.outside(a, item.url);
            // An address the app does not follow (mailto:, a script) leaves no link: plain text.
            entry = a.hasAttribute('href') ? a : h('span', { class: 'pdfv-outline-item' }, title);
          } else entry = h('span', { class: 'pdfv-outline-item' }, title);
          const li = h('li', null, entry);
          const inner = item.items?.length ? list(item.items, depth + 1) : null;
          if (inner?.childElementCount) {
            const n = inner.childElementCount;
            // Open by default: a reader sees the whole outline; a long branch folds away.
            li.append(
              h(
                'details',
                { open: '' },
                h('summary', null, `${n} ${n === 1 ? 'entry' : 'entries'} under “${title}”`),
                inner,
              ),
            );
          }
          ul.append(li);
        }
        return ul;
      };
      const tree = items?.length ? list(items, 1) : null;
      has = !!tree?.childElementCount;
      panel.replaceChildren();
      if (has && tree) {
        panel.append(h('p', { class: 'pdfv-outline-title' }, 'Outline'), tree);
        if (cut)
          panel.append(
            h(
              'p',
              { class: 'fineprint' },
              `Only the first ${OUTLINE_MAX_ITEMS} entries are shown.`,
            ),
          );
      }
      button.setAttribute('aria-disabled', String(!has));
      button.title = has ? 'Show or hide the outline of this PDF' : 'This PDF has no outline';
      if (!has) show(false);
    },
  };
}
