import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { FIND_DELAY_MS, FIND_STATE, findStatus, pdfFind } from '../src/pdf/find.ts';

function bus() {
  const listeners = new Map<string, Array<(data: never) => void>>();
  const sent: Array<[string, Record<string, unknown>]> = [];
  return {
    sent,
    on(name: string, fn: (data: never) => void) {
      listeners.set(name, [...(listeners.get(name) ?? []), fn]);
    },
    dispatch(name: string, data: object) {
      sent.push([name, data as Record<string, unknown>]);
    },
    emit(name: string, data: object) {
      for (const fn of listeners.get(name) ?? []) fn(data as never);
    },
  };
}
const key = (el: Element, k: string, init: KeyboardEventInit = {}) =>
  el.dispatchEvent(
    new KeyboardEvent('keydown', { key: k, bubbles: true, cancelable: true, ...init }),
  );

beforeEach(() => vi.useFakeTimers());
afterEach(() => {
  vi.useRealTimers();
  document.body.replaceChildren();
});

function make() {
  const b = bus();
  const find = pdfFind(b, 'Handbook');
  document.body.append(find.button, find.bar);
  const input = find.bar.querySelector('input')!;
  const type = (text: string) => {
    input.value = text;
    input.dispatchEvent(new Event('input', { bubbles: true }));
  };
  return { b, find, input, type, count: find.bar.querySelector('output')! };
}

describe('what the match count says', () => {
  it('counts, singular and plural, and says when there is nothing', () => {
    expect(findStatus('tide', { current: 3, total: 17 }, FIND_STATE.FOUND)).toBe('3 of 17 matches');
    expect(findStatus('tide', { current: 1, total: 1 }, FIND_STATE.FOUND)).toBe('1 of 1 match');
    expect(findStatus('zzz', { current: 0, total: 0 }, FIND_STATE.NOT_FOUND)).toBe('No matches');
    expect(findStatus('tide', { current: 0, total: 0 }, FIND_STATE.PENDING)).toBe('Searching…');
    expect(findStatus('tide', { current: 0, total: 0 }, null)).toBe('Searching…');
    expect(findStatus('tide', { current: 1, total: 4 }, FIND_STATE.WRAPPED)).toBe(
      '1 of 4 matches (went round to the other end)',
    );
    expect(findStatus('  ', { current: 2, total: 9 }, FIND_STATE.FOUND)).toBe('');
  });
  it('uses pdf.js’s own state numbers', () => {
    const viewer = readFileSync(
      join(process.cwd(), 'node_modules/pdfjs-dist/legacy/web/pdf_viewer.mjs'),
      'utf8',
    );
    expect(viewer).toMatch(
      /const FindState = \{\s*FOUND: 0,\s*NOT_FOUND: 1,\s*WRAPPED: 2,\s*PENDING: 3\s*\}/,
    );
    for (const name of [
      '"find"',
      '"findbarclose"',
      '"updatefindmatchescount"',
      '"updatefindcontrolstate"',
    ])
      expect(viewer).toContain(name);
  });
});

