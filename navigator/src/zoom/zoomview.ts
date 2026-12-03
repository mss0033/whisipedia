/**
 * The sheet view (deep zoom): a large map-sheet scan the reader can pan and zoom, drawn on a canvas
 * from the library's tile pyramid. Loaded on demand (mount.ts). Our own code, with no library under
 * it: OpenSeadragon writes a <style> element into the page, which the policy refuses (csp.ts), and
 * a canvas with a few hundred lines needs nothing the policy forbids. Tiles are fetched and decoded
 * to bitmaps (no blob: or data: addresses, no worker), and every element is styled from zoom.css.
 *
 * The rules a reader meets:
 * - The preview the page already showed is the base layer, and coarser tiles stand in for sharper
 *   ones on their way, so the view is never blank.
 * - The sheet is drawn as scanned in every palette: a map's colours are its content, so nothing
 *   here inverts or filters them. Only the bar, the frame and the ground around the sheet follow
 *   the palette.
 * - The wheel zooms only while the view has the keyboard focus (a click or Tab gives it) or with
 *   Ctrl held; otherwise it scrolls the page, as it does over any picture. At the widest view a
 *   wheel that would zoom out further scrolls the page too.
 * - A finger (or a pen) scrolls the page until the sheet is engaged: by a tap or click on it or
 *   one of its keys, not by the focus alone, which the view takes by itself when it opens. So a
 *   phone's reader is never held by a sheet as tall as the screen. Engaged, one finger moves the
 *   sheet and two zoom it (zoom.css, `.is-engaged`); a tap outside or the focus leaving ends it.
 * - Tiles are asked for when the view has come to rest for a moment, not for every frame of a
 *   drag or a run of the wheel: the library draws a tile it was asked for even when the reader
 *   has gone past it, one at a time.
 * - Everything the view starts (requests, listeners, the frame callback, the size observer) ends
 *   with the page's life or the Close button, and its bitmaps are freed then.
 *
 * Time comes from the frame callback's own clock (monotonic), never from the wall clock.
 */
import '../styles/zoom.css';
import { h, uid } from '../core/dom.ts';
import {
  addressUnder,
  between,
  clampView,
  descriptionAddress,
  fitView,
  levelForView,
  levelSize,
  type Pyramid,
  panBy,
  parsePyramid,
  rotated,
  type Size,
  sameView,
  scaleLimits,
  tilePath,
  tilePixels,
  tileRect,
  type View,
  visibleTiles,
  zoomAbout,
} from './maths.ts';
import type { SheetZoomHost, SheetZoomOptions, SheetZoomResult } from './mount.ts';
import { pictureSize } from './picture.ts';
import { TileStore, timerWait } from './tiles.ts';

/** A press of a zoom button or key. */
const STEP = 1.5;
/** An arrow key, in screen pixels. */
const PAN = 80;
/** The closest view: this many device pixels to one pixel of the scan. */
const MAX_ZOOM = 4;
/**
 * The most tiles of the drawn level in view; beyond it a coarser level is drawn (maths.ts). Below
 * the tile store's own limit, so the tiles in view and some stand-ins are all held at once.
 */
const MAX_VISIBLE = 64;
const ANIMATION_MS = 160;
/** The canvas's own bitmap: at most this many pixels, and no denser than this. */
const MAX_CANVAS_PIXELS = 8_300_000;
const MAX_DENSITY = 2;

export const NO_TILES_TEXT = 'This sheet has no closer view: the picture above is all there is.';
export const NOT_NOW_TEXT =
  'The sheet could not be opened: the library is busy or cannot be reached. Try again in a moment.';
export const SHEET_TROUBLE_TEXT =
  'Some of the sheet could not be read: the library is busy or the file is unreachable.';
export const NOT_JSON_TEXT =
  'The library’s description of this sheet could not be read, so it cannot be zoomed into here.';
export const BAD_PYRAMID_TEXT =
  'The library describes this sheet in a way this view does not accept, so it cannot be zoomed into here.';
