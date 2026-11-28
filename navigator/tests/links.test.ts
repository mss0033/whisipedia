import { describe, expect, it } from 'vitest';
import {
  anchorCandidates,
  anchorName,
  copyMath,
  findAnchor,
  resolveHref,
  sanitizeDocumentHtml,
  updateTableScroll,
} from '../src/core/links.ts';
import { linkify, renderPlainText } from '../src/core/text.ts';

const ctx = {
  sourceId: 'wikipedia-en-zim',
  nativeId: 'Alan_Turing',
  links: [
    { href: 'https://www.rfc-editor.org/rfc/rfc9110', target: 'wsp:rfc/9110' },
    { href: './Bletchley_Park', target: null },
  ],
};

describe('resolveHref', () => {
  it('uses the API resolution table first', () => {
    expect(resolveHref('https://www.rfc-editor.org/rfc/rfc9110', ctx)).toEqual({
      kind: 'local',
      address: 'wsp://rfc/9110',
    });
    expect(resolveHref('./Bletchley_Park', ctx).kind).toBe('missing');
  });

  it('resolves wsp:, relative and anchor links', () => {
    expect(resolveHref('wsp:wikidata/Q7251', ctx)).toEqual({
      kind: 'local',
      address: 'wsp://wikidata/Q7251',
    });
    expect(resolveHref('./Turing_machine', ctx)).toEqual({
      kind: 'local',
      address: 'wsp://wikipedia-en-zim/Turing_machine',
    });
    expect(resolveHref('Enigma_machine#Design', ctx)).toEqual({
      kind: 'local',
      address: 'wsp://wikipedia-en-zim/Enigma_machine#Design',
    });
    expect(resolveHref('#Legacy', ctx)).toEqual({ kind: 'anchor', id: 'Legacy' });
    for (const nowhere of ['#', '', 'javascript:void(0)', 'javascript:void(0);', 'javascript:']) {
      expect(resolveHref(nowhere, ctx)).toEqual({ kind: 'none' });
    }
  });

  it('treats everything remote or scripted as not in library', () => {
    for (const href of [
      'https://example.org/',
      '//cdn.example.org/x.js',
      'javascript:alert(1)',
      'mailto:a@b.c',
      'data:text/html,hi',
    ]) {
      const r = resolveHref(href, ctx);
      expect(r.kind).toBe('missing');
      if (r.kind === 'missing') expect(r.address.startsWith('wsp://offline?url=')).toBe(true);
    }
  });
});

describe('sanitizeDocumentHtml', () => {
  const html = `
    <p style="color:red" onclick="x()" class="c">Hello <a href="./Turing_machine">TM</a>
    <a href="https://evil.example/">out</a> <a href="#Legacy">jump</a></p>
    <script>window.pwned = 1</script><style>p{}</style>
    <iframe src="https://evil.example/"></iframe>
    <font color="red"><b>kept</b></font>
    <h2 id="Legacy">Legacy</h2>
    <img src="https://evil.example/x.png" alt="Portrait" onerror="x()">
    <img src="/v1/assets/x/2026-01/a.png" alt="ok" width="10" height="abc">
    <img src="/v1/search?q=a" alt="busy">
    <table><tr><td colspan="2" style="x">cell</td></tr></table>`;
  const { fragment, stats } = sanitizeDocumentHtml(html, ctx);
  const div = document.createElement('div');
  div.append(fragment);

  it('drops scripts, styles, frames and handlers', () => {
    expect(div.querySelector('script, style, iframe')).toBeNull();
    expect(div.innerHTML).not.toMatch(/onclick|onerror|style=|class="c"/);
    expect((window as unknown as { pwned?: number }).pwned).toBeUndefined();
  });

  it('unwraps unknown tags but keeps content', () => {
    expect(div.querySelector('font')).toBeNull();
    expect(div.querySelector('b')?.textContent).toBe('kept');
  });

  it('rewrites links into the offline web', () => {
    const local = div.querySelector<HTMLAnchorElement>(
      'a[data-wsp="wsp://wikipedia-en-zim/Turing_machine"]',
    );
    expect(local?.getAttribute('href')).toBe('#wsp://wikipedia-en-zim/Turing_machine');
    const broken = div.querySelector<HTMLAnchorElement>('a.broken-link');
    expect(broken?.dataset.missing).toBe('https://evil.example/');
    const anchor = div.querySelector<HTMLAnchorElement>('a[data-anchor]');
    expect(anchor?.dataset.anchor).toBe('pg-Legacy');
    expect(div.querySelector('#pg-Legacy')).not.toBeNull();
    expect(stats.broken).toBe(1);
  });

  it('allows library assets only, after resolving the path', async () => {
    const { allowedImagePath } = await import('../src/core/links.ts');
    expect(allowedImagePath('/v1/assets/s/g/a%20b.png')).toBe('/v1/assets/s/g/a%20b.png');
    for (const bad of [
      '/v1/assets/../search?q=a',
      '/v1/assets/%2e%2e/random',
      '/v1/assets/x/%2E%2E/%2E%2E/history',
      '/v1/files/x/../../history',
      '/v1/files/x/preview',
      '//evil.example/v1/assets/a.png',
      '/v1/assets\\..\\search',
      'v1/assets/a.png',
    ]) {
      expect(allowedImagePath(bad), bad).toBeNull();
    }
  });

  it('replaces remote images and keeps same-origin API images', () => {
    expect(div.querySelector('.broken-image')?.textContent).toBe('[IMAGE: Portrait]');
    const imgs = div.querySelectorAll('img');
    expect(imgs).toHaveLength(1);
    expect(imgs[0]?.getAttribute('src')).toBe('/v1/assets/x/2026-01/a.png');
    // Another API route as an image source would run that route per viewer: replaced.
    expect([...div.querySelectorAll('.broken-image')].map((s) => s.textContent)).toContain(
      '[IMAGE: busy]',
    );
    expect(imgs[0]?.getAttribute('height')).toBeNull();
    expect(div.querySelector('td')?.getAttribute('colspan')).toBe('2');
  });
});

