import { afterEach, describe, expect, it, vi } from 'vitest';
import { originalPanel } from '../src/pages/document.ts';

const base = (path: string) => `http://lib.test${path}`;

describe('original file panel', () => {
  it('frames a PDF and offers open and download', () => {
    const el = originalPanel(
      {
        title: 'Coast Pilot 1',
        kind: 'other',
        original: {
          url: '/v1/files/wsp%3Anoaa%2Fcp1',
          name: 'CP1.pdf',
          media_type: 'application/pdf',
          inline: true,
          preview_url: null,
          archive_url: null,
          tiles_url: null,
        },
      },
      base,
    )!;
    // Not loaded with the page: Chrome's PDF viewer takes the keyboard from it (2026-10-22).
    expect(el.querySelector('iframe')).toBeNull();
    el.querySelector<HTMLButtonElement>('button.original-show')!.click();
    const frame = el.querySelector('iframe')!;
    expect(frame.getAttribute('src')).toBe('http://lib.test/v1/files/wsp%3Anoaa%2Fcp1');
    expect(el.querySelector('button.original-show')).toBeNull();
    expect(frame.getAttribute('title')).toContain('Coast Pilot 1');
    expect(el.textContent).toContain('PDF document');
    expect(el.querySelector('a[download="CP1.pdf"]')).not.toBeNull();
    expect(el.querySelector('a[target="_blank"]')).not.toBeNull();
  });

  it('opens a chapter of a long PDF at its first page', () => {
    const el = originalPanel(
      {
        title: 'Closed-loop control — Lessons In Industrial Instrumentation',
        kind: 'other',
        url_native: 'https://ibiblio.org/kuphaldt/socratic/sinst/book/liii.pdf#page=2370',
        original: {
          url: '/v1/files/liii',
          name: 'liii.pdf',
          media_type: 'application/pdf',
          inline: true,
          preview_url: null,
          archive_url: null,
          tiles_url: null,
        },
      },
      base,
    )!;
    el.querySelector<HTMLButtonElement>('button.original-show')!.click();
    expect(el.querySelector('iframe')!.getAttribute('src')).toBe(
      'http://lib.test/v1/files/liii#page=2370',
    );
    expect(el.querySelector('a[target="_blank"]')!.getAttribute('href')).toBe(
      'http://lib.test/v1/files/liii#page=2370',
    );
    expect(el.querySelector('a[download]')!.getAttribute('href')).toBe(
      'http://lib.test/v1/files/liii',
    );
  });

  it('shows a map scan through its preview', () => {
    const el = originalPanel({
      title: 'Boston South 1:24,000',
      kind: 'maps',
      original: {
        url: '/v1/files/x',
        name: 'MA_Boston_South.tif',
        media_type: 'image/tiff',
        inline: false,
        preview_url: '/v1/files/x/preview',
        archive_url: null,
        tiles_url: null,
      },
    })!;
    expect(el.querySelector('iframe')).toBeNull();
    expect(el.querySelector('img')!.getAttribute('src')).toBe('/v1/files/x/preview');
    expect(el.querySelector('a.original-preview')!.getAttribute('href')).toBe('/v1/files/x');
    expect(el.querySelector('img')!.getAttribute('alt')).toContain('Boston South');
    expect(el.textContent).toContain('TIFF image');
  });

  it('offers only a download for other files, and nothing without one', () => {
    const el = originalPanel({
      title: 'Data',
      kind: 'data',
      original: {
        url: '/v1/files/z',
        name: 'data.zip',
        media_type: 'application/zip',
        inline: false,
        preview_url: null,
        archive_url: null,
        tiles_url: null,
      },
    })!;
    expect(el.querySelector('a[target="_blank"]')).toBeNull();
    expect(el.textContent).toContain('download it to open it');
    expect(originalPanel({ title: 'x', kind: 'other', original: null })).toBeNull();
  });

  it('does not say a text file cannot be shown (it is, below)', () => {
    const el = originalPanel({
      title: 'Internet Protocol',
      kind: 'papers',
      original: {
        url: '/v1/files/r',
        name: 'RFC-791.txt',
        media_type: 'text/plain',
        inline: false,
        preview_url: null,
        archive_url: null,
        tiles_url: null,
      },
    })!;
    expect(el.textContent).not.toContain('cannot show');
    expect(el.querySelector('h2')?.textContent).toBe('Text of the file');
  });

  it('shows a map PDF as its rendered sheet, not a viewer', () => {
    const el = originalPanel({
      title: 'RI East Greenwich 1942',
      kind: 'maps',
      original: {
        url: '/v1/files/m',
        name: 'East-Greenwich.pdf',
        media_type: 'application/pdf',
        inline: true,
        preview_url: '/v1/files/m/preview',
        archive_url: null,
        tiles_url: null,
      },
    })!;
    expect(el.querySelector('iframe')).toBeNull();
    expect(el.querySelector('img')!.getAttribute('src')).toBe('/v1/files/m/preview');
  });

  it('opens a long PDF from a maps source in the viewer (a Coast Pilot is a book)', () => {
    const el = originalPanel({
      title: 'Coast Pilot 8',
      kind: 'maps',
      text: 'Chapter 1. General information. '.repeat(200),
      original: {
        url: '/v1/files/cp8',
        name: 'COAST-PILOT-8.pdf',
        media_type: 'application/pdf',
        inline: true,
        preview_url: '/v1/files/cp8/preview',
        archive_url: null,
        tiles_url: null,
      },
    })!;
    el.querySelector<HTMLButtonElement>('button.original-show')!.click();
    expect(el.querySelector('iframe')?.getAttribute('src')).toBe('/v1/files/cp8');
    expect(el.querySelector('img')).toBeNull();
  });

  it('still shows a sheet whose only text is its catalog line', () => {
    const el = originalPanel({
      title: 'HI Puako 1928',
      kind: 'maps',
      text: 'HI Puako 349899 1928 62500 geo. US Geological Survey, scale 1:62,500.',
      original: {
        url: '/v1/files/p',
        name: 'HI_Puako.pdf',
        media_type: 'application/pdf',
        inline: true,
        preview_url: '/v1/files/p/preview',
        archive_url: null,
        tiles_url: null,
      },
    })!;
    expect(el.querySelector('iframe')).toBeNull();
    expect(el.querySelector('img')!.getAttribute('src')).toBe('/v1/files/p/preview');
  });
});

