/**
 * A move to a section of the page on screen is a step in the history like any other (live check
 * 2026-12-02): an entry of the contents box, or a link inside the article, gives the section its own
 * address and one history entry; Back returns to the place the reader was at, on the same page and
 * without loading it again; Forward goes to the section again. A link to a section of another page
 * keeps the behaviour of batch F1 (`sections.spec.ts`). At desktop and at phone width.
 * Mock target only: the pages are patched into the mock library's answers.
 */
import type { Page } from '@playwright/test';
import { expect, test } from './fixtures.ts';

test.skip(({ target }) => target === 'live', 'patched pages: mock only');

const ARTICLE = 'wsp://wikipedia-en-zim/Alan_Turing';

const FILLER = '<p>Filler paragraph, long enough to take a line or two of the page.</p>\n'.repeat(
  40,
);

/** A long article: five sections (so it gets a contents box), links to places in itself, a folded
 * section, and a link to a section of another page. The contents box and the links are near the top:
 * a click on them scrolls nothing by itself, and the place before the click is the one set. */
const LONG = `<h1>Long article</h1>
  <p>The lead of the article, long enough to be a lead paragraph of its own, before any section.</p>
  <p><a href="#Caf%C3%A9">To the café</a> · <a href="#inside">Into the folded section</a> ·
     <a href="#Q%26A%20%231%3F">To the questions</a> ·
     <a href="./Turing_machine#Formal">The other page's section</a></p>
  <h2 id="Early_life">Early life</h2>${FILLER}
  <h2 id="Work">Work</h2>${FILLER}
  <h2 id="Café">Café</h2>${FILLER}
  <h2 id="Legacy">Legacy</h2>${FILLER}
  <h3 id="Q&amp;A #1?">Questions</h3>${FILLER}
  <details><summary><h2 id="Folded">Folded</h2></summary><p>Hidden words.</p>${FILLER}
    <p id="inside">The place inside.</p>${FILLER}</details>
  ${FILLER}`;

const OTHER_HTML = `<h1>Other page</h1>${FILLER}<h2 id="Formal">Formal</h2>${FILLER}${FILLER}`;

/** The mock library's answers for the two pages; counts how many times each was asked for. */
async function patchPages(page: Page): Promise<{ article: () => number }> {
  let article = 0;
  const patch = async (glob: string, html: string, count: () => void): Promise<void> => {
    await page.route(glob, async (route) => {
      if (/\/history(\?|$)/.test(route.request().url())) return route.fallback();
      count();
      const res = await route.fetch();
      const doc = (await res.json()) as Record<string, unknown>;
      await route.fulfill({ response: res, json: { ...doc, html, section: null } });
    });
  };
  await patch('**/v1/documents/**Alan_Turing**', LONG, () => {
    article += 1;
  });
  await patch('**/v1/documents/**Turing_machine**', OTHER_HTML, () => undefined);
  return { article: () => article };
}

/** How far below the top of the viewport (the scrolling `main`) an element starts. */
async function offsetInMain(page: Page, selector: string): Promise<number> {
  return page.evaluate((sel) => {
    const main = document.querySelector('main')!;
    const el = main.querySelector(sel)!;
    return el.getBoundingClientRect().top - main.getBoundingClientRect().top;
  }, selector);
}

const scrollTop = (page: Page) => page.evaluate(() => document.querySelector('main')!.scrollTop);
const setScroll = (page: Page, y: number) =>
  page.evaluate((top) => {
    document.querySelector('main')!.scrollTop = top;
  }, y);

/** Mark the page on screen, to tell later whether it is still the same one (never built again). */
const markPage = (page: Page) =>
  page.evaluate(() => {
    (window as unknown as { marked?: Element | null }).marked = document.querySelector('main h1');
  });
const samePage = (page: Page) =>
  page.evaluate(() => {
    const marked = (window as unknown as { marked?: Element | null }).marked;
    return !!marked?.isConnected && marked === document.querySelector('main h1');
  });
const historyLength = (page: Page) => page.evaluate(() => history.length);

