/**
 * A long wiki article (trawl 2026-11-10, F5-3): a contents box built from its headings, reachable and
 * leavable by keyboard; the infobox after the lead on a narrow screen and beside the text on a wide
 * one; what the page's own site hides stays hidden. Mock target: the article is shaped like the
 * English Wikipedia archive's page (mock/reader-docs.ts).
 */
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import type { Page } from '@playwright/test';
import { expect, test } from './fixtures.ts';

test.skip(({ target }) => target !== 'mock', 'fixtures of the mock');

/** Set WSP_READER_SHOTS to a directory to keep a phone-width screenshot in each palette. */
const SHOTS = process.env.WSP_READER_SHOTS;
const EINSTEIN = 'wsp://wikipedia-en-zim/Albert_Einstein';
const TURING = 'wsp://wikipedia-en-zim/Alan_Turing';

// The portrait in the infobox: the mock holds no such picture.
const PORTRAIT =
  '<svg xmlns="http://www.w3.org/2000/svg" width="220" height="280"><rect width="220" height="280" fill="#888"/></svg>';
test.beforeEach(async ({ page }) => {
  await page.route('**/v1/assets/wikipedia-en-zim/1/einstein.svg', (route) =>
    route.fulfill({ contentType: 'image/svg+xml', body: PORTRAIT }),
  );
});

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

const rect = (page: Page, selector: string) =>
  page.evaluate((sel) => {
    const r = document.querySelector(`main ${sel}`)!.getBoundingClientRect();
    return { top: r.top, bottom: r.bottom, left: r.left, right: r.right, width: r.width };
  }, selector);

test('the contents box: a landmark, opened, used and left with the keyboard alone', async ({
  page,
  nav,
}) => {
  await nav.open(EINSTEIN);
  const contents = nav.main.getByRole('navigation', { name: 'Contents' });
  await expect(contents).toBeVisible();
  const summary = contents.locator('summary');
  await expect(summary).toHaveText('Contents (10 sections)');
  // Folded: one stop for the Tab key, its links out of the way.
  await expect(contents.getByRole('link', { name: 'Legacy' })).toBeHidden();
  await summary.focus();
  await page.keyboard.press('Enter');
  await expect(contents.getByRole('link', { name: 'Legacy' })).toBeVisible();
  await expect(contents.getByRole('listitem')).toHaveCount(10);

  await nav.step('the first stop inside leads past the box', async () => {
    await page.keyboard.press('Tab');
    await expect(contents.getByRole('link', { name: 'Skip the contents' })).toBeFocused();
    await page.keyboard.press('Enter');
    const after = await page.evaluate(() => {
      const a = document.activeElement!;
      const nav = document.querySelector('main nav[data-wsp-role="contents"]')!;
      return { follows: nav.nextElementSibling === a, inside: nav.contains(a) };
    });
    expect(after).toEqual({ follows: true, inside: false });
    // The next Tab is in the article, not back in the list.
    await page.keyboard.press('Tab');
    expect(
      await page.evaluate(() =>
        Boolean(document.activeElement?.closest('nav[data-wsp-role="contents"]')),
      ),
    ).toBe(false);
  });

  await nav.step('an entry lands on its heading, with focus there', async () => {
    await contents.getByRole('link', { name: 'General relativity' }).focus();
    await page.keyboard.press('Enter');
    const heading = nav.main.getByRole('heading', { name: 'General relativity' });
    await expect(heading).toBeFocused();
    await expect(heading).toBeInViewport();
    // A heading that had no id of its own is reached too.
    await contents.getByRole('link', { name: 'See also' }).click();
    await expect(nav.main.getByRole('heading', { name: 'See also' })).toBeFocused();
  });
});

test('at phone width the infobox follows the lead and nothing slides sideways', async ({
  page,
  nav,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await nav.open(EINSTEIN);
  const body = nav.main.locator('.doc-body');
  await expect(body.locator('[data-wsp-role="infobox"]')).toHaveCount(1);
  const lead = await rect(page, '.doc-body p');
  const box = await rect(page, '[data-wsp-role="infobox"]');
  const second = await rect(page, '[data-wsp-role="infobox"] + p');
  expect(box.top).toBeGreaterThanOrEqual(lead.bottom - 1);
  expect(second.top).toBeGreaterThanOrEqual(box.bottom - 1);
  expect(box.width).toBeLessThanOrEqual(390);
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow).toBeLessThanOrEqual(0);
  await expect(body).toContainText('Born14 March 1879');
  await expect(body).not.toContainText('1879-03-14');
});

test('on a wide screen the infobox stands beside the text that follows the lead', async ({
  page,
  nav,
}) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  await nav.open(EINSTEIN);
  const box = await rect(page, '[data-wsp-role="infobox"]');
  const second = await rect(page, '[data-wsp-role="infobox"] + p');
  const body = await rect(page, '.doc-body');
  // Floated to the end of the line: its far edge is the column's, and the next paragraph starts
  // level with it, not under it.
  expect(Math.abs(box.right - body.right)).toBeLessThan(2);
  expect(box.width).toBeLessThanOrEqual(22 * 16 + 1);
  expect(second.top).toBeLessThan(box.bottom - 20);
});

