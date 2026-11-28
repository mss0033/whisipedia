/**
 * A page's own recordings and films (ui/pagemedia.ts), on the mock library's fixtures: a tone made
 * in code as a WAV, a short WebM film with captions, and files that do not play (mock/files.ts
 * `MEDIA`, mock/data.ts "media-shelf" and "media-gaps"). Real decoding in a real Chromium, by
 * ranges, nothing from outside our origin (the offline guard of fixtures.ts fails the test).
 */
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import AxeBuilder from '@axe-core/playwright';
import type { Locator, Page } from '@playwright/test';
import { expect, test } from './fixtures.ts';
import type { Navigator } from './support/navigator.ts';

test.skip(({ target }) => target !== 'mock', 'the fixtures are the mock library’s');

const SHELF = 'wsp://openstax/media-shelf';
const GAPS = 'wsp://openstax/media-gaps';
/** Set WSP_MEDIA_SHOTS to a directory to keep a screenshot of the players in each palette. */
const SHOTS = process.env.WSP_MEDIA_SHOTS;

const recording = (nav: Navigator): Locator =>
  nav.main.getByRole('group', { name: 'Recording: tone.wav' });
const film = (nav: Navigator): Locator => nav.main.getByRole('group', { name: 'Film: clip.webm' });

function requestLog(page: Page): string[] {
  const seen: string[] = [];
  page.on('response', (r) => {
    const range = r.request().headers().range;
    seen.push(`${r.status()} ${new URL(r.url()).pathname}${range ? ` [${range}]` : ''}`);
  });
  return seen;
}

const state = (player: Locator) =>
  player.locator('audio, video').evaluate((m: HTMLMediaElement) => ({
    paused: m.paused,
    at: m.currentTime,
    duration: m.duration,
    muted: m.muted,
    src: m.getAttribute('src'),
    preload: m.getAttribute('preload'),
    autoplay: m.autoplay,
    loop: m.loop,
    controls: m.controls,
    attrs: m.getAttributeNames().sort(),
  }));

