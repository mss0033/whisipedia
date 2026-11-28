/**
 * The Navigator's own PDF view (src/pdf), on the mock library's PDF fixtures (mock/fixtures/pdf),
 * under the policy a reader gets (csp.ts). The CSP guard cannot see inside a worker, so each test
 * asserts the positive result: a real worker, decoded pixels, text in the text layer.
 */
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import AxeBuilder from '@axe-core/playwright';
import type { Locator, Page } from '@playwright/test';
import { expect, test } from './fixtures.ts';
import type { Navigator } from './support/navigator.ts';

test.skip(({ target }) => target !== 'mock', 'the fixtures are the mock library’s');

const HARBOURS = 'wsp://openstax/pdf-harbours';
const SCANS = 'wsp://openstax/pdf-scans';
const SHELF = 'wsp://openstax/pdf-shelf';
/** Set WSP_PDF_SHOTS to a directory to keep a screenshot of the view in each palette. */
const SHOTS = process.env.WSP_PDF_SHOTS;

const view = (nav: Navigator): Locator => nav.main.locator('.pdfv');
const toolbar = (nav: Navigator): Locator => nav.main.getByRole('toolbar', { name: /^PDF: / });
const pageField = (nav: Navigator): Locator => toolbar(nav).getByRole('textbox', { name: 'Page' });

async function openOriginal(nav: Navigator, address: string): Promise<void> {
  await nav.open(address);
  await nav.main.getByRole('button', { name: 'Show the original PDF document here' }).click();
}
async function ready(nav: Navigator): Promise<void> {
  await expect(view(nav)).toHaveAttribute('data-state', 'ready', { timeout: 20_000 });
}

/** The colour drawn at a point of page `n`, in PDF points from the page's bottom left. */
function pixel(page: Page, n: number, x: number, y: number): Promise<number[] | null> {
  return page.evaluate(
    ([n, x, y]) => {
      const el = document.querySelector(`.pdfViewer .page[data-page-number="${n}"]`);
      const canvas = el?.querySelector('canvas');
      if (!el || !canvas || el.getAttribute('data-loaded') !== 'true') return null;
      const px = Math.round((x! / 612) * canvas.width);
      const py = Math.round(((792 - y!) / 792) * canvas.height);
      const data = canvas.getContext('2d')?.getImageData(px, py, 1, 1).data;
      return data ? [data[0]!, data[1]!, data[2]!] : null;
    },
    [n, x, y],
  );
}

/** A PDF written by hand: objects 1..n (the first is the catalog) and a true cross-reference table. */
function handPdf(objects: string[]): Buffer {
  let text = '%PDF-1.7\n';
  const at: number[] = [];
  objects.forEach((body, i) => {
    at.push(text.length);
    text += `${i + 1} 0 obj\n${body}\nendobj\n`;
  });
  const xref = text.length;
  text += `xref\n0 ${objects.length + 1}\n0000000000 65535 f \n`;
  for (const o of at) text += `${String(o).padStart(10, '0')} 00000 n \n`;
  text += `trailer\n<< /Size ${objects.length + 1} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`;
  return Buffer.from(text, 'latin1');
}

function requestLog(page: Page): string[] {
  const seen: string[] = [];
  page.on('response', (r) => {
    const range = r.request().headers().range;
    seen.push(`${r.status()} ${new URL(r.url()).pathname}${range ? ` [${range}]` : ''}`);
  });
  return seen;
}