export const NO_CANVAS_TEXT = 'This browser gave the sheet view nothing to draw on.';
/** The view waits this long after the last movement before it asks for tiles. */
const SETTLE_MS = 100;

type Described = { pyramid: Pyramid } | { text: string; final: boolean };

/**
 * The sheet's pyramid from the library. An answer that breaks the contract (not JSON, or a pyramid
 * maths.ts refuses) is told apart from a library that is busy and from a file without tiles, in
 * its own sentence and with one line on the console for whoever looks into it.
 */
async function describe(opts: SheetZoomOptions, signal: AbortSignal): Promise<Described> {
  // Judged before it is fetched: only a sheet's tiles.json on the library's own origin.
  const address = descriptionAddress(opts.tilesUrl, opts.urlOf, document.baseURI);
  if (!address) {
    console.warn('Sheet view: the address of the sheet’s pyramid is not one this view fetches.');
    return { text: BAD_PYRAMID_TEXT, final: true };
  }
  let body: string;
  try {
    const res = await fetch(address, {
      signal,
      headers: { Accept: 'application/json' },
      redirect: 'error', // the address was checked; where a redirect leads was not
    });
    // 404 `no_tiles`: the file turned out not to be a one-page sheet. That will not change.
    if (res.status === 404 || res.status === 410) return { text: NO_TILES_TEXT, final: true };
    if (!res.ok) return { text: NOT_NOW_TEXT, final: false };
    body = await res.text();
  } catch {
    return { text: signal.aborted ? '' : NOT_NOW_TEXT, final: false };
  }
  let json: unknown;
  try {
    json = JSON.parse(body);
  } catch {
    console.warn(`Sheet view: the answer of ${opts.tilesUrl} is not JSON.`);
    return { text: NOT_JSON_TEXT, final: true };
  }
  const pyramid = parsePyramid(json, opts.tilesUrl);
  if (pyramid) return { pyramid };
  console.warn(`Sheet view: the pyramid of ${opts.tilesUrl} is not one this view accepts.`);
  return { text: BAD_PYRAMID_TEXT, final: true };
}

/** Ask the library for the sheet's pyramid and, when it has one, show the view in `slot`. */
export async function openSheet(
  slot: HTMLElement,
  opts: SheetZoomOptions,
  host: SheetZoomHost,
): Promise<SheetZoomResult> {
  const got = await describe(opts, opts.life);
  if (opts.life.aborted) return { open: false, text: '', final: false };
  if (!('pyramid' in got)) return { open: false, ...got };
  if (!mountSheet(slot, got.pyramid, opts, host))
    return { open: false, text: NO_CANVAS_TEXT, final: true };
  return { open: true };
}

/** The lines under the view: what the library knows of the sheet, and whose it is. */
function about(opts: SheetZoomOptions): string[] {
  const first =
    (opts.text ?? '')
      .split('\n')
      .map((line) => line.trim())
      .find(Boolean) ?? '';
  const catalog = first.length > 300 ? `${first.slice(0, 299)}…` : first;
  const credit = [opts.sourceName ? `Sheet from ${opts.sourceName}` : '', opts.license ?? '']
    .filter(Boolean)
    .join(' · ');
  return [catalog === opts.title ? '' : catalog, credit].filter(Boolean);
}

