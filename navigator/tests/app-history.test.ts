// Browser history entries match the page stack: the same address again adds none.
import { afterEach, describe, expect, it, vi } from 'vitest';
import { WspClient } from '../src/api/client.ts';
import { App } from '../src/app.ts';
import { MemoryStore, SafeStorage } from '../src/core/storage.ts';
import { mockFetch, until } from './helpers.ts';

const apps: App[] = [];
afterEach(() => {
  for (const a of apps.splice(0)) a.dispose();
});

describe('browser history', () => {
  it('does not push an entry when the same address is visited again', async () => {
    document.body.innerHTML = '<div id="app"></div>';
    history.replaceState(null, '', '/');
    const root = document.getElementById('app')!;
    const app = new App(root, {
      api: new WspClient({ fetch: mockFetch() }),
      storage: new SafeStorage(new MemoryStore()),
    });
    apps.push(app);
    app.start();
    const settled = () => until(() => !root.classList.contains('is-loading'));
    await settled();
    const push = vi.spyOn(history, 'pushState');
    app.navigate('wsp://directory');
    await until(() => location.hash === '#wsp://directory');
    await settled();
    expect(push).toHaveBeenCalledTimes(1);
    app.navigate('wsp://directory');
    await settled();
    await new Promise((r) => setTimeout(r, 50));
    await settled();
    expect(push).toHaveBeenCalledTimes(1);
    push.mockRestore();
  });

  const FRANK = 'wsp://gutenberg-zim/Frankenstein%3B%20Or%2C%20The%20Modern%20Prometheus.84';

  function boot(fetchImpl = mockFetch()) {
    document.body.innerHTML = '<div id="app"></div>';
    history.replaceState(null, '', '/');
    const root = document.getElementById('app')!;
    const app = new App(root, {
      api: new WspClient({ fetch: fetchImpl }),
      storage: new SafeStorage(new MemoryStore()),
    });
    apps.push(app);
    app.start();
    const main = () => document.querySelector('main')!;
    const settled = (pred: () => boolean = () => true) =>
      until(() => !root.classList.contains('is-loading') && pred());
    const at = (address: string) => app.stack.list().find((e) => e.address === address)!;
    return { app, root, main, settled, at };
  }

  it('keeps the place of the page being left in its own entry (navigator-code-04)', async () => {
    const { app, main, settled, at } = boot();
    await settled(() => !!main().querySelector('.page-home'));
    app.navigate('wsp://directory');
    await settled(() => app.stack.current?.address === 'wsp://directory');
    main().scrollTop = 300;
    app.navigate('wsp://about');
    await settled(() => app.stack.current?.address === 'wsp://about');
    main().scrollTop = 50;

    history.back();
    await until(() => app.stack.current?.address === 'wsp://directory');
    await settled(() => main().scrollTop === 300);
    // Before: the 50 of the page being left was written into the entry being opened.
    expect(at('wsp://directory').scrollY).toBe(300);
    expect(at('wsp://about').scrollY).toBe(50);

    history.forward();
    await until(() => app.stack.current?.address === 'wsp://about');
    await settled(() => main().scrollTop === 50);
  });

  it('Back pressed twice saves the page on screen once, into its own entry', async () => {
    // The first Back's page is slow: the second Back comes while "about" is still on screen.
    const inner = mockFetch();
    let gate: Promise<void> | null = null;
    const { app, main, settled, at } = boot(async (input, init) => {
      if (gate && input.includes('/v1/directory')) await gate;
      return inner(input, init);
    });
    await settled(() => !!main().querySelector('.page-home'));
    main().scrollTop = 10;
    app.navigate('wsp://directory');
    await settled(() => app.stack.current?.address === 'wsp://directory');
    main().scrollTop = 20;
    app.navigate('wsp://about');
    await settled(() => app.stack.current?.address === 'wsp://about');
    main().scrollTop = 30;

    let open: () => void = () => undefined;
    gate = new Promise<void>((r) => {
      open = r;
    });
    history.back();
    await until(() => app.stack.position === 1);
    expect(main().querySelector('h1')?.textContent).toMatch(/About/); // still the page on screen
    main().scrollTop = 35; // it is still being read
    history.back();
    await until(() => app.stack.position === 0);
    open();
    await settled(() => !!main().querySelector('.page-home'));
    expect(at('wsp://about').scrollY).toBe(35);
    expect(at('wsp://directory').scrollY).toBe(20); // never shown in between: not overwritten
    expect(main().scrollTop).toBe(10);
  });

  it('opens an address with a #section at the section, and Back returns to where the reader was', async () => {
    const into = vi.fn();
    (Element.prototype as { scrollIntoView?: unknown }).scrollIntoView = into;
    try {
      const { app, main, settled } = boot();
      await settled(() => !!main().querySelector('.page-home'));
      app.navigate(`${FRANK}#chap01`);
      await settled(() => !!main().querySelector('.page-document'));
      // The page's own id, under the sanitiser's prefix: "doc-chap01" never existed.
      const target = main().querySelector('#pg-chap01')!;
      expect(target.textContent).toBe('Chapter 1');
      expect(into).toHaveBeenCalledTimes(1);
      expect(into.mock.instances[0]).toBe(target);
      expect(document.activeElement).toBe(target); // the next Tab starts from the section

      main().scrollTop = 120; // the reader reads on
      app.navigate('wsp://about');
      await settled(() => app.stack.current?.address === 'wsp://about');
      history.back();
      await until(() => app.stack.current?.address === `${FRANK}#chap01`);
      await settled(() => !!main().querySelector('.page-document'));
      // The saved place wins over the section on a history traversal.
      expect(main().scrollTop).toBe(120);
      expect(into).toHaveBeenCalledTimes(1);
    } finally {
      delete (Element.prototype as { scrollIntoView?: unknown }).scrollIntoView;
    }
  });

  it('opens a section redirect at its section, also when the id is percent-encoded in the page', async () => {
    const into = vi.fn();
    (Element.prototype as { scrollIntoView?: unknown }).scrollIntoView = into;
    const inner = mockFetch();
    try {
      // The library answers a redirect-to-section with the page and the section's name.
      const { app, main, settled } = boot(async (input, init) => {
        const res = await inner(input, init);
        if (!input.includes('/v1/documents/')) return res;
        const doc = (await res.json()) as { section: string | null; html: string | null };
        doc.section = 'Early life';
        doc.html = `<p>Lead.</p><h2 id="Early_life">Early life</h2><p>Born.</p><h2 id="Caf%C3%A9">Café</h2>`;
        return new Response(JSON.stringify(doc), {
          status: res.status,
          headers: { 'Content-Type': 'application/json' },
        });
      });
      await settled(() => !!main().querySelector('.page-home'));
      app.navigate('wsp://wikipedia-en-zim/Alan_Turing');
      await settled(() => !!main().querySelector('.page-document'));
      expect(into.mock.instances[0]).toBe(main().querySelector('#pg-Early_life'));

      app.navigate('wsp://wikipedia-en-zim/Alan_Turing#Caf%C3%A9'); // the address decodes it: "Café"
      await settled(() => app.stack.current?.address.endsWith('#Caf%C3%A9') === true);
      expect(into.mock.instances[1]).toBe(main().querySelector('[id="pg-Caf%C3%A9"]'));
    } finally {
      delete (Element.prototype as { scrollIntoView?: unknown }).scrollIntoView;
    }
  });

  // Its own article: the pages of documents are kept (a cache of the module), across tests too.
  const ARTICLE = 'wsp://wikipedia-en-zim/Turing_machine';
  const PLACES = `<h1>Places</h1><p><a href="#Work">Work</a> <a href="#Legacy">Legacy</a>
    <a href="#Caf%C3%A9">Café</a> <a href="#50%">Half</a> <a href="#Q%2BA%20%231%3F">Questions</a></p>
    <h2 id="Work">Work</h2><h2 id="Legacy">Legacy</h2><h2 id="Caf%C3%A9">Café</h2>
    <h2 id="50%">Half</h2><h2 id="Q+A #1?">Questions</h2>`;

  /** The mock library with PLACES as the article. */
  function bootPlaces(wait: (input: string) => Promise<void> | null = () => null) {
    const inner = mockFetch();
    const b = boot(async (input, init) => {
      await wait(input);
      const res = await inner(input, init);
      if (!input.includes('/v1/documents/') || !input.includes('Turing_machine')) return res;
      if (/\/history(\?|$)/.test(input)) return res;
      const doc = (await res.json()) as { section: string | null; html: string | null };
      doc.section = null;
      doc.html = PLACES;
      return new Response(JSON.stringify(doc), {
        status: res.status,
        headers: { 'Content-Type': 'application/json' },
      });
    });
    const link = (name: string) =>
      [...b.main().querySelectorAll<HTMLAnchorElement>('a[data-anchor]')].find(
        (a) => a.textContent === name,
      )!;
    return { ...b, link };
  }

  it('a link to a place in the page is one entry: Back returns to the place left, on the same page', async () => {
    const { app, main, settled, link } = bootPlaces();
    await settled(() => !!main().querySelector('.page-home'));
    app.navigate(ARTICLE);
    await settled(() => !!main().querySelector('.page-document'));
    const page = main().firstElementChild;
    const push = vi.spyOn(history, 'pushState');
    main().scrollTop = 70;

    link('Legacy').click();
    expect(push).toHaveBeenCalledTimes(1);
    expect(location.hash).toBe(`#${ARTICLE}#Legacy`);
    expect(app.stack.list().map((e) => e.address)).toEqual([
      'wsp://home',
      ARTICLE,
      `${ARTICLE}#Legacy`,
    ]);
    expect(document.activeElement).toBe(main().querySelector('#pg-Legacy'));
    expect(document.querySelector<HTMLInputElement>('.location-row input')?.value).toBe(
      `${ARTICLE}#Legacy`,
    );
    // The same place again, and again: no entry more.
    link('Legacy').click();
    link('Legacy').click();
    expect(push).toHaveBeenCalledTimes(1);
    expect(app.stack.list()).toHaveLength(3);
    main().scrollTop = 900; // where the section is, say

    history.back();
    await until(() => app.stack.position === 1);
    expect(location.hash).toBe(`#${ARTICLE}`);
    expect(main().scrollTop).toBe(70);
    expect(main().firstElementChild).toBe(page); // the page itself, never built again
    expect(document.activeElement).toBe(link('Legacy')); // back at the link followed
    expect(app.stack.canForward).toBe(true);

    history.forward();
    await until(() => app.stack.position === 2);
    expect(main().scrollTop).toBe(900);
    expect(document.activeElement).toBe(main().querySelector('#pg-Legacy'));
    expect(main().firstElementChild).toBe(page);

    // One Back more leaves the page for the one before it.
    history.go(-2);
    await until(() => app.stack.position === 0);
    await settled(() => !!main().querySelector('.page-home'));
    push.mockRestore();
  });

  it('a place with an odd id keeps its address through Back and Forward', async () => {
    const { app, main, settled, link } = bootPlaces();
    await settled(() => !!main().querySelector('.page-home'));
    app.navigate(ARTICLE);
    await settled(() => !!main().querySelector('.page-document'));
    const page = main().firstElementChild;
    const ids = { Café: 'pg-Caf%C3%A9', Half: 'pg-50%', Questions: 'pg-Q+A #1?' };
    for (const name of Object.keys(ids)) link(name).click();
    expect(app.stack.list()).toHaveLength(5);
    expect(
      app.stack
        .list()
        .slice(1)
        .map((e) => e.address.slice(ARTICLE.length)),
    ).toEqual(['', '#Caf%25C3%25A9', '#50%25', '#Q%2BA%20%231%3F']);
    for (const pos of [3, 2, 1, 2, 3, 4]) {
      history.go(pos - app.stack.position);
      await until(() => app.stack.position === pos);
      expect(main().firstElementChild).toBe(page);
    }
    expect(document.activeElement?.id).toBe(ids.Questions);

    // Each address opens at its place when it is loaded anew.
    for (const [i, id] of Object.values(ids).entries()) {
      const address = app.stack.list()[2 + i]!.address;
      app.navigate('wsp://about');
      await settled(() => app.stack.current?.address === 'wsp://about');
      app.navigate(address);
      await settled(() => !!main().querySelector('.page-document'));
      expect(document.activeElement?.id).toBe(id);
    }
  });

  it('after Reload, and after a visit elsewhere, the entries are places of the page on screen again', async () => {
    const { app, main, settled, link } = bootPlaces();
    await settled(() => !!main().querySelector('.page-home'));
    app.navigate(ARTICLE);
    await settled(() => !!main().querySelector('.page-document'));
    main().scrollTop = 40;
    link('Work').click();
    const old = main().firstElementChild;
    app.reload();
    await settled(() => main().firstElementChild !== old);
    expect(app.stack.current?.address).toBe(`${ARTICLE}#Work`);
    const reloaded = main().firstElementChild;

    history.back();
    await until(() => app.stack.position === 1);
    expect(main().scrollTop).toBe(40);
    expect(main().firstElementChild).toBe(reloaded);
    history.forward();
    await until(() => app.stack.position === 2);
    main().scrollTop = 55;

    // Elsewhere and back: the page is built once more, for the entry returned to, and no more.
    app.navigate('wsp://about');
    await settled(() => app.stack.current?.address === 'wsp://about');
    history.back();
    await until(() => app.stack.position === 2);
    await settled(() => !!main().querySelector('.page-document'));
    expect(main().scrollTop).toBe(55);
    const again = main().firstElementChild;
    expect(again).not.toBe(reloaded);
    for (const [pos, y] of [
      [1, 40],
      [2, 55],
      [1, 40],
    ] as const) {
      history.go(pos - app.stack.position);
      await until(() => app.stack.position === pos);
      expect(main().scrollTop).toBe(y);
      expect(main().firstElementChild).toBe(again);
    }
    // The page before the article is another page: loaded.
    history.back();
    await until(() => app.stack.position === 0);
    await settled(() => !!main().querySelector('.page-home'));
  });

  it('a place the reader is at under another spelling, or folded since, or with its link folded', async () => {
    const { app, main, settled, link } = bootPlaces();
    await settled(() => !!main().querySelector('.page-home'));
    app.navigate(`${ARTICLE}#50%2525`); // "50%25" in the address: the id "50%" as a link may write it
    await settled(() => document.activeElement?.id === 'pg-50%');
    link('Half').click();
    expect(app.stack.list()).toHaveLength(2); // already there: no entry for the same place

    const box = document.createElement('details');
    link('Work').before(box);
    box.append(link('Work'));
    box.open = true;
    link('Work').click();
    expect(app.stack.list()).toHaveLength(3);
    box.open = false; // the reader folds the box the link is in
    history.back();
    await until(() => app.stack.position === 1);
    // jsdom focuses a link in a folded box all the same; a browser does not, and the section is next.
    expect([link('Work'), main().querySelector('[id="pg-50%"]')]).toContain(document.activeElement);
  });

  it('the Time Machine’s own address is another rendering: Forward to it opens the box', async () => {
    const { app, main, settled } = bootPlaces();
    await settled(() => !!main().querySelector('.page-home'));
    app.navigate(ARTICLE);
    await settled(() => !!main().querySelector('.page-document'));
    app.navigate(`${ARTICLE}#time-machine`);
    await settled(
      () => main().querySelector<HTMLDetailsElement>('#doc-time-machine')?.open === true,
    );
    history.back();
    await until(() => app.stack.position === 1);
    const before = main().firstElementChild;
    app.reload(); // the page without the box open
    await settled(() => main().firstElementChild !== before);
    expect(main().querySelector<HTMLDetailsElement>('#doc-time-machine')?.open).toBe(false);
    history.forward();
    await until(() => app.stack.position === 2);
    await settled(
      () => main().querySelector<HTMLDetailsElement>('#doc-time-machine')?.open === true,
    );
  });

  it('while another page is on its way, a link in the page only moves: the history is not touched', async () => {
    let gate: Promise<void> | null = null;
    const { app, main, settled } = bootPlaces((input) =>
      input.includes('/v1/directory') ? gate : null,
    );
    await settled(() => !!main().querySelector('.page-home'));
    app.navigate(ARTICLE);
    await settled(() => !!main().querySelector('.page-document'));
    let open: () => void = () => undefined;
    gate = new Promise<void>((r) => {
      open = r;
    });
    app.navigate('wsp://directory');
    const push = vi.spyOn(history, 'pushState');
    main().querySelector<HTMLAnchorElement>('a[data-anchor="pg-Work"]')!.click();
    expect(push).not.toHaveBeenCalled();
    expect(document.activeElement).toBe(main().querySelector('#pg-Work'));
    expect(app.stack.list()).toHaveLength(2);
    open();
    await settled(() => app.stack.current?.address === 'wsp://directory');
    expect(app.stack.list().map((e) => e.address)).toEqual([
      'wsp://home',
      ARTICLE,
      'wsp://directory',
    ]);
    push.mockRestore();

    // A page given up for a place of the page on screen: Back during a load.
    app.navigate(ARTICLE);
    await settled(() => !!main().querySelector('.page-document'));
    main().querySelector<HTMLAnchorElement>('a[data-anchor="pg-Work"]')!.click();
    const page = main().firstElementChild;
    gate = new Promise<void>((r) => {
      open = r;
    });
    app.navigate('wsp://directory');
    history.back();
    await until(() => app.stack.current?.address === ARTICLE);
    open();
    await new Promise((r) => setTimeout(r, 30));
    await settled();
    expect(main().firstElementChild).toBe(page); // the page on its way never arrived
    expect(app.stack.current?.address).toBe(ARTICLE);
    expect(app.stack.canForward).toBe(true);
  });

  it('after a reload, an old entry’s position is trusted only when it names the address shown', async () => {
    const { app, main, settled } = boot();
    await settled(() => !!main().querySelector('.page-home'));
    // The browser's entry says "position 0", from the stack of before the reload; position 0 of
    // the new stack is the Start Page.
    history.pushState({ pos: 0 }, '', '#wsp://directory');
    window.dispatchEvent(new PopStateEvent('popstate', { state: { pos: 0 } }));
    await settled(() => app.stack.current?.address === 'wsp://directory');
    expect(main().querySelector('.page-home')).toBeNull();
  });

  it('a non-ASCII address is the same address in the stack and in the hash: Forward is kept', async () => {
    const { app, main, settled } = boot();
    await settled(() => !!main().querySelector('.page-home'));
    const cafe = 'wsp://search?q=café crème'; // stored as given; the browser percent-encodes the hash
    app.navigate(cafe);
    await settled(() => app.stack.current?.address === cafe);
    app.navigate('wsp://about');
    await settled(() => app.stack.current?.address === 'wsp://about');
    history.back();
    await until(() => app.stack.current?.address === cafe);
    await settled();
    expect(app.stack.canForward).toBe(true);
    expect(app.stack.list()).toHaveLength(3);
  });
});
