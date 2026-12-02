/**
 * The Navigator application: window chrome, navigation controller, keyboard
 * shortcuts. Pages render into <main>; everything else lives here.
 */
import { ApiRequestError, ApiUnreachableError, WspClient } from './api/client.ts';
import type { DocumentResponse, SourceInfo } from './api/types.ts';
import { showDialog, sourceDataDialog } from './chrome/dialogs.ts';
import { type IconName, icon, throbberSvg } from './chrome/icons.ts';
import { MenuBar, type MenuDef, type MenuItem } from './chrome/menus.ts';
import { attachSuggest } from './chrome/suggest.ts';
import {
  HOME_ADDRESS,
  hashToAddress,
  interpretInput,
  isBuiltinHost,
  makeAddress,
  normalizeAddress,
  parseAddress,
  searchAddress,
  setReadableHosts,
} from './core/address.ts';
import { h } from './core/dom.ts';
import { GlobalHistory, Hotlist, SessionStack, type StackEntry } from './core/history.ts';
import { anchorName, findAnchor, revealAnchor } from './core/links.ts';
import { PLACES } from './core/places.ts';
import { type Route, resolveRoute } from './core/router.ts';
import { SafeStorage } from './core/storage.ts';
import { THEMES, ThemeManager } from './core/theme.ts';
import * as atlasPage from './pages/atlas.ts';
import * as definePage from './pages/define.ts';
import * as directoryPage from './pages/directory.ts';
import * as documentPage from './pages/document.ts';
import * as homePage from './pages/home.ts';
import {
  renderAbout,
  renderHelp,
  renderInvalid,
  renderOffline,
  renderRandom,
  VERSION,
} from './pages/info.ts';
import { renderHistory, renderHotlist } from './pages/local.ts';
import * as practicePage from './pages/practice.ts';
import * as screeningPage from './pages/screening.ts';
import * as searchPage from './pages/search.ts';
import * as sitePage from './pages/site.ts';
import * as systemPage from './pages/system.ts';
import type {
  AppServices,
  NavOptions,
  PageContext,
  PageRenderer,
  PageResult,
} from './pages/types.ts';
import * as weatherPage from './pages/weather.ts';
import * as whatsnewPage from './pages/whatsnew.ts';
import { errorPage, wspLink } from './ui/components.ts';

const SOURCES_WAIT_MS = 3000;

const RENDERERS: Record<Route['page'], PageRenderer> = {
  home: homePage.render,
  practice: practicePage.render,
  screening: screeningPage.render,
  define: definePage.render,
  atlas: atlasPage.render,
  weather: weatherPage.render,
  directory: directoryPage.render,
  search: searchPage.render,
  whatsnew: whatsnewPage.render,
  system: systemPage.render,
  history: renderHistory,
  hotlist: renderHotlist,
  about: renderAbout,
  help: renderHelp,
  random: renderRandom,
  offline: renderOffline,
  site: sitePage.render,
  document: documentPage.render,
  invalid: renderInvalid,
};

const MAX_REDIRECTS = 5;
const APP_NAME = 'Whisipedia Navigator';

type Mode = 'push' | 'replace' | 'none';

export interface AppOptions {
  api?: WspClient;
  storage?: SafeStorage;
  /** Delay before a transiently failed page (503 while warming up) loads again by itself. */
  transientRetryMs?: number;
}

const TRANSIENT_RETRIES = 15;
const TRANSIENT_RETRY_MS = 8000;
const TRANSIENT_CODES: ReadonlySet<string> = new Set([
  'zim_unavailable',
  'warming_up',
  'busy',
  'timeout',
  'unavailable',
]);

function isTransient(err: ApiRequestError): boolean {
  return err.status === 503 && TRANSIENT_CODES.has(err.code);
}

/** An address without its `#place`: the page it is a place of. */
function pageOf(address: string): string {
  const a = normalizeAddress(address) ?? address;
  const hashAt = a.indexOf('#');
  return hashAt === -1 ? a : a.slice(0, hashAt);
}

export class App implements AppServices {
  readonly api: WspClient;
  readonly storage: SafeStorage;
  readonly history: GlobalHistory;
  readonly hotlist: Hotlist;
  readonly theme: ThemeManager;
  readonly stack = new SessionStack(1000);

  private readonly root: HTMLElement;
  private main!: HTMLElement;
  private titleText!: HTMLElement;
  private locInput!: HTMLInputElement;
  private locLabel!: HTMLLabelElement;
  private statusText!: HTMLElement;
  private progress!: HTMLProgressElement;
  private live!: HTMLElement;
  private throbber!: HTMLButtonElement;
  private menu!: MenuBar;
  private buttons = new Map<string, HTMLButtonElement>();

  /** Ends the listeners outside the root (`dispose`). */
  private readonly disposed = new AbortController();
  /** The load in progress: aborted when it is superseded or stopped. */
  private controller: AbortController | null = null;
  /** The life of the page on screen: aborted when the page after it is shown. */
  private shownLife: AbortController | null = null;
  /** The stack entry of the page on screen, set when a page is shown: where its scroll is saved. */
  private shown: StackEntry | undefined;
  private seq = 0;
  /** Pages shown so far: each rendering has its number (`StackEntry.view`). */
  private views = 0;
  /** Automatic retries of a page whose last load failed transiently (503 while warming up). */
  private readonly transientTries = new Map<string, number>();
  private readonly transientRetryMs: number;
  private loading = false;
  private defaultStatus = 'Document: Done.';
  private statusTimer: ReturnType<typeof setTimeout> | undefined;
  private sourcesPromise: Promise<SourceInfo[]> | null = null;
  private currentDoc: DocumentResponse | null = null;
  private pendingDoc: DocumentResponse | null = null;
  private currentTitle = APP_NAME;