describe('plain text', () => {
  it('autolinks RFC references, wsp ids and marks URLs broken', () => {
    const div = document.createElement('div');
    div.append(linkify('See RFC 9111, wsp:gutenberg/84 and https://x.example/y.'));
    const links = [...div.querySelectorAll('a')];
    expect(links.map((a) => a.dataset.wsp)).toEqual([
      'wsp://rfc/9111',
      'wsp://gutenberg/84',
      'wsp://offline?url=https%3A%2F%2Fx.example%2Fy.',
    ]);
    expect(links[2]?.classList.contains('broken-link')).toBe(true);
  });

  it('reflows prose and keeps preformatted text', () => {
    expect(
      renderPlainText('CHAPTER I.\n\nIt is\na truth.\n\nAnother one.', false).querySelectorAll('p'),
    ).toHaveLength(2);
    expect(renderPlainText('  x\n  y', true).tagName).toBe('PRE');
  });

  it('gives a text of long lines and no blank line one paragraph per line', () => {
    const long = '《心跳回憶 Only Love》是科樂美數位娛樂製作的日本電視動畫。'.repeat(4);
    const ps = renderPlainText(`${long}\n故事簡介\n${long}`, false).querySelectorAll('p');
    expect(Array.from(ps).map((p) => p.textContent?.slice(0, 4))).toEqual([
      '《心跳回',
      '故事簡介',
      '《心跳回',
    ]);
    // A hard-wrapped paragraph is still one paragraph.
    expect(
      renderPlainText('It is a truth\nuniversally acknowledged.', false).querySelectorAll('p'),
    ).toHaveLength(1);
  });
});

describe('links to mirrored Wikimedia projects', () => {
  const ctx = { sourceId: 'wikipedia-top10', nativeId: 'en/October_12' };
  it('opens the library copy', () => {
    expect(resolveHref('https://en.wiktionary.org/wiki/calli', ctx)).toEqual({
      kind: 'local',
      address: 'wsp://wiktionary-en/calli',
    });
    expect(resolveHref('https://en.m.wikipedia.org/wiki/Alan%20Turing#Early_life', ctx)).toEqual({
      kind: 'local',
      address: 'wsp://wikipedia-en-zim/Alan_Turing#Early_life',
    });
    expect(resolveHref('https://de.wikipedia.org/w/index.php?title=Berlin', ctx)).toEqual({
      kind: 'local',
      address: 'wsp://wikipedia-top10/de/Berlin',
    });
    expect(resolveHref('https://mdwiki.org/wiki/Diabetes', ctx)).toEqual({
      kind: 'local',
      address: 'wsp://mdwiki/Diabetes',
    });
  });
  it('leaves what the library does not hold offline', () => {
    for (const href of [
      'https://ja.wikipedia.org/wiki/東京',
      'https://fr.wiktionary.org/wiki/chat',
      'https://en.wikipedia.org/wiki/Special:Random',
      'https://en.wikipedia.org/w/index.php?search=x',
      'https://www.britannica.com/topic/Columbus-Day',
    ]) {
      expect(resolveHref(href, ctx).kind).toBe('missing');
    }
  });
});

