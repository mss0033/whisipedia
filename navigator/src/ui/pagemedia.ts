/**
 * Players for the recordings and films an archived page embeds (a site's own `<audio>` and
 * `<video>`), when the library holds the file. The sanitiser (core/links.ts) decides what may play
 * and hands over a list of slots; nothing here reads the page to find players, and every address
 * is checked again before it is used. The file streams from the asset route with range requests.
 *
 * The player wraps the browser's own element with controls drawn from the palette's tokens (the
 * Screening Room's period skins in ui/player.ts are for a document's own film, with its own page).
 * Nothing starts by itself: no autoplay, and the file is not asked for until the player comes into
 * view (then only its first bytes: `preload="metadata"`). One player plays at a time.
 *
 * Keys, with focus anywhere in a player: Space or K play/pause (Space on a button is that button's),
 * J and L skip 10 s, Left and Right 5 s on the position slider, M mutes, F fills the screen (film).
 */
import { h } from '../core/dom.ts';
import { allowedImagePath, assetName, type MediaSlot, type MediaSource } from '../core/links.ts';
import { clock, formatLabel } from '../core/media.ts';

const SKIP = 10;
const STEP = 5;
/** How far outside the window a player is made ready. */
const NEAR = '300px';
/** Players built on one page; recordings beyond that stay plain links to save (a page of thousands). */
export const MAX_PLAYERS = 40;

/** Why a recording does not play, in the player's words. */
export type MediaFailure =
  | 'missing' // the archive does not hold the file (404)
  | 'large' // it holds it, larger than the library reads out of an archive
  | 'busy' // 503
  | 'network' // the request failed
  | 'unsupported'; // the file is there; this browser cannot play its format

export interface PageMediaOptions {
  /** Ends with the page: playback stops and the file is let go. */
  life?: AbortSignal | undefined;
  fetcher?: typeof fetch | undefined;
}

/** The one player playing: starting another pauses it. */
let playing: HTMLMediaElement | null = null;

/**
 * The first source this browser may be able to play: one whose type it does not rule out, or one
 * that names no type. Null when every source names a type the browser cannot play.
 */
export function pickSource(
  sources: readonly MediaSource[],
  canPlay: (type: string) => string,
): MediaSource | null {
  for (const s of sources) if (!s.type || canPlay(s.type) !== '') return s;
  return null;
}

/**
 * Ask the library why a file did not play: one request for its first byte, made only after the
 * browser gave up on it. The body is never read past the error message.
 */
export async function whyNot(
  path: string,
  life: AbortSignal | undefined,
  fetcher: typeof fetch = fetch,
): Promise<MediaFailure> {
  const stopper = new AbortController();
  const onEnd = () => stopper.abort();
  life?.addEventListener('abort', onEnd, { once: true });
  try {
    const r = await fetcher(path, {
      headers: { Range: 'bytes=0-0' },
      credentials: 'same-origin',
      redirect: 'error', // a file never redirects; a redirect could leave our origin
      signal: stopper.signal,
    });
    if (r.status === 404 || r.status === 410) {
      let code = '';
      try {
        code = String(((await r.json()) as { error?: { code?: unknown } }).error?.code ?? '');
      } catch {
        // no message: just gone
      }
      return code === 'asset_too_large' ? 'large' : 'missing';
    }
    if (r.status === 416) return 'missing'; // an empty entry: there is nothing of it to play
    if (r.status === 503 || r.status === 429) return 'busy';
    return r.ok ? 'unsupported' : 'network';
  } catch {
    return 'network';
  } finally {
    life?.removeEventListener('abort', onEnd);
    stopper.abort(); // whatever is left of the answer is not wanted
  }
}