/** Build the view in `slot`. False when this browser gives no canvas to draw on. */
function mountSheet(
  slot: HTMLElement,
  p: Pyramid,
  opts: SheetZoomOptions,
  from: SheetZoomHost,
): boolean {
  const canvas = h('canvas', { class: 'zoomv-canvas', 'aria-hidden': 'true' });
  const ctx = canvas.getContext('2d', { alpha: false });
  if (!ctx) return false;

  const ac = new AbortController();
  const life = ac.signal;
  const picture = from.preview;
  // Out of the page it would never load if it had not yet (it is `loading="lazy"` there).
  const wasLoading = picture.loading;
  picture.loading = 'eager';
  const pictureUsable = () => picture.complete && picture.naturalWidth > 0;

  // ------------------------------ the elements ------------------------------
  const keysId = uid('zoomv-keys');
  const aboutId = uid('zoomv-about');
  const view = h(
    'div',
    {
      class: 'zoomv-view',
      role: 'application',
      tabindex: '0',
      'aria-label': `Map sheet: ${opts.title}`,
      'aria-describedby': `${aboutId} ${keysId}`,
    },
    canvas,
  );
  const troubleText = h('span', { role: 'status' });
  const again = h('button', { type: 'button', class: 'btn btn-small', hidden: true }, 'Try again');
  // In the page from the start, empty: a live region is announced when words arrive in it.
  const trouble = h('p', { class: 'zoomv-trouble' }, troubleText, ' ', again);
  const loading = h('p', { class: 'zoomv-loading', hidden: true }, 'Loading detail…');
  const readout = h('span', { class: 'zoomv-readout' });
  // What a screen reader hears of the zoom: the readout once it has come to rest, not every step.
  const live = h('span', { class: 'visually-hidden', role: 'status' });
  // What the bar has to say for itself (full screen refused): seen and heard, empty otherwise.
  const said = h('span', { class: 'zoomv-said', role: 'status' });
  const button = (text: string, title: string, act: () => void) => {
    const b = h('button', { type: 'button', class: 'btn btn-small', title }, text);
    // A button at its limit says so and does nothing, but stays where the keyboard can stand on it
    // (a disabled one would drop the focus of the reader who just pressed it).
    b.addEventListener(
      'click',
      () => {
        if (b.getAttribute('aria-disabled') !== 'true') act();
      },
      { signal: life },
    );
    return b;
  };
  const fullButton = button('Full screen', 'Fill the screen with the sheet (Esc leaves)', () => {
    said.textContent = '';
    if (document.fullscreenElement === root) void document.exitFullscreen().catch(() => undefined);
    else
      root.requestFullscreen().catch(() => {
        if (!closed) said.textContent = 'The browser did not allow full screen.';
      });
  });
  fullButton.hidden = !document.fullscreenEnabled;
  fullButton.setAttribute('aria-pressed', 'false');
  const inButton = button('Zoom in', 'Zoom in (+)', () => zoomStep(STEP));
  const outButton = button('Zoom out', 'Zoom out (-)', () => zoomStep(1 / STEP));
  const bar = h(
    'div',
    { class: 'zoomv-bar', role: 'group', 'aria-label': 'Sheet controls' },
    inButton,
    outButton,
    button('Whole sheet', 'Show the whole sheet (0)', () => showWhole(false)),
    button('Reset', 'The view the sheet opened with, unturned', () => showWhole(true)),
    button('Rotate', 'Turn the sheet a quarter turn clockwise', () => turnSheet()),
    fullButton,
    readout,
    live,
    said,
    h(
      'a',
      { class: 'btn btn-small zoomv-file', href: opts.fileUrl, download: opts.name },
      'Download original',
    ),
    button('Close', 'Back to the preview', () => close()),
  );
  const root = h(
    'div',
    { class: 'zoomv', role: 'group', 'aria-label': `Zoom view of ${opts.title}` },
    // The bar and the sheet share one frame the height of the window's page area, so however
    // many rows the bar wraps to, the buttons and the bottom of the sheet are on screen together.
    h(
      'div',
      { class: 'zoomv-frame' },
      bar,
      h('div', { class: 'zoomv-stage' }, view, trouble, loading),
    ),
    h(
      'p',
      { class: 'zoomv-about', id: aboutId },
      h('b', null, opts.title),
      about(opts).map((line) => [h('br'), line]),
    ),
    h(
      'p',
      { class: 'zoomv-keys', id: keysId },
      'Drag the sheet to move it; double-click to zoom in. With the sheet focused: arrow keys move, ' +
        '+ and - zoom, 0 shows the whole sheet, and the wheel zooms (or hold Ctrl and turn the ' +
        'wheel without focusing it). Esc leaves full screen. On a touch screen, tap the sheet to ' +
        'move it with a finger: then one finger moves it and two zoom it; until you tap it, and ' +
        'again after you tap outside it, a finger scrolls the page.',
    ),
  );

  // ------------------------------ the state ------------------------------
  let vp: Size = { w: 0, h: 0 };
  /** Device pixels per CSS pixel of the canvas (the screen's, within the limits above). */
  let density = 1;
  let shown: View = { cx: p.width / 2, cy: p.height / 2, scale: 1, rotation: 0 };
  /** The reader has not moved off the whole sheet: a new size shows the whole sheet again. */
  let whole = true;
  let animation: { from: View; to: View; start: number | null } | null = null;
  let frame = 0;
  let liveTimer: ReturnType<typeof setTimeout> | undefined;
  let colours = { ground: '', edge: '' };
  let troubled = false;
  let closed = false;
  /** The view the tiles in hand were asked for, and whether anything else they depend on changed. */
  let askedFor: View | null = null;
  let askAgain = false;
  let settleTimer: ReturnType<typeof setTimeout> | undefined;

  const maxScale = () => MAX_ZOOM / density;
  /** Where the view is going: the end of an animation under way, else where it is. */
  const heading = () => animation?.to ?? shown;
  const stillMotion = () => {
    try {
      return (
        opts.theme?.reducedMotion() ??
        globalThis.matchMedia('(prefers-reduced-motion: reduce)').matches
      );
    } catch {
      return true;
    }
  };

  const store = new TileStore<ImageBitmap>(
    // Built from the template, then held to the pyramid's own directory once more, as resolved.
    (t) => addressUnder(opts.urlOf(tilePath(p, t)), opts.urlOf(opts.tilesUrl), document.baseURI),
    (t) => tilePixels(p, t),
    () => invalidate(),
    {
      fetch: (url, init) => fetch(url, { ...init, redirect: 'error' }),
      decode: (blob) => createImageBitmap(blob),
      measure: pictureSize,
      wait: timerWait,
    },
  );

  // ------------------------------ drawing ------------------------------
  const invalidate = () => {
    if (!frame && !closed) frame = requestAnimationFrame(draw);
  };

  /** The palette's colours for the ground around the sheet and its edge, as the stylesheet set
   * them on the canvas (zoom.css): read here because a canvas is painted, not styled. */
  const readColours = () => {
    const style = getComputedStyle(canvas);
    colours = { ground: style.backgroundColor, edge: style.color };
  };

  const measure = () => {
    const w = view.clientWidth;
    const tall = view.clientHeight;
    let d = Math.min(MAX_DENSITY, Math.max(1, globalThis.devicePixelRatio || 1));
    if (w * tall * d * d > MAX_CANVAS_PIXELS) d = Math.sqrt(MAX_CANVAS_PIXELS / (w * tall));
    if (w === vp.w && tall === vp.h && d === density) return;
    vp = { w, h: tall };
    density = d;
    canvas.width = Math.round(w * d);
    canvas.height = Math.round(tall * d);
    animation = null;
    shown = whole
      ? fitView(p, vp, shown.rotation, maxScale())
      : clampView(p, shown, vp, maxScale());
    askAgain = true;
    // Drawn now, not at the next frame: setting a canvas's size clears it, and a cleared frame
    // would flash at every step of a window being resized.
    cancelAnimationFrame(frame);
    draw(performance.now());
  };

  const draw = (now: number) => {
    frame = 0;
    if (closed || !(vp.w > 0 && vp.h > 0)) return;
    if (animation) {
      animation.start ??= now;
      const t = (now - animation.start) / ANIMATION_MS;
      if (t >= 1) {
        shown = animation.to;
        animation = null;
      } else {
        shown = between(animation.from, animation.to, 1 - (1 - Math.max(0, t)) ** 3);
        invalidate();
      }
    }
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.fillStyle = colours.ground;
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    // Sheet pixels to device pixels: turned about the middle of the view, then scaled.
    const k = shown.scale * density;
    const cos = shown.rotation === 0 ? 1 : shown.rotation === 180 ? -1 : 0;
    const sin = shown.rotation === 90 ? 1 : shown.rotation === 270 ? -1 : 0;
    ctx.setTransform(cos * k, sin * k, -sin * k, cos * k, canvas.width / 2, canvas.height / 2);
    ctx.translate(-shown.cx, -shown.cy);
    ctx.imageSmoothingEnabled = true;
    // Coarsest first, each sharper layer over it. The preview takes its place among the levels by
    // its own size: under every level sharper than it, over the ones it is sharper than.
    const top = levelForView(p, shown, vp, density, MAX_VISIBLE);
    let previewDue = pictureUsable();
    for (let z = 0; z <= top; z += 1) {
      if (previewDue && levelSize(p, z).w > picture.naturalWidth) {
        ctx.drawImage(picture, 0, 0, p.width, p.height);
        previewDue = false;
      }
      for (const t of visibleTiles(p, shown, vp, z)) {
        const image = store.get(t);
        const at = image && tileRect(p, t);
        if (image && at) ctx.drawImage(image, at.x, at.y, at.w, at.h);
      }
    }
    if (previewDue) ctx.drawImage(picture, 0, 0, p.width, p.height);
    ctx.strokeStyle = colours.edge;
    ctx.lineWidth = 1 / k;
    ctx.strokeRect(0, 0, p.width, p.height);
    plan();
    tell();
  };

  /** Ask for the tiles the view needs where it is going. */
  const ask = () => {
    settleTimer = undefined;
    if (closed) return;
    const to = heading();
    askedFor = to;
    askAgain = false;
    const z = levelForView(p, to, vp, density, MAX_VISIBLE);
    // The library cuts every level no larger than the preview from the preview itself: where the
    // preview in hand is as sharp as the level, its tiles would add nothing.
    const enough = pictureUsable() && picture.naturalWidth >= levelSize(p, z).w;
    store.want(enough ? [] : visibleTiles(p, to, vp, z));
    status();
  };

  /**
   * Called with every frame drawn. The first time, the tiles are asked for at once; after that,
   * when the view has stayed where it is going for SETTLE_MS. A drag, a run of the wheel or a pinch
   * changes the view at every frame, and each of those views would otherwise ask for tiles the
   * next one no longer wants (the library draws them all the same).
   */
  const plan = () => {
    const to = heading();
    if (!askedFor) ask();
    else if (askAgain || !sameView(to, askedFor)) {
      // The view moved since the timer was last set: it starts again from this frame. A frame
      // drawn for any other reason (a tile of the old view arriving) leaves it running, or tiles
      // arriving in a steady drip would put the new view's request off for as long as they came.
      askAgain = false;
      askedFor = to;
      clearTimeout(settleTimer);
      settleTimer = setTimeout(ask, SETTLE_MS);
    }
    status();
  };

  /** Say how the tiles stand: on the view (`data-state`), the quiet loading mark, the notice. */
  const status = () => {
    const waiting = store.loading || settleTimer !== undefined;
    const failed = store.trouble;
    root.dataset.state = failed ? 'trouble' : waiting ? 'loading' : 'ready';
    // The mark is for tiles on their way, not for the moment the view waits before asking.
    loading.hidden = !store.loading || failed;
    // Said once per spell of trouble, and unsaid when everything in view has been read.
    if (failed && !troubled) {
      troubled = true;
      troubleText.textContent = SHEET_TROUBLE_TEXT;
      trouble.classList.add('is-on');
      again.hidden = false;
    } else if (troubled && !failed && !waiting) {
      troubled = false;
      const had = again === document.activeElement;
      troubleText.textContent = '';
      trouble.classList.remove('is-on');
      again.hidden = true;
      if (had) view.focus({ preventScroll: true });
    }
  };

  const tell = () => {
    const percent = Math.round(shown.scale * density * 100);
    const text =
      `${percent}% of full detail` +
      (p.dpi ? ` (${Math.round(p.dpi)} dpi scan)` : '') +
      (shown.rotation ? `, turned ${shown.rotation}°` : '');
    // The zoom buttons say when there is no further to go.
    const { min, max } = scaleLimits(p, vp, heading().rotation, maxScale());
    const limit = (b: HTMLElement, at: boolean) => {
      if (at) b.setAttribute('aria-disabled', 'true');
      else b.removeAttribute('aria-disabled');
    };
    limit(inButton, heading().scale >= max);
    limit(outButton, heading().scale <= min);
    if (text === readout.textContent) return;
    readout.textContent = text;
    clearTimeout(liveTimer);
    liveTimer = setTimeout(() => {
      live.textContent = text;
    }, 600);
  };

  // ------------------------------ moving ------------------------------
  /** Go to a view at once (a drag, the wheel, a pinch). */
  const jump = (to: View) => {
    animation = null;
    whole = false;
    shown = to;
    invalidate();
  };
  /** Go to a view in a short glide (a button, a key, a double click), or at once for a reader who
   * asked for less motion. */
  const glide = (to: View, isWhole = false) => {
    whole = isWhole;
    if (stillMotion() || to.rotation !== shown.rotation) {
      animation = null;
      shown = to;
    } else animation = sameView(to, shown) ? null : { from: shown, to, start: null };
    invalidate();
  };
  const zoomStep = (factor: number, sx = vp.w / 2, sy = vp.h / 2) =>
    glide(zoomAbout(p, heading(), vp, factor, sx, sy, maxScale()));
  const showWhole = (unturned: boolean) =>
    glide(fitView(p, vp, unturned ? 0 : heading().rotation, maxScale()), true);
  const turnSheet = () => {
    const to = rotated(p, heading(), vp, maxScale());
    glide(whole ? fitView(p, vp, to.rotation, maxScale()) : to, whole);
  };

  // ------------------------------ the keyboard ------------------------------
  view.addEventListener(
    'keydown',
    (ev) => {
      // Only the view's own keys, and only plain ones: Ctrl with + is the browser's zoom, and Tab
      // is never touched, so the keyboard walks through the view like any other stop.
      if (ev.target !== view || ev.ctrlKey || ev.metaKey || ev.altKey) return;
      /** False when the sheet is already at its edge that way: the key is then the page's. */
      const move = (dx: number, dy: number): boolean => {
        const to = panBy(p, heading(), vp, dx, dy, maxScale());
        if (sameView(to, heading())) return false;
        glide(to);
        return true;
      };
      switch (ev.key) {
        case 'ArrowLeft':
          if (!move(PAN, 0)) return;
          break;
        case 'ArrowRight':
          if (!move(-PAN, 0)) return;
          break;
        case 'ArrowUp':
          if (!move(0, PAN)) return;
          break;
        case 'ArrowDown':
          if (!move(0, -PAN)) return;
          break;
        case '+':
        case '=':
          zoomStep(STEP);
          break;
        case '-':
        case '_':
          zoomStep(1 / STEP);
          break;
        case '0':
          showWhole(false);
          break;
        case 'Escape':
          if (document.fullscreenElement !== root) return;
          void document.exitFullscreen().catch(() => undefined);
          break;
        default:
          return;
      }
      // +, - and 0 are the window's text-size keys too: here they are the sheet's.
      engage();
      ev.preventDefault();
      ev.stopPropagation();
    },
    { signal: life },
  );

  // ------------------------------ engaged, or not ------------------------------
  /**
   * Whether touches on the sheet are the sheet's. Not the same as the focus: the view takes the
   * focus when it opens (the button the reader pressed is gone), and a reader on a phone who has
   * only just opened it must still be able to scroll past. A tap or click on the sheet, or one of
   * its keys, engages it; the focus leaving, or a press anywhere else, lets it go.
   */
  let engaged = false;
  const engage = () => {
    engaged = true;
    view.classList.add('is-engaged');
  };
  const disengage = () => {
    engaged = false;
    view.classList.remove('is-engaged');
  };
  view.addEventListener('click', engage, { signal: life });
  // The view's own bar is part of it: a tap on Zoom in or Rotate must not let the sheet go, or
  // the finger that comes back to the sheet would scroll the page.
  const inside = (target: EventTarget | null) => target instanceof Node && root.contains(target);
  view.addEventListener(
    'blur',
    (ev) => {
      if (!inside(ev.relatedTarget)) disengage();
    },
    { signal: life },
  );
  document.addEventListener(
    'pointerdown',
    (ev) => {
      if (!inside(ev.target)) disengage();
    },
    { capture: true, signal: life },
  );
  // The stylesheet's `touch-action: none` (zoom.css, .is-engaged) is what stops the browser
  // scrolling under an engaged sheet, but a browser may have settled a gesture's fate before the
  // class arrived: refusing the move itself is the second line.
  view.addEventListener(
    'touchmove',
    (ev) => {
      if (engaged && ev.cancelable) ev.preventDefault();
    },
    { passive: false, signal: life },
  );

  // ------------------------------ the pointer ------------------------------
  const pointers = new Map<number, { x: number; y: number }>();
  /** How far the last press has moved the sheet: a press that dragged it is not half a double click. */
  let dragged = 0;
  const place = (ev: MouseEvent) => {
    const box = view.getBoundingClientRect();
    return { x: ev.clientX - box.left - view.clientLeft, y: ev.clientY - box.top - view.clientTop };
  };
  view.addEventListener(
    'pointerdown',
    (ev) => {
      if (ev.pointerType === 'mouse' && ev.button !== 0) return;
      // A finger or a pen on a sheet that is not engaged is scrolling the page (the rule at the
      // top of this file); the tap that ends without scrolling engages it. A mouse has a wheel
      // to scroll the page with, so its press is for the sheet at once.
      if (ev.pointerType === 'mouse') engage();
      else if (!engaged) return;
      pointers.set(ev.pointerId, place(ev));
      dragged = 0;
      try {
        view.setPointerCapture(ev.pointerId);
      } catch {
        // The pointer is already gone (lifted between the event and here): the drag just ends
        // when it leaves the view.
      }
      view.classList.add('is-dragging');
    },
    { signal: life },
  );
  view.addEventListener(
    'pointermove',
    (ev) => {
      const was = pointers.get(ev.pointerId);
      if (!was) return;
      const now = place(ev);
      pointers.set(ev.pointerId, now);
      dragged += Math.abs(now.x - was.x) + Math.abs(now.y - was.y);
      if (pointers.size === 1) {
        if (now.x !== was.x || now.y !== was.y)
          jump(panBy(p, shown, vp, now.x - was.x, now.y - was.y, maxScale()));
        return;
      }
      if (pointers.size !== 2) return;
      // Two fingers: the sheet follows the point between them and grows as they part.
      const other = [...pointers].find(([id]) => id !== ev.pointerId)![1];
      const before = Math.hypot(was.x - other.x, was.y - other.y);
      const after = Math.hypot(now.x - other.x, now.y - other.y);
      const moved = panBy(p, shown, vp, (now.x - was.x) / 2, (now.y - was.y) / 2, maxScale());
      jump(
        before > 0 && after > 0
          ? zoomAbout(
              p,
              moved,
              vp,
              after / before,
              (now.x + other.x) / 2,
              (now.y + other.y) / 2,
              maxScale(),
            )
          : moved,
      );
    },
    { signal: life },
  );
  const lift = (ev: PointerEvent) => {
    pointers.delete(ev.pointerId);
    if (!pointers.size) view.classList.remove('is-dragging');
  };
  for (const type of ['pointerup', 'pointercancel', 'lostpointercapture'] as const)
    view.addEventListener(type, lift, { signal: life });
  view.addEventListener(
    'dblclick',
    (ev) => {
      if (dragged > 6) return;
      const at = place(ev);
      zoomStep(ev.shiftKey ? 1 / 2 : 2, at.x, at.y);
    },
    { signal: life },
  );
  view.addEventListener(
    'wheel',
    (ev) => {
      // The rule at the top of this file: the wheel is the page's unless the reader gave it here.
      if (!ev.ctrlKey && document.activeElement !== view) return;
      const unit = ev.deltaMode === 1 ? 16 : ev.deltaMode === 2 ? vp.h : 1;
      const factor = Math.exp(Math.max(-1, Math.min(1, (-ev.deltaY * unit) / 400)));
      const at = place(ev);
      const to = zoomAbout(p, shown, vp, factor, at.x, at.y, maxScale());
      const stuck = sameView(to, shown);
      // Ctrl with the wheel is also the browser's own zoom: over the sheet it is never that.
      if (ev.ctrlKey || !stuck) ev.preventDefault();
      if (!stuck) jump(to);
    },
    { passive: false, signal: life },
  );

  // ------------------------------ the rest of its life ------------------------------
  let describing = false;
  again.addEventListener(
    'click',
    () => {
      if (describing) return;
      if (!store.missing) {
        store.retry();
        invalidate();
        return;
      }
      // The library says it has no such tile, of a pyramid it described itself: the description
      // in hand is out of date (the sheet was read in again, and its tiles' addresses carry a new
      // version). Ask for it once more, and start from nothing with the new one.
      describing = true;
      void describe(opts, life).then((got) => {
        describing = false;
        if (closed) return;
        if ('pyramid' in got) {
          p = got.pyramid;
          store.reset();
          askedFor = null;
          animation = null;
          shown = whole
            ? fitView(p, vp, shown.rotation, maxScale())
            : clampView(p, shown, vp, maxScale());
        } else {
          // No new description: say why (busy, or one this view refuses) in the notice itself.
          // The tiles are not asked for again from a description known to be out of date.
          troubleText.textContent = got.text || SHEET_TROUBLE_TEXT;
        }
        invalidate();
      });
    },
    { signal: life },
  );
  picture.addEventListener(
    'load',
    () => {
      askAgain = true;
      invalidate();
    },
    { signal: life },
  );
  document.addEventListener(
    'fullscreenchange',
    () => {
      fullButton.setAttribute('aria-pressed', String(document.fullscreenElement === root));
    },
    { signal: life },
  );
  // The system's own high-contrast colours replace the palette's without the palette changing.
  for (const query of ['(forced-colors: active)', '(prefers-contrast: more)']) {
    try {
      globalThis.matchMedia(query).addEventListener(
        'change',
        () => {
          readColours();
          invalidate();
        },
        { signal: life },
      );
    } catch {
      // A browser without the query has no such change to tell of.
    }
  }
  // A window moved to a denser screen, or the browser's own zoom: the canvas is measured again.
  globalThis.addEventListener('resize', measure, { signal: life });
  const sizes = new ResizeObserver(measure);
  const forget = opts.theme?.onChange(() => {
    readColours();
    invalidate();
  });

  /** The end, by the Close button or with the page: nothing is left running or held. */
  const end = () => {
    if (closed) return;
    closed = true;
    opts.life.removeEventListener('abort', end);
    ac.abort();
    cancelAnimationFrame(frame);
    clearTimeout(liveTimer);
    clearTimeout(settleTimer);
    sizes.disconnect();
    forget?.();
    store.destroy();
    pointers.clear();
    disengage();
    picture.loading = wasLoading;
    // A canvas keeps its bitmap while anything refers to it: give the memory back now.
    canvas.width = 0;
    canvas.height = 0;
    if (document.fullscreenElement === root) void document.exitFullscreen().catch(() => undefined);
  };
  const close = () => {
    end();
    from.restore();
  };
  opts.life.addEventListener('abort', end, { once: true });

  const had = slot.contains(document.activeElement);
  slot.replaceChildren(root);
  readColours();
  sizes.observe(view);
  // Measured, and so drawn, now: the preview is on the canvas before the reader sees the canvas.
  measure();
  if (had) view.focus({ preventScroll: true });
  return true;
}