describe('plain-text documents', () => {
  it('link Wikimedia URLs to the library copy and others to the offline page', () => {
    const div = document.createElement('div');
    div.append(linkify('See https://en.wikipedia.org/wiki/Allah and https://x.example/y.'));
    const [wiki, other] = [...div.querySelectorAll('a')];
    expect(wiki?.dataset.wsp).toBe('wsp://wikipedia-en-zim/Allah');
    expect(wiki?.dataset.missing).toBeUndefined();
    expect(other?.dataset.wsp?.startsWith('wsp://offline')).toBe(true);
  });
});

describe('navigation blocks', () => {
  it('folds a sidebar and a navbox into one closed details each, inner ones kept as they are', () => {
    const html = `<table class="sidebar nomobile"><tbody><tr><th class="sidebar-title">Thermodynamics</th></tr>
      <tr><td><table class="sidebar-subgroup"><tbody><tr><td>Branches</td></tr></tbody></table></td></tr></tbody></table>
      <p>Lead.</p><div class="navbox"><div class="navbox"><span class="navbox-title">Voting</span></div></div>`;
    const div = document.createElement('div');
    div.append(sanitizeDocumentHtml(html, ctx).fragment);
    const boxes = div.querySelectorAll('details[data-wsp-role="navigation"]');
    expect(boxes.length).toBe(2);
    expect(boxes[0]?.hasAttribute('open')).toBe(false);
    expect(boxes[0]?.querySelector('summary')?.textContent).toBe('Thermodynamics');
    expect(boxes[0]?.querySelectorAll('table').length).toBe(2);
    expect(boxes[1]?.querySelector('summary')?.textContent).toBe('Voting');
    expect(div.querySelector('p')?.textContent).toBe('Lead.');
  });
});

describe('formulas', () => {
  it("keeps MathML formulas (allowlisted, in the MathML namespace) and drops Wikipedia's hidden copy", () => {
    const html = `<p>Let <math alttext="(X,d)" display="inline" onclick="x()"><mrow><mo stretchy="false">(</mo><mi href="https://evil.example/">X</mi><mo>,</mo><mi>d</mi><mo>)</mo></mrow></math> be complete.</p>
      <p><span class="mwe-math-element"><span class="mwe-math-mathml-inline mwe-math-mathml-a11y"><math><semantics><mi>y</mi><annotation encoding="application/x-tex">y</annotation></semantics></math></span><img src="/v1/assets/w/1/y.svg" alt="y"></span></p>
      <p><math><semantics><mi>z</mi><annotation encoding="application/x-tex">z</annotation></semantics></math></p>`;
    const div = document.createElement('div');
    div.append(sanitizeDocumentHtml(html, ctx).fragment);
    const maths = div.querySelectorAll('math');
    expect(maths.length).toBe(2);
    expect(maths[0]?.namespaceURI).toBe('http://www.w3.org/1998/Math/MathML');
    expect(maths[0]?.textContent).toBe('(X,d)');
    expect(maths[0]?.getAttribute('alttext')).toBe('(X,d)');
    expect(div.innerHTML).not.toMatch(/onclick|evil|annotation/);
    expect(maths[1]?.textContent).toBe('z');
    expect(div.querySelector('img')?.getAttribute('alt')).toBe('y');
  });
});

