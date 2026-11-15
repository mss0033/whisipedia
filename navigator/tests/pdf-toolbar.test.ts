import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  pageAnnouncement,
  parsePageEntry,
  pdfToolbar,
  type ToolbarActions,
  type ToolbarState,
} from '../src/pdf/toolbar.ts';

const LABELS = ['i', 'ii', '1', '2', 'A-1'];

describe('what a reader types in the page field', () => {
  it('a printed label wins over a page number', () => {
    expect(parsePageEntry('ii', 5, LABELS)).toBe(2);
    expect(parsePageEntry('2', 5, LABELS)).toBe(4); // the page printed "2", not the second sheet
    expect(parsePageEntry('a-1', 5, LABELS)).toBe(5);
    expect(parsePageEntry(' II ', 5, LABELS)).toBe(2);
  });
  it('else a number, alone or as "3 of 5"', () => {
    expect(parsePageEntry('5', 5, LABELS)).toBe(5);
    expect(parsePageEntry('3 of 5', 5, LABELS)).toBe(3);
    expect(parsePageEntry('3/5', 5, null)).toBe(3);
    expect(parsePageEntry('3', 5, null)).toBe(3);
  });
  it('and nothing else', () => {
    for (const bad of ['', '  ', '0', '6', '-1', '1.5', 'x', '1e3', '99999999999'])
      expect(parsePageEntry(bad, 5, null), bad).toBeNull();
  });
  it('the announcement gives the label and the count', () => {
    expect(pageAnnouncement({ page: 2, pages: 12, label: null })).toBe('Page 2 of 12');
    expect(pageAnnouncement({ page: 2, pages: 12, label: '2' })).toBe('Page 2 of 12');
    expect(pageAnnouncement({ page: 4, pages: 12, label: 'iv' })).toBe('Page iv (4 of 12)');
  });
});

function make() {
  const actions: ToolbarActions = {
    previous: vi.fn(),
    next: vi.fn(),
    goTo: vi.fn((text: string) => text === '7'),
    zoomOut: vi.fn(),
    zoomIn: vi.fn(),
    fitWidth: vi.fn(),
    fitPage: vi.fn(),
    rotate: vi.fn(),
  };
  const bar = pdfToolbar({
    label: 'PDF: Handbook',
    downloadUrl: '/v1/files/h',
    downloadName: 'handbook.pdf',
    openUrl: '/v1/files/h#page=4',
    actions,
  });
  document.body.replaceChildren(bar.el, bar.live);
  return { actions, bar };
}
const STATE: ToolbarState = { page: 4, pages: 12, label: null, scale: 1.172, mode: 'page-width' };
const key = (el: Element, k: string) =>
  el.dispatchEvent(new KeyboardEvent('keydown', { key: k, bubbles: true, cancelable: true }));

afterEach(() => {
  vi.useRealTimers();
  document.body.replaceChildren();
});