test.describe('a page with its own players', () => {
  test('nothing plays by itself, and nothing of the page’s own element survives', async ({
    page,
    nav,
  }) => {
    const seen = requestLog(page);
    await nav.open(SHELF);
    await expect(recording(nav)).toBeVisible();
    await expect(film(nav)).toBeVisible();
    // In view: the file's first bytes are asked for (preload="metadata"), and its length is known.
    await expect(recording(nav).locator('.pm-time')).toHaveText('0:00 / 0:20');
    const audio = await state(recording(nav));
    expect(audio).toMatchObject({
      paused: true,
      at: 0,
      autoplay: false,
      loop: false,
      controls: false,
      preload: 'metadata',
      src: '/v1/assets/openstax/1/media/tone.wav',
    });
    expect(audio.attrs).toEqual(['aria-label', 'preload', 'src']);
    await expect(film(nav).locator('.pm-time')).toHaveText('0:00 / 0:12');
    const video = await state(film(nav));
    // The first source the browser can play that the library holds: not the remote one, not RealVideo.
    expect(video).toMatchObject({
      paused: true,
      autoplay: false,
      muted: false,
      src: '/v1/assets/openstax/1/media/clip.webm',
    });
    expect(video.attrs).toEqual(['aria-label', 'playsinline', 'preload', 'src']);
    await expect(page).not.toHaveTitle(/pwned/);

    // The station elsewhere is gone; the box that only said it was a player is a box.
    await expect(nav.main.locator('audio, video')).toHaveCount(3);
    await expect(nav.main.locator('[data-wsp-role="media"]')).toHaveCount(3);
    await expect(nav.main.getByText('A box that only says it is a player.')).toBeVisible();
    expect(await nav.main.innerHTML()).not.toMatch(/example\.org|onplay|onloadeddata/);

    // Every request for a recording asked for a range and got one; none left our origin (guard).
    const media = seen.filter((s) => /\/media\/.*\.(wav|webm|rm|ra|mp3|mp4)/.test(s));
    expect(media.length).toBeGreaterThan(0);
    for (const one of media)
      expect(one).toMatch(/^206 \/v1\/assets\/openstax\/1\/media\/\S+ \[bytes=\d+-\d*\]$/);
    expect(media.some((s) => s.includes('tone.ra') || s.includes('clip.rm'))).toBe(false);
  });

  test('plays, seeks and mutes by keyboard alone; one player at a time', async ({ page, nav }) => {
    await nav.open(SHELF);
    const play = recording(nav).getByRole('button', { name: 'Play' });
    await expect(recording(nav).locator('.pm-time')).toHaveText('0:00 / 0:20');
    await play.focus();
    await page.keyboard.press('Enter');
    await expect(recording(nav).getByRole('button', { name: 'Pause' })).toBeFocused();
    await expect.poll(async () => (await state(recording(nav))).at).toBeGreaterThan(0.2);
    expect((await state(recording(nav))).paused).toBe(false);

    await nav.step('the position slider moves five seconds a press', async () => {
      await page.keyboard.press('Tab');
      const seek = recording(nav).getByRole('slider', { name: 'Position' });
      await expect(seek).toBeFocused();
      const before = (await state(recording(nav))).at;
      await page.keyboard.press('ArrowRight');
      await page.keyboard.press('ArrowRight');
      await expect.poll(async () => (await state(recording(nav))).at).toBeGreaterThan(before + 9.5);
      await expect(seek).toHaveAttribute('aria-valuetext', /^0:1\d of 0:20$/);
      await page.keyboard.press('ArrowLeft');
      await page.keyboard.press('j'); // ten back: at the start again, or near it
      await expect.poll(async () => (await state(recording(nav))).at).toBeLessThan(3);
      await page.keyboard.press('k');
      await expect(recording(nav).getByRole('button', { name: 'Play' })).toBeVisible();
      expect((await state(recording(nav))).paused).toBe(true);
    });

    await nav.step('mute is a pressed button', async () => {
      await page.keyboard.press('Tab');
      const mute = recording(nav).getByRole('button', { name: 'Mute' });
      await expect(mute).toBeFocused();
      await page.keyboard.press('Space');
      await expect(mute).toHaveAttribute('aria-pressed', 'true');
      expect(await state(recording(nav))).toMatchObject({ muted: true, paused: true });
      await page.keyboard.press('Space');
      await expect(mute).toHaveAttribute('aria-pressed', 'false');
    });

    await nav.step('starting the film pauses the recording', async () => {
      await recording(nav).getByRole('button', { name: 'Play' }).click();
      await expect.poll(async () => (await state(recording(nav))).paused).toBe(false);
      await film(nav).getByRole('button', { name: 'Play' }).focus();
      await page.keyboard.press('Space');
      await expect.poll(async () => (await state(film(nav))).paused).toBe(false);
      await expect.poll(async () => (await state(recording(nav))).paused).toBe(true);
      await expect(nav.main.locator('.pm.is-playing')).toHaveCount(1);
    });

    await nav.step('leaving the page stops it', async () => {
      const handle = await film(nav).locator('video').elementHandle();
      await nav.open('wsp://wikipedia-en-zim/Lisbon');
      expect(
        await handle!.evaluate((v: HTMLVideoElement) => [v.paused, v.hasAttribute('src')]),
      ).toEqual([true, false]);
    });
  });

  test('a film shows the captions the library holds, in the player’s own line', async ({
    page,
    nav,
  }) => {
    await nav.open(SHELF);
    const captions = film(nav).getByRole('combobox', { name: 'Captions' });
    // The library's track only: the one from elsewhere is not offered.
    await expect(captions.locator('option')).toHaveText(['Captions off', 'English']);
    await expect(captions).toHaveValue('0');
    await expect(film(nav).locator('track')).toHaveCount(1);
    await expect(film(nav).locator('track')).toHaveAttribute(
      'src',
      '/v1/assets/openstax/1/media/clip.en.vtt',
    );
    await expect(film(nav).locator('.pm-time')).toHaveText('0:00 / 0:12');
    await film(nav).getByRole('button', { name: 'Play' }).click();
    // The cue's words, without its voice tag.
    await expect(film(nav).locator('.pm-cues')).toHaveText('A test card, and a steady tone.');
    // The picture is really decoded: the film has a size and frames.
    await expect
      .poll(() =>
        film(nav)
          .locator('video')
          .evaluate((v: HTMLVideoElement) => v.videoWidth),
      )
      .toBe(160);
    await film(nav).getByRole('slider', { name: 'Position' }).focus();
    await page.keyboard.press('ArrowRight');
    await expect(film(nav).locator('.pm-cues')).toHaveText('The colours move; the tone does not.');
    await captions.selectOption('');
    await expect(film(nav).locator('.pm-cues')).toHaveText('');
    await expect(film(nav).getByRole('button', { name: 'Full screen' })).toBeEnabled();
  });

  test('a format the browser cannot play says so, and asks the library for nothing', async ({
    page,
    nav,
  }) => {
    const seen = requestLog(page);
    await nav.open(SHELF);
    const old = nav.main.getByRole('group', { name: 'Recording: tone.ra' });
    await old.scrollIntoViewIfNeeded();
    await expect(old.getByRole('status')).toContainText(
      'Your browser cannot play this recording’s format.',
    );
    await expect(old.getByRole('status').getByRole('link', { name: 'Save it' })).toHaveAttribute(
      'download',
      'tone.ra',
    );
    await expect(old.getByRole('button', { name: 'Play' })).toBeDisabled();
    expect(seen.filter((s) => s.includes('tone.ra'))).toEqual([]);
  });
});