describe('the Gutenberg cover page (2026-10-16 field exam)', () => {
  const cover = {
    sourceId: 'gutenberg-zim',
    nativeId: "Alice's Adventures in Wonderland_cover.11",
    links: [],
  };
  const render = (html: string) => {
    const div = document.createElement('div');
    div.append(sanitizeDocumentHtml(html, cover).fragment);
    return div;
  };

  it('saves the EPUB instead of opening it as a page, and names icon-only links', () => {
    const div = render(
      `<a title="Alice's Adventures in Wonderland: EPUB" href="/v1/assets/gutenberg-zim/2025-11/Alice%27s%20Adventures%20in%20Wonderland.11.epub"> <i class="fa fa-download fa-6x"></i> </a>` +
        `<a title="Alice's Adventures in Wonderland: HTML" href="wsp://gutenberg-zim/Alice%27s%20Adventures%20in%20Wonderland.11"> <i class="fa fa-html5"></i> </a>`,
    );
    const [epub, html] = [...div.querySelectorAll('a')];
    expect(epub!.getAttribute('href')).toBe(
      '/v1/assets/gutenberg-zim/2025-11/Alice%27s%20Adventures%20in%20Wonderland.11.epub',
    );
    expect(epub!.getAttribute('download')).toBe("Alice's Adventures in Wonderland.11.epub");
    expect(epub!.dataset.wsp).toBeUndefined(); // the browser saves it; the Navigator does not route it
    expect(epub!.textContent).toBe("Alice's Adventures in Wonderland: EPUB");
    expect(html!.textContent).toBe("Alice's Adventures in Wonderland: HTML");
    expect(html!.dataset.wsp).toBe("wsp://gutenberg-zim/Alice's%20Adventures%20in%20Wonderland.11");
  });

  it('opens a linked picture to look at and saves sheet music (files the archive holds)', () => {
    const div = render(
      `<a href="/v1/assets/kiwix-x/2026-09/site.org/Graphics/sharpsBass.png">Bass clef</a>` +
        `<a href="/v1/assets/kiwix-x/2026-09/site.org/ftp/wtk2prelude1.mid">MIDI</a>`,
    );
    const [png, mid] = [...div.querySelectorAll('a')];
    expect(png!.getAttribute('target')).toBe('_blank');
    expect(png!.getAttribute('rel')).toBe('noopener');
    expect(png!.hasAttribute('download')).toBe(false);
    expect(mid!.getAttribute('download')).toBe('wtk2prelude1.mid');
    expect(mid!.hasAttribute('target')).toBe(false);
  });

  it('opens a PDF the archive holds to read, not to save (2026-11-05 deep dive)', () => {
    const div = render(
      `<a href="/v1/assets/kiwix-tl/2026-05/tomlehrersongs.com/wp-content/uploads/agnes.pdf">view</a>` +
        `<a href="/v1/assets/kiwix-tl/2026-05/tomlehrersongs.com/x/agnes.PDF">score</a>`,
    );
    const [lyrics, score] = [...div.querySelectorAll('a')];
    expect(lyrics!.hasAttribute('download')).toBe(false);
    expect(lyrics!.getAttribute('target')).toBe('_blank');
    expect(lyrics!.dataset.pdf).toBe('agnes.pdf');
    expect(score!.dataset.pdf).toBe('agnes.PDF');
    expect(lyrics!.dataset.wsp).toBeUndefined();
  });

  it('does not offer a download outside the library’s assets', () => {
    expect(resolveHref('/v1/assets/../search?q=x', cover).kind).toBe('missing');
    expect(resolveHref('/v1/files/x.epub', cover).kind).toBe('local');
  });

  it('turns the author button into a search for the author’s books', async () => {
    const { authorButtons } = await import('../src/pages/document.ts');
    const body = document.createElement('div');
    body.innerHTML = '<a class="author-btn" data-author-name="Lewis Carroll">Lewis Carroll</a>';
    expect(authorButtons(body, 'gutenberg-zim')).toBe(1);
    const a = render(body.innerHTML).querySelector('a')!;
    expect(a.dataset.wsp).toBe('wsp://search?q=Lewis+Carroll&source=gutenberg-zim');
  });
});