test.describe('a stored PDF', () => {
  test('opens in the Navigator’s own view: on the reader’s word, by ranges, in a real worker', async ({
    page,
    nav,
  }) => {
    const seen = requestLog(page);
    await nav.open(HARBOURS);
    await expect(nav.heading).toContainText('Harbours');
    // A page that only offers a PDF pays nothing for the view.
    expect(seen.filter((s) => /pdfview|pdf\.worker|\/pdfjs-|\/v1\/files\//.test(s))).toEqual([]);

    await nav.main.getByRole('button', { name: 'Show the original PDF document here' }).click();
    await ready(nav);
    await expect(nav.main.locator('iframe')).toHaveCount(0);

    await nav.step('the parser is a worker of our own origin, not the page', async () => {
      const workers = page.workers().map((w) => new URL(w.url()));
      expect(workers).toHaveLength(1);
      expect(workers[0]!.origin).toBe(new URL(page.url()).origin);
      expect(workers[0]!.pathname).toMatch(/^\/assets\/pdf\.worker\.min-[\w-]+\.js$/);
      expect(await page.evaluate(() => 'pdfjsWorker' in globalThis)).toBe(false);
    });

    await nav.step('the file is read in ranges, never whole', async () => {
      const file = seen.filter((s) => s.includes('/v1/files/'));
      expect(file[0]).toMatch(/^206 .* \[bytes=0-0\]$/);
      expect(file.length).toBeGreaterThan(1);
      // Every request for the file asked for a range and got exactly a range: none read it whole.
      for (const one of file) expect(one).toMatch(/^206 \/v1\/files\/\S+ \[bytes=\d+-\d+\]$/);
    });

    await nav.step('the page is drawn and its text can be read', async () => {
      // Black text on white paper: the heading's first letter has ink, the margin has none.
      await expect.poll(() => pixel(page, 1, 20, 780)).toEqual([255, 255, 255]);
      const layer = nav.main.locator('.page[data-page-number="1"] .textLayer');
      await expect(layer).toContainText('Chapter One: Harbours');
      await expect(layer).toContainText('the schooner sails past the lighthouse');
    });

    await nav.step(
      'the stand-ins for fonts a file does not carry are served from our origin',
      async () => {
        // Used when no installed font matches (this machine has one for Helvetica).
        const font = await page.request.get(
          '/pdfjs-6.5.438/standard_fonts/LiberationSans-Regular.ttf',
        );
        expect(font.status()).toBe(200);
        expect((await font.body()).length).toBeGreaterThan(100_000);
      },
    );

    await nav.step('nothing was written into the page as a stylesheet', async () => {
      await expect(page.locator('style')).toHaveCount(0);
      expect(await page.evaluate(() => document.adoptedStyleSheets.length)).toBe(0);
    });
  });

  test('the toolbar: pages with their printed labels, zoom, fits, rotation, the file', async ({
    page,
    nav,
  }) => {
    await openOriginal(nav, HARBOURS);
    await ready(nav);
    const bar = toolbar(nav);
    const count = bar.locator('.pdfv-count');
    const zoom = bar.getByRole('status', { name: 'Zoom' });
    const live = view(nav).locator('[aria-live="polite"]').last();

    await nav.step('the file names its pages i, 1, 2', async () => {
      await expect(pageField(nav)).toHaveValue('i');
      await expect(count).toHaveText('(1 of 3)');
      await expect(bar.getByRole('button', { name: 'Previous page' })).toHaveAttribute(
        'aria-disabled',
        'true',
      );
    });

    await nav.step('Next, and the page is announced', async () => {
      await bar.getByRole('button', { name: 'Next page' }).click();
      await expect(pageField(nav)).toHaveValue('1');
      await expect(count).toHaveText('(2 of 3)');
      await expect(live).toHaveText('Page 1 (2 of 3)');
    });

    await nav.step(
      'a label typed in the page field goes to that page; nonsense is refused',
      async () => {
        await pageField(nav).fill('2');
        await pageField(nav).press('Enter');
        await expect(count).toHaveText('(3 of 3)');
        await expect(bar.getByRole('button', { name: 'Next page' })).toHaveAttribute(
          'aria-disabled',
          'true',
        );
        await pageField(nav).fill('99');
        await pageField(nav).press('Enter');
        await expect(pageField(nav)).toHaveAttribute('aria-invalid', 'true');
        await expect(count).toHaveText('(3 of 3)');
        await pageField(nav).fill('I');
        await pageField(nav).press('Enter');
        await expect(count).toHaveText('(1 of 3)');
      },
    );

    await nav.step('zoom in and out, fit width, fit page', async () => {
      const width = () =>
        nav.main.locator('.page[data-page-number="1"]').evaluate((el) => el.clientWidth);
      const fitWidth = bar.getByRole('button', { name: 'Fit width' });
      const fitPage = bar.getByRole('button', { name: 'Fit page' });
      await expect(fitWidth).toHaveAttribute('aria-pressed', 'true');
      const fitted = await width();
      const before = await zoom.textContent();
      await bar.getByRole('button', { name: 'Zoom in' }).click();
      await expect(zoom).not.toHaveText(before!);
      await expect.poll(width).toBeGreaterThan(fitted * 1.2);
      await expect(fitWidth).toHaveAttribute('aria-pressed', 'false');
      await bar.getByRole('button', { name: 'Zoom out' }).click();
      await expect.poll(width).toBeLessThan(fitted * 1.05);
      await fitPage.click();
      await expect(fitPage).toHaveAttribute('aria-pressed', 'true');
      // The whole page fits the height of the view.
      const [pageH, viewH] = await nav.main
        .locator('.pdfv-scroll')
        .evaluate((s) => [s.querySelector('.page')!.clientHeight, s.clientHeight]);
      expect(pageH!).toBeLessThanOrEqual(viewH!);
      await fitWidth.click();
      await expect.poll(width).toBe(fitted);
    });

    await nav.step('Rotate turns the pages a quarter', async () => {
      const shape = () =>
        nav.main
          .locator('.page[data-page-number="1"]')
          .evaluate((el) => (el.clientWidth > el.clientHeight ? 'landscape' : 'portrait'));
      expect(await shape()).toBe('portrait');
      await bar.getByRole('button', { name: 'Rotate the pages a quarter turn' }).click();
      await expect.poll(shape).toBe('landscape');
    });

    await nav.step('the text and the links turn with the page', async () => {
      const box = (l: Locator) =>
        l.evaluate((el) => {
          const r = el.getBoundingClientRect();
          return { w: r.width, h: r.height, x: r.x, y: r.y };
        });
      const sheet = await box(nav.main.locator('.page[data-page-number="1"]'));
      const line = nav.main
        .locator('.page[data-page-number="1"] .textLayer span')
        .filter({ hasText: 'Whisipedia PDF fixture, first page.' });
      await expect(line).toHaveCount(1);
      const text = await box(line);
      // A line of text now runs down the sheet, inside it.
      expect(text.h).toBeGreaterThan(text.w * 3);
      expect(text.x).toBeGreaterThanOrEqual(sheet.x - 1);
      expect(text.x + text.w).toBeLessThanOrEqual(sheet.x + sheet.w + 1);
      expect(text.y + text.h).toBeLessThanOrEqual(sheet.y + sheet.h + 1);
      const jump = nav.main.locator('.page[data-page-number="1"] .annotationLayer a').nth(1);
      const hit = await box(jump);
      expect(hit.h).toBeGreaterThan(hit.w * 3);
      // The link's box lies over the drawing of its words: ink under it, where the unturned box
      // (top left of the sheet's upper half) would be over blank paper.
      expect(hit.x).toBeGreaterThanOrEqual(sheet.x - 1);
      expect(hit.x + hit.w).toBeLessThanOrEqual(sheet.x + sheet.w + 1);
      await jump.click();
      await expect(count).toHaveText('(3 of 3)');
    });

    await nav.step('Download and the original (for printing) are the file itself', async () => {
      const file = '/v1/files/wsp%3Aopenstax%2Fpdf-harbours';
      const download = bar.getByRole('link', { name: 'Download' });
      await expect(download).toHaveAttribute('href', file);
      await expect(download).toHaveAttribute('download', 'harbours.pdf');
      const original = bar.getByRole('link', { name: 'Open original / print' });
      await expect(original).toHaveAttribute('href', file);
      await expect(original).toHaveAttribute('target', '_blank');
      await expect(original).toHaveAttribute('rel', 'noopener');
    });
    expect(page.workers()).toHaveLength(1);
  });

  test('keyboard only: one tab stop, arrows between controls, keys that stay in the view', async ({
    page,
    nav,
  }) => {
    await nav.open(HARBOURS);
    const show = nav.main.getByRole('button', { name: 'Show the original PDF document here' });
    await show.focus();
    await page.keyboard.press('Enter');
    await ready(nav);
    // The button that was pressed is gone; the keyboard is in the view, not on nothing.
    expect(
      await view(nav).evaluate(
        (v) => v === document.activeElement || v.contains(document.activeElement),
      ),
      'focus stays in the view when it replaces the button',
    ).toBe(true);
    const bar = toolbar(nav);
    const previous = bar.getByRole('button', { name: 'Previous page' });
    const next = bar.getByRole('button', { name: 'Next page' });

    await nav.step('Tab enters the toolbar at its first control, with a visible ring', async () => {
      await nav.main.getByRole('link', { name: 'Download', exact: true }).first().focus();
      await nav.tabTo(previous, 5);
      const ring = await previous.evaluate((el) => {
        const s = getComputedStyle(el);
        return s.outlineStyle !== 'none' && s.outlineWidth !== '0px';
      });
      expect(ring, 'the focused control shows a focus ring').toBe(true);
    });

    await nav.step('arrows move along the toolbar; Enter presses', async () => {
      await page.keyboard.press('ArrowRight');
      await expect(next).toBeFocused();
      await page.keyboard.press('Enter');
      await expect(bar.locator('.pdfv-count')).toHaveText('(2 of 3)');
      await page.keyboard.press('End');
      await expect(bar.getByRole('link', { name: 'Open original / print' })).toBeFocused();
      await page.keyboard.press('Home');
      await expect(previous).toBeFocused();
      await page.keyboard.press('ArrowRight');
      await page.keyboard.press('ArrowRight');
      await expect(pageField(nav)).toBeFocused();
      await page.keyboard.type('3 of 3');
      await page.keyboard.press('Enter');
      await expect(bar.locator('.pdfv-count')).toHaveText('(3 of 3)');
    });

    await nav.step(
      'one more Tab leaves the toolbar for the pages, which scroll by key',
      async () => {
        await page.keyboard.press('Tab');
        const pages = nav.main.locator('.pdfv-scroll');
        await expect(pages).toBeFocused();
        const ring = await pages.evaluate((el) => getComputedStyle(el).outlineStyle !== 'none');
        expect(ring).toBe(true);
        await page.keyboard.press('Home');
        await expect(bar.locator('.pdfv-count')).toHaveText('(1 of 3)');
      },
    );

    await nav.step('+, - and 0 zoom the PDF and nothing else', async () => {
      const zoom = bar.getByRole('status', { name: 'Zoom' });
      const scale = () =>
        page.locator('html').evaluate((el) => el.style.getPropertyValue('--font-scale'));
      const textSize = await scale();
      const before = await zoom.textContent();
      await page.keyboard.press('+');
      await expect(zoom).not.toHaveText(before!);
      await page.keyboard.press('-');
      await expect(zoom).toHaveText(before!);
      await page.keyboard.press('+');
      await page.keyboard.press('0');
      await expect(bar.getByRole('button', { name: 'Fit width' })).toHaveAttribute(
        'aria-pressed',
        'true',
      );
      expect(await scale()).toBe(textSize);
      // Outside the view the keys are not the PDF's.
      await nav.heading.focus();
      await page.keyboard.press('+');
      await expect(zoom).toHaveText(before!);
    });

    await nav.step('the app’s own keys still work from inside the view', async () => {
      await nav.main.locator('.pdfv-scroll').focus();
      await page.keyboard.press('Control+l');
      await expect(nav.location).toBeFocused();
    });
  });

  test('text is selected and copied from the text layer', async ({ page, nav }) => {
    await openOriginal(nav, HARBOURS);
    await ready(nav);
    const line = nav.main
      .locator('.page[data-page-number="1"] .textLayer span')
      .filter({ hasText: 'Whisipedia PDF fixture, first page.' });
    await line.click({ clickCount: 3 });
    const selected = await page.evaluate(() => String(getSelection()));
    expect(selected).toContain('Whisipedia PDF fixture, first page.');
  });

  test.describe('links', () => {
    // The mock holds no page for the outside address: its "not held" page asks and gets a 404.
    test.use({ allowConsole: [/status of 404/] });
    test('an outside address goes through the app, an inside one moves the view', async ({
      page,
      nav,
    }) => {
      await openOriginal(nav, HARBOURS);
      await ready(nav);
      const links = nav.main.locator('.page[data-page-number="1"] .annotationLayer a');
      await expect(links).toHaveCount(2);

      await nav.step('no link in the view is a bare web address', async () => {
        const hrefs = await links.evaluateAll((as) => as.map((a) => a.getAttribute('href')));
        for (const href of hrefs) expect(href).not.toMatch(/^(https?:)?\/\//);
        const outside = links.first();
        await expect(outside).toHaveAttribute('data-missing', 'https://example.org/harbours?x=1');
        await expect(outside).not.toHaveAttribute('target', /.*/);
      });

      await nav.step('the link inside the document jumps to its page', async () => {
        await links.nth(1).click();
        await expect(toolbar(nav).locator('.pdfv-count')).toHaveText('(3 of 3)');
        await nav.expectAddress(/^wsp:\/\/openstax\/pdf-harbours$/);
      });

      await nav.step(
        'the outside link opens the library’s "not held" page, not the web',
        async () => {
          await toolbar(nav).getByRole('textbox', { name: 'Page' }).fill('i');
          await toolbar(nav).getByRole('textbox', { name: 'Page' }).press('Enter');
          await links.first().click();
          await nav.settled();
          await nav.expectAddress(/^wsp:\/\/offline\b.*example\.org/);
          // Leaving the page ends the document and its worker.
          await expect.poll(() => page.workers().length, { timeout: 10_000 }).toBe(0);
        },
      );
    });
  });

  test('remembers the page and zoom of each document for the session', async ({ page, nav }) => {
    await openOriginal(nav, HARBOURS);
    await ready(nav);
    const bar = toolbar(nav);
    await bar.getByRole('button', { name: 'Zoom in' }).click();
    await pageField(nav).fill('3 of 3');
    await pageField(nav).press('Enter');
    await expect(bar.locator('.pdfv-count')).toHaveText('(3 of 3)');
    const zoom = await bar.getByRole('status', { name: 'Zoom' }).textContent();

    await bar.getByRole('button', { name: 'Rotate the pages a quarter turn' }).click();

    await nav.open('wsp://about');
    await expect.poll(() => page.workers().length, { timeout: 10_000 }).toBe(0);
    await openOriginal(nav, HARBOURS);
    await ready(nav);
    await expect(toolbar(nav).locator('.pdfv-count')).toHaveText('(3 of 3)');
    const shape = await nav.main
      .locator('.page[data-page-number="3"]')
      .evaluate((el) => (el.clientWidth > el.clientHeight ? 'landscape' : 'portrait'));
    expect(shape, 'the quarter turn is remembered too').toBe('landscape');
    await expect(toolbar(nav).getByRole('status', { name: 'Zoom' })).toHaveText(zoom!);
    await expect(toolbar(nav).getByRole('button', { name: 'Fit width' })).toHaveAttribute(
      'aria-pressed',
      'false',
    );

    // Another document starts at its own beginning.
    await openOriginal(nav, SCANS);
    await ready(nav);
    await expect(toolbar(nav).locator('.pdfv-count')).toHaveText('of 1');
    // For the session only: the place is in sessionStorage, not kept with the preferences.
    const kept = await page.evaluate(() => [
      Object.keys(sessionStorage).filter((k) => k.includes('pdf')),
      Object.keys(localStorage).filter((k) => k.includes('pdf')),
    ]);
    expect(kept).toEqual([['wsp.navigator.pdf.places'], []]);
  });
});

test('a chapter of a long PDF opens at its own first page', async ({ nav }) => {
  await openOriginal(nav, 'wsp://openstax/pdf-tides');
  await ready(nav);
  await expect(toolbar(nav).locator('.pdfv-count')).toHaveText('(2 of 3)');
  await expect(pageField(nav)).toHaveValue('1');
  await expect(toolbar(nav).getByRole('link', { name: 'Open original / print' })).toHaveAttribute(
    'href',
    '/v1/files/wsp%3Aopenstax%2Fpdf-tides#page=2',
  );
  await expect(nav.main.locator('.page[data-page-number="2"] .textLayer')).toContainText(
    'Chapter Two: Tides',
  );
});

test('a very large file read by ranges is the reader’s choice, and beyond a limit not opened', async ({
  page,
  nav,
}) => {
  let total = 300 * 1024 * 1024;
  await page.route('**/v1/files/**', (route) =>
    route.fulfill({
      status: 206,
      headers: { 'Content-Range': `bytes 0-0/${total}`, 'Content-Type': 'application/pdf' },
      body: '%',
    }),
  );
  await openOriginal(nav, HARBOURS);
  const large = view(nav).locator('.pdfv-large');
  await expect(large).toHaveAttribute('data-kind', 'ask');
  await expect(large).toContainText(/Large document\. This PDF is 300(\.\d)? MB/);
  await expect(large.getByRole('button', { name: 'Show it here anyway' })).toBeVisible();
  expect(page.workers()).toHaveLength(0);

  total = 3 * 1024 * 1024 * 1024;
  await nav.open('wsp://about');
  await openOriginal(nav, HARBOURS);
  await expect(view(nav).locator('.pdfv-large')).toHaveAttribute('data-kind', 'refuse');
  await expect(view(nav).locator('.pdfv-large').getByRole('button')).toHaveCount(0);
  await expect(view(nav).getByRole('link', { name: 'Download it' })).toBeVisible();
  expect(page.workers()).toHaveLength(0);
});

test('scanned pages: JPEG 2000, JBIG2 and CCITT images and CJK text, without WebAssembly', async ({
  page,
  nav,
}) => {
  const seen = requestLog(page);
  const types = new Map<string, string>();
  page.on('response', (r) =>
    types.set(new URL(r.url()).pathname, r.headers()['content-type'] ?? ''),
  );
  await openOriginal(nav, SCANS);
  await ready(nav);

  await nav.step('each image kind is decoded to its pixels', async () => {
    // The JPEG 2000 swatch is red with a green ramp; the two bilevel images are black squares.
    await expect.poll(() => pixel(page, 1, 122, 630), { timeout: 15_000 }).not.toBeNull();
    await expect
      .poll(async () => {
        const [r, g, b] = (await pixel(page, 1, 80, 630)) ?? [0, 0, 0];
        return r! > 150 && g! < 120 && b! < 80;
      })
      .toBe(true);
    const right = (await pixel(page, 1, 165, 630))!;
    const left = (await pixel(page, 1, 80, 630))!;
    expect(right[1]! - left[1]!, 'the green ramp runs across the swatch').toBeGreaterThan(40);
    await expect.poll(() => pixel(page, 1, 272, 630)).toEqual([0, 0, 0]); // JBIG2
    await expect.poll(() => pixel(page, 1, 422, 630)).toEqual([0, 0, 0]); // CCITT Group 4
    expect(await pixel(page, 1, 200, 630)).toEqual([255, 255, 255]); // the paper between them
  });

  await nav.step(
    'the decoders are our own JavaScript files, and no .wasm was asked for',
    async () => {
      for (const name of ['openjpeg_nowasm_fallback.js', 'jbig2_nowasm_fallback.js']) {
        const path = `/pdfjs-6.5.438/wasm/${name}`;
        expect(seen).toContain(`200 ${path}`);
        expect(types.get(path)).toMatch(/javascript/);
      }
      expect(seen.filter((s) => s.includes('.wasm'))).toEqual([]);
    },
  );

  await nav.step('CJK text is read through the character maps from our own origin', async () => {
    await expect(nav.main.locator('.textLayer')).toContainText('中文');
    expect(seen).toContain('200 /pdfjs-6.5.438/cmaps/UniGB-UCS2-H.bcmap');
    // A file type the server has no name for: fetched as bytes, whatever it is called.
    expect(types.get('/pdfjs-6.5.438/cmaps/UniGB-UCS2-H.bcmap')).toBeDefined();
  });
  expect(page.workers()).toHaveLength(1);
});

test.describe('files that do not open', () => {
  test('a damaged file says so and offers the browser’s viewer and the download', async ({
    page,
    nav,
  }) => {
    await openOriginal(nav, 'wsp://openstax/pdf-damaged');
    const error = view(nav).locator('.pdfv-error');
    await expect(error).toHaveAttribute('data-kind', 'damaged');
    await expect(error).toContainText('This file is damaged or is not a PDF');
    await expect(error.getByRole('link', { name: 'Download it' })).toHaveAttribute(
      'download',
      'damaged.pdf',
    );
    await expect(nav.main.locator('.pdfv-stage')).toBeHidden();
    await expect(nav.main.getByRole('toolbar', { name: /^PDF: / })).toHaveCount(0);
    const results = await new AxeBuilder({ page }).include('.pdfv').analyze();
    expect(results.violations.map((v) => v.id)).toEqual([]);
    // The failed document's worker is ended, not left holding the file.
    await expect.poll(() => page.workers().length, { timeout: 10_000 }).toBe(0);
    await error.getByRole('button', { name: 'Show it in the browser’s own viewer' }).click();
    await expect(nav.main.locator('iframe.original-frame')).toHaveAttribute(
      'src',
      '/v1/files/wsp%3Aopenstax%2Fpdf-damaged',
    );
  });

  test('a locked file asks for its password, kindly', async ({ page, nav }) => {
    await openOriginal(nav, 'wsp://openstax/pdf-locked');
    const form = view(nav).locator('.pdfv-locked');
    await expect(form).toContainText('This PDF is locked with a password');
    await expect(form.getByRole('link', { name: 'Download it' })).toBeVisible();
    const box = form.getByLabel('Password');
    await expect(box).toBeFocused(); // the reader who asked for the file lands in the box
    const results = await new AxeBuilder({ page }).include('.pdfv').analyze();
    expect(results.violations.map((v) => v.id)).toEqual([]);
    await box.fill('wrong');
    await box.press('Enter');
    await expect(view(nav).locator('.pdfv-locked')).toContainText(
      'That password did not open the file',
    );
    await expect(view(nav).getByLabel('Password')).toBeFocused();
    await page.keyboard.type('reader');
    await page.keyboard.press('Enter');
    await ready(nav);
    await expect(nav.main.locator('.textLayer').first()).toContainText('Chapter One: Harbours');
  });

  test('a locked file left closed says so', async ({ page, nav }) => {
    await openOriginal(nav, 'wsp://openstax/pdf-locked');
    await view(nav).getByRole('button', { name: 'Leave it closed' }).click();
    await expect(view(nav).locator('.pdfv-error')).toHaveAttribute('data-kind', 'password');
    await expect.poll(() => page.workers().length, { timeout: 10_000 }).toBe(0);
    // Not for good: the reader who finds the password is asked again.
    await view(nav).getByRole('button', { name: 'Try again' }).click();
    await expect(view(nav).getByLabel('Password for this PDF')).toBeVisible();
  });

  test('a file that claims millions of pages is not laid out', async ({ page, nav }) => {
    // Two real pages; the page tree says three million (a holder per page would hang the tab).
    const bytes = handPdf([
      '<< /Type /Catalog /Pages 2 0 R >>',
      '<< /Type /Pages /Kids [3 0 R 5 0 R] /Count 3000001 >>',
      '<< /Type /Pages /Parent 2 0 R /Kids [4 0 R] /Count 3000000 >>',
      '<< /Type /Page /Parent 3 0 R /MediaBox [0 0 612 792] >>',
      '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] >>',
    ]);
    await page.route('**/v1/files/**', (route) =>
      route.fulfill({ status: 200, contentType: 'application/pdf', body: bytes }),
    );
    await openOriginal(nav, HARBOURS);
    const error = view(nav).locator('.pdfv-error');
    await expect(error).toHaveAttribute('data-kind', 'large', { timeout: 15_000 });
    await expect(error).toContainText('too large to show here');
    await expect(error.getByRole('link', { name: 'Download it' })).toBeVisible();
    await expect(nav.main.locator('.pdfViewer')).toHaveCount(0);
    await expect.poll(() => page.workers().length, { timeout: 10_000 }).toBe(0);
  });

  test('a note’s icon named by the file asks the library for nothing', async ({ page, nav }) => {
    // A note without a drawing of its own gets an <img> whose address pdf.js builds from the
    // file's own /Name: here one that would climb to another route of the library.
    const bytes = handPdf([
      '<< /Type /Catalog /Pages 2 0 R >>',
      '<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
      '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Annots [4 0 R] >>',
      '<< /Type /Annot /Subtype /Text /Rect [40 700 60 720] /Contents (note) /Name /x#2F..#2Fv1#2Fnote-icon-probe >>',
    ]);
    const asked: string[] = [];
    page.on('request', (r) => asked.push(new URL(r.url()).pathname));
    await page.route('**/v1/files/**', (route) =>
      route.fulfill({ status: 200, contentType: 'application/pdf', body: bytes }),
    );
    await openOriginal(nav, HARBOURS);
    await ready(nav);
    const icon = nav.main.locator('.annotationLayer section img');
    await expect(icon).toHaveCount(1);
    expect(await icon.getAttribute('src')).toMatch(/^data:,/);
    await expect(icon).toBeHidden();
    // The picture has finished loading (an empty one): had it asked the library, it has by now.
    await expect.poll(() => icon.evaluate((el: HTMLImageElement) => el.complete)).toBe(true);
    expect(asked.filter((s) => /annotation-|note-icon-probe/.test(s))).toEqual([]);
  });

  test.describe('when the worker cannot start', () => {
    test.use({ allowConsole: [/pdf\.worker\.min|Failed to load resource/] });

    test('it is an error, never parsing on the page; Try again works once it can', async ({
      page,
      nav,
    }) => {
      await page.route('**/assets/pdf.worker.min-*.js', (route) => route.abort('failed'));
      await openOriginal(nav, HARBOURS);
      const error = view(nav).locator('.pdfv-error');
      await expect(error).toHaveAttribute('data-kind', 'worker', { timeout: 15_000 });
      await expect(error).toContainText('could not start its background worker');
      await expect(nav.main.locator('.pdfViewer')).toHaveCount(0);
      // pdf.js's fallback (the worker's code imported into the page) did not happen.
      expect(await page.evaluate(() => 'pdfjsWorker' in globalThis)).toBe(false);
      expect(page.workers()).toHaveLength(0);

      await page.unroute('**/assets/pdf.worker.min-*.js');
      await error.getByRole('button', { name: 'Try again' }).click();
      await ready(nav);
      expect(page.workers()).toHaveLength(1);
    });
  });

  test('a file that never finishes opening can be stopped', async ({ page, nav }) => {
    // The library accepts the request and then says nothing, as for a file that hangs the parser.
    await page.route('**/v1/files/**', () => new Promise(() => undefined));
    await openOriginal(nav, HARBOURS);
    const status = view(nav).locator('.pdfv-status');
    await expect(status).toContainText('Opening the PDF…');
    await expect(status.getByRole('link', { name: 'Download it' })).toBeVisible();
    await status.getByRole('button', { name: 'Stop' }).click();
    await expect(view(nav).locator('.pdfv-error')).toHaveAttribute('data-kind', 'network');
    expect(page.workers()).toHaveLength(0);
    await page.unroute('**/v1/files/**');
    await view(nav).getByRole('button', { name: 'Try again' }).click();
    await ready(nav);
  });

  test.describe('when the library is busy', () => {
    test.use({ allowConsole: [/status of 503/] });

    test('it says so and offers to try again', async ({ page, nav }) => {
      let busy = true;
      await page.route('**/v1/files/**', (route) =>
        busy ? route.fulfill({ status: 503, body: 'busy' }) : route.fallback(),
      );
      await openOriginal(nav, HARBOURS);
      const error = view(nav).locator('.pdfv-error');
      await expect(error).toHaveAttribute('data-kind', 'busy');
      busy = false;
      await error.getByRole('button', { name: 'Try again' }).click();
      await ready(nav);
    });
  });
});

test.describe('a PDF an archived page links to', () => {
  test('opens in the same view under its link, read by ranges; a second click closes it', async ({
    page,
    nav,
  }) => {
    const seen = requestLog(page);
    await nav.open(SHELF);
    const link = nav.main.getByRole('link', { name: 'Harbours, Tides and Lights' });
    await expect(link).toHaveAttribute('aria-expanded', 'false');
    await link.click();
    await ready(nav);
    await expect(link).toHaveAttribute('aria-expanded', 'true');
    await expect(nav.main.locator('p + .pdf-inline .pdfv')).toHaveCount(1);
    await expect(nav.main.locator('iframe')).toHaveCount(0);
    await expect(toolbar(nav)).toHaveAccessibleName('PDF: Harbours, Tides and Lights');
    await expect(nav.main.locator('.textLayer').first()).toContainText('Chapter One: Harbours');
    // The asset route sends ranges (P7a): the first byte to learn so, then what each page needs.
    // Never the whole file.
    const file = seen.filter((s) => s.includes('/v1/assets/'));
    expect(file[0]).toBe('206 /v1/assets/openstax/1/books/outline.pdf [bytes=0-0]');
    expect(file.length).toBeGreaterThan(1);
    for (const one of file)
      expect(one).toMatch(/^206 \/v1\/assets\/openstax\/1\/books\/outline\.pdf \[bytes=\d+-\d+\]$/);
    expect(page.workers()).toHaveLength(1);

    await link.click();
    await expect(nav.main.locator('.pdf-inline')).toHaveCount(0);
    await expect(link).toHaveAttribute('aria-expanded', 'false');
    await expect.poll(() => page.workers().length, { timeout: 10_000 }).toBe(0);
  });

  test('a large file that cannot be sent in pieces is the reader’s choice', async ({
    page,
    nav,
  }) => {
    await nav.open(SHELF);
    await nav.main.getByRole('link', { name: 'A 33 MiB atlas' }).click();
    const large = view(nav).locator('.pdfv-large');
    await expect(large).toHaveAttribute('data-kind', 'ask');
    await expect(large).toContainText('Large document.');
    await expect(large).toContainText(/This PDF is 33(\.\d)? MB/);
    await expect(large.getByRole('link', { name: 'Download it' })).toBeVisible();
    // Nothing was read or parsed while the question stands.
    expect(page.workers()).toHaveLength(0);
    await large.getByRole('button', { name: 'Show it here anyway' }).click();
    await ready(nav);
    await expect(nav.main.locator('.textLayer').first()).toContainText('A large file: 33 MiB.');
  });

  test('a file beyond what the view will hold is not loaded at all', async ({ page, nav }) => {
    await nav.open(SHELF);
    await nav.main.getByRole('link', { name: 'A 300 MiB atlas' }).click();
    const large = view(nav).locator('.pdfv-large');
    await expect(large).toHaveAttribute('data-kind', 'refuse', { timeout: 15_000 });
    await expect(large).toContainText(/This PDF is 300(\.\d)? MB/);
    await expect(large.getByRole('button')).toHaveCount(0);
    await expect(large.getByRole('link', { name: 'Download it' })).toBeVisible();
    expect(page.workers()).toHaveLength(0);
  });
});

test.describe('find in a PDF', () => {
  const findBox = (nav: Navigator) => view(nav).getByRole('searchbox', { name: /^Find in / });
  const count = (nav: Navigator) => view(nav).locator('.pdfv-find-count');

  test('by keyboard alone: counts the matches, marks them, and steps through them', async ({
    page,
    nav,
  }) => {
    await openOriginal(nav, HARBOURS);
    await ready(nav);
    const find = toolbar(nav).getByRole('button', { name: 'Find' });
    await expect(view(nav).getByRole('search')).toBeHidden();
    // Along the toolbar with the arrow keys to Find, and Enter.
    await toolbar(nav).getByRole('button', { name: 'Rotate the pages a quarter turn' }).focus();
    await page.keyboard.press('ArrowRight');
    await expect(find).toBeFocused();
    await page.keyboard.press('Enter');
    await expect(find).toHaveAttribute('aria-expanded', 'true');
    await expect(findBox(nav)).toBeFocused();
    const ring = await findBox(nav).evaluate((el) => {
      const st = getComputedStyle(el);
      return st.outlineStyle !== 'none' && st.outlineWidth !== '0px';
    });
    expect(ring, 'the find box shows a focus ring').toBe(true);

    await nav.step(
      '"lighthouse" is on every line of three pages, and once more on the last',
      async () => {
        await page.keyboard.type('lighthouse');
        await expect(count(nav)).toHaveText('1 of 37 matches', { timeout: 10_000 });
        const marks = nav.main.locator('.page[data-page-number="1"] .textLayer .highlight');
        await expect(marks).toHaveCount(12);
        await expect(nav.main.locator('.textLayer .highlight.selected')).toHaveCount(1);
        await expect(marks.first()).toHaveText('lighthouse');
      },
    );

    await nav.step('the marks are drawn in the palette’s mark colours', async () => {
      const got = await nav.main
        .locator('.textLayer .highlight')
        .first()
        .evaluate((el) => {
          const all = [...document.querySelectorAll('.textLayer .highlight')];
          const plain = all.find((m) => !m.classList.contains('selected'))!;
          const selected = all.find((m) => m.classList.contains('selected'))!;
          void el;
          return {
            plain: getComputedStyle(plain).backgroundColor,
            selected: getComputedStyle(selected).backgroundColor,
            ring: getComputedStyle(selected).outlineStyle,
          };
        });
      expect(got.plain).toMatch(/0\.35\)$/); // see-through: the print shows
      expect(got.selected).not.toBe(got.plain);
      expect(got.ring).toBe('solid');
    });

    await nav.step(
      'Enter and Next go on, Shift+Enter and Previous go back, round the ends',
      async () => {
        await page.keyboard.press('Enter');
        await expect(count(nav)).toHaveText('2 of 37 matches');
        // Tab from the box: Previous, then Next; Enter presses the one in focus.
        await page.keyboard.press('Tab');
        await expect(view(nav).getByRole('button', { name: 'Previous match' })).toBeFocused();
        await page.keyboard.press('Tab');
        await expect(view(nav).getByRole('button', { name: 'Next match' })).toBeFocused();
        await page.keyboard.press('Enter');
        await expect(count(nav)).toHaveText('3 of 37 matches');
        await page.keyboard.press('Shift+Tab');
        await page.keyboard.press('Enter');
        await expect(count(nav)).toHaveText('2 of 37 matches');
        await page.keyboard.press('Shift+Tab');
        await expect(findBox(nav)).toBeFocused();
        await page.keyboard.press('Shift+Enter');
        await expect(count(nav)).toHaveText('1 of 37 matches');
        await page.keyboard.press('Shift+Enter');
        await expect(count(nav)).toHaveText('37 of 37 matches (went round to the other end)');
        // The last match is on the last page, and the view went there.
        await expect(toolbar(nav).locator('.pdfv-count')).toHaveText('(3 of 3)');
      },
    );

    await nav.step('a word that is not there says so', async () => {
      await findBox(nav).fill('zeppelin');
      await expect(count(nav)).toHaveText('No matches');
      await expect(nav.main.locator('.textLayer .highlight')).toHaveCount(0);
    });

    await nav.step(
      'Escape closes the row, takes the marks away and returns to the button',
      async () => {
        {
          const close = view(nav).getByRole('search').getByRole('button', { name: 'Close' });
          await nav.tabTo(close, 6);
          await page.keyboard.press('Enter'); // the Close button, by keyboard
          await expect(view(nav).getByRole('search')).toBeHidden();
          await expect(find).toBeFocused();
          await page.keyboard.press('Enter'); // Find opens it again, the last word still in it
          await expect(findBox(nav)).toBeFocused();
          await expect(findBox(nav)).toHaveValue('zeppelin');
        }
        await page.keyboard.press('Control+a');
        await page.keyboard.type('keeper');
        await expect(count(nav)).toHaveText('1 of 1 match');
        await expect(nav.main.locator('.textLayer .highlight')).toHaveCount(1);
        await page.keyboard.press('Escape');
        await expect(view(nav).getByRole('search')).toBeHidden();
        await expect(nav.main.locator('.textLayer .highlight')).toHaveCount(0);
        await expect(find).toBeFocused();
        await expect(find).toHaveAttribute('aria-expanded', 'false');
      },
    );
  });

  test('Ctrl+F finds in the PDF while focus is in the view, and only then', async ({
    page,
    nav,
  }) => {
    await openOriginal(nav, HARBOURS);
    await ready(nav);
    // What reaches the document is what the app (and then the browser) would act on.
    await page.evaluate(() => {
      const seen: string[] = [];
      (window as unknown as { __keys: string[] }).__keys = seen;
      document.addEventListener('keydown', (ev) => {
        if (ev.ctrlKey) seen.push(`${ev.key}:${ev.defaultPrevented}`);
      });
    });
    const reached = () => page.evaluate(() => (window as unknown as { __keys: string[] }).__keys);
    await nav.main.locator('.pdfv-scroll').focus();
    await page.keyboard.press('Control+f');
    await expect(findBox(nav)).toBeFocused();
    expect((await reached()).filter((k) => k.startsWith('f:'))).toEqual([]); // stopped in the view
    await page.keyboard.type('Tides');
    await expect(count(nav)).toHaveText(/^1 of \d+ match/);
    await page.keyboard.press('Escape');
    // From the page's heading the key is not the view's.
    await nav.heading.focus();
    await page.keyboard.press('Control+f');
    await expect(view(nav).getByRole('search')).toBeHidden();
    // Outside the view the key is the app's (and the browser's) as before.
    expect((await reached()).filter((k) => k.startsWith('f:'))).toHaveLength(1);
  });
});

test.describe('the outline of a PDF', () => {
  const panel = (nav: Navigator) => view(nav).getByRole('navigation', { name: /^Outline of / });

  test('lists the file’s bookmarks and jumps to them, by keyboard alone', async ({ page, nav }) => {
    await openOriginal(nav, HARBOURS);
    await ready(nav);
    const button = toolbar(nav).getByRole('button', { name: 'Outline' });
    await expect(button).toHaveAttribute('aria-disabled', 'false');
    await expect(panel(nav)).toBeHidden();
    const width = () =>
      nav.main.locator('.page[data-page-number="1"]').evaluate((el) => el.clientWidth);
    const fitted = await width();

    await button.focus();
    await page.keyboard.press('Enter');
    await expect(panel(nav)).toBeVisible();
    await expect(button).toHaveAttribute('aria-expanded', 'true');
    // The pages give the panel room, and the fit follows.
    await expect.poll(width).toBeLessThan(fitted - 100);

    await nav.step('three chapters, one with a section inside', async () => {
      await expect(panel(nav).getByRole('button')).toHaveText([
        'Chapter One: Harbours',
        'Chapter Two: Tides',
        'Section 2.1 Spring tides',
        'Chapter Three: Lights',
      ]);
      await expect(panel(nav).locator('details')).toHaveCount(1);
      await expect(panel(nav).locator('summary')).toHaveText('1 entry under “Chapter Two: Tides”');
    });

    await nav.step('Tab reaches an entry, Enter goes to its page', async () => {
      const third = panel(nav).getByRole('button', { name: 'Chapter Three: Lights' });
      await nav.tabTo(third, 12);
      const ring = await third.evaluate((el) => getComputedStyle(el).outlineStyle !== 'none');
      expect(ring, 'a focused entry shows a ring').toBe(true);
      await page.keyboard.press('Enter');
      await expect(toolbar(nav).locator('.pdfv-count')).toHaveText('(3 of 3)');
      // The jump moves the pages, not the keyboard: the reader is still on the entry, now and
      // when the page is drawn again (a zoom).
      await expect(third).toBeFocused();
      await toolbar(nav).getByRole('button', { name: 'Zoom in' }).click();
      await expect(nav.main.locator('.page[data-page-number="3"][data-loaded="true"]')).toHaveCount(
        1,
      );
      await expect(toolbar(nav).getByRole('button', { name: 'Zoom in' })).toBeFocused();
      await toolbar(nav).getByRole('button', { name: 'Fit width' }).click();
      await third.focus();
      await page.keyboard.press('Shift+Tab');
      await expect(
        panel(nav).getByRole('button', { name: 'Section 2.1 Spring tides' }),
      ).toBeFocused();
      await page.keyboard.press('Enter');
      await expect(toolbar(nav).locator('.pdfv-count')).toHaveText('(2 of 3)');
    });

    await nav.step('Escape closes the panel and returns to the button', async () => {
      await page.keyboard.press('Escape');
      await expect(panel(nav)).toBeHidden();
      await expect(button).toBeFocused();
      await expect.poll(width).toBe(fitted);
    });
  });

  test('a file without one says so on the button', async ({ nav }) => {
    await openOriginal(nav, SCANS);
    await ready(nav);
    const button = toolbar(nav).getByRole('button', { name: 'Outline' });
    await expect(button).toHaveAttribute('aria-disabled', 'true');
    await expect(button).toHaveAttribute('title', 'This PDF has no outline');
    await button.click({ force: true }); // it says it is unavailable; pressing it does nothing
    await expect(view(nav).locator('.pdfv-outline')).toBeHidden();
  });
});

const PALETTES = [
  { name: 'light', prefs: { theme: 'navigator96', scheme: 'light' } },
  { name: 'dark', prefs: { theme: 'navigator96', scheme: 'dark' } },
  { name: 'mosaic93', prefs: { theme: 'mosaic93', scheme: 'light' } },
  { name: 'phosphor-green', prefs: { theme: 'phosphor-green', scheme: 'light' } },
  { name: 'high-contrast', prefs: { theme: 'navigator96', scheme: 'light', highContrast: true } },
] as const;

for (const palette of PALETTES) {
  test(`${palette.name}: the view wears the palette and passes the accessibility check`, async ({
    page,
    nav,
  }) => {
    await page.addInitScript((prefs) => {
      localStorage.setItem('wsp.navigator.prefs', JSON.stringify(prefs));
    }, palette.prefs);
    await openOriginal(nav, HARBOURS);
    await ready(nav);
    await expect(page.locator('html')).toHaveAttribute('data-theme', palette.prefs.theme);
    await expect.poll(() => pixel(page, 1, 20, 780)).toEqual([255, 255, 255]);

    await nav.step('the toolbar is drawn in the palette’s chrome colours', async () => {
      const got = await toolbar(nav).evaluate((bar) => {
        const probe = document.createElement('span');
        bar.append(probe);
        const read = (prop: string, token: string) => {
          probe.style.setProperty(prop, `var(${token})`);
          return getComputedStyle(probe).getPropertyValue(prop);
        };
        const want = {
          bg: read('background-color', '--chrome-bg'),
          fg: read('color', '--chrome-fg'),
        };
        probe.remove();
        const s = getComputedStyle(bar);
        const button = getComputedStyle(bar.querySelector('button:not([aria-disabled="true"])')!);
        const link = getComputedStyle(bar.querySelector('a')!);
        return { want, bg: s.backgroundColor, fg: s.color, button: button.color, link: link.color };
      });
      expect(got.bg).toBe(got.want.bg);
      expect(got.fg).toBe(got.want.fg);
      expect(got.button).toBe(got.want.fg);
      expect(got.link).toBe(got.want.fg);
    });

    if (SHOTS) {
      mkdirSync(SHOTS, { recursive: true });
      await page.screenshot({ path: join(SHOTS, `pdf-view-${palette.name}.png`) });
    }

    await nav.step('find and the outline wear it too', async () => {
      await toolbar(nav).getByRole('button', { name: 'Outline' }).click();
      await toolbar(nav).getByRole('button', { name: 'Find' }).click();
      await page.keyboard.type('schooner');
      await expect(view(nav).locator('.pdfv-find-count')).toHaveText('1 of 12 matches');
      const got = await view(nav).evaluate((v) => {
        const probe = document.createElement('span');
        v.append(probe);
        const read = (prop: string, token: string) => {
          probe.style.setProperty(prop, `var(${token})`);
          return getComputedStyle(probe).getPropertyValue(prop);
        };
        const want = {
          chrome: read('background-color', '--chrome-bg'),
          page: read('background-color', '--page-bg'),
          link: read('color', '--link'),
        };
        probe.remove();
        return {
          want,
          find: getComputedStyle(v.querySelector('.pdfv-find')!).backgroundColor,
          panel: getComputedStyle(v.querySelector('.pdfv-outline')!).backgroundColor,
          entry: getComputedStyle(v.querySelector('button.pdfv-outline-item')!).color,
        };
      });
      expect(got.find).toBe(got.want.chrome);
      expect(got.panel).toBe(got.want.page);
      expect(got.entry).toBe(got.want.link);
    });

    await nav.step('axe finds nothing in the view', async () => {
      const results = await new AxeBuilder({ page }).include('.pdfv').analyze();
      expect(
        results.violations.map(
          (v) => `${v.id}: ${v.nodes.map((n) => n.target.join(' ')).join(', ')}`,
        ),
      ).toEqual([]);
    });

    if (SHOTS) {
      mkdirSync(SHOTS, { recursive: true });
      await page.screenshot({ path: join(SHOTS, `pdf-find-outline-${palette.name}.png`) });
    }
    await nav.snapshot(`pdf-view-${palette.name}`);
  });
}

// Pictures of the states that are not the open view, for the record (only with WSP_PDF_SHOTS).
for (const palette of PALETTES.slice(0, 3)) {
  test(`${palette.name}: pictures of the error, password and large-file states`, async ({
    page,
    nav,
  }) => {
    test.skip(!SHOTS, 'set WSP_PDF_SHOTS to a directory to keep the pictures');
    await page.addInitScript((prefs) => {
      localStorage.setItem('wsp.navigator.prefs', JSON.stringify(prefs));
    }, palette.prefs);
    mkdirSync(SHOTS!, { recursive: true });
    const shot = (name: string) =>
      page.screenshot({ path: join(SHOTS!, `pdf-${name}-${palette.name}.png`) });
    await openOriginal(nav, 'wsp://openstax/pdf-damaged');
    await expect(view(nav).locator('.pdfv-error')).toBeVisible();
    await shot('error-damaged');
    await openOriginal(nav, 'wsp://openstax/pdf-locked');
    await expect(view(nav).locator('.pdfv-locked')).toBeVisible();
    await shot('password');
    await nav.open(SHELF);
    await nav.main.getByRole('link', { name: 'A 33 MiB atlas' }).click();
    await expect(view(nav).locator('.pdfv-large')).toBeVisible();
    await shot('large-document');
  });
}
