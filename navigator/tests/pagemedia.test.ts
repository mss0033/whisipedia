// A page's own recordings and films: what the sanitiser keeps of <audio> and <video>, and the
// players built from its list (ui/pagemedia.ts). jsdom has no media pipeline: playback is stubbed.
import { afterEach, describe, expect, it, vi } from 'vitest';
import { MEDIA_ROLE, type MediaSlot, ROLE_ATTR, sanitizeDocumentHtml } from '../src/core/links.ts';
import { emptyPageNotice } from '../src/pages/document.ts';
import { cueText, MAX_PLAYERS, mountPageMedia, pickSource, whyNot } from '../src/ui/pagemedia.ts';

const ctx = { sourceId: 'site', nativeId: 'page', links: [] };
const A = '/v1/assets/site/1';
const clean = (html: string) => {
  const out = sanitizeDocumentHtml(html, ctx);
  const host = document.createElement('div');
  host.appendChild(out.fragment);
  document.body.replaceChildren(host);
  return { host, ...out };
};

function stubPlayback(media: HTMLMediaElement, duration = 120) {
  let paused = true;
  Object.defineProperty(media, 'paused', { get: () => paused, configurable: true });
  Object.defineProperty(media, 'duration', { get: () => duration, configurable: true });
  media.play = vi.fn(async () => {
    paused = false;
    media.dispatchEvent(new Event('play'));
  });
  media.pause = vi.fn(() => {
    paused = true;
    media.dispatchEvent(new Event('pause'));
  });
  media.load = vi.fn();
}

const key = (el: Element, k: string) =>
  el.dispatchEvent(new KeyboardEvent('keydown', { key: k, bubbles: true, cancelable: true }));

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  document.body.replaceChildren();
});