describe('links a reader cannot see or that lead nowhere (2026-10-16 crawl of 400 pages)', () => {
  const site = {
    sourceId: 'kiwix-nhs-uk-en-medicines',
    nativeId: 'www.nhs.uk/medicines/',
    links: [],
  };
  const render = (html: string) => {
    const div = document.createElement('div');
    div.append(sanitizeDocumentHtml(html, site).fragment);
    return div;
  };

  it('keeps the id of an unwrapped element, so "Skip to content" lands', () => {
    const div = render(
      '<a href="#maincontent">Skip to content</a><main id="maincontent"><p>Medicines A to Z</p></main>',
    );
    const a = div.querySelector('a')!;
    expect(a.dataset.anchor).toBe('pg-maincontent');
    expect(div.querySelector('#pg-maincontent')).not.toBeNull();
  });

  it('makes a link to a place that is not in the page plain text', () => {
    const div = render('<a href="#nav-a-z">A to Z</a><p>text</p>');
    const a = div.querySelector('a')!;
    expect(a.hasAttribute('href')).toBe(false);
    expect(a.textContent).toBe('A to Z');
  });

  it('names an empty link to a library page and leaves out an empty link out of the library', () => {
    const div = render(
      '<a href="https://www.facebook.com/nhs"><i class="fa fa-facebook"></i></a>' +
        '<a href="medicines/aspirin_for_pain"><svg></svg></a>' +
        '<a href="https://x.com/nhs" aria-label="NHS on X"><i></i></a>',
    );
    const links = [...div.querySelectorAll('a')].map((a) => a.textContent);
    expect(links).toEqual(['aspirin for pain', 'NHS on X']);
  });
});

describe('a page heading with its own id', () => {
  it('keeps it as a place to land when it becomes the page title', async () => {
    const { App } = await import('../src/app.ts');
    const { WspClient } = await import('../src/api/client.ts');
    const { MemoryStore, SafeStorage } = await import('../src/core/storage.ts');
    const { mockFetch, until } = await import('./helpers.ts');
    document.body.innerHTML = '<div id="app"></div>';
    const root = document.getElementById('app')!;
    const app = new App(root, {
      api: new WspClient({ fetch: mockFetch() }),
      storage: new SafeStorage(new MemoryStore()),
    });
    app.start();
    app.navigate('wsp://gutenberg-zim/Frankenstein; Or, The Modern Prometheus.84');
    await until(() => !root.classList.contains('is-loading') && !!root.querySelector('#doc-title'));
    expect(root.querySelector('main h1')?.id).toBe('doc-title');
    // TruePrepper's "Skip to content" points at <h1 id="main"> (2026-10-16 crawl)
    const skip = [...root.querySelectorAll<HTMLAnchorElement>('main a')].find(
      (a) => a.textContent === 'Skip to content',
    )!;
    expect(skip.dataset.anchor).toBe('pg-main');
    expect(root.querySelector('#pg-main')).not.toBeNull();
  });
});

describe('an image the archive holds as an empty file (2026-10-24 audit: MDWiki)', () => {
  it('becomes the placeholder at once, without asking again', async () => {
    const { replaceBrokenImages } = await import('../src/core/links.ts');
    let asked = 0;
    const realFetch = globalThis.fetch;
    globalThis.fetch = (async () => {
      asked += 1;
      return new Response(new Uint8Array(0), {
        status: 200,
        headers: { 'Content-Type': 'image/png', 'Content-Length': '0' },
      });
    }) as typeof fetch;
    try {
      const div = document.createElement('div');
      div.innerHTML = '<img src="/v1/assets/mdwiki/2025-11/x/rabies.png" alt="Rabies incidence">';
      document.body.append(div);
      replaceBrokenImages(div);
      div.querySelector('img')?.dispatchEvent(new Event('error'));
      await new Promise((r) => setTimeout(r, 50));
      expect(div.querySelector('.broken-image')?.textContent).toBe('[IMAGE: Rabies incidence]');
      expect(asked).toBe(1);
      div.remove();
    } finally {
      globalThis.fetch = realFetch;
    }
  });
});