function sentence(why: MediaFailure, film: boolean): string {
  const what = film ? 'film' : 'recording';
  switch (why) {
    case 'missing':
      return `This ${what} is not in the archive: the page was saved without it.`;
    case 'large':
      return `This ${what} is in the archive, but it is too large for the library to play from there.`;
    case 'busy':
      return 'The library is busy just now.';
    case 'network':
      return `The ${what} could not be loaded.`;
    case 'unsupported':
      return `Your browser cannot play this ${what}’s format.`;
  }
}

/** A cue's words without its WebVTT markup (`<v Speaker>`, `<i>`, timestamps), for a browser that
 * cannot say them itself (`cueWords`). */
export function cueText(raw: string): string {
  return raw
    .replace(/<\/?[a-z0-9][^<>]*>/gi, '')
    .replace(/[ \t]+/g, ' ')
    .trim();
}

/** What a cue says: the browser's own reading of it (entities and tags resolved), as plain text. */
function cueWords(cue: TextTrackCue): string {
  const vtt = cue as VTTCue;
  try {
    const parsed = vtt.getCueAsHTML?.().textContent;
    if (typeof parsed === 'string') return parsed.replace(/[ \t]+/g, ' ').trim();
  } catch {
    // an old browser: the text as written, tags taken out
  }
  return cueText(vtt.text ?? '');
}

/**
 * Build the players for a page's slots (the first `MAX_PLAYERS`; the rest keep their plain link).
 * Returns the slots' elements, in order.
 */
export function mountPageMedia(
  slots: readonly MediaSlot[],
  opts: PageMediaOptions = {},
): HTMLElement[] {
  if (opts.life?.aborted) return slots.map((s) => s.el);
  // One watcher for the page's players: each is given its file when it comes near the window.
  const waiting = new Map<Element, () => void>();
  const Watcher = (globalThis as { IntersectionObserver?: typeof IntersectionObserver })
    .IntersectionObserver;
  const watcher = Watcher
    ? new Watcher(
        (entries) => {
          for (const e of entries) {
            if (!e.isIntersecting) continue;
            const ready = waiting.get(e.target);
            waiting.delete(e.target);
            watcher?.unobserve(e.target);
            ready?.();
          }
        },
        { rootMargin: NEAR },
      )
    : null;
  opts.life?.addEventListener(
    'abort',
    () => {
      watcher?.disconnect();
      waiting.clear();
    },
    { once: true },
  );
  return slots.map((slot, i) => {
    if (i >= MAX_PLAYERS) return slot.el;
    return mount(slot, opts, (el, attach) => {
      if (!watcher) return; // cannot tell what is in view: at the first press of Play
      waiting.set(el, attach);
      watcher.observe(el);
    });
  });
}