const SIZES = [
  { name: 'desktop', width: 1280, height: 900 },
  { name: 'phone', width: 390, height: 844 },
];

for (const size of SIZES) {
  test.describe(`${size.name} width`, () => {
    test.use({ viewport: { width: size.width, height: size.height } });

    test('a contents entry is one history entry: Back returns to the place before it, Forward to the section', async ({
      page,
      nav,
    }) => {
      const asked = await patchPages(page);
      await nav.open('wsp://home');
      await nav.go(ARTICLE);
      await expect(nav.heading).toHaveText('Long article');
      await markPage(page);
      const contents = nav.main.getByRole('navigation', { name: 'Contents' });
      await contents.locator('summary').click();
      await setScroll(page, 60);
      const before = await scrollTop(page);
      expect(before).toBe(60);
      const entries = await historyLength(page);

      await contents.getByRole('link', { name: 'Legacy' }).click();
      const legacy = nav.main.getByRole('heading', { name: 'Legacy' });
      await expect(legacy).toBeInViewport();
      expect(Math.abs(await offsetInMain(page, '#pg-Legacy'))).toBeLessThan(40);
      await expect(legacy).toBeFocused();
      const atSection = await scrollTop(page);

      await nav.step('the section has its own address, in one new entry', async () => {
        await nav.expectAddress(/\/Alan_Turing#Legacy$/);
        await expect(nav.location).toHaveValue(`${ARTICLE}#Legacy`);
        expect(await historyLength(page)).toBe(entries + 1);
        await expect(nav.button('Back')).toBeEnabled();
      });

      await nav.step('Back: the same page, at the place before the click', async () => {
        await page.keyboard.press('Alt+ArrowLeft');
        await nav.expectAddress(/\/Alan_Turing$/);
        await nav.settled();
        await expect(nav.heading).toHaveText('Long article');
        await expect.poll(() => scrollTop(page)).toBe(before);
        await expect(nav.location).toHaveValue(ARTICLE);
        expect(await samePage(page)).toBe(true);
        expect(asked.article()).toBe(1);
      });

      await nav.step('Forward: the section again', async () => {
        await page.keyboard.press('Alt+ArrowRight');
        await nav.expectAddress(/\/Alan_Turing#Legacy$/);
        await expect.poll(() => scrollTop(page)).toBe(atSection);
        expect(await samePage(page)).toBe(true);
        expect(asked.article()).toBe(1);
      });

      await nav.step('the same entry again and again adds no entry', async () => {
        await setScroll(page, 60);
        for (let i = 0; i < 3; i++) await contents.getByRole('link', { name: 'Legacy' }).click();
        expect(Math.abs(await offsetInMain(page, '#pg-Legacy'))).toBeLessThan(40);
        expect(await historyLength(page)).toBe(entries + 1);
        await nav.button('Back').click();
        await nav.expectAddress(/\/Alan_Turing$/);
        await expect.poll(() => scrollTop(page)).toBe(before);
        expect(await samePage(page)).toBe(true);
      });

      await nav.step('entry after entry: each its own step back', async () => {
        await contents.getByRole('link', { name: 'Work' }).click();
        await nav.expectAddress(/\/Alan_Turing#Work$/);
        expect(Math.abs(await offsetInMain(page, '#pg-Work'))).toBeLessThan(40);
        // The reader scrolls back up to the contents box: that is the place the next Back returns to.
        await contents.getByRole('link', { name: 'Early life' }).scrollIntoViewIfNeeded();
        const atBox = await scrollTop(page);
        await contents.getByRole('link', { name: 'Early life' }).click();
        await nav.expectAddress(/\/Alan_Turing#Early_life$/);
        expect(Math.abs(await offsetInMain(page, '#pg-Early_life'))).toBeLessThan(40);
        await page.keyboard.press('Alt+ArrowLeft');
        await nav.expectAddress(/\/Alan_Turing#Work$/);
        await expect.poll(() => scrollTop(page)).toBe(atBox);
        await page.keyboard.press('Alt+ArrowLeft');
        await nav.expectAddress(/\/Alan_Turing$/);
        await expect.poll(() => scrollTop(page)).toBe(before);
        expect(await samePage(page)).toBe(true);
        expect(asked.article()).toBe(1);
      });

      await nav.step('one more Back leaves the article for the page before it', async () => {
        await page.keyboard.press('Alt+ArrowLeft');
        await nav.expectAddress(/^wsp:\/\/home$/);
        await nav.settled();
        await expect(nav.main.locator('.page-home')).toBeVisible();
      });
    });

    test('a link inside the article is one history entry too, also into a folded section', async ({
      page,
      nav,
    }) => {
      const asked = await patchPages(page);
      await nav.open('wsp://home');
      await nav.go(ARTICLE);
      await markPage(page);
      await setScroll(page, 30);

      await nav.main.getByRole('link', { name: 'To the café' }).click();
      const cafe = nav.main.getByRole('heading', { name: 'Café' });
      expect(Math.abs(await offsetInMain(page, '[id="pg-Café"]'))).toBeLessThan(40);
      await expect(cafe).toBeFocused();
      await nav.expectAddress(/\/Alan_Turing#Café$/);

      await page.keyboard.press('Alt+ArrowLeft');
      await nav.expectAddress(/\/Alan_Turing$/);
      await expect(nav.heading).toHaveText('Long article');
      await expect.poll(() => scrollTop(page)).toBe(30);
      expect(await samePage(page)).toBe(true);

      await nav.step(
        'an id of odd characters: its address, Back, Forward, loaded again',
        async () => {
          await nav.main.getByRole('link', { name: 'To the questions' }).click();
          const questions = nav.main.getByRole('heading', { name: 'Questions' });
          await expect(questions).toBeFocused();
          expect(await page.evaluate(() => location.hash)).toBe(`#${ARTICLE}#Q%26A%20%231%3F`);
          const at = await scrollTop(page);
          await page.keyboard.press('Alt+ArrowLeft');
          await expect.poll(() => page.evaluate(() => location.hash)).toBe(`#${ARTICLE}`);
          await expect.poll(() => scrollTop(page)).toBe(30);
          await page.keyboard.press('Alt+ArrowRight');
          await expect.poll(() => scrollTop(page)).toBe(at);
          await expect(questions).toBeFocused();
          expect(await samePage(page)).toBe(true);
          await page.reload();
          await nav.settled();
          await expect(questions).toBeInViewport();
          expect(await page.evaluate(() => location.hash)).toBe(`#${ARTICLE}#Q%26A%20%231%3F`);
          await nav.go(ARTICLE); // the journey goes on from the article, as before
          await markPage(page);
          await setScroll(page, 30);
        },
      );

      await nav.step('a place inside a folded section: it opens, Back returns', async () => {
        await expect(nav.main.getByText('The place inside.')).toBeHidden();
        await nav.main.getByRole('link', { name: 'Into the folded section' }).click();
        await expect(nav.main.getByText('The place inside.')).toBeInViewport();
        await nav.expectAddress(/\/Alan_Turing#inside$/);
        await page.keyboard.press('Alt+ArrowLeft');
        await nav.expectAddress(/\/Alan_Turing$/);
        await expect.poll(() => scrollTop(page)).toBe(30);
        expect(await samePage(page)).toBe(true);
        // Folded again by the reader: Forward shows the place all the same.
        await nav.main.locator('details', { hasText: 'Hidden words.' }).evaluate((d) => {
          (d as HTMLDetailsElement).open = false;
        });
        await page.keyboard.press('Alt+ArrowRight');
        await nav.expectAddress(/\/Alan_Turing#inside$/);
        await expect(nav.main.getByText('The place inside.')).toBeVisible();
        await expect(nav.main.getByText('The place inside.')).toBeFocused();
        await page.keyboard.press('Alt+ArrowLeft');
        await nav.expectAddress(/\/Alan_Turing$/);
      });
      expect(asked.article()).toBe(2); // the first visit and the reload; the visit after it is from memory

      await nav.step('the address of a section opens at it when loaded again', async () => {
        await page.keyboard.press('Alt+ArrowRight');
        await nav.expectAddress(/\/Alan_Turing#inside$/);
        await page.reload();
        await nav.settled();
        await nav.expectAddress(/\/Alan_Turing#inside$/);
        await expect(nav.main.getByText('The place inside.')).toBeInViewport();
        expect(Math.abs(await offsetInMain(page, '#pg-inside'))).toBeLessThan(40);
        // Back after the reload: the article still, not the page before it.
        await page.goBack();
        await nav.expectAddress(/\/Alan_Turing$/);
        await nav.settled();
        await expect(nav.heading).toHaveText('Long article');
      });
    });

    test('a link to a section of another page, then Back: the place on the page left', async ({
      page,
      nav,
    }) => {
      await patchPages(page);
      await nav.open('wsp://home');
      await nav.go(ARTICLE);
      await setScroll(page, 45);

      await nav.main.getByRole('link', { name: "The other page's section" }).click();
      await nav.settled();
      await expect(nav.heading).toHaveText('Other page');
      await nav.expectAddress(/\/Turing_machine#Formal$/);
      expect(Math.abs(await offsetInMain(page, '#pg-Formal'))).toBeLessThan(40);
      await expect(nav.main.getByRole('heading', { name: 'Formal' })).toBeFocused();

      await page.keyboard.press('Alt+ArrowLeft');
      await nav.expectAddress(/\/Alan_Turing$/);
      await nav.settled();
      await expect(nav.heading).toHaveText('Long article');
      await expect.poll(() => scrollTop(page)).toBe(45);

      await page.keyboard.press('Alt+ArrowRight');
      await nav.expectAddress(/\/Turing_machine#Formal$/);
      await nav.settled();
      await expect(nav.heading).toHaveText('Other page');
    });

    test('by keyboard: Enter on a contents entry moves focus to the section, Back gives it back', async ({
      page,
      nav,
    }) => {
      await patchPages(page);
      await nav.open('wsp://home');
      await nav.go(ARTICLE);
      const contents = nav.main.getByRole('navigation', { name: 'Contents' });
      await contents.locator('summary').focus();
      await page.keyboard.press('Enter');
      const entry = contents.getByRole('link', { name: 'Work' });
      await entry.focus();
      const before = await scrollTop(page);
      await page.keyboard.press('Enter');
      await expect(nav.main.getByRole('heading', { name: 'Work' })).toBeFocused();
      await nav.expectAddress(/\/Alan_Turing#Work$/);

      await page.keyboard.press('Alt+ArrowLeft');
      await nav.expectAddress(/\/Alan_Turing$/);
      await expect.poll(() => scrollTop(page)).toBe(before);
      // The reader is back at the link they followed: the next Tab goes on from it.
      await expect(entry).toBeFocused();

      await page.keyboard.press('Alt+ArrowRight');
      await nav.expectAddress(/\/Alan_Turing#Work$/);
      await expect(nav.main.getByRole('heading', { name: 'Work' })).toBeFocused();

      // The contents box folded since: its link takes no focus, and focus is not left on the
      // section scrolled away (the page takes it).
      await contents.locator('summary').click();
      await page.keyboard.press('Alt+ArrowLeft');
      await nav.expectAddress(/\/Alan_Turing$/);
      await expect(nav.main).toBeFocused();

      // Elsewhere and back, then between the places: the page is built once, not at every step.
      await page.keyboard.press('Alt+ArrowRight');
      await nav.expectAddress(/\/Alan_Turing#Work$/);
      await nav.go('wsp://about');
      await page.keyboard.press('Alt+ArrowLeft');
      await nav.expectAddress(/\/Alan_Turing#Work$/);
      await nav.settled();
      await expect(nav.heading).toHaveText('Long article');
      await markPage(page);
      await page.keyboard.press('Alt+ArrowLeft');
      await nav.expectAddress(/\/Alan_Turing$/);
      await expect.poll(() => scrollTop(page)).toBe(before);
      expect(await samePage(page)).toBe(true);
      await page.keyboard.press('Alt+ArrowRight');
      await nav.expectAddress(/\/Alan_Turing#Work$/);
      expect(await samePage(page)).toBe(true);
    });
  });
}
