/**
 * Find in a PDF: a search row under the toolbar that drives pdf.js's find controller over its
 * event bus and says how many matches there are. Plain DOM (the bus is handed in), tested in jsdom.
 */
import { h } from '../core/dom.ts';

/** pdf.js's `FindState` (web/pdf_viewer.mjs), checked by tests/pdf-find.test.ts. */
export const FIND_STATE = { FOUND: 0, NOT_FOUND: 1, WRAPPED: 2, PENDING: 3 } as const;

/**
 * Typing waits this long before a search starts: a 600-page file is not searched per letter. (The
 * view gives pdf.js's controller no delay of its own, so this is the only wait.)
 *
 * The first search of a document reads the text of every page, one after another, and goes on until
 * it has them all or the view closes; over ranges that fetches most of a text-heavy file. That is
 * what finding in a document costs; it starts only when a reader searches.
 */
export const FIND_DELAY_MS = 250;

export interface FindBus {
  on(name: string, listener: (data: never) => void): void;
  dispatch(name: string, data: object): void;
}

export interface FindCount {
  current: number;
  total: number;
}

/** What the count says: "3 of 17 matches", "No matches", "Searching…". */
export function findStatus(query: string, count: FindCount, state: number | null): string {
  if (!query.trim()) return '';
  if (state === FIND_STATE.PENDING) return 'Searching…';
  if (!count.total) return state === null ? 'Searching…' : 'No matches';
  const of = `${count.current || 1} of ${count.total} ${count.total === 1 ? 'match' : 'matches'}`;
  return state === FIND_STATE.WRAPPED ? `${of} (went round to the other end)` : of;
}

export interface PdfFind {
  /** The toolbar's Find button (shows and hides the row). */
  button: HTMLButtonElement;
  /** The search row, hidden until asked for. */
  bar: HTMLElement;
  open(): void;
  close(): void;
}

export function pdfFind(bus: FindBus, title: string): PdfFind {
  const button = h(
    'button',
    {
      type: 'button',
      class: 'btn btn-small pdfv-btn',
      'aria-expanded': 'false',
      'aria-keyshortcuts': 'Control+F',
      title: 'Find in this PDF (Ctrl+F)',
    },
    'Find',
  );
  const input = h('input', {
    type: 'search',
    class: 'pdfv-find-input',
    autocomplete: 'off',
    spellcheck: 'false',
    'aria-label': `Find in ${title}`,
  });
  const count = h('output', { class: 'pdfv-find-count', role: 'status', 'aria-live': 'polite' });
  const step = (text: string, name: string, back: boolean) => {
    const b = h(
      'button',
      { type: 'button', class: 'btn btn-small', 'aria-label': name, title: name },
      text,
    );
    b.addEventListener('click', () => again(back));
    return b;
  };
  const previous = step('Previous', 'Previous match', true);
  const next = step('Next', 'Next match', false);
  const shut = h('button', { type: 'button', class: 'btn btn-small' }, 'Close');
  const bar = h(
    'form',
    { class: 'pdfv-find', role: 'search', 'aria-label': `Find in ${title}`, hidden: '' },
    h('label', { class: 'pdfv-find-label' }, h('span', null, 'Find:'), input),
    previous,
    next,
    count,
    shut,
  );

  let state: number | null = null;
  let matches: FindCount = { current: 0, total: 0 };
  let timer: ReturnType<typeof setTimeout> | undefined;
  let searched = '';
  const say = () => {
    count.textContent = findStatus(input.value, matches, state);
  };
  const search = (type: '' | 'again', findPrevious: boolean) => {
    clearTimeout(timer);
    // Nothing but spaces is no question: pdf.js would mark every gap between words.
    if (!input.value.trim()) {
      if (searched) bus.dispatch('findbarclose', { source: bar });
      searched = '';
      state = null;
      matches = { current: 0, total: 0 };
      say();
      return;
    }
    searched = input.value;
    state = null;
    if (type === '') matches = { current: 0, total: 0 };
    bus.dispatch('find', {
      source: bar,
      type,
      query: input.value,
      caseSensitive: false,
      entireWord: false,
      highlightAll: true,
      findPrevious,
      matchDiacritics: false,
    });
    say();
  };
  /** The next (or previous) match; a query not yet searched for is searched first. */
  const again = (back: boolean) => {
    if (!input.value.trim()) return;
    search(input.value === searched ? 'again' : '', back);
  };
  input.addEventListener('input', () => {
    clearTimeout(timer);
    timer = setTimeout(() => search('', false), FIND_DELAY_MS);
  });
  bar.addEventListener('submit', (ev) => {
    ev.preventDefault();
    again(false);
  });
  bar.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter' && ev.shiftKey && ev.target === input) {
      ev.preventDefault();
      again(true);
    } else if (ev.key === 'Escape') {
      ev.preventDefault();
      ev.stopPropagation();
      close();
      button.focus();
    }
  });
  bus.on('updatefindmatchescount', ((ev: { matchesCount: FindCount }) => {
    matches = ev.matchesCount;
    say();
  }) as (data: never) => void);
  bus.on('updatefindcontrolstate', ((ev: { state: number; matchesCount: FindCount }) => {
    state = ev.state;
    matches = ev.matchesCount;
    say();
  }) as (data: never) => void);

  const open = () => {
    bar.hidden = false;
    button.setAttribute('aria-expanded', 'true');
    input.focus();
    input.select();
    // The marks of the last search come back with the row.
    if (input.value.trim()) search('', false);
  };
  const close = () => {
    clearTimeout(timer);
    if (bar.hidden) return;
    bar.hidden = true;
    button.setAttribute('aria-expanded', 'false');
    searched = '';
    bus.dispatch('findbarclose', { source: bar }); // pdf.js takes the marks off the pages
  };
  button.addEventListener('click', () => (bar.hidden ? open() : close()));
  shut.addEventListener('click', () => {
    close();
    button.focus();
  });
  return { button, bar, open, close };
}