describe('a map sheet with a tile pyramid', () => {
  const sheet = (tiles: string | null, text = 'HI Puako 349899 1928 62500 geo.') => ({
    title: 'HI Puako 1928',
    kind: 'maps' as const,
    text,
    original: {
      url: '/v1/files/p',
      name: 'HI_Puako.pdf',
      media_type: 'application/pdf',
      inline: true,
      preview_url: '/v1/files/p/preview',
      archive_url: null,
      tiles_url: tiles,
    },
  });
  const page = (life = new AbortController()) => ({ life: life.signal, sourceId: 'usgs-topo' });
  const settled = async (el: HTMLElement) => {
    await vi.waitFor(() =>
      expect(el.querySelector('.original-zoom-note')!.textContent).not.toBe('Opening the sheet…'),
    );
  };
  afterEach(() => vi.unstubAllGlobals());

  it('shows the preview at once and offers to zoom into it', () => {
    const el = originalPanel(sheet('/v1/files/p/tiles.json'), base, undefined, undefined, page())!;
    expect(el.querySelector('a.original-preview img')!.getAttribute('src')).toBe(
      'http://lib.test/v1/files/p/preview',
    );
    expect(el.querySelector('button.original-zoom')!.textContent).toBe('Zoom into this sheet');
    expect(el.querySelector('canvas')).toBeNull();
    // The note is a live region in the page from the start, empty.
    const note = el.querySelector('.original-zoom-note')!;
    expect(note.getAttribute('role')).toBe('status');
    expect(note.textContent).toBe('');
  });

  it('makes no offer without tiles, for a book among the maps, or without a page to end with', () => {
    expect(
      originalPanel(sheet(null), base, undefined, undefined, page())!.querySelector('button'),
    ).toBeNull();
    const book = sheet('/v1/files/p/tiles.json', 'Chapter 1. General information. '.repeat(200));
    const el = originalPanel(book, base, undefined, undefined, page())!;
    expect(el.querySelector('button.original-zoom')).toBeNull();
    expect(el.querySelector('button.original-show')).not.toBeNull();
    expect(
      originalPanel(sheet('/v1/files/p/tiles.json'), base)!.querySelector('button.original-zoom'),
    ).toBeNull();
  });

  it('says so when the file turns out to have no tiles, and keeps the preview', async () => {
    const asked: string[] = [];
    vi.stubGlobal('fetch', async (url: string) => {
      asked.push(url);
      return new Response('{"error":{"code":"no_tiles"}}', { status: 404 });
    });
    const el = originalPanel(sheet('/v1/files/p/tiles.json'), base, undefined, undefined, page())!;
    document.body.append(el);
    const open = el.querySelector<HTMLButtonElement>('button.original-zoom')!;
    open.focus();
    open.click();
    expect(el.querySelector('.original-zoom-note')!.textContent).toBe('Opening the sheet…');
    await settled(el);
    expect(asked).toEqual(['http://lib.test/v1/files/p/tiles.json']);
    expect(el.querySelector('.original-zoom-note')!.textContent).toMatch(/no closer view/);
    expect(el.querySelector('a.original-preview img')).not.toBeNull();
    // Nothing to press again: the button is gone and the keyboard is on the sentence.
    expect(el.querySelector('button.original-zoom')).toBeNull();
    expect(document.activeElement).toBe(el.querySelector('.original-zoom-offer'));
    el.remove();
  });

  it('keeps the offer when the library is only busy', async () => {
    vi.stubGlobal('fetch', async () => new Response('busy', { status: 503 }));
    const el = originalPanel(sheet('/v1/files/p/tiles.json'), base, undefined, undefined, page())!;
    const open = el.querySelector<HTMLButtonElement>('button.original-zoom')!;
    open.click();
    await settled(el);
    expect(el.querySelector('.original-zoom-note')!.textContent).toMatch(
      /busy or cannot be reached/,
    );
    expect(el.querySelector('button.original-zoom')).toBe(open);
  });

  it('tells a broken description apart from a busy library and from no tiles, and leaves a trace', async () => {
    const warned = vi.spyOn(console, 'warn').mockImplementation(() => undefined);
    // Tiles from another site's address are not a pyramid of ours.
    let answer = Response.json({
      width: 5000,
      height: 6100,
      tile_size: 512,
      levels: 5,
      dpi: 576,
      url_template: 'https://elsewhere.example/{z}/{x}/{y}.jpg',
    });
    vi.stubGlobal('fetch', async () => answer);
    let el = originalPanel(sheet('/v1/files/p/tiles.json'), base, undefined, undefined, page())!;
    el.querySelector<HTMLButtonElement>('button.original-zoom')!.click();
    await settled(el);
    const said = el.querySelector('.original-zoom-note')!.textContent;
    expect(said).toMatch(/describes this sheet in a way this view does not accept/);
    expect(el.querySelector('canvas')).toBeNull();
    expect(el.querySelector('a.original-preview img')).not.toBeNull();
    expect(warned).toHaveBeenCalledTimes(1);
    expect(String(warned.mock.calls[0]![0])).toContain('/v1/files/p/tiles.json');

    // An answer that is not JSON at all: another sentence, another line.
    answer = new Response('<html>502 Bad Gateway</html>', { status: 200 });
    el = originalPanel(sheet('/v1/files/p/tiles.json'), base, undefined, undefined, page())!;
    el.querySelector<HTMLButtonElement>('button.original-zoom')!.click();
    await settled(el);
    const other = el.querySelector('.original-zoom-note')!.textContent;
    expect(other).toMatch(/description of this sheet could not be read/);
    expect(other).not.toBe(said);
    expect(el.querySelector('a.original-preview img')).not.toBeNull();
    expect(warned).toHaveBeenCalledTimes(2);
    expect(String(warned.mock.calls[1]![0])).toContain('not JSON');
    warned.mockRestore();
  });

  it('fetches nothing for a pyramid address that is not a sheet’s tiles.json of this library', async () => {
    const warned = vi.spyOn(console, 'warn').mockImplementation(() => undefined);
    const fetched = vi.fn(async () => new Response('{}'));
    vi.stubGlobal('fetch', fetched);
    for (const hostile of [
      '/\\evil.example/tiles.json',
      '//evil.example/v1/files/p/tiles.json',
      'https://evil.example/v1/files/p/tiles.json',
      '/v1/files/p/../../admin/tiles.json',
      '/v1/sources',
    ]) {
      // With the library on the page's own origin, as it is served.
      const el = originalPanel(sheet(hostile), (path) => path, undefined, undefined, page())!;
      el.querySelector<HTMLButtonElement>('button.original-zoom')!.click();
      await settled(el);
      expect(el.querySelector('.original-zoom-note')!.textContent, hostile).toMatch(
        /in a way this view does not accept/,
      );
      expect(el.querySelector('a.original-preview img')).not.toBeNull();
    }
    expect(fetched).not.toHaveBeenCalled();
    expect(warned).toHaveBeenCalledTimes(5);
    warned.mockRestore();
  });

  it('does nothing once the page has ended', () => {
    const life = new AbortController();
    const fetched = vi.fn();
    vi.stubGlobal('fetch', fetched);
    const el = originalPanel(
      sheet('/v1/files/p/tiles.json'),
      base,
      undefined,
      undefined,
      page(life),
    )!;
    life.abort();
    el.querySelector<HTMLButtonElement>('button.original-zoom')!.click();
    expect(el.querySelector('.original-zoom-note')!.textContent).toBe('');
    expect(fetched).not.toHaveBeenCalled();
  });
});

