import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  OUTLINE_MAX_DEPTH,
  OUTLINE_MAX_ITEMS,
  OUTLINE_MAX_TITLE,
  type OutlineItem,
  pdfOutline,
} from '../src/pdf/outline.ts';

const item = (
  title: string,
  dest: OutlineItem['dest'],
  items: OutlineItem[] = [],
): OutlineItem => ({
  title,
  dest,
  items,
});
const TREE: OutlineItem[] = [
  item('Chapter One: Harbours', ['ref1', { name: 'Fit' }]),
  item('Chapter Two: Tides', 'ch2', [item('Section 2.1 Spring tides', 'sec21')]),
  { title: 'The publisher', dest: null, url: 'https://example.org/', items: [] },
  item('No place of its own', null),
];

function make() {
  const go = vi.fn();
  const outside = vi.fn((a: HTMLAnchorElement, url: string) => a.setAttribute('data-missing', url));
  const outline = pdfOutline({ title: 'Handbook', go, outside });
  document.body.append(outline.button, outline.panel);
  return { go, outside, outline };
}
afterEach(() => document.body.replaceChildren());

describe('the outline of a PDF', () => {
  it('is a named panel its button shows and hides', () => {
    const { outline } = make();
    outline.set(TREE);
    expect(outline.panel.tagName).toBe('NAV');
    expect(outline.panel.getAttribute('aria-label')).toBe('Outline of Handbook');
    expect(outline.button.getAttribute('aria-controls')).toBe(outline.panel.id);
    expect(outline.panel.hidden).toBe(true);
    outline.button.click();
    expect(outline.panel.hidden).toBe(false);
    expect(outline.button.getAttribute('aria-expanded')).toBe('true');
    outline.button.click();
    expect(outline.panel.hidden).toBe(true);
    expect(outline.button.getAttribute('aria-expanded')).toBe('false');
  });

  it('lists the entries, nested ones in a details that starts open', () => {
    const { outline } = make();
    outline.set(TREE);
    const top = [...outline.panel.querySelectorAll(':scope > ul > li')];
    expect(top).toHaveLength(4);
    expect(top[0]!.querySelector('button')!.textContent).toBe('Chapter One: Harbours');
    const details = top[1]!.querySelector('details')!;
    expect(details.open).toBe(true);
    expect(details.querySelector('summary')!.textContent).toBe(
      '1 entry under “Chapter Two: Tides”',
    );
    expect(details.querySelector('li button')!.textContent).toBe('Section 2.1 Spring tides');
  });

  it('an entry goes to its place; an outside address goes through the app; none is a bare link', () => {
    const { go, outside, outline } = make();
    outline.set(TREE);
    const buttons = [...outline.panel.querySelectorAll('button')];
    buttons[0]!.click();
    expect(go).toHaveBeenLastCalledWith(['ref1', { name: 'Fit' }]);
    buttons[2]!.click();
    expect(go).toHaveBeenLastCalledWith('sec21');
    // `outside` gave this one no href (the stand-in here never does): it is text, not a dead link.
    expect(outside).toHaveBeenCalledWith(expect.any(HTMLAnchorElement), 'https://example.org/');
    expect(outline.panel.querySelector('a')).toBeNull();
    const plain = [...outline.panel.querySelectorAll('span.pdfv-outline-item')].map(
      (el) => el.textContent,
    );
    // So is an entry with nowhere to go: text, not a dead button.
    expect(plain).toEqual(['The publisher', 'No place of its own']);
  });

  it('an outside address the app gives a place becomes a link through the app', () => {
    const outline = pdfOutline({
      title: 'Handbook',
      go: vi.fn(),
      outside: (a, url) => {
        a.setAttribute('href', '#wsp://offline?url=x');
        a.dataset.missing = url;
      },
    });
    outline.set(TREE);
    const a = outline.panel.querySelector('a')!;
    expect(a.textContent).toBe('The publisher');
    expect(a.getAttribute('href')).toBe('#wsp://offline?url=x');
    // Exactly the limit is not "more than the limit".
    outline.set(Array.from({ length: OUTLINE_MAX_ITEMS }, (_, i) => item(`e${i}`, 'd')));
    expect(outline.panel.textContent).not.toContain('Only the first');
  });

  it('a file without an outline has a button that says so and does nothing', () => {
    const { outline } = make();
    expect(outline.button.title).toBe('The outline of this PDF is being read');
    for (const none of [null, []]) {
      outline.set(none);
      expect(outline.button.getAttribute('aria-disabled')).toBe('true');
      expect(outline.button.title).toBe('This PDF has no outline');
      outline.button.click();
      expect(outline.panel.hidden).toBe(true);
    }
    outline.set(TREE);
    expect(outline.button.getAttribute('aria-disabled')).toBe('false');
  });

  it('Escape in the panel closes it and returns to the button', () => {
    const { outline } = make();
    outline.set(TREE);
    outline.button.click();
    const first = outline.panel.querySelector('button')!;
    first.focus();
    first.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }),
    );
    expect(outline.panel.hidden).toBe(true);
    expect(document.activeElement).toBe(outline.button);
  });

  it('titles from the file are text, tidied and capped', () => {
    const { outline } = make();
    outline.set([
      item('<img src=x onerror=alert(1)>', 'a'),
      item('  two\nlines\u0000here  ', 'b'),
      item('', 'c'),
      item('x'.repeat(OUTLINE_MAX_TITLE + 50), 'd'),
    ]);
    const texts = [...outline.panel.querySelectorAll('button')].map((b) => b.textContent);
    expect(outline.panel.querySelector('img')).toBeNull();
    expect(texts[0]).toBe('<img src=x onerror=alert(1)>');
    expect(texts[1]).toBe('two lines here');
    expect(texts[2]).toBe('(untitled)');
    expect(texts[3]).toHaveLength(OUTLINE_MAX_TITLE + 1);
  });

  it('a hostile outline cannot make a page of unbounded size', () => {
    const { outline } = make();
    const wide = Array.from({ length: OUTLINE_MAX_ITEMS + 500 }, (_, i) => item(`e${i}`, 'd'));
    outline.set(wide);
    expect(outline.panel.querySelectorAll('button')).toHaveLength(OUTLINE_MAX_ITEMS);
    expect(outline.panel.textContent).toContain(`Only the first ${OUTLINE_MAX_ITEMS} entries`);
    let deep = item('leaf', 'd');
    for (let i = 0; i < OUTLINE_MAX_DEPTH + 20; i += 1) deep = item(`level ${i}`, 'd', [deep]);
    outline.set([deep]);
    expect(outline.panel.querySelectorAll('button')).toHaveLength(OUTLINE_MAX_DEPTH);
    // A self-referencing outline ends too.
    const loop = item('loop', 'd');
    loop.items = [loop];
    outline.set([loop]);
    expect(outline.panel.querySelectorAll('button').length).toBeLessThanOrEqual(OUTLINE_MAX_DEPTH);
    // And what is not a list at all is no outline.
    outline.set('nonsense' as unknown as OutlineItem[]);
    expect(outline.button.getAttribute('aria-disabled')).toBe('true');
  });
});