describe('the find row', () => {
  it('is hidden until Find is pressed, then takes the focus', () => {
    const { find, input } = make();
    expect(find.bar.hidden).toBe(true);
    expect(find.bar.getAttribute('role')).toBe('search');
    expect(find.button.getAttribute('aria-expanded')).toBe('false');
    find.button.click();
    expect(find.bar.hidden).toBe(false);
    expect(find.button.getAttribute('aria-expanded')).toBe('true');
    expect(document.activeElement).toBe(input);
    expect(input.getAttribute('aria-label')).toBe('Find in Handbook');
  });

  it('searches a moment after typing stops, highlighting every match', () => {
    const { b, find, type } = make();
    find.open();
    type('t');
    type('ti');
    type('tide');
    expect(b.sent).toEqual([]);
    vi.advanceTimersByTime(FIND_DELAY_MS);
    expect(b.sent).toHaveLength(1);
    expect(b.sent[0]![0]).toBe('find');
    expect(b.sent[0]![1]).toMatchObject({
      type: '',
      query: 'tide',
      caseSensitive: false,
      entireWord: false,
      highlightAll: true,
      findPrevious: false,
      matchDiacritics: false,
    });
  });

  it('Enter and Next go on, Shift+Enter and Previous go back', () => {
    const { b, find, input, type } = make();
    find.open();
    type('tide');
    // Enter before the pause is over searches at once, not "again" for a query never searched.
    find.bar.dispatchEvent(new Event('submit', { cancelable: true }));
    expect(b.sent.at(-1)![1]).toMatchObject({ type: '', query: 'tide' });
    vi.advanceTimersByTime(FIND_DELAY_MS * 2);
    expect(b.sent).toHaveLength(1); // the pending search was not sent a second time
    find.bar.dispatchEvent(new Event('submit', { cancelable: true }));
    expect(b.sent.at(-1)![1]).toMatchObject({ type: 'again', findPrevious: false });
    key(input, 'Enter', { shiftKey: true });
    expect(b.sent.at(-1)![1]).toMatchObject({ type: 'again', findPrevious: true });
    const [previous, next] = [...find.bar.querySelectorAll('button')];
    expect(previous!.getAttribute('aria-label')).toBe('Previous match');
    previous!.click();
    expect(b.sent.at(-1)![1]).toMatchObject({ type: 'again', findPrevious: true });
    next!.click();
    expect(b.sent.at(-1)![1]).toMatchObject({ type: 'again', findPrevious: false });
  });

  it('says the count as pdf.js reports it, politely', () => {
    const { b, find, type, count, input } = make();
    find.open();
    type('tide');
    vi.advanceTimersByTime(FIND_DELAY_MS);
    expect(count.textContent).toBe('Searching…');
    expect(count.getAttribute('aria-live')).toBe('polite');
    b.emit('updatefindmatchescount', { matchesCount: { current: 1, total: 5 } });
    expect(count.textContent).toBe('1 of 5 matches');
    b.emit('updatefindcontrolstate', {
      state: FIND_STATE.FOUND,
      matchesCount: { current: 2, total: 12 },
    });
    expect(count.textContent).toBe('2 of 12 matches');
    b.emit('updatefindcontrolstate', {
      state: FIND_STATE.NOT_FOUND,
      matchesCount: { current: 0, total: 0 },
    });
    expect(count.textContent).toBe('No matches');
    // Said in words; no aria-invalid (an empty one means "false", and a search is not an error).
    expect(input.hasAttribute('aria-invalid')).toBe(false);
  });

  it('Escape and Close shut the row, take the marks off and give the focus back', () => {
    const { b, find, input, type } = make();
    find.open();
    type('tide');
    vi.advanceTimersByTime(FIND_DELAY_MS);
    key(input, 'Escape');
    expect(find.bar.hidden).toBe(true);
    expect(b.sent.at(-1)![0]).toBe('findbarclose');
    expect(document.activeElement).toBe(find.button);
    // Opening again brings the last search's marks back.
    find.button.click();
    expect(b.sent.at(-1)![1]).toMatchObject({ type: '', query: 'tide' });
    [...find.bar.querySelectorAll('button')].at(-1)!.click();
    expect(find.bar.hidden).toBe(true);
    expect(document.activeElement).toBe(find.button);
    const before = b.sent.length;
    find.close(); // already shut: nothing more is sent
    expect(b.sent).toHaveLength(before);
  });

  it('an empty box, or one of spaces, searches nothing and clears the last marks', () => {
    const { b, find, input, type, count } = make();
    find.open();
    find.bar.dispatchEvent(new Event('submit', { cancelable: true }));
    key(input, 'Enter', { shiftKey: true });
    type('   ');
    vi.advanceTimersByTime(FIND_DELAY_MS);
    expect(b.sent).toEqual([]);
    type('tide');
    vi.advanceTimersByTime(FIND_DELAY_MS);
    b.emit('updatefindcontrolstate', {
      state: FIND_STATE.FOUND,
      matchesCount: { current: 1, total: 3 },
    });
    type('  ');
    vi.advanceTimersByTime(FIND_DELAY_MS);
    expect(b.sent.at(-1)![0]).toBe('findbarclose');
    expect(count.textContent).toBe('');
  });
});