describe('the sanitiser and a page’s recordings', () => {
  it('keeps a recording the library holds as a slot, with nothing of the page’s element', () => {
    const { host, media, stats } = clean(
      `<p>Listen:</p><audio class="x" controls autoplay loop preload="auto" onplay="alert(1)"
         onerror="alert(2)" style="position:fixed" src="${A}/songs/silent-e.mp3%3F_%3D1">
         No audio here. <a href="https://evil.example/x.mp3">get it</a><script>alert(3)</script>
       </audio>`,
    );
    expect(media).toHaveLength(1);
    const slot = media[0]!;
    expect(slot.kind).toBe('audio');
    expect(slot.sources).toEqual([{ path: `${A}/songs/silent-e.mp3%3F_%3D1`, type: '' }]);
    expect(slot.name).toBe('silent-e.mp3');
    // On the page: a box of the sanitiser's own with a plain link to save the file, and no element
    // that plays, no handler, no fallback markup from the page.
    expect(host.querySelectorAll('audio, video, source, track, script')).toHaveLength(0);
    expect(slot.el.getAttribute(ROLE_ATTR)).toBe(MEDIA_ROLE);
    expect(slot.el.isConnected).toBe(true);
    expect(slot.el.getAttributeNames()).toEqual([ROLE_ATTR]);
    const link = slot.el.querySelector('a')!;
    expect(link.getAttribute('href')).toBe(`${A}/songs/silent-e.mp3%3F_%3D1`);
    expect(link.getAttribute('download')).toBe('silent-e.mp3');
    expect(host.innerHTML).not.toMatch(/autoplay|onplay|onerror|evil\.example|alert/);
    expect(stats.removed).toBe(0);
  });

  it('takes only library addresses from <source> and <track>, in the page’s order', () => {
    const { media } = clean(
      `<video autoplay muted poster="${A}/card.png" src="https://cdn.example/a.mp4">
         <source src="//cdn.example/b.mp4" type="video/mp4">
         <source src="${A}/clip.mp4" type='video/mp4; codecs="avc1.42E01E, mp4a.40.2"'>
         <source src="${A}/clip.webm" type="video/webm">
         <source src="${A}/clip.webm" type="video/webm">
         <source src="${A}/clip.ogv" type="<script>">
         <source src="javascript:alert(1)">
         <source src="data:video/mp4;base64,AAAA">
         <source src="blob:https://x/1">
         <source src="/v1/search?q=x">
         <source src="/v1/assets/../search">
         <source src="/v1/assets/%2e%2e/search">
         <track kind="captions" srclang="en" label="  English   captions " src="${A}/clip.en.vtt" default>
         <track kind="subtitles" srclang="fr" src="${A}/clip.fr.vtt">
         <track kind="captions" srclang="de" src="https://cdn.example/de.vtt">
         <track kind="metadata" src="${A}/meta.vtt">
         <track kind="chapters" src="${A}/chapters.vtt">
         <track kind="captions" srclang="x y<z" src="${A}/odd.vtt">
       </video>`,
    );
    expect(media).toHaveLength(1);
    const slot = media[0]!;
    expect(slot.kind).toBe('video');
    expect(slot.sources).toEqual([
      { path: `${A}/clip.mp4`, type: 'video/mp4; codecs="avc1.42E01E, mp4a.40.2"' },
      { path: `${A}/clip.webm`, type: 'video/webm' },
      { path: `${A}/clip.ogv`, type: '' },
    ]);
    expect(slot.tracks).toEqual([
      { path: `${A}/clip.en.vtt`, kind: 'captions', lang: 'en', label: 'English captions' },
      { path: `${A}/clip.fr.vtt`, kind: 'subtitles', lang: 'fr', label: '' },
      { path: `${A}/odd.vtt`, kind: 'captions', lang: '', label: '' },
    ]);
    expect(slot.poster).toBe(`${A}/card.png`);
  });

  it('drops a recording with no library address, as before', () => {
    for (const html of [
      '<audio controls autoplay src="https://radio.example/live.mp3"></audio>',
      '<audio controls></audio>',
      '<video><source src="//cdn.example/a.mp4"><track src="https://x/y.vtt"></video>',
      '<audio src="/v1/files/wsp%3Ax"></audio>',
      `<audio src="${A}\\..\\x.mp3"></audio>`,
      `<audio class="hiddenStructure" src="${A}/a.mp3"></audio>`,
    ]) {
      const { host, media, stats } = clean(`<p>a</p>${html}<p>b</p>`);
      expect(media, html).toEqual([]);
      expect(host.querySelectorAll(`audio, video, [${ROLE_ATTR}]`), html).toHaveLength(0);
      expect(stats.removed, html).toBe(1);
    }
    // <source> and <track> on their own are still nothing.
    const { host, media } = clean(`<source src="${A}/a.mp3"><track src="${A}/a.vtt"><p>x</p>`);
    expect(media).toEqual([]);
    expect(host.innerHTML).toBe('<p>x</p>');
  });

  it('a page cannot give itself the players’ role', () => {
    const { host, media } = clean(
      `<div data-wsp-role="media" data-src="https://evil.example/a.mp3" data-kind="audio">fake</div>
       <div data-wsp-role="thread">kept</div>`,
    );
    expect(media).toEqual([]);
    expect(host.querySelectorAll(`[${ROLE_ATTR}="${MEDIA_ROLE}"]`)).toHaveLength(0);
    expect(host.querySelectorAll(`[${ROLE_ATTR}="thread"]`)).toHaveLength(1);
    expect(host.innerHTML).not.toContain('evil.example');
  });

  it('reads a bounded number of sources and tracks from one element', () => {
    const many = Array.from({ length: 50 }, (_, i) => `<source src="${A}/s${i}.mp3">`).join('');
    const tracks = Array.from(
      { length: 50 },
      (_, i) => `<track kind="captions" src="${A}/t${i}.vtt">`,
    ).join('');
    const { media } = clean(`<audio>${many}${tracks}</audio>`);
    expect(media[0]!.sources).toHaveLength(6);
    expect(media[0]!.tracks).toHaveLength(8);
  });
});

