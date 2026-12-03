import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { PdfMountOptions } from '../src/pdf/mount.ts';

const mounted: Array<{
  slot: HTMLElement;
  opts: PdfMountOptions;
  close: ReturnType<typeof vi.fn>;
}> = [];
vi.mock('../src/pdf/mount.ts', () => ({
  mountPdfView: (slot: HTMLElement, opts: PdfMountOptions) => {
    const close = vi.fn();
    mounted.push({ slot, opts, close });
    return { close };
  },
}));

const base = (path: string) => `http://lib.test${path}`;
const original = {
  url: '/v1/files/liii',
  name: 'liii.pdf',
  media_type: 'application/pdf',
  inline: true,
  preview_url: null,
  archive_url: null,
  tiles_url: null,
};

beforeEach(() => {
  mounted.length = 0;
  document.body.replaceChildren();
});

describe('both ways to a PDF go through the Navigator’s own view', () => {
  it('a stored original: on the button, with the page’s life, the start page and the document as its memory', async () => {
    const { originalPanel } = await import('../src/pages/document.ts');
    const life = new AbortController();
    const el = originalPanel(
      {
        title: 'Lessons In Industrial Instrumentation',
        kind: 'other',
        url_native: 'https://ibiblio.org/kuphaldt/socratic/sinst/book/liii.pdf#page=2370',
        original,
      },
      base,
      undefined,
      undefined,
      { life: life.signal, sourceId: 'ibiblio', docId: 'wsp:ibiblio/liii-23' },
    )!;
    expect(mounted).toHaveLength(0); // nothing until the reader asks
    el.querySelector<HTMLButtonElement>('button.original-show')!.click();
    expect(el.querySelector('iframe')).toBeNull();
    expect(mounted).toHaveLength(1);
    const { slot, opts } = mounted[0]!;
    expect(slot.classList.contains('original-frame-slot')).toBe(true);
    expect(opts.url).toBe('http://lib.test/v1/files/liii');
    expect(opts.openUrl).toBe('http://lib.test/v1/files/liii#page=2370');
    expect(opts.startPage).toBe(2370);
    expect(opts.title).toBe('Lessons In Industrial Instrumentation');
    expect(opts.name).toBe('liii.pdf');
    expect(opts.memoryKey).toBe('wsp:ibiblio/liii-23');
    expect(opts.life).toBe(life.signal);
    expect(opts.links).toEqual({ sourceId: 'ibiblio', docId: 'wsp:ibiblio/liii-23' });
    // What the view offers when it cannot show the file: the frame this button made before.
    const frame = opts.fallback() as HTMLIFrameElement;
    expect(frame.tagName).toBe('IFRAME');
    expect(frame.getAttribute('src')).toBe('http://lib.test/v1/files/liii#page=2370');
    expect(frame.getAttribute('title')).toContain('Lessons In Industrial Instrumentation');
  });

  it('a stored original without a start page opens at the beginning', async () => {
    const { originalPanel } = await import('../src/pages/document.ts');
    const el = originalPanel({ title: 'T', kind: 'other', original }, base, undefined, undefined, {
      life: new AbortController().signal,
      sourceId: 's',
      docId: 'wsp:s/t',
    })!;
    el.querySelector<HTMLButtonElement>('button.original-show')!.click();
    expect(mounted[0]!.opts.startPage).toBeUndefined();
    expect(mounted[0]!.opts.openUrl).toBe('http://lib.test/v1/files/liii');
  });

  it('a map sheet is still a picture, not a PDF view', async () => {
    const { originalPanel } = await import('../src/pages/document.ts');
    const el = originalPanel(
      {
        title: 'Sheet',
        kind: 'maps',
        text: 'short',
        original: { ...original, preview_url: '/v1/files/liii/preview' },
      },
      base,
      undefined,
      undefined,
      { life: new AbortController().signal, sourceId: 's', docId: 'wsp:s/m' },
    )!;
    expect(el.querySelector('button.original-show')).toBeNull();
    expect(el.querySelector('a.original-preview img')).not.toBeNull();
  });

  it('a PDF a page links to: the same view under the link, closed with its panel', async () => {
    const { pdfLinks } = await import('../src/pages/document.ts');
    const content = document.createElement('div');
    content.innerHTML =
      '<p>Lyrics: <a href="/v1/assets/kiwix-tl/2026-05/t.com/agnes.pdf" data-pdf="agnes.pdf">Agnes</a></p>';
    document.body.append(content);
    const life = new AbortController();
    pdfLinks(content, base, {
      life: life.signal,
      sourceId: 'kiwix-tl',
      docId: 'wsp:kiwix-tl/songs',
    });
    const link = content.querySelector<HTMLAnchorElement>('a[data-pdf]')!;
    link.click();
    expect(content.querySelector('iframe')).toBeNull();
    expect(mounted).toHaveLength(1);
    const { slot, opts, close } = mounted[0]!;
    expect(content.querySelector('p + .pdf-inline')!.contains(slot)).toBe(true);
    expect(opts.url).toBe('http://lib.test/v1/assets/kiwix-tl/2026-05/t.com/agnes.pdf');
    expect(opts.title).toBe('Agnes');
    expect(opts.name).toBe('agnes.pdf');
    expect(opts.memoryKey).toBe(opts.url); // no document of its own: the file is the key
    expect(opts.life).toBe(life.signal);
    expect(opts.links).toEqual({ sourceId: 'kiwix-tl', docId: 'wsp:kiwix-tl/songs' });
    expect((opts.fallback() as HTMLIFrameElement).getAttribute('src')).toBe(opts.url);
    expect(link.getAttribute('aria-expanded')).toBe('true');
    // The download and the new window stay beside it.
    expect(content.querySelector('.pdf-inline a[download="agnes.pdf"]')).not.toBeNull();

    link.click(); // closing the panel ends the document and its worker
    expect(close).toHaveBeenCalledTimes(1);
    expect(content.querySelector('.pdf-inline')).toBeNull();
    expect(link.getAttribute('aria-expanded')).toBe('false');
    link.click(); // and it opens afresh
    expect(mounted).toHaveLength(2);
  });

  it('one PDF open at a time on a page: opening another closes the first', async () => {
    const { pdfLinks } = await import('../src/pages/document.ts');
    const content = document.createElement('div');
    content.innerHTML =
      '<p><a href="/v1/assets/s/1/a.pdf" data-pdf="a.pdf">A</a></p><p><a href="/v1/assets/s/1/b.pdf" data-pdf="b.pdf">B</a></p>';
    document.body.append(content);
    pdfLinks(content, base, {
      life: new AbortController().signal,
      sourceId: 's',
      docId: 'wsp:s/p',
    });
    const [a, b] = [...content.querySelectorAll<HTMLAnchorElement>('a[data-pdf]')];
    a!.click();
    b!.click();
    expect(mounted).toHaveLength(2);
    expect(mounted[0]!.close).toHaveBeenCalledTimes(1);
    expect(mounted[1]!.close).not.toHaveBeenCalled();
    expect(content.querySelectorAll('.pdf-inline')).toHaveLength(1);
    expect(a!.getAttribute('aria-expanded')).toBe('false');
    expect(b!.getAttribute('aria-expanded')).toBe('true');
  });
});