  constructor(root: HTMLElement, opts: AppOptions = {}) {
    this.root = root;
    this.api = opts.api ?? new WspClient();
    const storage = opts.storage ?? new SafeStorage();
    this.storage = storage;
    this.history = new GlobalHistory(storage);
    this.hotlist = new Hotlist(storage);
    this.theme = new ThemeManager(storage, document.documentElement);
    this.transientRetryMs = opts.transientRetryMs ?? TRANSIENT_RETRY_MS;
    this.build();
  }

  /* ------------------------------ services ------------------------------ */

  sources(): Promise<SourceInfo[]> {
    if (!this.sourcesPromise) {
      this.sourcesPromise = this.api.sources().then(
        (list) => {
          setReadableHosts(list.filter((x) => x.readable).map((x) => x.id));
          return list;
        },
        () => {
          this.sourcesPromise = null;
          return [];
        },
      );
    }
    // Pages use the list for site names and the webring only: a slow library (busy NAS) must not
    // hold a page back, so after a short wait they render without it (E2E-2). The request carries
    // on, and later pages get the list once it arrives.
    let timer: ReturnType<typeof setTimeout> | undefined;
    const late = new Promise<SourceInfo[]>((resolve) => {
      timer = setTimeout(() => resolve([]), SOURCES_WAIT_MS);
    });
    return Promise.race([this.sourcesPromise, late]).finally(() => clearTimeout(timer));
  }

  status(text: string): void {
    this.statusText.textContent = text;
    this.live.textContent = text;
    if (this.statusTimer !== undefined) clearTimeout(this.statusTimer);
    this.statusTimer = setTimeout(() => {
      if (!this.loading) this.statusText.textContent = this.defaultStatus;
    }, 4000);
  }

  openSourceData(doc: DocumentResponse): void {
    showDialog(sourceDataDialog(doc));
  }

  setCurrentDocument(doc: DocumentResponse | null): void {
    this.pendingDoc = doc;
  }

  lastDocId(): string | null {
    return this.currentDoc?.doc_id ?? null;
  }

  navigate(address: string, opts: NavOptions = {}): void {
    void this.load(address, 'push', opts);
  }

  replaceAddress(address: string): void {
    // Only for the page whose entry the stack is at: after Back is pressed and stopped, the stack
    // is at the entry asked for while the map on screen is still alive, and its moves would write
    // its address over that entry.
    if (this.shown !== this.stack.current) return;
    const title = this.currentTitle;
    this.stack.replace(address, title);
    history.replaceState({ pos: this.stack.position }, '', `#${address}`);
    this.setLocation(address);
  }

  /* ------------------------------ lifecycle ----------------------------- */

  start(): void {
    const initial = hashToAddress(location.hash) ?? HOME_ADDRESS;
    const signal = this.disposed.signal;
    window.addEventListener('popstate', (ev) => this.onPopState(ev), { signal });
    document.addEventListener('keydown', (ev) => this.onKey(ev), { signal });
    void this.load(initial, 'replace', {}, { focus: false });
  }

  /**
   * Take the application down: its listeners on the window and the document, the load in progress
   * and the page on screen. For a host that replaces it (the tests start many in one window, and a
   * stale one answered the next one's Back).
   */
  dispose(): void {
    this.disposed.abort();
    this.seq += 1;
    this.controller?.abort();
    this.shownLife?.abort();
  }

  back(): void {
    if (this.stack.canBack) history.back();
  }

  forward(): void {
    if (this.stack.canForward) history.forward();
  }

  reload(): void {
    const cur = this.stack.current;
    if (cur) void this.load(cur.address, 'none', { reload: true });
  }

  stop(): void {
    if (!this.loading) return;
    this.controller?.abort();
    this.seq += 1;
    this.endLoading('Transfer interrupted!');
  }

  home(): void {
    this.navigate(HOME_ADDRESS);
  }

  bookmarkCurrent(): void {
    const cur = this.stack.current;
    if (!cur) return;
    const added = this.hotlist.add(cur.address, this.currentTitle);
    this.status(
      added
        ? `Added “${this.currentTitle}” to the Hotlist.`
        : `“${this.currentTitle}” is already in the Hotlist.`,
    );
  }

  viewSourceData(): void {
    if (this.currentDoc) this.openSourceData(this.currentDoc);
    else this.status('View Source Data is available on document pages.');
  }

  focusLocation(): void {
    this.locInput.focus();
    this.locInput.select();
  }

  private onPopState(ev: PopStateEvent): void {
    // The page on screen is left: its place is kept in its own entry, before the stack moves (and
    // however many times Back is pressed before the next page shows).
    this.saveScroll();
    const pos = (ev.state as { pos?: number } | null)?.pos;
    const addr = hashToAddress(location.hash);
    // A position is trusted only when that entry is the address the browser shows: after a reload
    // the stack starts again, and an old entry's position may name another page.
    const there = typeof pos === 'number' ? this.stack.list()[pos] : undefined;
    if (there && typeof pos === 'number' && normalizeAddress(there.address) === addr) {
      // Another place of the page on screen (a section followed from its contents): a move in the
      // page, which is not loaded or built again.
      if (
        there.view !== undefined &&
        there.view === this.shown?.view &&
        pageOf(there.address) === pageOf(this.shown.address) // a map's entry moves with the map
      ) {
        this.returnToPlace(pos, there);
        return;
      }
      this.stack.go(pos);
      void this.load(there.address, 'none', {}, { scrollY: there.scrollY });
      return;
    }
    if (addr) void this.load(addr, 'push', {}, { pushState: false });
  }

