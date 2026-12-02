/**
 * Texts whose lines are their structure (trawl 2026-11-10, F5-1): a poem keeps its lines and runs
 * the way its script does, an Act keeps a provision to a line. Mock target: the fixtures are copies
 * of the library's stored text (mock/reader-docs.ts).
 */
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { expect, test } from './fixtures.ts';

test.skip(({ target }) => target !== 'mock', 'fixtures of the mock');

// A page in another language asks whether the library can translate it; the mock has no translator.
test.beforeEach(async ({ page }) => {
  await page.route('**/v1/translate', (route) =>
    route.fulfill({
      json: {
        available: false,
        reason: 'off',
        model: null,
        state: 'off',
        error: null,
        languages: [],
      },
    }),
  );
});

/** Set WSP_READER_SHOTS to a directory to keep a screenshot of each page in each palette. */
const SHOTS = process.env.WSP_READER_SHOTS;
const GHAZAL = 'wsp://ganjoor-persian-poetry/ganjoor:ganjoor-db/saeb/divan-saeb/ghazalkasa/sh118';
const SONG = 'wsp://ecpa-poetry/ecpa:bao18-w0300/refined-again';
const ACT = 'wsp://legislation-gov-uk/uk-leg:ukcm-2025-2';

const PALETTES = [
  { name: 'light', prefs: { theme: 'navigator96', scheme: 'light' } },
  { name: 'dark', prefs: { theme: 'navigator96', scheme: 'dark' } },
  { name: 'mosaic93', prefs: { theme: 'mosaic93', scheme: 'light' } },
] as const;

test('a Persian ghazal: each hemistich on its own line, from the right', async ({ nav }) => {
  await nav.open(GHAZAL);
  const body = nav.main.locator('.doc-body');
  await expect(body).toHaveAttribute('dir', 'rtl');
  const stanzas = body.locator('.stanza');
  await expect(stanzas).toHaveCount(11);
  const first = stanzas.first().locator('.verse-line');
  await expect(first).toHaveCount(2);
  const [a, b] = [await first.nth(0).boundingBox(), await first.nth(1).boundingBox()];
  // Two rows, the second under the first, both starting at the right edge of the column.
  expect(b!.y).toBeGreaterThanOrEqual(a!.y + a!.height - 1);
  expect(Math.abs(a!.x + a!.width - (b!.x + b!.width))).toBeLessThan(1);
  await expect(first.first()).toHaveCSS('direction', 'rtl');
  await expect(first.first()).toHaveCSS('text-align', 'start');
  await expect(body.locator('h2, h3')).toHaveCount(0);
});

test('an English song: stanzas apart, lines together, from the left', async ({ nav }) => {
  await nav.open(SONG);
  const body = nav.main.locator('.doc-body');
  const stanzas = body.locator('.stanza');
  await expect(stanzas).toHaveCount(4);
  const quatrain = stanzas.nth(1).locator('.verse-line');
  await expect(quatrain).toHaveCount(4);
  const rows = await quatrain.evaluateAll((els) => els.map((e) => e.getBoundingClientRect().top));
  expect(new Set(rows).size).toBe(4);
  // The gap between stanzas is wider than the gap between lines.
  const gap = await stanzas.evaluateAll((els) => {
    const one = els[1]!.getBoundingClientRect();
    const two = els[2]!.getBoundingClientRect();
    const lines = els[1]!.querySelectorAll('.verse-line');
    const l0 = lines[0]!.getBoundingClientRect();
    const l1 = lines[1]!.getBoundingClientRect();
    return { stanza: two.top - one.bottom, line: l1.top - l0.bottom };
  });
  expect(gap.stanza).toBeGreaterThan(gap.line + 8);
  await expect(quatrain.first()).toHaveCSS('direction', 'ltr');
});

test('a long line of verse wraps under itself, set in, at phone width', async ({ nav, page }) => {
  await page.setViewportSize({ width: 390, height: 800 });
  await nav.open(GHAZAL);
  const body = nav.main.locator('.doc-body');
  await expect(body.locator('.verse-line').first()).toBeVisible();
  // Nothing pushes the page sideways.
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow).toBeLessThanOrEqual(0);
  const indent = await body
    .locator('.verse-line')
    .first()
    .evaluate((e) => getComputedStyle(e).paddingInlineStart);
  expect(Number.parseFloat(indent)).toBeGreaterThan(0);
});

test('an Act: a provision to a line, its number before its words', async ({ nav }) => {
  await nav.open(ACT);
  const body = nav.main.locator('.doc-body');
  await expect(
    body.getByRole('heading', { name: '1 Scheme to transfer assets of certain Church funds' }),
  ).toBeVisible();
  const numbered = body.locator('p.numbered');
  await expect(numbered.first()).toHaveText(/^\(1\)\s+The trustee of a CBF Church of England Fund/);
  // (a) … (f) are six lines, not one run-on paragraph.
  const subs = body.locator('p.numbered.sub');
  expect(await subs.count()).toBeGreaterThanOrEqual(6);
  const tops = await subs.evaluateAll((els) =>
    els.slice(0, 6).map((e) => e.getBoundingClientRect().top),
  );
  expect(new Set(tops).size).toBe(6);
});

for (const palette of PALETTES) {
  test(`${palette.name}: line layouts take their colours from the palette`, async ({
    page,
    nav,
  }) => {
    await page.addInitScript((prefs) => {
      localStorage.setItem('wsp.navigator.prefs', JSON.stringify(prefs));
    }, palette.prefs);
    for (const [name, address] of [
      ['verse', GHAZAL],
      ['legislation', ACT],
    ] as const) {
      await nav.open(address);
      await expect(page.locator('html')).toHaveAttribute('data-theme', palette.prefs.theme);
      const body = nav.main.locator('.doc-body');
      const got = await body.evaluate((box) => {
        const probe = document.createElement('span');
        box.append(probe);
        const token = (prop: string, name: string) => {
          probe.style.setProperty(prop, `var(${name})`);
          return getComputedStyle(probe).getPropertyValue(prop);
        };
        const want = { fg: token('color', '--page-fg'), muted: token('color', '--page-muted') };
        probe.remove();
        const line = box.querySelector('.verse-line, p.line');
        const no = box.querySelector('p.numbered .line-no');
        return {
          want,
          line: line ? getComputedStyle(line).color : null,
          no: no ? getComputedStyle(no).color : null,
        };
      });
      expect(got.line).toBe(got.want.fg);
      if (name === 'legislation') expect(got.no).toBe(got.want.muted);
      if (SHOTS) {
        mkdirSync(SHOTS, { recursive: true });
        await page.screenshot({ path: join(SHOTS, `${name}-${palette.name}.png`), fullPage: true });
      }
    }
  });
}