describe('links of a text document (audit 2026-10-12 F6)', () => {
  it('lists held pages first and the rest as broken links', async () => {
    const { linksList } = await import('../src/pages/document.ts');
    const el = linksList({
      format: 'text',
      html: null,
      links: [
        { href: 'https://doi.org/10.1/x', target: null },
        { href: 'wsp:gutenberg-zim/Alice.11', target: 'wsp:gutenberg-zim/Alice.11' },
      ],
    })!;
    const anchors = [...el.querySelectorAll('a')];
    expect(anchors[0]!.dataset.wsp).toBe('wsp://gutenberg-zim/Alice.11');
    expect(anchors[1]!.className).toBe('broken-link');
    expect(el.querySelector('h2')!.textContent).toBe('Also in the library');
    expect(
      linksList({ format: 'html', html: '<p>x</p>', links: [{ href: 'a', target: null }] }),
    ).toBeNull();
    expect(linksList({ format: 'text', html: null, links: [] })).toBeNull();
  });
});

describe('View Source Data names a borrowed page (audit 2026-10-12 F16)', () => {
  it('shows where the page on screen comes from', async () => {
    const { sourceDataDialog } = await import('../src/chrome/dialogs.ts');
    const { mockFetch } = await import('./helpers.ts');
    const { WspClient } = await import('../src/api/client.ts');
    const api = new WspClient({ fetch: mockFetch() });
    const doc = await api.document('wsp:gutenberg/84');
    const el = sourceDataDialog({
      ...doc,
      rendition: {
        source_id: 'wikipedia-en-zim',
        generation_id: '2026-08',
        doc_id: 'wsp:wikipedia-en-zim/Dog',
      },
    });
    expect(el.textContent).toContain('Page shown from');
    expect(el.textContent).toContain('wsp:wikipedia-en-zim/Dog');
  });
});

