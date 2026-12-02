/**
 * Formulas written between dollar signs (trawl 2026-11-10, F5-2): typeset on a page of a source that
 * writes them so (ProofWiki), with the page's own macros; a price is never a formula, there or on a
 * page of a source that does not (a money question). Mock target: mock/reader-docs.ts.
 */
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { expect, test } from './fixtures.ts';

test.skip(({ target }) => target !== 'mock', 'fixtures of the mock');

/** Set WSP_READER_SHOTS to a directory to keep a screenshot of the page in each palette. */
const SHOTS = process.env.WSP_READER_SHOTS;
const PROOF = "wsp://kiwix-proofwiki-org-en-all/Pythagoras's_Theorem";
const MONEY =
  'wsp://stackexchange/money.stackexchange.com_en_all/questions/78862/cost-of-carrying-precious-metals-in-portfolio';

const PALETTES = [
  { name: 'light', prefs: { theme: 'navigator96', scheme: 'light' } },
  { name: 'dark', prefs: { theme: 'navigator96', scheme: 'dark' } },
  { name: 'mosaic93', prefs: { theme: 'mosaic93', scheme: 'light' } },
] as const;

test('a ProofWiki page: its formulas are drawn, its prices and its code are not touched', async ({
  nav,
}) => {
  await nav.open(PROOF);
  const body = nav.main.locator('.doc-body');
  // Typesetting is done once the renderer has loaded: the count is left on the page.
  await expect(nav.main.locator('[data-formulas]')).toHaveAttribute('data-formulas', '10');
  await expect(body.locator('math')).toHaveCount(10);
  // A formula is drawn, with a size on the screen: never an empty box.
  for (const m of await body.locator('math').all()) {
    const box = await m.boundingBox();
    expect(box!.width).toBeGreaterThan(4);
    expect(box!.height).toBeGreaterThan(4);
  }
  // The page's own macros (\paren, \ds, \R, \size, \empty) made these two readable.
  await expect(body.locator('dd math').nth(1)).toHaveAttribute('alttext', /\\paren/);
  await expect(body.locator('math[display="block"]')).toHaveCount(1);
  // What is left of dollar signs: the two prices, the code and the preformatted line.
  const left = await body.evaluate((el) => {
    const copy = el.cloneNode(true) as Element;
    for (const m of copy.querySelectorAll('math')) m.remove();
    return copy.textContent ?? '';
  });
  expect(left).toContain('costs $5 and $10 buys the bound edition');
  expect(left).toContain('$a^2$ is how the page writes a square');
  expect(left).toContain('$a^2 + b^2$ is typed between dollar signs');
  // \P is MathJax's \unicode{xb6} in the page's table: the pilcrow itself.
  await expect(body.locator('math[alttext="\\\\P"]')).toHaveText('¶');
  expect(left.match(/\$/g)).toHaveLength(6);
  // The configuration script is not shown and was not run.
  expect(left).not.toContain('MathJax');
});

test('a money question: no flag from its source, so every dollar sign stays', async ({ nav }) => {
  await nav.open(MONEY);
  const body = nav.main.locator('.doc-body');
  await expect(body).toContainText('min. $4 including insurance');
  await expect(body).toContainText('between $a$ and $b$ nothing is typeset here');
  await expect(body.locator('math')).toHaveCount(0);
  await expect(nav.main.locator('[data-formulas]')).toHaveCount(0);
});

for (const palette of PALETTES) {
  test(`${palette.name}: formulas are drawn in the page's ink`, async ({ page, nav }) => {
    await page.addInitScript((prefs) => {
      localStorage.setItem('wsp.navigator.prefs', JSON.stringify(prefs));
    }, palette.prefs);
    await nav.open(PROOF);
    await expect(page.locator('html')).toHaveAttribute('data-theme', palette.prefs.theme);
    const body = nav.main.locator('.doc-body');
    await expect(body.locator('math')).toHaveCount(10);
    const got = await body.evaluate((box) => {
      const probe = document.createElement('span');
      box.append(probe);
      probe.style.setProperty('color', 'var(--page-fg)');
      const want = getComputedStyle(probe).color;
      probe.remove();
      return { want, math: getComputedStyle(box.querySelector('math mi')!).color };
    });
    expect(got.math).toBe(got.want);
    if (SHOTS) {
      mkdirSync(SHOTS, { recursive: true });
      await page.screenshot({ path: join(SHOTS, `proofwiki-${palette.name}.png`), fullPage: true });
    }
  });
}