describe('places in a page (views-documents-fragment-scroll)', () => {
  const clean = (html: string) => {
    const div = document.createElement('div');
    div.append(sanitizeDocumentHtml(html, ctx).fragment);
    return div;
  };

  it('a link inside the page finds its target however the two are written', () => {
    const div = clean(
      `<p><a href="#Caf%C3%A9">one</a> <a href="#Early life">two</a> <a href="#R%C3%A9sum%C3%A9">three</a> <a href="#gone">four</a></p>
       <h2 id="Café">Café</h2><h2 id="Early_life">Early life</h2><h2 id="R%C3%A9sum%C3%A9">Résumé</h2>`,
    );
    const [one, two, three, four] = [...div.querySelectorAll('a')];
    expect(one?.dataset.anchor).toBe('pg-Café');
    expect(one?.getAttribute('href')).toBe('#pg-Café');
    expect(two?.dataset.anchor).toBe('pg-Early_life');
    expect(three?.dataset.anchor).toBe('pg-R%C3%A9sum%C3%A9');
    // A target that is not on the page: plain text, as before.
    expect(four?.hasAttribute('href')).toBe(false);
    expect(four?.dataset.anchor).toBeUndefined();
  });

  it('keeps <a name> as a place to land (old sites, man pages, Gutenberg HTML)', () => {
    const div = clean(
      `<p><a href="#notes">Notes</a> <a href="#both">Both</a></p><p><a name="notes"></a>The notes.</p>
       <p><a name="other" id="both">x</a></p>`,
    );
    expect(div.querySelector('#pg-notes')?.localName).toBe('a');
    expect(div.querySelector<HTMLAnchorElement>('a[href="#pg-notes"]')?.dataset.anchor).toBe(
      'pg-notes',
    );
    // An id wins over a name; the name attribute itself is not kept.
    expect(div.querySelector('#pg-both')).not.toBeNull();
    expect(div.querySelector('#pg-other')).toBeNull();
    expect(div.querySelector('[name]')).toBeNull();
  });

  it('one lookup: as given, decoded, spaces as underscores, percent-encoded', () => {
    expect(anchorCandidates('Early life')).toEqual(['Early life', 'Early_life', 'Early%20life']);
    expect(anchorCandidates('Caf%C3%A9')).toContain('Café');
    expect(anchorCandidates('Café')).toContain('Caf%C3%A9');
    expect(anchorCandidates('100%')).toContain('100%'); // not an encoding: kept as written
    const div = clean(
      `<h2 id="Early_life">a</h2><h2 id="Caf%C3%A9">b</h2><h2 id='say "hi"'>c</h2><a name="top"></a>`,
    );
    expect(findAnchor(div, 'Early life')?.textContent).toBe('a');
    expect(findAnchor(div, 'Café')?.textContent).toBe('b'); // an address's fragment is decoded
    expect(findAnchor(div, 'say "hi"')?.textContent).toBe('c');
    expect(findAnchor(div, 'top')?.localName).toBe('a');
    // A page's own id may start with the sanitiser's prefix (Gutenberg: id="pg-footer").
    const pg = clean(
      '<p><a href="#pg-footer">End</a></p><div id="pg-footer">The end</div><div id="footer">x</div>',
    );
    expect(findAnchor(pg, 'pg-footer')?.textContent).toBe('The end');
    expect(findAnchor(pg, anchorName(pg.querySelector('a')!.dataset.anchor!))?.textContent).toBe(
      'The end',
    );
    expect(findAnchor(div, 'nowhere')).toBeNull();
  });
});