test.describe('recordings that do not play', () => {
  // One pattern: a two-item array here is read by Playwright as [value, options].
  test.use({ allowConsole: [/status of 404|Failed to load resource/] });

  test('a file the archive lacks, one too large and one that is no recording each say which', async ({
    page,
    nav,
  }) => {
    const seen = requestLog(page);
    await nav.open(GAPS);
    const missing = nav.main.getByRole('group', { name: 'Recording: missing.mp3' });
    const huge = nav.main.getByRole('group', { name: 'Film: huge.mp4' });
    const noise = nav.main.getByRole('group', { name: 'Recording: noise.mp3' });
    await expect(missing.getByRole('status')).toHaveText(
      'This recording is not in the archive: the page was saved without it.',
    );
    await expect(missing.getByRole('button', { name: 'Play' })).toBeDisabled();
    await expect(missing.getByRole('slider', { name: 'Position' })).toBeDisabled();
    await expect(missing.getByRole('link')).toHaveCount(0); // no link to a file that is not there
    await huge.scrollIntoViewIfNeeded();
    await expect(huge.getByRole('status')).toHaveText(
      'This film is in the archive, but it is too large for the library to play from there.',
    );
    await expect(huge.getByRole('link')).toHaveCount(0);
    await noise.scrollIntoViewIfNeeded();
    await expect(noise.getByRole('status')).toContainText(
      'Your browser cannot play this recording’s format.',
    );
    await expect(noise.getByRole('link', { name: 'Save it' })).toHaveAttribute(
      'href',
      '/v1/assets/openstax/1/media/noise.mp3',
    );
    // One question each, for the first byte, after the browser gave up; the file the library does
    // hold is asked for once more before it is called unplayable (it may only have been busy).
    expect(seen.filter((s) => s.endsWith('[bytes=0-0]')).sort()).toEqual([
      '206 /v1/assets/openstax/1/media/noise.mp3 [bytes=0-0]',
      '206 /v1/assets/openstax/1/media/noise.mp3 [bytes=0-0]',
      '404 /v1/assets/openstax/1/media/huge.mp4 [bytes=0-0]',
      '404 /v1/assets/openstax/1/media/missing.mp3 [bytes=0-0]',
    ]);
    await expect(page.locator('.pm.is-broken')).toHaveCount(3);
  });
});

/** WCAG contrast ratio of two computed `rgb()`/`rgba()` colours (opaque ones). */
function contrast(a: string, b: string): number {
  const lum = (colour: string) => {
    const parts = /^rgba?\((\d+), (\d+), (\d+)(?:, ([\d.]+))?\)$/.exec(colour);
    if (!parts || (parts[4] !== undefined && Number(parts[4]) !== 1))
      throw new Error(`not an opaque rgb colour: ${colour}`);
    const [r, g, bl] = [parts[1], parts[2], parts[3]].map((v) => {
      const c = Number(v) / 255;
      return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
    }) as [number, number, number];
    return 0.2126 * r + 0.7152 * g + 0.0722 * bl;
  };
  const [hi, lo] = [lum(a), lum(b)].sort((x, y) => y - x) as [number, number];
  return (hi + 0.05) / (lo + 0.05);
}