describe('pickSource', () => {
  const can = (t: string) => (t.startsWith('video/webm') ? 'probably' : '');
  it('takes the first source the browser does not rule out', () => {
    expect(
      pickSource(
        [
          { path: '/a.mp4', type: 'video/mp4' },
          { path: '/a.webm', type: 'video/webm' },
          { path: '/a.ogv', type: '' },
        ],
        can,
      )?.path,
    ).toBe('/a.webm');
    expect(pickSource([{ path: '/a.bin', type: '' }], can)?.path).toBe('/a.bin');
    expect(pickSource([{ path: '/a.mp4', type: 'video/mp4' }], can)).toBeNull();
    expect(pickSource([], can)).toBeNull();
  });
});

describe('whyNot', () => {
  const answer = (status: number, body?: unknown) =>
    vi.fn(async () => new Response(body === undefined ? null : JSON.stringify(body), { status }));
  it('tells a file the archive lacks from one too large, one busy and one unplayable', async () => {
    const gone = answer(404, { error: { code: 'asset_not_found', message: 'no' } });
    expect(await whyNot('/v1/assets/s/1/a.mp3', undefined, gone as unknown as typeof fetch)).toBe(
      'missing',
    );
    const [url, init] = gone.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe('/v1/assets/s/1/a.mp3');
    expect(init.headers).toEqual({ Range: 'bytes=0-0' }); // its first byte, not the file
    expect(init.redirect).toBe('error');
    expect(init.credentials).toBe('same-origin');
    const large = answer(404, { error: { code: 'asset_too_large', message: 'big' } });
    expect(await whyNot('/x', undefined, large as unknown as typeof fetch)).toBe('large');
    expect(await whyNot('/x', undefined, answer(404) as unknown as typeof fetch)).toBe('missing');
    expect(await whyNot('/x', undefined, answer(503) as unknown as typeof fetch)).toBe('busy');
    expect(await whyNot('/x', undefined, answer(206) as unknown as typeof fetch)).toBe(
      'unsupported',
    );
    expect(await whyNot('/x', undefined, answer(500) as unknown as typeof fetch)).toBe('network');
    // An empty entry answers 416: there is nothing of it to play.
    expect(await whyNot('/x', undefined, answer(416) as unknown as typeof fetch)).toBe('missing');
    const down = vi.fn(async () => {
      throw new TypeError('failed');
    });
    expect(await whyNot('/x', undefined, down as unknown as typeof fetch)).toBe('network');
  });
});

describe('cueText', () => {
  it('is the cue’s words without its markup', () => {
    expect(cueText('<v Pilot>Steady   as she <i>goes</i>.</v>')).toBe('Steady as she goes.');
    expect(cueText('<img src=x onerror=alert(1)>hello')).toBe('hello');
    expect(cueText('if 1 < 2 and 3 > 2')).toBe('if 1 < 2 and 3 > 2'); // not every < is a tag
  });
});