describe('catalog cards (Open Library)', () => {
  it('say they are not the book and point to it', async () => {
    const { catalogNotice } = await import('../src/pages/document.ts');
    const el = catalogNotice(
      {
        title: 'Coast Pilot 1 : Atlantic Coast',
        source_id: 'open-library',
        text: 'Open Library catalog record: edition.\nWork: works/OL14903344W\n',
      },
      { domain: ['catalog'] },
    )!;
    const links = [...el.querySelectorAll('a')].map((a) => a.dataset.wsp);
    expect(links[0]).toBe('wsp://search?q=Coast+Pilot+1&kind=books');
    expect(links[1]).toBe('wsp://open-library/works/OL14903344W');
    expect(el.textContent).toContain('not the book');
    expect(
      catalogNotice({ title: 'x', source_id: 'gutenberg', text: '' }, { domain: ['books'] }),
    ).toBeNull();
  });
});

describe('text documents', () => {
  it('do not repeat the title under the heading', async () => {
    const { withoutTitleLine } = await import('../src/pages/document.ts');
    expect(
      withoutTitleLine(
        'Coast Pilot 1 : Atlantic Coast\nOpen Library catalog record',
        'Coast Pilot 1 : Atlantic Coast',
      ),
    ).toBe('Open Library catalog record');
    expect(withoutTitleLine('\n  Moby  Dick \nCall me Ishmael.', 'Moby Dick')).toBe(
      'Call me Ishmael.',
    );
    expect(withoutTitleLine('Chapter 1\nIt was', 'Moby Dick')).toBe('Chapter 1\nIt was');
  });
});