function mount(
  slot: MediaSlot,
  opts: PageMediaOptions,
  whenNear: (el: Element, attach: () => void) => void,
): HTMLElement {
  const film = slot.kind === 'video';
  const el = slot.el;
  if (el.classList.contains('pm')) return el; // built already
  // Checked again here: the list is the sanitiser's, but an address is never used on its word alone.
  const sources = slot.sources.filter((s) => allowedImagePath(s.path) === s.path);
  const tracks = slot.tracks.filter((t) => allowedImagePath(t.path) === t.path);
  const poster = slot.poster && allowedImagePath(slot.poster) === slot.poster ? slot.poster : null;
  if (!sources.length) return el; // the plain link stays
  // A player inside a link would follow the link at every press of Play: it goes after the link.
  el.closest('a')?.after(el);

  const media = (film ? h('video') : h('audio')) as HTMLMediaElement;
  media.preload = 'metadata';
  if (film) media.setAttribute('playsinline', '');
  const canPlay = (t: string) => {
    try {
      return media.canPlayType(t);
    } catch {
      return 'maybe';
    }
  };
  // The files to try, in the page's order: those the browser does not rule out. An archive often
  // holds one of a page's alternatives only, so a file that is not there gives way to the next.
  const candidates = sources.filter((s) => !s.type || canPlay(s.type) !== '');
  let turn = 0;
  let file = candidates[0] ?? sources[0]!;
  let name = assetName(file.path);

  const play = h('button', { type: 'button', class: 'btn pm-play', 'aria-label': 'Play' }, '▶');
  const seek = h('input', {
    type: 'range',
    class: 'pm-seek',
    min: '0',
    max: '0',
    step: '1',
    value: '0',
    disabled: '',
    'aria-label': 'Position',
    'aria-valuetext': '0:00',
  });
  const time = h('span', { class: 'pm-time' }, '0:00');
  const mute = h(
    'button',
    { type: 'button', class: 'btn pm-mute', 'aria-pressed': 'false' },
    'Mute',
  );
  const volume = h('input', {
    type: 'range',
    class: 'pm-volume',
    min: '0',
    max: '100',
    step: '5',
    value: '100',
    'aria-label': 'Volume',
  });
  const captions = tracks.length
    ? h(
        'select',
        { class: 'pm-cc', 'aria-label': 'Captions' },
        h('option', { value: '' }, 'Captions off'),
        tracks.map((t, i) =>
          h(
            'option',
            { value: String(i), selected: i === 0 ? '' : undefined },
            t.label || t.lang || `Captions ${i + 1}`,
          ),
        ),
      )
    : null;
  const full = film ? h('button', { type: 'button', class: 'btn pm-full' }, 'Full screen') : null;
  const save = h('a', { class: 'pm-save' }, 'Save');
  // Not paragraphs: the page's translation takes paragraphs for the page's own words.
  const cues = tracks.length
    ? h('div', { class: 'pm-cues', lang: tracks[0]!.lang || undefined })
    : null;
  // Always there, empty until there is something to say: a status that appears with its words
  // already in it is not reliably read out.
  const notice = h('div', { class: 'pm-notice', role: 'status', tabindex: '-1' });
  const fileName = h('span', { class: 'pm-file' });
  const format = h('span', { class: 'pm-format' });
  const label = h('div', { class: 'pm-name' }, fileName, ' ', format);
  const bar = h('div', { class: 'pm-bar' }, play, seek, time, mute, volume, captions, full, save);

  /** Name the player for the file in hand, which need not be the first the page listed. */
  const named = () => {
    name = assetName(file.path);
    media.setAttribute('aria-label', name);
    el.setAttribute('aria-label', `${film ? 'Film' : 'Recording'}: ${name}`);
    save.setAttribute('href', file.path);
    save.setAttribute('download', name);
    fileName.textContent = name;
    format.textContent = formatLabel(file.type, name);
  };
  named();

  el.classList.add('pm', film ? 'pm-video' : 'pm-audio');
  el.setAttribute('role', 'group');
  el.replaceChildren(
    ...(film ? [h('div', { class: 'pm-screen' }, media)] : [media]),
    ...(cues ? [cues] : []),
    bar,
    label,
    notice,
  );

  /** The length, when the file says one (a stream without one cannot be sought). */
  const total = () => (Number.isFinite(media.duration) && media.duration > 0 ? media.duration : 0);
  let dragging = false;
  let broken = false;
  let attached = false;
  let known = false; // the file's metadata arrived: it is there and it is a recording
  let retried = false;
  const show = () => {
    const at = media.currentTime || 0;
    const all = total();
    time.textContent = all ? `${clock(at)} / ${clock(all)}` : clock(at);
    seek.max = String(Math.floor(all));
    seek.disabled = broken || !all;
    if (!dragging) seek.value = String(Math.floor(at));
    seek.setAttribute('aria-valuetext', all ? `${clock(at)} of ${clock(all)}` : clock(at));
  };
  const controls = [play, mute, volume, ...(captions ? [captions] : []), ...(full ? [full] : [])];

  const mend = () => {
    broken = false;
    el.classList.remove('is-broken');
    delete el.dataset.failure;
    for (const c of controls) c.disabled = false;
    save.hidden = false;
    notice.replaceChildren();
    show();
  };
  const fail = (why: MediaFailure) => {
    const held = el.contains(document.activeElement);
    broken = true;
    media.pause();
    stopped();
    el.classList.add('is-broken');
    el.dataset.failure = why;
    for (const c of controls) c.disabled = true;
    seek.disabled = true;
    const gone = why === 'missing' || why === 'large';
    save.hidden = gone; // nothing to save: the library would answer the link the same way
    notice.replaceChildren(sentence(why, film));
    if (why === 'unsupported')
      notice.append(
        ' ',
        h('a', { href: file.path, download: name }, 'Save it'),
        ' to open it in a player of your own.',
      );
    if (!gone && candidates.length) {
      const again = h('button', { type: 'button', class: 'btn btn-small' }, 'Try again');
      again.addEventListener('click', () => {
        mend();
        retried = false;
        media.load();
        play.focus();
      });
      notice.append(' ', again);
    }
    // The control that had the keyboard is disabled now: the words that say why take it.
    if (held) notice.focus();
  };

  const useTracks = () => {
    const on = captions?.value ?? '';
    Array.from(media.textTracks ?? []).forEach((t, i) => {
      t.mode = String(i) === on ? 'hidden' : 'disabled';
    });
    if (cues) {
      cues.textContent = '';
      const lang = on ? tracks[Number(on)]?.lang : '';
      if (lang) cues.lang = lang;
    }
  };

  /** Give the element its file. Until then nothing has been asked of the library. */
  const attach = () => {
    if (attached || broken || opts.life?.aborted) return;
    attached = true;
    if (!candidates.length) {
      fail('unsupported'); // every source names a type this browser cannot play: nothing to ask for
      return;
    }
    if (poster) media.setAttribute('poster', poster);
    tracks.forEach((t, i) => {
      const track = h('track', { kind: t.kind, src: t.path, label: t.label || t.lang });
      if (t.lang) track.setAttribute('srclang', t.lang);
      media.append(track);
      const list = track.track as TextTrack | undefined;
      // Hidden, not showing: the words go in the player's own line, in the palette's colours.
      list?.addEventListener('cuechange', () => {
        if (!cues || captions?.value !== String(i)) return;
        cues.textContent = Array.from(list.activeCues ?? [])
          .map(cueWords)
          .join('\n');
      });
    });
    useTracks(); // as the reader has set it, which may already be "off"
    media.src = file.path;
  };

  const toggle = () => {
    if (broken) return;
    attach();
    if (broken) return;
    if (media.paused) void media.play()?.catch(() => undefined);
    else media.pause();
  };
  const jump = (to: number) => {
    if (broken || !total()) return;
    media.currentTime = Math.min(total(), Math.max(0, to));
    show();
  };

  play.addEventListener('click', toggle);
  seek.addEventListener('pointerdown', () => {
    dragging = true;
  });
  // A press that moves nothing fires no "change": the slider must not stay held.
  for (const end of ['pointerup', 'pointercancel', 'blur'])
    seek.addEventListener(end, () => {
      dragging = false;
    });
  seek.addEventListener('change', () => {
    dragging = false;
    jump(Number(seek.value));
  });
  seek.addEventListener('input', () => {
    if (total()) time.textContent = `${clock(Number(seek.value))} / ${clock(total())}`;
  });
  seek.addEventListener('keydown', (ev) => {
    // Five seconds a press, whatever the file's length (a slider's own step is one second here).
    if (ev.key !== 'ArrowLeft' && ev.key !== 'ArrowRight') return;
    if (ev.ctrlKey || ev.altKey || ev.metaKey) return;
    ev.preventDefault();
    ev.stopPropagation();
    jump(media.currentTime + (ev.key === 'ArrowLeft' ? -STEP : STEP));
  });
  volume.addEventListener('input', () => {
    media.volume = Number(volume.value) / 100;
    media.muted = false;
  });
  mute.addEventListener('click', () => {
    media.muted = !media.muted;
  });
  captions?.addEventListener('change', useTracks);
  full?.addEventListener('click', () => {
    // The whole player, not the picture alone: the picture has no controls of its own.
    if (document.fullscreenElement) void document.exitFullscreen?.();
    else void el.requestFullscreen?.()?.catch(() => undefined);
  });

  media.addEventListener('loadedmetadata', () => {
    known = true;
    show();
  });
  media.addEventListener('durationchange', show);
  media.addEventListener('timeupdate', show);
  media.addEventListener('play', () => {
    if (playing && playing !== media) playing.pause();
    playing = media;
    play.textContent = '❚❚';
    play.setAttribute('aria-label', 'Pause');
    el.classList.add('is-playing');
  });
  function stopped(): void {
    if (playing === media) playing = null;
    play.textContent = '▶';
    play.setAttribute('aria-label', 'Play');
    el.classList.remove('is-playing');
  }
  media.addEventListener('pause', stopped);
  media.addEventListener('ended', stopped);
  media.addEventListener('volumechange', () => {
    mute.setAttribute('aria-pressed', String(media.muted));
    if (!media.muted) volume.value = String(Math.round(media.volume * 100));
  });
  media.addEventListener('error', () => {
    if (broken || !attached || opts.life?.aborted) return;
    broken = true; // one question per failure
    // A file that had begun (its metadata arrived) is there and is a recording: what failed is the
    // sending of it (the library was busy, the connection broke). The same for the browser's own
    // "network" verdict.
    if (known || media.error?.code === 2) {
      fail('network');
      return;
    }
    // Else the browser says only that it failed. Ask the library which it was: a file it does not
    // hold (the commonest: a site archived without its recordings) or a format this browser lacks.
    const asked = file;
    void whyNot(asked.path, opts.life, opts.fetcher).then((why) => {
      if (opts.life?.aborted || file !== asked) return;
      const next = candidates[turn + 1];
      if ((why === 'missing' || why === 'large' || (why === 'unsupported' && retried)) && next) {
        // The page offered another file: try it before saying anything.
        turn += 1;
        file = next;
        retried = false;
        named();
        broken = false;
        media.src = file.path;
        return;
      }
      if (why === 'unsupported' && !retried) {
        // The library has the file after all: it may only have been busy when the browser asked
        // (a refusal looks like a bad file to it). Once more before calling it unplayable.
        retried = true;
        broken = false;
        media.load();
        return;
      }
      fail(why);
    });
  });

  el.addEventListener('keydown', (ev) => {
    if (ev.ctrlKey || ev.altKey || ev.metaKey || ev.defaultPrevented) return;
    const t = ev.target;
    if (t instanceof HTMLSelectElement || t instanceof HTMLAnchorElement) return;
    const k = ev.key.toLowerCase();
    const letter = k === 'k' || k === 'j' || k === 'l' || k === 'm' || k === 'f';
    if (t instanceof HTMLInputElement && !letter) return;
    // Space and Enter on a button are that button's own.
    if ((k === ' ' || k === 'enter') && t instanceof HTMLButtonElement) return;
    let handled = true;
    if (k === ' ' || k === 'k') toggle();
    else if (k === 'j') jump(media.currentTime - SKIP);
    else if (k === 'l') jump(media.currentTime + SKIP);
    else if (k === 'm') mute.click();
    else if (k === 'f' && full) full.click();
    else handled = false;
    if (handled) ev.preventDefault();
  });

  whenNear(el, attach);
  opts.life?.addEventListener(
    'abort',
    () => {
      media.pause();
      if (playing === media) playing = null;
      if (attached) {
        // Let the file go: an element that keeps its address keeps its connection.
        media.removeAttribute('src');
        media.removeAttribute('poster');
        for (const t of Array.from(media.querySelectorAll('track'))) t.remove();
        try {
          media.load();
        } catch {
          // nothing to stop
        }
      }
    },
    { once: true },
  );
  show();
  return el;
}