describe('the PDF toolbar', () => {
  it('is a named toolbar whose every control has a name', () => {
    const { bar } = make();
    bar.update(STATE);
    expect(bar.el.getAttribute('role')).toBe('toolbar');
    expect(bar.el.getAttribute('aria-label')).toBe('PDF: Handbook');
    const controls = [...bar.el.querySelectorAll<HTMLElement>('button, input, a')];
    expect(controls).toHaveLength(10);
    for (const c of controls)
      expect((c.getAttribute('aria-label') ?? c.textContent ?? '').trim(), c.outerHTML).not.toBe(
        '',
      );
    for (const b of bar.el.querySelectorAll('button'))
      expect(b.getAttribute('type')).toBe('button');
  });

  it('has one tab stop, moved by the arrow keys, Home and End', () => {
    const { bar } = make();
    bar.update(STATE);
    const controls = [...bar.el.querySelectorAll<HTMLElement>('button, input, a')];
    const stops = () => controls.filter((c) => c.tabIndex === 0);
    expect(stops()).toEqual([controls[0]]);
    controls[0]!.focus();
    key(controls[0]!, 'ArrowRight');
    expect(document.activeElement).toBe(controls[1]);
    expect(stops()).toEqual([controls[1]]);
    key(controls[1]!, 'End');
    expect(document.activeElement).toBe(controls.at(-1));
    key(controls.at(-1)!, 'ArrowRight'); // wraps
    expect(document.activeElement).toBe(controls[0]);
    key(controls[0]!, 'ArrowLeft');
    expect(document.activeElement).toBe(controls.at(-1));
    key(controls.at(-1)!, 'Home');
    expect(document.activeElement).toBe(controls[0]);
    expect(stops()).toHaveLength(1);
  });

  it('in the page field the arrows move the caret and leave only from its ends', () => {
    const { bar } = make();
    bar.update({ ...STATE, page: 12 });
    const field = bar.el.querySelector('input')!;
    field.focus();
    field.setSelectionRange(1, 1); // between the 1 and the 2
    key(field, 'ArrowRight');
    expect(document.activeElement).toBe(field);
    field.setSelectionRange(2, 2);
    key(field, 'ArrowRight');
    expect(document.activeElement).not.toBe(field);
    field.focus();
    field.setSelectionRange(0, 0);
    key(field, 'ArrowLeft');
    expect((document.activeElement as HTMLElement).textContent).toBe('Next');
  });

  it('the page field goes on Enter, marks what names no page, and restores on Escape', () => {
    const { actions, bar } = make();
    bar.update(STATE);
    const field = bar.el.querySelector('input')!;
    expect(field.value).toBe('4');
    field.focus();
    field.value = 'nowhere';
    key(field, 'Enter');
    expect(actions.goTo).toHaveBeenCalledWith('nowhere');
    expect(field.getAttribute('aria-invalid')).toBe('true');
    key(field, 'Escape');
    expect(field.value).toBe('4');
    expect(field.hasAttribute('aria-invalid')).toBe(false);
    field.value = '7';
    key(field, 'Enter');
    expect(field.hasAttribute('aria-invalid')).toBe(false);
  });

  it('shows the state: label and count, ends of the file, zoom, which fit is on', () => {
    const { bar } = make();
    bar.update({ page: 1, pages: 3, label: 'i', scale: 0.5, mode: 'page-fit' });
    const text = (sel: string) => bar.el.querySelector(sel)!.textContent;
    const named = (name: string) =>
      [...bar.el.querySelectorAll('button')].find((b) => b.textContent === name)!;
    expect(bar.el.querySelector('input')!.value).toBe('i');
    expect(text('.pdfv-count')).toBe('(1 of 3)');
    expect(text('.pdfv-zoom')).toBe('50%');
    expect(named('Previous').getAttribute('aria-disabled')).toBe('true');
    expect(named('Next').getAttribute('aria-disabled')).toBe('false');
    expect(named('Previous').disabled).toBe(false); // stays focusable: focus is never dropped
    expect(named('Fit page').getAttribute('aria-pressed')).toBe('true');
    expect(named('Fit width').getAttribute('aria-pressed')).toBe('false');
    bar.update({ page: 3, pages: 3, label: null, scale: 1, mode: 'custom' });
    expect(text('.pdfv-count')).toBe('of 3');
    expect(named('Next').getAttribute('aria-disabled')).toBe('true');
    expect(named('Fit page').getAttribute('aria-pressed')).toBe('false');
  });

  it('announces the page once the scrolling settles, not each page passed', () => {
    vi.useFakeTimers();
    const { bar } = make();
    for (const page of [1, 2, 3, 4]) bar.update({ ...STATE, page });
    expect(bar.live.textContent).toBe('');
    vi.advanceTimersByTime(500);
    expect(bar.live.textContent).toBe('Page 4 of 12');
    expect(bar.live.getAttribute('aria-live')).toBe('polite');
    bar.update({ ...STATE, scale: 2 }); // a zoom is not a page change
    vi.advanceTimersByTime(500);
    expect(bar.live.textContent).toBe('Page 4 of 12');
  });

  it('the file links are the original, never a script or another origin', () => {
    const { bar } = make();
    const [download, original] = [...bar.el.querySelectorAll('a')];
    expect(download!.getAttribute('href')).toBe('/v1/files/h');
    expect(download!.getAttribute('download')).toBe('handbook.pdf');
    expect(original!.getAttribute('href')).toBe('/v1/files/h#page=4');
    expect(original!.getAttribute('target')).toBe('_blank');
    expect(original!.getAttribute('rel')).toBe('noopener');
  });

  it('buttons call their actions; added controls join the arrow keys', () => {
    const { actions, bar } = make();
    bar.update(STATE);
    for (const b of bar.el.querySelectorAll('button')) b.click();
    for (const name of [
      'previous',
      'next',
      'zoomOut',
      'zoomIn',
      'fitWidth',
      'fitPage',
      'rotate',
    ] as const)
      expect(actions[name], name).toHaveBeenCalledTimes(1);
    const extra = document.createElement('button');
    extra.textContent = 'Find';
    bar.add(extra);
    const rotate = [...bar.el.querySelectorAll('button')].find((b) => b.textContent === 'Rotate')!;
    rotate.focus();
    key(rotate, 'ArrowRight');
    expect(document.activeElement).toBe(extra);
  });
});