  /**
   * Follow a link to a place in the page on screen (an entry of its contents box, a footnote): the
   * place gets its own address and one history entry, so Back returns to where the reader was and
   * the address can be kept. The page stays as it is: nothing is loaded, nothing is built again.
   */
  private goToPlace(el: HTMLElement, link: HTMLElement): void {
    const from = this.shown;
    // Only from the page whose entry the stack is at, and not while another page is on its way
    // (after Back is pressed and stopped, the page on screen is not the entry the browser is at):
    // then the move is a scroll and no more.
    const name = anchorName(el.id);
    // Only a place its own address finds again (the same lookup as a page opened at a `#section`).
    if (
      from &&
      from === this.stack.current &&
      !this.loading &&
      findAnchor(this.main, name) === el
    ) {
      const address = `${pageOf(from.address)}#${encodeURIComponent(name)}`;
      // The place the reader is already at (the same entry clicked again, however the address in
      // the entry spells it) is no new entry.
      const here = parseAddress(from.address)?.fragment;
      const same =
        normalizeAddress(address) === normalizeAddress(from.address) ||
        (!!here && findAnchor(this.main, here) === el);
      if (!same) {
        this.saveScroll();
        from.link = new WeakRef(link);
        const entry = this.stack.push(address, from.title);
        if (from.view !== undefined) entry.view = from.view;
        history.pushState({ pos: this.stack.position }, '', `#${address}`);
        this.shown = entry;
        this.setLocation(address);
        this.updateButtons();
      }
    }
    this.showPlace(el);
  }

  /** Bring a place of the page on screen into view, with focus on it: the next Tab and a screen
   * reader go on from there. A place inside a folded section opens the section. */
  private showPlace(el: HTMLElement): void {
    revealAnchor(el);
    el.scrollIntoView?.();
    if (!el.hasAttribute('tabindex')) el.setAttribute('tabindex', '-1');
    el.focus({ preventScroll: true });
  }

  /** Back or Forward to another entry of the page on screen: its saved place, and focus on the link
   * the reader followed from it (else on the section the entry names, else on the page). */
  private returnToPlace(pos: number, there: StackEntry): void {
    if (this.loading) {
      // A page on its way is given up, as for any Back: the reader asked for this place.
      this.controller?.abort();
      this.seq += 1;
      this.endLoading('Document: Done.');
    }
    this.stack.go(pos);
    this.shown = there;
    this.setLocation(there.address);
    this.updateButtons();
    const link = there.link?.deref();
    const fragment = parseAddress(there.address)?.fragment;
    const section = fragment ? findAnchor(this.main, fragment) : null;
    if (section) revealAnchor(section); // folded again since: the entry's place is shown
    this.main.scrollTop = there.scrollY;
    // The first of these that takes focus: a link in a box folded since takes none.
    for (const target of [link && this.main.contains(link) ? link : null, section, this.main]) {
      if (!target) continue;
      if (target !== this.main && !target.hasAttribute('tabindex') && !target.matches('a[href]'))
        target.setAttribute('tabindex', '-1');
      target.focus({ preventScroll: true });
      if (document.activeElement === target) break;
    }
  }

  /* ------------------------------ navigation ---------------------------- */

  private async load(
    address: string,
    mode: Mode,
    opts: NavOptions,
    extra: { scrollY?: number; focus?: boolean; redirects?: number; pushState?: boolean } = {},
  ): Promise<void> {
    this.saveScroll();
    this.controller?.abort();
    const ac = new AbortController();
    this.controller = ac;
    // The page's own life: handed to the page on screen when this load is shown, ended here when it
    // is not (superseded, stopped, redirected, failed), so nothing an abandoned page started lives on.
    const life = new AbortController();
    let shown = false;
    const seq = ++this.seq;
    const started = performance.now();
    const parsed = parseAddress(address);
    this.beginLoading(parsed?.host ?? 'unknown');
    this.pendingDoc = null;

    const route = resolveRoute(address);
    const ctx: PageContext = {
      route,
      address,
      app: this,
      signal: ac.signal,
      life: life.signal,
      opts,
    };
    try {
      let result: PageResult;
      const waiting = setTimeout(() => {
        if (seq === this.seq) this.setProgress('Host contacted. Waiting for reply…', 40);
      }, 120);
      try {
        result = await RENDERERS[route.page](ctx);
      } catch (err) {
        if (ac.signal.aborted || seq !== this.seq) return;
        life.abort(); // whatever the failed page had started; the error page starts nothing
        result = this.failurePage(err, address, seq);
      } finally {
        clearTimeout(waiting);
      }
      if (seq !== this.seq) return;

      if ('redirect' in result) {
        const n = (extra.redirects ?? 0) + 1;
        if (n <= MAX_REDIRECTS) {
          // The page redirected to is a new visit: a place kept for the address that redirects is
          // not a place on it, and its own `#section` applies.
          const { scrollY: _left, ...rest } = extra;
          void this.load(result.redirect, mode === 'none' ? 'replace' : mode, opts, {
            ...rest,
            redirects: n,
          });
          return;
        }
        result = {
          status: 'error',
          title: 'Too many redirects',
          body: errorPage({
            title: 'Redirect loop',
            heading: 'Redirect loop',
            message: 'This address redirects too many times.',
            address,
          }),
        };
      }

      this.setProgress(`Transferring data from ${parsed?.host ?? 'library'}…`, 80);
      let done = 'Document: Done, with an error.';
      try {
        this.commit(result, address, mode, extra, life);
        done = `Document: Done. (${((performance.now() - started) / 1000).toFixed(2)} secs)`;
        this.live.textContent = `Loaded: ${result.title}`;
      } catch (err) {
        console.error(err); // a bug of the Navigator's: said, not swallowed
      } finally {
        // Whatever showing the page threw, the load is over: the throbber stops and Stop is off.
        if (seq === this.seq) this.endLoading(done);
        shown = this.shownLife === life; // false when showing it failed before it was the page
      }
    } finally {
      if (!shown) life.abort();
    }
  }