const PALETTES = [
  { name: 'light', prefs: { theme: 'navigator96', scheme: 'light' } },
  { name: 'dark', prefs: { theme: 'navigator96', scheme: 'dark' } },
  { name: 'mosaic93', prefs: { theme: 'mosaic93', scheme: 'light' } },
  { name: 'mosaic93-dark', prefs: { theme: 'mosaic93', scheme: 'dark' } },
  { name: 'encarta95', prefs: { theme: 'encarta95', scheme: 'light' } },
  { name: 'phosphor-amber', prefs: { theme: 'phosphor-amber', scheme: 'light' } },
  { name: 'phosphor-green', prefs: { theme: 'phosphor-green', scheme: 'light' } },
  { name: 'system7', prefs: { theme: 'system7', scheme: 'light' } },
  { name: 'high-contrast', prefs: { theme: 'navigator96', scheme: 'light', highContrast: true } },
] as const;

for (const palette of PALETTES) {
  test(`${palette.name}: the players wear the palette and pass the accessibility check`, async ({
    page,
    nav,
  }) => {
    await page.addInitScript((prefs) => {
      localStorage.setItem('wsp.navigator.prefs', JSON.stringify(prefs));
    }, palette.prefs);
    await nav.open(SHELF);
    await expect(page.locator('html')).toHaveAttribute('data-theme', palette.prefs.theme);
    await expect(film(nav).locator('.pm-time')).toHaveText('0:00 / 0:12');
    for (const player of [recording(nav), film(nav)]) {
      const got = await player.evaluate((box) => {
        const probe = document.createElement('span');
        box.append(probe);
        const read = (prop: string, token: string) => {
          probe.style.setProperty(prop, `var(${token})`);
          return getComputedStyle(probe).getPropertyValue(prop);
        };
        const want = {
          bg: read('background-color', '--chrome-bg'),
          fg: read('color', '--chrome-fg'),
          field: read('background-color', '--field-bg'),
          fieldFg: read('color', '--field-fg'),
        };
        probe.remove();
        const s = getComputedStyle(box);
        const cues = box.querySelector('.pm-cues');
        return {
          want,
          bg: s.backgroundColor,
          fg: s.color,
          button: getComputedStyle(box.querySelector('button')!).color,
          save: getComputedStyle(box.querySelector('a.pm-save')!).color,
          cues: cues ? getComputedStyle(cues).backgroundColor : null,
          cuesFg: cues ? getComputedStyle(cues).color : null,
          sliders: [...box.querySelectorAll('input[type="range"]')].map(
            (el) => getComputedStyle(el).accentColor,
          ),
        };
      });
      // The sliders' fill against the player it sits on: 3:1 at least (WCAG 1.4.11). On dark chrome
      // the accent was about 2:1.
      expect(got.sliders.length).toBe(2);
      for (const fill of got.sliders) expect(contrast(fill, got.bg)).toBeGreaterThanOrEqual(3);
      expect(got.bg).toBe(got.want.bg);
      expect(got.fg).toBe(got.want.fg);
      expect(got.button).toBe(got.want.fg);
      expect(got.save).toBe(got.want.fg);
      if (got.cues) {
        expect(got.cues).toBe(got.want.field);
        expect(got.cuesFg).toBe(got.want.fieldFg);
      }
    }
    await nav.step('axe finds nothing in the players', async () => {
      const results = await new AxeBuilder({ page }).include('.pm').analyze();
      expect(
        results.violations.map(
          (v) => `${v.id}: ${v.nodes.map((n) => n.target.join(' ')).join(', ')}`,
        ),
      ).toEqual([]);
    });
    if (SHOTS) {
      mkdirSync(SHOTS, { recursive: true });
      await page.screenshot({ path: join(SHOTS, `media-${palette.name}.png`), fullPage: true });
    }
  });
}