describe('one-ink drawings in dark palettes (views-documents-dark-math-images)', () => {
  const clean = (html: string, more: object = {}) => {
    const div = document.createElement('div');
    div.append(sanitizeDocumentHtml(html, { ...ctx, ...more }).fragment);
    return div;
  };
  const formula = (mathml: string) =>
    `<p><span class="mwe-math-element"><span class="mwe-math-mathml-inline mwe-math-mathml-a11y"><math xmlns="http://www.w3.org/1998/Math/MathML" alttext="{\\displaystyle x}">${mathml}</math></span><img src="/v1/assets/w/1/f.svg" class="mwe-math-fallback-image-inline mw-invert skin-invert" alt="{\\displaystyle x}"></span></p>`;
  const SIMPLE =
    '<semantics><mrow class="MJX-TeXAtom-ORD"><mfrac><mi>a</mi><mn>2</mn></mfrac></mrow><annotation encoding="application/x-tex">a/2</annotation></semantics>';

  it('marks a formula image as ink, and what a wiki marks for inverting, on the image or a wrapper', () => {
    const div = clean(
      `${formula(SIMPLE)}
       <figure class="skin-invert-image"><a href="./File:Graph.svg"><img src="/v1/assets/w/1/graph.svg" alt="graph"></a></figure>
       <div class="skin-invert"><p><img src="/v1/assets/w/1/diagram.png" alt="diagram"></p></div>
       <p><img src="/v1/assets/w/1/sign.svg" class="mw-invert" alt="sign"></p>
       <p><img src="/v1/assets/w/1/photo.jpg" class="mw-file-element" alt="photo"></p>`,
    );
    const role = (alt: string) =>
      div.querySelector(`img[alt="${alt}"]`)?.getAttribute('data-wsp-role');
    expect(div.querySelector('img[src$="f.svg"]')?.getAttribute('data-wsp-role')).toBe('ink');
    expect(role('graph')).toBe('ink');
    expect(role('diagram')).toBe('ink');
    expect(role('sign')).toBe('ink');
    expect(role('photo')).toBeNull(); // photographs are never inverted
    // The image is the formula on screen: the hidden MathML copy is not shown beside it.
    expect(div.querySelectorAll('math').length).toBe(0);
  });

  it('copyMath says whether the copy shows all the source did', () => {
    const math = (inner: string) => {
      const d = document.createElement('div');
      d.innerHTML = `<math>${inner}</math>`;
      return copyMath(d.querySelector('math')!);
    };
    expect(math(SIMPLE).lossless).toBe(true);
    expect(math('<mi mathvariant="normal">x</mi>').lossless).toBe(true);
    // Kept, but MathML Core draws no other variant (a double-struck R would be an italic R) and
    // no alignment of columns or rows.
    expect(math('<mi mathvariant="double-struck">R</mi>').lossless).toBe(false);
    expect(
      math('<mtable columnalign="left"><mtr><mtd><mi>x</mi></mtd></mtr></mtable>').lossless,
    ).toBe(false);
    // Dropped with its whole subtree: a term would go missing with nothing to compare against.
    const tensor = math(
      '<mrow><mi>R</mi><mmultiscripts><mi>T</mi><mi>a</mi><mi>b</mi></mmultiscripts></mrow>',
    );
    expect(tensor.lossless).toBe(false);
    expect(tensor.math?.textContent).toBe('R');
    expect(math('<mlabeledtr><mtd><mi>x</mi></mtd></mlabeledtr>').lossless).toBe(false);
    expect(math('<maction><mi>x</mi></maction>').lossless).toBe(false);
    // Kept, but not drawn by MathML Core: no brackets, no strike.
    expect(math('<mfenced><mi>x</mi></mfenced>').lossless).toBe(false);
    expect(math('<menclose notation="updiagonalstrike"><mi>x</mi></menclose>').lossless).toBe(
      false,
    );
    // Attributes that change the drawing.
    expect(math('<mi mathcolor="red">x</mi>').lossless).toBe(false);
    expect(
      math('<mtable columnspacing="1em"><mtr><mtd><mi>x</mi></mtd></mtr></mtable>').lossless,
    ).toBe(false);
    // A second presentation child of <semantics> is lost; an annotation is not.
    expect(math('<semantics><mi>x</mi><mi>y</mi></semantics>').lossless).toBe(false);
    expect(
      math(
        '<semantics><mi>x</mi><annotation-xml encoding="MathML-Content"><ci>x</ci></annotation-xml></semantics>',
      ).lossless,
    ).toBe(true);
  });

  it('shows the MathML in place of the image only when asked and only when it loses nothing', () => {
    const LOSSY =
      '<semantics><mrow><mi>R</mi><mmultiscripts><mi>T</mi><mi>a</mi></mmultiscripts></mrow></semantics>';
    // Off (the default, until the formula fixtures pass their screenshot comparison): image, as ink.
    const off = clean(formula(SIMPLE));
    expect(off.querySelectorAll('math').length).toBe(0);
    expect(off.querySelectorAll('img[data-wsp-role="ink"]').length).toBe(1);

    const on = clean(formula(SIMPLE) + formula(LOSSY), { mathSwap: true });
    const [good, lossy] = [...on.querySelectorAll('p')];
    expect(good?.querySelectorAll('math').length).toBe(1);
    expect(good?.querySelector('math')?.textContent).toBe('a2');
    expect(good?.querySelector('img')).toBeNull();
    expect(good?.innerHTML).not.toMatch(/annotation|class=/);
    // The lossy one keeps its image (as ink) and shows no half formula.
    expect(lossy?.querySelectorAll('math').length).toBe(0);
    expect(lossy?.querySelector('img')?.getAttribute('data-wsp-role')).toBe('ink');

    // A hidden copy with no image after it is never shown: nothing would say it is a formula's twin.
    const alone = clean(
      '<p><span class="mwe-math-mathml-a11y"><math><mi>q</mi></math></span></p>',
      { mathSwap: true },
    );
    expect(alone.querySelectorAll('math').length).toBe(0);
  });
});