  /** The place the reader is at, kept in the entry of the page on screen. */
  private saveScroll(): void {
    if (this.shown) this.shown.scrollY = this.main.scrollTop;
  }

  /** Show a rendered page: history, the page itself, its scroll position and focus. */
  private commit(
    result: Exclude<PageResult, { redirect: string }>,
    address: string,
    mode: Mode,
    extra: { scrollY?: number; focus?: boolean; pushState?: boolean },
    life: AbortController,
  ): void {
    const title = result.title;
    if (mode === 'push') {
      // The same address again (Home twice) is no new entry: the stack keeps one, and so must the
      // browser's history, or the first Back does nothing (review 2026-10-14 E).
      const same = this.stack.current?.address === address;
      this.stack.push(address, title);
      if (extra.pushState !== false && !same)
        history.pushState({ pos: this.stack.position }, '', `#${address}`);
      else history.replaceState({ pos: this.stack.position }, '', `#${address}`);
    } else if (mode === 'replace') {
      this.stack.replace(address, title);
      history.replaceState({ pos: this.stack.position }, '', `#${address}`);
    } else {
      this.stack.setTitle(title);
    }
    if (result.status !== 'retrying') this.transientTries.delete(address);
    this.currentDoc = this.pendingDoc;
    this.currentTitle = title;
    if (!result.status) this.history.record(address, title); // error pages are not places visited

    // The page before this one ends here, and not before: until now it was the page on screen.
    this.shownLife?.abort();
    this.shownLife = life;
    this.shown = this.stack.current;
    if (this.shown) {
      // A new rendering: the entries of places in the page it replaces are not places in this one.
      this.views += 1;
      this.shown.view = this.views;
      delete this.shown.link;
    }
    this.main.replaceChildren(result.body);
    // The same page again (Back from elsewhere, Reload): the entries next to this one that are
    // places of this very page are places of the rendering now on screen, when the page has the
    // place (the Time Machine's own address opens its box: another rendering). Never of an error
    // page: Back from it asks for the page again.
    if (this.shown && !result.status) {
      const list = this.stack.list();
      const page = pageOf(this.shown.address);
      for (const step of [-1, 1])
        for (let i = this.stack.position + step; list[i]; i += step) {
          const e = list[i]!;
          if (pageOf(e.address) !== page) break;
          const place = parseAddress(e.address)?.fragment;
          if (!place || findAnchor(this.main, place)) e.view = this.views;
        }
    }
    this.markVisited();
    this.setTitle(title);
    this.setLocation(address);
    this.updateButtons();

    // Back and Forward return to where the reader was, also on an address with a `#section`; the
    // section (or a book's bookmark) is where a new visit opens.
    let section: HTMLElement | null = null;
    if (extra.scrollY !== undefined) {
      this.main.scrollTop = extra.scrollY;
    } else {
      section = result.scrollTo ? document.getElementById(result.scrollTo) : null;
      if (section) {
        revealAnchor(section); // an address's `#place` inside a folded section opens it
        section.scrollIntoView?.();
      } else this.main.scrollTop = 0;
    }
    if (extra.focus !== false) {
      // At a section, focus goes there too: the next Tab and a screen reader start from it, not
      // from the top of the page.
      const target = result.focus ?? section ?? this.main.querySelector<HTMLElement>('h1');
      if (target) {
        if (
          !target.hasAttribute('tabindex') &&
          !/^(INPUT|BUTTON|TEXTAREA|SELECT)$/.test(target.tagName) &&
          !(target.tagName === 'A' && target.hasAttribute('href')) // `<a name>` takes no focus by itself
        )
          target.setAttribute('tabindex', '-1');
        target.focus({ preventScroll: !!section || (extra.scrollY ?? 0) > 0 });
      }
    }
  }