describe('an empty text document', () => {
  it('says so instead of showing a blank page', async () => {
    const { renderBody } = await import('../src/pages/document.ts');
    const { mockFetch } = await import('./helpers.ts');
    const { WspClient } = await import('../src/api/client.ts');
    const doc = await new WspClient({ fetch: mockFetch() }).document('wsp:gutenberg/84');
    const { node } = renderBody({ ...doc, format: 'text', html: null, text: '', original: null });
    expect(node.textContent).toContain('no text of its own');
    expect(node.querySelector('a')?.dataset.wsp).toContain('wsp://search?q=');
  });
});

describe('a front page with no way in (2026-10-17 field exam)', () => {
  it('points to the site’s shelves when it links to almost none of its pages', async () => {
    const { deadEndNotice } = await import('../src/pages/document.ts');
    const source = {
      id: 'aops',
      home_doc_id: 'wsp:aops/A/Main_Page',
      domain: ['education'],
      doc_count: 11529,
    };
    const doc = { doc_id: 'wsp:aops/A/Main_Page', source_id: 'aops' };
    const bare = document.createElement('div');
    bare.innerHTML = '<p>Popular Topics</p><a data-wsp="wsp://aops/A/One">one</a>';
    const note = deadEndNotice(doc, source, bare);
    expect(note?.textContent).toContain('few of the site’s 11,529 pages');
    expect(note?.querySelector('a')?.dataset.wsp).toBe('wsp://directory/education/aops');
    const linked = document.createElement('div');
    linked.innerHTML = ['A', 'B', 'C']
      .map((x) => `<a data-wsp="wsp://aops/A/${x}">${x}</a>`)
      .join('');
    expect(deadEndNotice(doc, source, linked)).toBeNull();
    expect(deadEndNotice({ ...doc, doc_id: 'wsp:aops/A/Other' }, source, bare)).toBeNull();
  });
});

describe('a PDF an archived page links to (2026-11-05 deep dive)', () => {
  const page = () => {
    const content = document.createElement('div');
    content.innerHTML =
      '<p>Lyrics: <a href="/v1/assets/kiwix-tl/2026-05/t.com/agnes.pdf" data-pdf="agnes.pdf" target="_blank">view</a></p>' +
      '<ul><li><a href="/v1/assets/kiwix-tl/2026-05/t.com/score.pdf" data-pdf="score.pdf">score</a></li></ul>' +
      '<a href="/v1/assets/kiwix-tl/2026-05/t.com/x.png" target="_blank">picture</a>';
    document.body.append(content);
    return content;
  };

  it('shows it in the original’s frame below its paragraph on a click, and closes it on another', async () => {
    const { pdfLinks } = await import('../src/pages/document.ts');
    const content = page();
    expect(pdfLinks(content, base)).toBe(2);
    expect(content.querySelector('iframe')).toBeNull(); // never loaded with the page
    const view = content.querySelector<HTMLAnchorElement>('a[data-pdf="agnes.pdf"]')!;
    const click = new MouseEvent('click', { bubbles: true, cancelable: true, button: 0 });
    view.dispatchEvent(click);
    expect(click.defaultPrevented).toBe(true);
    const frame = content.querySelector('p + .pdf-inline iframe.original-frame')!;
    expect(frame.getAttribute('src')).toBe(
      'http://lib.test/v1/assets/kiwix-tl/2026-05/t.com/agnes.pdf',
    );
    expect(frame.getAttribute('title')).toBe('view (PDF document)');
    expect(content.querySelector('.pdf-inline a[download="agnes.pdf"]')).not.toBeNull();
    expect(view.getAttribute('aria-expanded')).toBe('true');
    view.click();
    expect(content.querySelector('iframe')).toBeNull();
    expect(view.getAttribute('aria-expanded')).toBe('false');
    // In a list, the frame goes inside the item.
    content.querySelector<HTMLAnchorElement>('a[data-pdf="score.pdf"]')!.click();
    expect(content.querySelector('li > .pdf-inline iframe')).not.toBeNull();
    content.remove();
  });

  it('leaves a modified click to the browser (a new tab)', async () => {
    const { pdfLinks } = await import('../src/pages/document.ts');
    const content = page();
    pdfLinks(content, base);
    const click = new MouseEvent('click', { bubbles: true, cancelable: true, ctrlKey: true });
    content.querySelector('a[data-pdf]')!.dispatchEvent(click);
    expect(click.defaultPrevented).toBe(false);
    expect(content.querySelector('iframe')).toBeNull();
    content.remove();
  });
});