describe('wide tables at phone width (views-documents-mobile-overflow)', () => {
  const clean = (html: string) => {
    const div = document.createElement('div');
    div.append(sanitizeDocumentHtml(html, ctx).fragment);
    return div;
  };
  const BOX = '[data-wsp-role="table-scroll"]';

  it('puts each outer table in a scroll box that is not a tab stop', () => {
    const div = clean(
      `<table><caption>Rivers</caption><tr><td>a <table><tr><td>inner</td></tr></table></td></tr></table>
       <p>Text.</p><table><tr><td>b</td></tr></table>
       <table class="navbox"><tr><th>Voting</th></tr><tr><td><table><tr><td>n</td></tr></table></td></tr></table>`,
    );
    const boxes = [...div.querySelectorAll(BOX)];
    expect(boxes.length).toBe(2);
    for (const box of boxes) {
      expect(box.localName).toBe('div');
      expect(box.children.length).toBe(1);
      expect(box.firstElementChild?.localName).toBe('table');
      // No tab stop and no unnamed region per table: dozens on an article otherwise.
      expect(box.hasAttribute('tabindex')).toBe(false);
      expect(box.hasAttribute('role')).toBe(false);
    }
    expect(div.querySelectorAll('table').length).toBe(5);
    // Not a table inside a table, nor one in a folded navigation box.
    expect(div.querySelector(`${BOX} ${BOX}`)).toBeNull();
    expect(div.querySelector(`details ${BOX}`)).toBeNull();
    expect(div.querySelector('[tabindex]')).toBeNull();
  });

  it('makes the box a named tab stop only while its table is wider than it', () => {
    const div = clean(
      '<table><caption> Longest  rivers </caption><tr><td>a</td></tr></table><table><tr><td>b</td></tr></table>',
    );
    const [named, bare] = [...div.querySelectorAll<HTMLElement>(BOX)] as [HTMLElement, HTMLElement];
    const size = (el: HTMLElement, scrollWidth: number, clientWidth: number) => {
      Object.defineProperty(el, 'scrollWidth', { value: scrollWidth, configurable: true });
      Object.defineProperty(el, 'clientWidth', { value: clientWidth, configurable: true });
    };
    size(named, 900, 390);
    size(bare, 900, 390);
    updateTableScroll(named);
    updateTableScroll(bare);
    expect(named.getAttribute('tabindex')).toBe('0');
    expect(named.getAttribute('role')).toBe('region');
    expect(named.getAttribute('aria-label')).toBe('Table: Longest rivers');
    expect(bare.getAttribute('aria-label')).toBe('Table');
    // The window got wider: it fits, and is no stop any more.
    size(named, 390, 900);
    updateTableScroll(named);
    expect(named.hasAttribute('tabindex')).toBe(false);
    expect(named.hasAttribute('role')).toBe(false);
    expect(named.hasAttribute('aria-label')).toBe(false);
  });
});

describe('file names an archived page writes', () => {
  const page = { sourceId: 'site', nativeId: 'page', links: [] };
  it('a link with a stray "%" is a download, and the page is still drawn', () => {
    // decodeURIComponent throws on "%zz": one such link stopped the whole page (2026-11-27 fuzz).
    expect(resolveHref('/v1/assets/site/1/%zz', page)).toEqual({
      kind: 'download',
      path: '/v1/assets/site/1/%zz',
      name: '%zz',
      view: false,
    });
    const { fragment } = sanitizeDocumentHtml(
      '<p>before</p><a href="/v1/assets/site/1/50%.mp3">x</a><p>after</p>',
      page,
    );
    expect(fragment.textContent).toBe('beforexafter');
    expect(fragment.querySelector('a')?.getAttribute('download')).toBe('50%.mp3');
  });
  it('a name cannot reorder itself on screen or carry control characters', () => {
    const target = resolveHref('/v1/assets/site/1/%E2%80%AEgpj.exe', page);
    expect(target).toMatchObject({ kind: 'download', name: 'gpj.exe', view: false });
    const { media } = sanitizeDocumentHtml(
      '<audio src="/v1/assets/site/1/a%E2%80%AE3pm%0A%00.exe"></audio>',
      page,
    );
    expect(media[0]?.name).toBe('a3pm.exe');
  });
});