  private failurePage(err: unknown, address: string, seq: number): PageResult {
    const retry = h('button', { type: 'button', class: 'btn' }, 'Try Again');
    retry.addEventListener('click', () => this.reload());
    if (err instanceof ApiRequestError && isTransient(err)) {
      // A large archive still opening after a restart, or the library still loading: retry on our own.
      const tries = (this.transientTries.get(address) ?? 0) + 1;
      if (tries <= TRANSIENT_RETRIES) {
        this.transientTries.set(address, tries);
        setTimeout(() => {
          if (this.seq === seq) this.reload();
        }, this.transientRetryMs);
        return {
          status: 'retrying',
          title: 'Still loading',
          body: errorPage({
            title: 'Still loading',
            heading: 'This page is still loading',
            message:
              'The library is opening a large archive or is still starting up, which can take a minute or two after a restart. This page will try again by itself.',
            address,
            suggestions: [retry],
          }),
        };
      }
    }
    this.transientTries.delete(address);
    if (err instanceof ApiRequestError) {
      return {
        status: 'error',
        title: `Error ${err.status}`,
        body: errorPage({
          title: 'Error',
          heading: `Error ${err.status}: ${err.code}`,
          message: err.message,
          address,
          suggestions: [
            retry,
            wspLink(
              searchAddress(address.replace(/^wsp:\/\//, '').replace(/[/_]+/g, ' ')),
              'Search for it instead',
            ),
          ],
        }),
      };
    }
    if (err instanceof ApiUnreachableError) {
      return {
        status: 'error',
        title: 'Unable to locate the server',
        body: errorPage({
          title: 'Unable to locate the server',
          heading: 'Unable to locate the server',
          message: `${APP_NAME} is unable to reach the Whisipedia daemon on this computer. It may not be running. (${err.message})`,
          address,
          suggestions: [retry],
        }),
      };
    }
    // Anything else is the Navigator's own fault (a page it could not draw), not the library's:
    // saying "server not reachable" sent readers to restart a daemon that was running.
    return {
      status: 'error',
      title: 'Page could not be shown',
      body: errorPage({
        title: 'Page could not be shown',
        heading: 'The Navigator hit an error showing this page',
        message: `The library answered, but ${APP_NAME} failed while drawing the page. (${String(err)})`,
        address,
        suggestions: [retry],
      }),
    };
  }

  private markVisited(): void {
    for (const a of this.main.querySelectorAll<HTMLAnchorElement>('a[data-wsp]')) {
      if (this.history.has(a.dataset.wsp!)) a.classList.add('visited');
    }
  }

  private beginLoading(host: string): void {
    this.loading = true;
    this.root.classList.add('is-loading');
    this.throbber.classList.add('is-active');
    this.progress.hidden = false;
    this.root.setAttribute('aria-busy', 'true');
    this.setProgress(`Contacting host: ${host}…`, 10);
    this.updateButtons();
  }

  private endLoading(text: string): void {
    this.loading = false;
    this.root.classList.remove('is-loading');
    this.throbber.classList.remove('is-active');
    this.progress.hidden = true;
    this.root.removeAttribute('aria-busy');
    this.defaultStatus = text;
    this.statusText.textContent = text;
    this.updateButtons();
  }

  private setProgress(text: string, pct: number): void {
    this.statusText.textContent = text;
    this.progress.value = pct;
  }

  private setTitle(title: string): void {
    this.titleText.textContent = `${APP_NAME} - [${title}]`;
    document.title = `${title} - ${APP_NAME}`;
  }

  private setLocation(address: string): void {
    this.locInput.value = address;
    const host = parseAddress(address)?.host ?? '';
    this.locLabel.textContent = isBuiltinHost(host) ? 'Netsite:' : 'Location:';
  }

  private updateButtons(): void {
    const set = (k: string, enabled: boolean) => {
      const b = this.buttons.get(k);
      if (b) b.disabled = !enabled;
    };
    set('back', this.stack.canBack);
    set('forward', this.stack.canForward);
    set('stop', this.loading);
  }

  /* ------------------------------- keyboard ----------------------------- */

  private onKey(ev: KeyboardEvent): void {
    const t = ev.target as HTMLElement | null;
    const typing =
      !!t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable);
    // AltGr (Ctrl+Alt on Windows) types a character: `[`, `]`, `{`, `@` on most European layouts.
    // It is never one of the Navigator's Ctrl shortcuts.
    const altGr = ev.getModifierState?.('AltGraph') || (ev.ctrlKey && ev.altKey);
    const held = ev.ctrlKey || ev.metaKey;
    const ctrl = held && !altGr;
    const alt = ev.altKey && !altGr;
    const plain = !ev.shiftKey && !ev.altKey; // Ctrl+Shift+B, Ctrl+Alt+H are the browser's or the system's
    const key = ev.key;
    let handled = true;

    if (alt && !held && key === 'ArrowLeft') this.back();
    else if (alt && !held && key === 'ArrowRight') this.forward();
    else if (alt && !held && key === 'Home') this.home();
    else if (
      (ctrl && key.toLowerCase() === 'l') ||
      (alt && key.toLowerCase() === 'd') ||
      key === 'F6'
    )
      this.focusLocation();
    else if (ctrl && !ev.shiftKey && key.toLowerCase() === 'd') this.bookmarkCurrent();
    else if (ctrl && plain && key.toLowerCase() === 'h') this.navigate(makeAddress('history'));
    else if (ctrl && plain && key.toLowerCase() === 'b') this.navigate(makeAddress('hotlist'));
    else if (ctrl && plain && key.toLowerCase() === 'u') this.viewSourceData();
    else if ((ctrl && key.toLowerCase() === 'r' && !ev.shiftKey) || key === 'F5') this.reload();
    // Not while typing: a bracket belongs to the text being written.
    else if (ctrl && !typing && key === ']') this.theme.zoom(1);
    else if (ctrl && !typing && key === '[') this.theme.zoom(-1);
    else if (ctrl && key === '0') this.theme.zoom(0);
    else if (key === 'F10' && !ev.shiftKey) this.menu.focusFirst();
    else if (key === 'Escape' && this.loading) this.stop();
    else if (key === '/' && !typing && !held && !ev.altKey) {
      const box = this.main.querySelector<HTMLInputElement>('input[data-search-box]');
      if (box) {
        box.focus();
        box.select();
      } else this.focusLocation();
    } else handled = false;

    if (handled) ev.preventDefault();
  }

  /* -------------------------------- chrome ------------------------------ */

  private menus(): MenuDef[] {
    const go = (addr: string) => () => this.navigate(addr);
    const prefs = () => this.theme.current;
    return [
      {
        label: 'File',
        items: () => [
          {
            type: 'item',
            label: 'New Window',
            shortcut: 'Ctrl+N',
            action: () =>
              window.open(`#${this.stack.current?.address ?? HOME_ADDRESS}`, '_blank', 'noopener'),
          },
          {
            type: 'item',
            label: 'Open Location…',
            shortcut: 'Ctrl+L',
            action: () => this.focusLocation(),
          },
          { type: 'sep' },
          { type: 'item', label: 'Print…', shortcut: 'Ctrl+P', action: () => window.print() },
          { type: 'sep' },
          { type: 'item', label: 'Close Menu', action: () => undefined },
        ],
      },
      {
        label: 'Edit',
        items: () => [
          {
            type: 'item',
            label: 'Copy Address',
            action: () => void navigator.clipboard?.writeText(this.stack.current?.address ?? ''),
          },
          {
            type: 'item',
            label: 'Find in Page…',
            shortcut: 'Ctrl+F',
            action: () => this.status('Use your browser’s Find (Ctrl+F).'),
          },
          { type: 'sep' },
          {
            type: 'item',
            label: 'Search the Library…',
            shortcut: '/',
            action: go(makeAddress('search')),
          },
        ],
      },
      {
        label: 'View',
        items: () => [
          { type: 'item', label: 'Reload', shortcut: 'Ctrl+R', action: () => this.reload() },
          {
            type: 'item',
            label: 'View Source Data',
            shortcut: 'Ctrl+U',
            disabled: !this.currentDoc,
            action: () => this.viewSourceData(),
          },
          { type: 'sep' },
          { type: 'header', label: 'Theme' },
          ...THEMES.map(
            (t): MenuItem => ({
              type: 'radio',
              label: t.name,
              checked: prefs().theme === t.id,
              action: () => this.theme.setTheme(t.id),
            }),
          ),
          { type: 'sep' },
          { type: 'header', label: 'Light or Dark' },
          ...(
            [
              ['system', 'Follow System Setting'],
              ['light', 'Always Light'],
              ['dark', 'Always Dark'],
            ] as const
          ).map(
            ([scheme, label]): MenuItem => ({
              type: 'radio',
              label,
              checked: prefs().scheme === scheme,
              action: () => this.theme.update({ scheme }),
            }),
          ),
          { type: 'sep' },
          {
            type: 'check',
            label: 'High Contrast',
            checked: prefs().highContrast,
            action: () => this.theme.update({ highContrast: !prefs().highContrast }),
          },
          {
            type: 'check',
            label: 'CRT Scanlines',
            checked: prefs().scanlines,
            action: () => this.theme.update({ scanlines: !prefs().scanlines }),
          },
          { type: 'sep' },
          {
            type: 'item',
            label: 'Larger Text',
            shortcut: 'Ctrl+]',
            action: () => this.theme.zoom(1),
          },
          {
            type: 'item',
            label: 'Smaller Text',
            shortcut: 'Ctrl+[',
            action: () => this.theme.zoom(-1),
          },
          {
            type: 'item',
            label: 'Normal Text Size',
            shortcut: 'Ctrl+0',
            action: () => this.theme.zoom(0),
          },
        ],
      },
      {
        label: 'Go',
        items: () => {
          const list = this.stack.list();
          const pos = this.stack.position;
          const from = Math.max(0, list.length - 12);
          return [
            {
              type: 'item',
              label: 'Back',
              shortcut: 'Alt+Left',
              disabled: !this.stack.canBack,
              action: () => this.back(),
            },
            {
              type: 'item',
              label: 'Forward',
              shortcut: 'Alt+Right',
              disabled: !this.stack.canForward,
              action: () => this.forward(),
            },
            { type: 'item', label: 'Home', shortcut: 'Alt+Home', action: () => this.home() },
            { type: 'sep' },
            { type: 'item', label: 'Search', action: go(makeAddress('search')) },
            { type: 'item', label: 'Directory', action: go(makeAddress('directory')) },
            { type: 'item', label: "What's New!", action: go(makeAddress('whatsnew')) },
            { type: 'item', label: 'Random Page', action: go(makeAddress('random')) },
            { type: 'item', label: 'System Monitor', action: go(makeAddress('system')) },
            {
              type: 'item',
              label: 'History',
              shortcut: 'Ctrl+H',
              action: go(makeAddress('history')),
            },
            { type: 'sep' },
            ...PLACES.map(
              (p): MenuItem => ({ type: 'item', label: p.label, action: go(p.address) }),
            ),
            { type: 'sep' },
            ...list.slice(from).map((e, k): MenuItem => {
              const i = from + k;
              return {
                type: 'radio',
                label: e.title || e.address,
                checked: i === pos,
                action: () => history.go(i - pos),
              };
            }),
          ];
        },
      },
      {
        label: 'Bookmarks',
        items: () => [
          {
            type: 'item',
            label: 'Add Bookmark',
            shortcut: 'Ctrl+D',
            action: () => this.bookmarkCurrent(),
          },
          {
            type: 'item',
            label: 'Go to Hotlist',
            shortcut: 'Ctrl+B',
            action: go(makeAddress('hotlist')),
          },
          ...(this.hotlist.list().length ? [{ type: 'sep' } as MenuItem] : []),
          ...this.hotlist
            .list()
            .slice(0, 25)
            .map((b): MenuItem => ({ type: 'item', label: b.title, action: go(b.address) })),
        ],
      },
      {
        label: 'Options',
        items: () => [
          {
            type: 'check',
            label: 'Show Toolbar',
            checked: prefs().showToolbar,
            action: () => this.theme.update({ showToolbar: !prefs().showToolbar }),
          },
          {
            type: 'check',
            label: 'Show Directory Buttons',
            checked: prefs().showDirectoryButtons,
            action: () =>
              this.theme.update({ showDirectoryButtons: !prefs().showDirectoryButtons }),
          },
          { type: 'sep' },
          { type: 'header', label: 'Motion' },
          {
            type: 'radio',
            label: 'Follow System Setting',
            checked: prefs().motion === 'system',
            action: () => this.theme.update({ motion: 'system' }),
          },
          {
            type: 'radio',
            label: 'Reduce Motion',
            checked: prefs().motion === 'reduce',
            action: () => this.theme.update({ motion: 'reduce' }),
          },
          {
            type: 'radio',
            label: 'Full Animation',
            checked: prefs().motion === 'full',
            action: () => this.theme.update({ motion: 'full' }),
          },
          { type: 'sep' },
          { type: 'item', label: 'Clear History…', action: go(makeAddress('history')) },
        ],
      },
      {
        label: 'Help',
        items: () => [
          { type: 'item', label: 'Handbook', action: go(makeAddress('help')) },
          { type: 'item', label: 'Search Tips', action: go(makeAddress('help', 'search')) },
          { type: 'item', label: 'Keyboard Shortcuts', action: go(makeAddress('help')) },
          { type: 'sep' },
          { type: 'item', label: `About ${APP_NAME}`, action: go(makeAddress('about')) },
        ],
      },
    ];
  }

  private toolButton(
    key: string,
    label: string,
    iconName: IconName,
    action: () => void,
    shortcut?: string,
  ): HTMLButtonElement {
    const b = h(
      'button',
      {
        type: 'button',
        class: `tool-btn tool-${key}`,
        title: shortcut ? `${label} (${shortcut})` : label,
        'aria-keyshortcuts': shortcut?.replace(/Ctrl/g, 'Control'),
      },
      icon(iconName),
      h('span', { class: 'tool-label' }, label),
    );
    b.addEventListener('click', action);
    this.buttons.set(key, b);
    return b;
  }

  private build(): void {
    this.root.classList.add('app');
    const skip = h('a', { class: 'skip-link', href: '#content' }, 'Skip to page content');
    skip.addEventListener('click', (ev) => {
      ev.preventDefault();
      this.main.focus();
    });

    this.titleText = h('span', { class: 'titlebar-text' }, APP_NAME);
    const titlebar = h(
      'header',
      { class: 'titlebar' },
      h('span', { class: 'titlebar-icon', 'aria-hidden': 'true' }, 'W'),
      this.titleText,
      h(
        'span',
        { class: 'titlebar-buttons', 'aria-hidden': 'true' },
        h('span', { class: 'titlebar-btn' }, '_'),
        h('span', { class: 'titlebar-btn' }, '□'),
        h('span', { class: 'titlebar-btn' }, '×'),
      ),
    );

    this.menu = new MenuBar(this.menus(), () => this.main.focus({ preventScroll: true }));

    const toolbar = h(
      'div',
      { class: 'toolbar', role: 'toolbar', 'aria-label': 'Navigation' },
      this.toolButton('back', 'Back', 'back', () => this.back(), 'Alt+Left'),
      this.toolButton('forward', 'Forward', 'forward', () => this.forward(), 'Alt+Right'),
      this.toolButton('home', 'Home', 'home', () => this.home(), 'Alt+Home'),
      this.toolButton('reload', 'Reload', 'reload', () => this.reload(), 'Ctrl+R'),
      this.toolButton('search', 'Search', 'search', () => this.navigate(makeAddress('search'))),
      this.toolButton(
        'bookmark',
        'Hotlist',
        'bookmark',
        () => this.navigate(makeAddress('hotlist')),
        'Ctrl+B',
      ),
      this.toolButton('print', 'Print', 'print', () => window.print(), 'Ctrl+P'),
      this.toolButton('stop', 'Stop', 'stop', () => this.stop(), 'Esc'),
    );

    this.throbber = h(
      'button',
      {
        type: 'button',
        class: 'throbber',
        title: 'Go to the Start Page',
        'aria-label': 'Start Page (throbber)',
      },
      throbberSvg(),
    );
    this.throbber.addEventListener('click', () => this.home());

    this.locLabel = h('label', { for: 'location', class: 'loc-label' }, 'Location:');
    this.locInput = h('input', {
      id: 'location',
      type: 'text',
      class: 'loc-input',
      autocomplete: 'off',
      spellcheck: 'false',
      'aria-describedby': 'loc-hint',
      'aria-keyshortcuts': 'Control+L',
    });
    const locForm = h(
      'form',
      { class: 'location', role: 'search', 'aria-label': 'Location' },
      this.locLabel,
      this.locInput,
      h(
        'span',
        { id: 'loc-hint', class: 'visually-hidden' },
        'Type a wsp:// address, or anything else to search.',
      ),
    );
    locForm.addEventListener('submit', (ev) => {
      ev.preventDefault();
      this.submitLocation(this.locInput.value);
    });
    this.locInput.addEventListener('input', () => {
      this.locLabel.textContent = 'Go to:';
    });
    attachSuggest(this.locInput, this, {
      history: true,
      onPick: (s) => {
        if (s.address) this.navigate(s.address);
        else this.navigate(searchAddress(s.text), { fromLocation: true });
      },
    });
    // After the suggestion list's handler: Escape with the list open only closes the list (it
    // prevents the default); a second Escape restores the address (review 2026-10-14 F).
    this.locInput.addEventListener('keydown', (ev) => {
      if (ev.key === 'Escape' && !ev.defaultPrevented) {
        this.setLocation(this.stack.current?.address ?? '');
        this.locInput.select();
      }
    });

    const dirButton = (label: string, addr: string) => wspLink(addr, label);
    const dirbuttons = h(
      'nav',
      { class: 'dirbuttons', 'aria-label': 'Directory buttons' },
      dirButton("What's New!", makeAddress('whatsnew')),
      dirButton('Atlas', makeAddress('atlas')),
      dirButton('Weather', makeAddress('weather')),
      dirButton("What's Cool?", makeAddress('directory')),
      dirButton('Handbook', makeAddress('help')),
      dirButton('Net Search', makeAddress('search')),
      dirButton('Net Directory', makeAddress('directory')),
      dirButton('System', makeAddress('system')),
    );

    this.main = h('main', {
      id: 'content',
      class: 'viewport',
      tabindex: '-1',
      'aria-label': 'Page',
    });
    this.statusText = h('span', { class: 'status-text' }, 'Document: Done.');
    this.progress = h('progress', {
      class: 'status-progress',
      max: 100,
      value: 0,
      hidden: true,
      'aria-label': 'Loading progress',
    });
    this.live = h('div', { class: 'visually-hidden', role: 'status', 'aria-live': 'polite' });
    const statusbar = h(
      'footer',
      { class: 'statusbar' },
      h('span', { class: 'status-cell status-main' }, this.statusText),
      h('span', { class: 'status-cell status-progress-cell' }, this.progress),
      h(
        'span',
        {
          class: 'status-cell status-offline',
          title: 'No network: everything is served from this computer',
        },
        h('span', { class: 'lock', 'aria-hidden': 'true' }, '🔒'),
        ' Offline',
      ),
    );

    const chromeTop = h(
      'div',
      { class: 'chrome-top' },
      titlebar,
      this.menu.el,
      h('div', { class: 'toolbar-row' }, toolbar, this.throbber),
      h('div', { class: 'location-row' }, locForm),
      dirbuttons,
    );

    const win = h('div', { class: 'window' }, chromeTop, this.main, statusbar);
    this.root.replaceChildren(skip, win, this.live);
    this.root.dataset.version = VERSION;

    // Delegated link handling and hover status.
    this.root.addEventListener('click', (ev) => this.onClick(ev));
    this.root.addEventListener('mouseover', (ev) => this.onHover(ev));
    this.root.addEventListener('focusin', (ev) => this.onHover(ev));
    this.root.addEventListener('mouseout', (ev) => this.onUnhover(ev));
    this.root.addEventListener('focusout', (ev) => this.onUnhover(ev));
    this.updateButtons();
  }

  submitLocation(text: string): void {
    const r = interpretInput(text);
    if (!r) return;
    if (r.type === 'search') this.navigate(searchAddress(r.query), { fromLocation: true });
    else this.navigate(r.address, { fromLocation: true });
  }

  private onClick(ev: MouseEvent): void {
    if (
      ev.defaultPrevented ||
      ev.button !== 0 ||
      ev.ctrlKey ||
      ev.metaKey ||
      ev.shiftKey ||
      ev.altKey
    )
      return;
    const a = (ev.target as Element | null)?.closest?.('a');
    if (!a) return;
    if (a.dataset.wsp) {
      ev.preventDefault();
      this.navigate(a.dataset.wsp);
    } else if (a.dataset.anchor) {
      ev.preventDefault();
      // The same lookup as an address's `#section`: the id as written, decoded, or encoded.
      const el =
        findAnchor(this.main, anchorName(a.dataset.anchor)) ??
        document.getElementById(a.dataset.anchor);
      if (el) this.goToPlace(el, a);
    } else if (a.getAttribute('href')?.startsWith('#') && a.getAttribute('href') !== '#content') {
      const addr = hashToAddress(a.getAttribute('href')!);
      if (addr) {
        ev.preventDefault();
        this.navigate(addr);
      }
    }
  }

  private onHover(ev: Event): void {
    if (this.loading) return;
    const a = (ev.target as Element | null)?.closest?.('a');
    if (!a) return;
    const text = a.dataset.missing
      ? `Not in library: ${a.dataset.missing}`
      : (a.dataset.wsp ?? a.getAttribute('href') ?? '');
    this.statusText.textContent = text;
  }

  private onUnhover(ev: Event): void {
    if (this.loading) return;
    if ((ev.target as Element | null)?.closest?.('a'))
      this.statusText.textContent = this.defaultStatus;
  }
}