describe('the players', () => {
  const slotsOf = (html: string): { host: HTMLElement; slots: MediaSlot[] } => {
    const { host, media } = clean(html);
    return { host, slots: media };
  };
  const audio = `<audio autoplay src="${A}/tone.mp3"></audio>`;

  it('builds a labelled group of real controls and asks for nothing until wanted', () => {
    const { slots } = slotsOf(audio);
    const [el] = mountPageMedia(slots);
    expect(el).toBe(slots[0]!.el);
    expect(el!.getAttribute('role')).toBe('group');
    expect(el!.getAttribute('aria-label')).toBe('Recording: tone.mp3');
    const media = el!.querySelector('audio')!;
    expect(media.getAttribute('preload')).toBe('metadata');
    // No file yet (no way to tell what is in view here): nothing was asked of the library.
    expect(media.hasAttribute('src')).toBe(false);
    for (const attr of ['autoplay', 'loop', 'controls', 'onplay'])
      expect(media.hasAttribute(attr), attr).toBe(false);
    expect(media.autoplay).toBe(false);
    const names = Array.from(el!.querySelectorAll('button, input, select, a')).map(
      (c) => c.getAttribute('aria-label') ?? c.textContent,
    );
    expect(names).toEqual(['Play', 'Position', 'Mute', 'Volume', 'Save']);
    expect(el!.querySelector('.pm-format')!.textContent).toBe('MP3');
    expect(el!.querySelector('a.pm-save')!.getAttribute('href')).toBe(`${A}/tone.mp3`);
  });

  it('plays on the button and on the keys, one player at a time', () => {
    const { slots } = slotsOf(`${audio}<audio src="${A}/second.mp3"></audio>`);
    const [first, second] = mountPageMedia(slots);
    const a = first!.querySelector('audio')!;
    const b = second!.querySelector('audio')!;
    stubPlayback(a);
    stubPlayback(b);
    const play = first!.querySelector<HTMLButtonElement>('.pm-play')!;
    play.click();
    expect(a.getAttribute('src')).toBe(`${A}/tone.mp3`); // given its file at the first press
    expect(a.paused).toBe(false);
    expect(play.getAttribute('aria-label')).toBe('Pause');
    // Starting the second pauses the first.
    key(second!.querySelector('.pm-seek')!, 'k');
    expect(b.paused).toBe(false);
    expect(a.paused).toBe(true);
    expect(play.getAttribute('aria-label')).toBe('Play');
    // Space on a button is the button's own: the group does not toggle a second time.
    const mute = second!.querySelector<HTMLButtonElement>('.pm-mute')!;
    key(mute, ' ');
    expect(b.paused).toBe(false);
    key(mute, 'm');
    expect(b.muted).toBe(true);
    expect(mute.getAttribute('aria-pressed')).toBe('true');
    // Seeking by keyboard: five seconds on the slider, ten with J and L.
    const seek = second!.querySelector<HTMLInputElement>('.pm-seek')!;
    b.currentTime = 30;
    key(seek, 'ArrowRight');
    expect(b.currentTime).toBe(35);
    key(seek, 'ArrowLeft');
    key(seek, 'j');
    expect(b.currentTime).toBe(20);
    key(seek, 'l');
    expect(b.currentTime).toBe(30);
    expect(seek.getAttribute('aria-valuetext')).toBe('0:30 of 2:00');
  });

  it('a film gets its screen, full screen and the captions the library holds', () => {
    const { slots } = slotsOf(
      `<video autoplay><source src="${A}/clip.webm" type="video/webm">
        <track kind="captions" srclang="en" label="English" src="${A}/clip.en.vtt">
        <track kind="subtitles" srclang="pt" src="${A}/clip.pt.vtt"></video>`,
    );
    // jsdom rules nothing in: say this browser plays WebM.
    vi.spyOn(HTMLMediaElement.prototype, 'canPlayType').mockReturnValue('probably');
    const [el] = mountPageMedia(slots);
    const video = el!.querySelector('video')!;
    stubPlayback(video);
    expect(el!.getAttribute('aria-label')).toBe('Film: clip.webm');
    expect(el!.querySelector('.pm-screen video')).toBe(video);
    expect(el!.querySelector('.pm-full')!.textContent).toBe('Full screen');
    const cc = el!.querySelector<HTMLSelectElement>('select.pm-cc')!;
    expect(cc.getAttribute('aria-label')).toBe('Captions');
    expect(Array.from(cc.options).map((o) => o.textContent)).toEqual([
      'Captions off',
      'English',
      'pt',
    ]);
    expect(cc.value).toBe('0'); // shown when present
    expect(el!.querySelector('.pm-cues')).not.toBeNull();
    el!.querySelector<HTMLButtonElement>('.pm-play')!.click();
    const tracks = Array.from(video.querySelectorAll('track'));
    expect(tracks.map((t) => [t.getAttribute('src'), t.getAttribute('srclang'), t.kind])).toEqual([
      [`${A}/clip.en.vtt`, 'en', 'captions'],
      [`${A}/clip.pt.vtt`, 'pt', 'subtitles'],
    ]);
  });

  it('says a format is not playable without asking for the file', () => {
    const fetcher = vi.fn();
    const { slots } = slotsOf(
      `<audio><source src="${A}/tone.ra" type="audio/x-pn-realaudio"></audio>`,
    );
    const [el] = mountPageMedia(slots, { fetcher: fetcher as unknown as typeof fetch });
    const media = el!.querySelector('audio')!;
    stubPlayback(media);
    el!.querySelector<HTMLButtonElement>('.pm-play')!.click();
    expect(media.hasAttribute('src')).toBe(false);
    expect(fetcher).not.toHaveBeenCalled();
    expect(el!.dataset.failure).toBe('unsupported');
    const notice = el!.querySelector('.pm-notice')!;
    expect(notice.getAttribute('role')).toBe('status');
    expect(notice.textContent).toContain('cannot play this recording’s format');
    expect(notice.querySelector('a')!.getAttribute('download')).toBe('tone.ra');
    expect(el!.querySelector<HTMLButtonElement>('.pm-play')!.disabled).toBe(true);
  });

  it('says a recording is missing when the library says so, and offers no dead link', async () => {
    const fetcher = vi.fn(
      async () =>
        new Response(JSON.stringify({ error: { code: 'asset_not_found', message: 'no' } }), {
          status: 404,
        }),
    );
    const { slots } = slotsOf(audio);
    const [el] = mountPageMedia(slots, { fetcher: fetcher as unknown as typeof fetch });
    const media = el!.querySelector('audio')!;
    stubPlayback(media);
    // Before the file was given to the element an error is not ours to explain.
    media.dispatchEvent(new Event('error'));
    expect(fetcher).not.toHaveBeenCalled();
    el!.querySelector<HTMLButtonElement>('.pm-play')!.click();
    media.dispatchEvent(new Event('error'));
    media.dispatchEvent(new Event('error')); // one question per failure
    await vi.waitFor(() => expect(el!.dataset.failure).toBe('missing'));
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(el!.querySelector('.pm-notice')!.textContent).toBe(
      'This recording is not in the archive: the page was saved without it.',
    );
    expect(el!.querySelector<HTMLAnchorElement>('a.pm-save')!.hidden).toBe(true);
    expect(el!.querySelector('.pm-notice a, .pm-notice button')).toBeNull();
    for (const c of el!.querySelectorAll<HTMLButtonElement | HTMLInputElement>('button, input'))
      expect(c.disabled).toBe(true);
  });

  it('a busy library can be asked again', async () => {
    const fetcher = vi.fn(async () => new Response(null, { status: 503 }));
    const { slots } = slotsOf(audio);
    const [el] = mountPageMedia(slots, { fetcher: fetcher as unknown as typeof fetch });
    const media = el!.querySelector('audio')!;
    stubPlayback(media);
    el!.querySelector<HTMLButtonElement>('.pm-play')!.click();
    media.dispatchEvent(new Event('error'));
    await vi.waitFor(() => expect(el!.dataset.failure).toBe('busy'));
    const again = el!.querySelector<HTMLButtonElement>('.pm-notice button')!;
    expect(again.textContent).toBe('Try again');
    again.click();
    expect(media.load).toHaveBeenCalledTimes(1);
    expect(el!.dataset.failure).toBeUndefined();
    expect(el!.querySelector('.pm-notice')!.textContent).toBe('');
    expect(el!.querySelector<HTMLButtonElement>('.pm-play')!.disabled).toBe(false);
  });

  it('is given its file when it comes into view, and lets it go with the page', () => {
    type Seen = Array<{ isIntersecting: boolean; target: Element }>;
    let seen: ((entries: Seen) => void) | null = null;
    const disconnect = vi.fn();
    vi.stubGlobal(
      'IntersectionObserver',
      class {
        constructor(cb: (entries: Seen) => void) {
          seen = cb;
        }
        observe() {}
        unobserve() {}
        disconnect = disconnect;
      },
    );
    const life = new AbortController();
    const { slots } = slotsOf(audio);
    const [el] = mountPageMedia(slots, { life: life.signal });
    const media = el!.querySelector('audio')!;
    stubPlayback(media);
    expect(media.hasAttribute('src')).toBe(false);
    seen!([{ isIntersecting: false, target: el! }]);
    expect(media.hasAttribute('src')).toBe(false);
    seen!([{ isIntersecting: true, target: el! }]);
    expect(media.getAttribute('src')).toBe(`${A}/tone.mp3`);
    expect(media.play).not.toHaveBeenCalled(); // in view is not playing
    el!.querySelector<HTMLButtonElement>('.pm-play')!.click();
    expect(media.paused).toBe(false);
    life.abort();
    expect(media.paused).toBe(true);
    expect(media.hasAttribute('src')).toBe(false);
    expect(media.load).toHaveBeenCalled();
  });

  it('uses no address it has not checked itself', () => {
    const { slots } = slotsOf(audio);
    const forged: MediaSlot = {
      ...slots[0]!,
      sources: [{ path: 'https://evil.example/a.mp3', type: '' }],
      tracks: [{ path: '//evil.example/a.vtt', kind: 'captions', lang: 'en', label: 'x' }],
    };
    const [el] = mountPageMedia([forged]);
    expect(el!.querySelector('audio, video')).toBeNull(); // the plain link stays
    expect(el!.innerHTML).not.toContain('evil.example');
  });
  const reply = (status: number, code?: string) =>
    new Response(code ? JSON.stringify({ error: { code, message: code } }) : null, { status });

  it('a file the archive lacks gives way to the next the page offered', async () => {
    const fetcher = vi.fn(async () => reply(404, 'asset_not_found'));
    const { slots } = slotsOf(
      `<audio><source src="${A}/song.ogg"><source src="${A}/song.mp3"></audio>`,
    );
    const [el] = mountPageMedia(slots, { fetcher: fetcher as unknown as typeof fetch });
    const media = el!.querySelector('audio')!;
    stubPlayback(media);
    el!.querySelector<HTMLButtonElement>('.pm-play')!.click();
    expect(media.getAttribute('src')).toBe(`${A}/song.ogg`);
    media.dispatchEvent(new Event('error'));
    await vi.waitFor(() => expect(media.getAttribute('src')).toBe(`${A}/song.mp3`));
    expect(el!.dataset.failure).toBeUndefined();
    expect(el!.getAttribute('aria-label')).toBe('Recording: song.mp3');
    expect(el!.querySelector('a.pm-save')!.getAttribute('href')).toBe(`${A}/song.mp3`);
    // The last one failing too is said.
    media.dispatchEvent(new Event('error'));
    await vi.waitFor(() => expect(el!.dataset.failure).toBe('missing'));
    expect(fetcher).toHaveBeenCalledTimes(2);
  });

  it('a file the library does hold is asked for once more before it is called unplayable', async () => {
    // The browser's request met a busy library (to it, a bad file); the question after it did not.
    const fetcher = vi.fn(async () => reply(206));
    const { slots } = slotsOf(audio);
    const [el] = mountPageMedia(slots, { fetcher: fetcher as unknown as typeof fetch });
    const media = el!.querySelector('audio')!;
    stubPlayback(media);
    el!.querySelector<HTMLButtonElement>('.pm-play')!.click();
    media.dispatchEvent(new Event('error'));
    await vi.waitFor(() => expect(media.load).toHaveBeenCalledTimes(1));
    expect(el!.dataset.failure).toBeUndefined();
    media.dispatchEvent(new Event('error'));
    await vi.waitFor(() => expect(el!.dataset.failure).toBe('unsupported'));
    expect(media.load).toHaveBeenCalledTimes(1);
    // Even then it can be tried again by hand.
    expect(el!.querySelector('.pm-notice button')!.textContent).toBe('Try again');
  });

  it('a recording that breaks off after it began is a failed sending, not a bad format', () => {
    const fetcher = vi.fn();
    const { slots } = slotsOf(audio);
    const [el] = mountPageMedia(slots, { fetcher: fetcher as unknown as typeof fetch });
    document.body.append(el!);
    const media = el!.querySelector('audio')!;
    stubPlayback(media);
    const play = el!.querySelector<HTMLButtonElement>('.pm-play')!;
    play.focus();
    play.click();
    media.dispatchEvent(new Event('loadedmetadata'));
    expect(el!.querySelector<HTMLInputElement>('.pm-seek')!.disabled).toBe(false);
    media.dispatchEvent(new Event('error'));
    expect(fetcher).not.toHaveBeenCalled();
    expect(el!.dataset.failure).toBe('network');
    expect(media.paused).toBe(true);
    expect(play.getAttribute('aria-label')).toBe('Play');
    expect(el!.classList.contains('is-playing')).toBe(false);
    expect(el!.querySelector('.pm-notice button')!.textContent).toBe('Try again');
    // The keyboard was on a control that is disabled now: it is on the words that say why.
    expect(document.activeElement).toBe(el!.querySelector('.pm-notice'));
  });

  it('a file with no length cannot be sought and shows only the time played', () => {
    const { slots } = slotsOf(audio);
    const [el] = mountPageMedia(slots);
    const media = el!.querySelector('audio')!;
    stubPlayback(media, Number.POSITIVE_INFINITY);
    el!.querySelector<HTMLButtonElement>('.pm-play')!.click();
    media.dispatchEvent(new Event('loadedmetadata'));
    expect(el!.querySelector<HTMLInputElement>('.pm-seek')!.disabled).toBe(true);
    expect(el!.querySelector('.pm-time')!.textContent).toBe('0:00');
  });

  it('a player inside a link is put after the link', () => {
    const { host, slots } = slotsOf(
      `<p><a href="./Other">Listen <audio src="${A}/a.mp3"></audio></a></p>`,
    );
    const [el] = mountPageMedia(slots);
    expect(el!.closest('a')).toBeNull();
    expect(host.querySelector('a')!.nextElementSibling).toBe(el);
    expect(host.querySelector('a .pm')).toBeNull();
  });

  it('a film’s still picture and captions are asked for with the film, not before', () => {
    const { slots } = slotsOf(
      `<video poster="${A}/card.png" src="${A}/clip.webm"><track kind="captions" src="${A}/c.vtt"></video>`,
    );
    const [el] = mountPageMedia(slots);
    const video = el!.querySelector('video')!;
    stubPlayback(video);
    expect(video.hasAttribute('poster')).toBe(false);
    expect(video.querySelector('track')).toBeNull();
    // Captions turned off before the film was asked for stay off.
    const cc = el!.querySelector<HTMLSelectElement>('select.pm-cc')!;
    cc.value = '';
    cc.dispatchEvent(new Event('change'));
    el!.querySelector<HTMLButtonElement>('.pm-play')!.click();
    expect(video.getAttribute('poster')).toBe(`${A}/card.png`);
    expect(video.querySelectorAll('track')).toHaveLength(1);
    const modes = Array.from(video.textTracks ?? []).map((t) => t.mode);
    expect(modes.every((m) => m === 'disabled')).toBe(true);
  });

  it('builds a bounded number of players; the rest stay links, and none is built twice', () => {
    const many = Array.from(
      { length: MAX_PLAYERS + 5 },
      (_, i) => `<audio src="${A}/n${i}.mp3"></audio>`,
    ).join('');
    const { host, slots } = slotsOf(many);
    expect(slots).toHaveLength(MAX_PLAYERS + 5);
    mountPageMedia(slots);
    mountPageMedia(slots);
    expect(host.querySelectorAll('.pm')).toHaveLength(MAX_PLAYERS);
    expect(host.querySelectorAll('audio')).toHaveLength(MAX_PLAYERS);
    expect(host.querySelectorAll(`[${ROLE_ATTR}="${MEDIA_ROLE}"] > a[download]`)).toHaveLength(5);
    expect(host.querySelectorAll('.pm-play')).toHaveLength(MAX_PLAYERS);
    // A page already left builds none.
    const gone = new AbortController();
    gone.abort();
    const later = slotsOf(audio);
    mountPageMedia(later.slots, { life: gone.signal });
    expect(later.host.querySelector('.pm')).toBeNull();
  });

  it('a page that is a heading and a recording is not called empty', () => {
    const html = `<h1>Silent E</h1><audio src="${A}/silent-e.mp3"></audio>`;
    const { seen } = clean(html);
    expect(seen.recordings).toBe(1);
    expect(emptyPageNotice(html, 'Silent E', null, seen)).toBeNull();
    expect(emptyPageNotice(html, 'Silent E', null)).toBeNull(); // counted by parsing, too
    const remote = '<h1>Silent E</h1><audio src="https://x.example/a.mp3"></audio>';
    expect(emptyPageNotice(remote, 'Silent E', null, clean(remote).seen)).not.toBeNull();
  });
});