test('a link into a folded section opens it: from the contents box and from an address', async ({
  page,
  nav,
}) => {
  const filler = '<p>Filler paragraph, long enough to take a line or two of the page.</p>'.repeat(
    30,
  );
  const html = `<p>Lead.</p><h2 id="One">One</h2>${filler}<h2 id="Two">Two</h2>${filler}<h2 id="Three">Three</h2>${filler}
<details><summary><h2 id="Folded">Folded section</h2></summary><p id="inside">Words inside the folded section.</p></details>`;
  await page.route('**/v1/documents/**Alan_Turing**', async (route) => {
    if (/\/history(\?|$)/.test(route.request().url())) return route.fallback();
    const res = await route.fetch();
    const doc = (await res.json()) as Record<string, unknown>;
    await route.fulfill({ response: res, json: { ...doc, html, section: null } });
  });
  await nav.open(TURING);
  const inside = nav.main.getByText('Words inside the folded section.');
  await expect(inside).toBeHidden();
  const contents = nav.main.getByRole('navigation', { name: 'Contents' });
  await contents.locator('summary').click();
  await contents.getByRole('link', { name: 'Folded section' }).click();
  await expect(inside).toBeVisible();
  await expect(nav.main.getByRole('heading', { name: 'Folded section' })).toBeInViewport();

  await nav.open(`${TURING}#inside`);
  await expect(nav.main.getByText('Words inside the folded section.')).toBeVisible();
  await expect(nav.main.getByText('Words inside the folded section.')).toBeInViewport();
});

test('in a right-to-left article the infobox floats to the left and the contents hang from the right', async ({
  page,
  nav,
}) => {
  const para = `<p>${'מילים של ערך ארוך דיו כדי שיהיה לו תוכן עניינים. '.repeat(40)}</p>`;
  const html = `<html dir="rtl" lang="he"><body><table class="infobox"><tr><th>נולד</th><td>1879</td></tr></table>${para}${para}
<h2 id="a">חיים</h2>${para}<h2 id="b">מדע</h2>${para}<h2 id="c">השקפות</h2>${para}<h2 id="d">מורשת</h2>${para}</body></html>`;
  await page.route('**/v1/documents/**Alan_Turing**', async (route) => {
    if (/\/history(\?|$)/.test(route.request().url())) return route.fallback();
    const res = await route.fetch();
    const doc = (await res.json()) as Record<string, unknown>;
    await route.fulfill({ response: res, json: { ...doc, html, lang: 'he', section: null } });
  });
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
  await page.setViewportSize({ width: 1280, height: 900 });
  await nav.open(TURING);
  await expect(nav.main.locator('.doc-body')).toHaveAttribute('dir', 'rtl');
  const box = await rect(page, '[data-wsp-role="infobox"]');
  const body = await rect(page, '.doc-body');
  expect(Math.abs(box.left - body.left)).toBeLessThan(2); // the end of a right-to-left line
  const contents = nav.main.getByRole('navigation', { name: 'Contents' });
  await contents.locator('summary').click();
  // The reader's own words stay whole, in English; the entries run as their script does.
  await expect(contents.locator('summary bdi')).toHaveText('Contents (4 sections)');
  await expect(contents.locator('summary bdi')).toHaveCSS('direction', 'ltr');
  const entry = contents.getByRole('link', { name: 'חיים' });
  await expect(entry).toHaveCSS('direction', 'rtl');
  const nb = await rect(page, 'nav[data-wsp-role="contents"]');
  const eb = await rect(page, 'nav[data-wsp-role="contents"] ol a');
  expect(nb.right - eb.right).toBeLessThan(nb.width / 2); // the list hangs from the right
  // The box and the floated infobox do not overlap.
  expect(nb.left >= box.right - 1 || nb.top >= box.bottom - 1).toBe(true);
});

for (const palette of PALETTES) {
  test(`${palette.name}: the contents box and the infobox wear the palette, at phone width`, async ({
    page,
    nav,
  }) => {
    await page.addInitScript((prefs) => {
      localStorage.setItem('wsp.navigator.prefs', JSON.stringify(prefs));
    }, palette.prefs);
    await page.setViewportSize({ width: 390, height: 844 });
    await nav.open(EINSTEIN);
    await expect(page.locator('html')).toHaveAttribute('data-theme', palette.prefs.theme);
    const shot = async (name: string) => {
      if (!SHOTS || !['light', 'dark', 'mosaic93'].includes(palette.name)) return;
      mkdirSync(SHOTS, { recursive: true });
      await page.screenshot({ path: join(SHOTS, `${name}-${palette.name}.png`) });
    };
    await shot('wiki-phone'); // the top of the article: the lead, then the infobox
    const contents = nav.main.getByRole('navigation', { name: 'Contents' });
    await contents.locator('summary').click();
    const got = await nav.main.locator('.doc-body').evaluate((box) => {
      const probe = document.createElement('span');
      box.append(probe);
      const token = (prop: string, name: string) => {
        probe.style.setProperty(prop, `var(${name})`);
        return getComputedStyle(probe).getPropertyValue(prop);
      };
      const want = {
        rule: token('border-top-color', '--rule'),
        fg: token('color', '--page-fg'),
        link: token('color', '--link'),
      };
      probe.remove();
      const nav = box.querySelector('nav[data-wsp-role="contents"]')!;
      return {
        want,
        border: getComputedStyle(nav).borderTopColor,
        summary: getComputedStyle(nav.querySelector('summary')!).color,
        link: getComputedStyle(nav.querySelector('ol a')!).color,
        cell: getComputedStyle(box.querySelector('[data-wsp-role="infobox"] td')!).borderTopColor,
      };
    });
    expect(got.border).toBe(got.want.rule);
    expect(got.summary).toBe(got.want.fg);
    expect(got.link).toBe(got.want.link);
    expect(got.cell).toBe(got.want.rule);
    await contents.scrollIntoViewIfNeeded();
    await shot('wiki-phone-contents');
  });
}
