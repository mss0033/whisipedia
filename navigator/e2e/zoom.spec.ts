/**
 * The sheet view (src/zoom): a map sheet's scan panned and zoomed on a canvas, on the mock library's
 * sheet (mock/files.ts `SHEETS`), under the policy a reader gets (csp.ts). The mock's tiles are each
 * one flat colour that says which tile it is, so every test reads pixels of the canvas and asserts
 * the positive result: this tile is drawn here. The guards (fixtures.ts) fail a test on any policy
 * violation or console error.
 */
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import AxeBuilder from '@axe-core/playwright';
import type { Locator, Page } from '@playwright/test';
import { SHEET_PREVIEW_COLOUR, sheetTileColour } from '../mock/files.ts';
import {
  fitView,
  levelForView,
  levelSize,
  type Pyramid,
  panBy,
  type Size,
  type TileRef,
  tileRect,
  toScreen,
  toSheet,
  type View,
  visibleTiles,
  zoomAbout,
} from '../src/zoom/maths.ts';
import { expect, test } from './fixtures.ts';
import type { Navigator } from './support/navigator.ts';

test.skip(({ target }) => target !== 'mock', 'the sheet and its tiles are the mock library’s');

const SHEET = 'wsp://usgs-topo/HI_Puako_349899_1928_62500';
const NO_TILES = 'wsp://usgs-topo/HI_Kohala_349880_1913_62500';
const FILES = '/v1/files/wsp%3Ausgs-topo%2FHI_Puako_349899_1928_62500';
/** Set WSP_ZOOM_SHOTS to a directory to keep a picture of the view, zoomed in, in each palette. */
const SHOTS = process.env.WSP_ZOOM_SHOTS;

/** The mock's sheet as the view reads it, and the view's own limits (zoomview.ts). */
const P: Pyramid = {
  width: 5000,
  height: 6100,
  tileSize: 512,
  levels: 5,
  dpi: 576,
  template: `${FILES}/tiles/{z}/{x}/{y}.jpg?v=mock`,
};
const MAX_SCALE = 4;
const MAX_VISIBLE = 64;
const STEP = 1.5;

const zoomv = (nav: Navigator): Locator => nav.main.locator('.zoomv');
const sheet = (nav: Navigator): Locator =>
  nav.main.getByRole('application', { name: /^Map sheet: / });
const bar = (nav: Navigator): Locator => nav.main.getByRole('group', { name: 'Sheet controls' });
const readout = (nav: Navigator): Locator => zoomv(nav).locator('.zoomv-readout');
const offer = (nav: Navigator): Locator =>
  nav.main.getByRole('button', { name: 'Zoom into this sheet' });
const percent = (view: View) => `${Math.round(view.scale * 100)}% of full detail (576 dpi scan)`;

async function openView(nav: Navigator, address = SHEET): Promise<void> {
  await nav.open(address);
  await offer(nav).click();
  await expect(zoomv(nav)).toHaveAttribute('data-state', 'ready', { timeout: 15_000 });
}

/** The view's size in CSS pixels (the tests run at one device pixel to a CSS pixel). */
async function viewport(nav: Navigator): Promise<Size> {
  return sheet(nav).evaluate((el) => ({ w: el.clientWidth, h: el.clientHeight }));
}

/** The colour the canvas shows at a point of the view. */
function pixel(page: Page, x: number, y: number): Promise<number[] | null> {
  return page.evaluate(
    ([x, y]) => {
      const canvas = document.querySelector<HTMLCanvasElement>('.zoomv-canvas');
      if (!canvas?.width) return null;
      const k = canvas.width / canvas.clientWidth;
      const data = canvas
        .getContext('2d')
        ?.getImageData(Math.round(x! * k), Math.round(y! * k), 1, 1);
      return data ? [data.data[0]!, data.data[1]!, data.data[2]!] : null;
    },
    [x, y],
  );
}

/** Where the middle of a tile is drawn in a view, and the colour the mock gave that tile. */
function tileAt(view: View, vp: Size, t: TileRef): { x: number; y: number; colour: number[] } {
  const r = tileRect(P, t)!;
  const [x, y] = toScreen(view, vp, r.x + r.w / 2, r.y + r.h / 2);
  return { x, y, colour: sheetTileColour(t.z, t.x, t.y) };
}

/** The tile of the level a view is drawn from that holds the middle of the view. */
function middleTile(view: View, vp: Size): TileRef {
  const z = levelForView(P, view, vp, 1, MAX_VISIBLE);
  const level = levelSize(P, z);
  const [x, y] = toSheet(view, vp, vp.w / 2, vp.h / 2);
  return {
    z,
    x: Math.floor(((x / P.width) * level.w) / P.tileSize),
    y: Math.floor(((y / P.height) * level.h) / P.tileSize),
  };
}

/** The canvas shows this tile's own colour at its middle. */
async function expectTile(page: Page, view: View, vp: Size, t: TileRef): Promise<void> {
  const at = tileAt(view, vp, t);
  expect(at.x, 'the tile’s middle is in view').toBeGreaterThan(0);
  expect(at.x).toBeLessThan(vp.w);
  expect(at.y).toBeGreaterThan(0);
  expect(at.y).toBeLessThan(vp.h);
  await expect.poll(() => pixel(page, at.x, at.y), `tile ${t.z}/${t.x}/${t.y}`).toEqual(at.colour);
}

/** A colour token as the browser resolves it for an element. */
function token(el: Locator, name: string): Promise<string> {
  return el.evaluate((node, name) => {
    const probe = document.createElement('span');
    node.append(probe);
    probe.style.setProperty('background-color', `var(${name})`);
    const value = getComputedStyle(probe).backgroundColor;
    probe.remove();
    return value;
  }, name);
}
const rgb = (css: string): number[] => (css.match(/\d+/g) ?? []).slice(0, 3).map(Number);

function requestLog(page: Page): string[] {
  const seen: string[] = [];
  page.on('response', (r) => {
    const url = new URL(r.url());
    seen.push(`${r.status()} ${url.pathname}${url.search}`);
  });
  return seen;
}

test.describe('a map sheet', () => {
  test('shows its preview at once and opens the zoom view on the reader’s word', async ({
    page,
    nav,
  }) => {
    const seen = requestLog(page);
    await nav.open(SHEET);
    await expect(nav.heading).toContainText('Puako');
    const preview = nav.main.getByRole('img', { name: /^Preview of Puako/ });
    await expect(preview).toBeVisible();
    await expect
      .poll(() => preview.evaluate((img: HTMLImageElement) => img.naturalWidth))
      .toBe(410);
    await expect(offer(nav)).toBeVisible();
    // A page that only offers the view pays nothing for it: no script, no stylesheet, no tiles.
    expect(seen.filter((s) => /zoomview|tiles/.test(s))).toEqual([]);

    await offer(nav).click();
    await expect(zoomv(nav)).toHaveAttribute('data-state', 'ready', { timeout: 15_000 });
    await expect(sheet(nav)).toBeFocused(); // the button is gone: the view has the keyboard
    const vp = await viewport(nav);
    const fit = fitView(P, vp, 0, MAX_SCALE);

    await nav.step('the view’s own code and stylesheet arrived only now', async () => {
      expect(seen.filter((s) => /^200 \/assets\/zoomview-[\w-]+\.js$/.test(s))).toHaveLength(1);
      expect(seen.filter((s) => /^200 \/assets\/zoomview-[\w-]+\.css$/.test(s))).toHaveLength(1);
      expect(seen).toContain(`200 ${FILES}/tiles.json`);
    });

    await nav.step(
      'the tiles of the level the view needs are drawn, each in its place',
      async () => {
        // The whole sheet in view: the level whose pixels are at least the screen's, all of it.
        const z = levelForView(P, fit, vp, 1, MAX_VISIBLE);
        const level = levelSize(P, z);
        expect(level.w).toBeGreaterThan(410); // sharper than the preview, so its tiles are needed
        const cols = Math.ceil(level.w / 512);
        const rows = Math.ceil(level.h / 512);
        for (let y = 0; y < rows; y += 1)
          for (let x = 0; x < cols; x += 1) await expectTile(page, fit, vp, { z, x, y });
        // Exactly those were asked for, each once; no other level.
        const tiles = seen.filter((s) => s.includes('/tiles/'));
        expect([...tiles].sort()).toEqual(
          Array.from(
            { length: cols * rows },
            (_, i) => `200 ${FILES}/tiles/${z}/${i % cols}/${Math.floor(i / cols)}.jpg?v=mock`,
          ).sort(),
        );
      },
    );

    await nav.step(
      'beside the sheet is the palette’s ground, and the readout says the zoom',
      async () => {
        const ground = rgb(await token(zoomv(nav), '--page-bg'));
        expect(await pixel(page, 3, vp.h / 2)).toEqual(ground);
        await expect(readout(nav)).toHaveText(percent(fit));
      },
    );

    await nav.step('with the sheet: its title, its catalog line and whose it is', async () => {
      const about = zoomv(nav).locator('.zoomv-about');
      await expect(about).toContainText('Puako, Hawaii, 1928');
      await expect(about).toContainText(
        'HI Puako 349899 1928 62500 geo. US Geological Survey, scale 1:62,500.',
      );
      await expect(about).toContainText(
        'Sheet from USGS Historical Topographic Maps · Public domain',
      );
      await expect(bar(nav).getByRole('link', { name: 'Download original' })).toHaveAttribute(
        'download',
        'HI_Puako_349899_1928_62500_geo.pdf',
      );
      await expect(bar(nav).getByRole('link', { name: 'Download original' })).toHaveAttribute(
        'href',
        FILES,
      );
    });

    await nav.step(
      'nothing was written into the page as a stylesheet, and no worker runs',
      async () => {
        await expect(page.locator('style')).toHaveCount(0);
        expect(await page.evaluate(() => document.adoptedStyleSheets.length)).toBe(0);
        expect(await zoomv(nav).locator('[style]').count()).toBe(0);
        expect(page.workers()).toHaveLength(0);
      },
    );
  });

  test('the mouse: the wheel zooms about the cursor once the view has focus, a drag moves the sheet', async ({
    page,
    nav,
  }) => {
    await openView(nav);
    const vp = await viewport(nav);
    const box = (await sheet(nav).boundingBox())!;
    // Border and all: where the view's own pixels start in the window.
    const edge = await sheet(nav).evaluate((el) => ({ x: el.clientLeft, y: el.clientTop }));
    const ox = box.x + edge.x;
    const oy = box.y + edge.y;
    let view = fitView(P, vp, 0, MAX_SCALE);
    // The middle of tile 3/4 of the largest level: the wheel is turned over this very spot.
    const spot = tileAt(view, vp, { z: 4, x: 3, y: 4 });

    await nav.step(
      'a click gives the view the focus; the wheel then zooms about the cursor',
      async () => {
        await page.mouse.click(ox + spot.x, oy + spot.y);
        await expect(sheet(nav)).toBeFocused();
        for (let i = 0; i < 8; i += 1) {
          await page.mouse.wheel(0, -100);
          view = zoomAbout(P, view, vp, Math.exp(0.25), spot.x, spot.y, MAX_SCALE);
        }
        await expect(readout(nav)).toHaveText(percent(view));
        expect(levelForView(P, view, vp, 1, MAX_VISIBLE)).toBe(4);
        await expect(zoomv(nav)).toHaveAttribute('data-state', 'ready', { timeout: 15_000 });
        // The view is where zooming about the cursor puts it (the sheet centred for as long as it
        // is narrower than the view): the tile under the cursor and its neighbours are each drawn
        // where the arithmetic says.
        await expectTile(page, view, vp, { z: 4, x: 3, y: 4 });
        await expectTile(page, view, vp, { z: 4, x: 4, y: 4 });
      },
    );

    await nav.step('a drag moves the sheet with the pointer', async () => {
      const by = Math.round(512 * view.scale); // one tile to the right
      const was = tileAt(view, vp, { z: 4, x: 3, y: 4 });
      await page.mouse.move(ox + spot.x, oy + spot.y);
      await page.mouse.down();
      await page.mouse.move(ox + spot.x + by / 2, oy + spot.y + 20, { steps: 4 });
      await page.mouse.move(ox + spot.x + by, oy + spot.y + 40, { steps: 4 });
      await page.mouse.up();
      view = panBy(P, view, vp, by, 40, MAX_SCALE);
      await expect(zoomv(nav)).toHaveAttribute('data-state', 'ready', { timeout: 15_000 });
      // Where tile 3/4 was is now the tile to its left.
      await expect.poll(() => pixel(page, was.x, was.y + 40)).toEqual(sheetTileColour(4, 2, 4));
      await expectTile(page, view, vp, { z: 4, x: 3, y: 4 });
      await expect(sheet(nav)).not.toHaveClass(/is-dragging/);
    });

    await nav.step(
      'a double click zooms in on the spot, and the sheet cannot be dragged away',
      async () => {
        await bar(nav).getByRole('button', { name: 'Reset' }).click();
        view = fitView(P, vp, 0, MAX_SCALE);
        await expect(readout(nav)).toHaveText(percent(view));
        await page.mouse.dblclick(ox + spot.x, oy + spot.y);
        view = zoomAbout(P, view, vp, 2, spot.x, spot.y, MAX_SCALE);
        await expect(readout(nav)).toHaveText(percent(view));
        // A drag far beyond the sheet's edge stops with the edge at the view's edge.
        await page.mouse.move(ox + 100, oy + 100);
        await page.mouse.down();
        await page.mouse.move(ox + vp.w - 10, oy + vp.h - 10, { steps: 6 });
        await page.mouse.up();
        await page.mouse.move(ox + 300, oy + 60);
        await page.mouse.down();
        await page.mouse.move(ox + vp.w - 10, oy + vp.h - 10, { steps: 6 });
        await page.mouse.up();
        view = panBy(P, view, vp, 5000, 5000, MAX_SCALE);
        await expect(zoomv(nav)).toHaveAttribute('data-state', 'ready', { timeout: 15_000 });
        const corner = { z: levelForView(P, view, vp, 1, MAX_VISIBLE), x: 0, y: 0 };
        await expectTile(page, view, vp, corner);
        // The top of the sheet is at the top of the view: sheet, not ground, just inside it.
        const ground = rgb(await token(zoomv(nav), '--page-bg'));
        expect(await pixel(page, vp.w / 2, 30)).not.toEqual(ground);
      },
    );
  });

  test('the wheel scrolls the page until the view has the focus, or with Ctrl', async ({
    page,
    nav,
  }) => {
    await openView(nav);
    const vp = await viewport(nav);
    const fit = fitView(P, vp, 0, MAX_SCALE);
    // The keyboard elsewhere: the view is only under the pointer.
    await bar(nav).getByRole('button', { name: 'Zoom in' }).focus();
    await sheet(nav).hover();
    const scrolled = () => nav.main.evaluate((el) => el.scrollTop);
    const before = await scrolled();
    await page.mouse.wheel(0, 200);
    await expect.poll(scrolled).toBeGreaterThan(before);
    await expect(readout(nav)).toHaveText(percent(fit));

    await sheet(nav).hover();
    await page.keyboard.down('Control');
    await page.mouse.wheel(0, -100);
    await page.keyboard.up('Control');
    await expect(readout(nav)).not.toHaveText(percent(fit));
    await expect(bar(nav).getByRole('button', { name: 'Zoom in' })).toBeFocused();
    // The key list says the rule.
    await expect(zoomv(nav).locator('.zoomv-keys')).toContainText('the wheel zooms');

    // With the focus, at the widest view, a wheel that would zoom out further scrolls the page.
    await bar(nav).getByRole('button', { name: 'Whole sheet' }).click();
    await expect(readout(nav)).toHaveText(percent(fit));
    await sheet(nav).focus();
    // With the page near its top, so there is somewhere for it to scroll to.
    await nav.main.evaluate((el) => el.scrollTo(0, 10));
    await sheet(nav).hover();
    await expect(sheet(nav)).toBeFocused();
    const rested = await scrolled();
    expect(rested).toBeLessThan(await nav.main.evaluate((el) => el.scrollHeight - el.clientHeight));
    // The wheel is turned until the page moves (one turn that lands while the page is still
    // settling from the hover above is lost: seen once in nine runs on a loaded machine); the
    // sheet must not have zoomed for any of the turns.
    await expect(async () => {
      await page.mouse.wheel(0, 200);
      expect(await scrolled()).toBeGreaterThan(rested);
    }).toPass({ timeout: 5_000 });
    await expect(readout(nav)).toHaveText(percent(fit));
  });

  test('by keyboard alone: Tab to it, arrows, + and -, 0, the buttons, and Tab leaves it', async ({
    page,
    nav,
  }) => {
    await nav.open(SHEET);
    await nav.tabTo(offer(nav), 80);
    await page.keyboard.press('Enter');
    await expect(zoomv(nav)).toHaveAttribute('data-state', 'ready', { timeout: 15_000 });
    await expect(sheet(nav)).toBeFocused();
    const vp = await viewport(nav);
    const fit = fitView(P, vp, 0, MAX_SCALE);
    let view = fit;
    const back = async (to: Locator) => {
      for (let i = 0; i < 12; i += 1) {
        await page.keyboard.press('Shift+Tab');
        if (await to.evaluate((el) => el === document.activeElement)) return;
      }
      throw new Error(`Shift+Tab never reached ${to}`);
    };

    await nav.step('it says what it is, and its keys, to a screen reader', async () => {
      await expect(sheet(nav)).toHaveAccessibleName(
        'Map sheet: Puako, Hawaii, 1928 (sheet fixture)',
      );
      await expect(sheet(nav)).toHaveAccessibleDescription(
        /HI Puako 349899 1928 62500 geo\..*arrow keys move/,
      );
      // The focus shows: a ring in the palette's focus colour.
      const ring = await sheet(nav).evaluate((el) => getComputedStyle(el).outlineStyle);
      expect(ring).toBe('dotted');
      expect(rgb(await sheet(nav).evaluate((el) => getComputedStyle(el).outlineColor))).toEqual(
        rgb(await token(zoomv(nav), '--focus')),
      );
    });

    await nav.step('+ zooms the sheet, not the window’s text; arrows move it', async () => {
      for (let i = 0; i < 4; i += 1) {
        await page.keyboard.press('+');
        view = zoomAbout(P, view, vp, STEP, vp.w / 2, vp.h / 2, MAX_SCALE);
      }
      await expect(readout(nav)).toHaveText(percent(view));
      expect(
        await page.evaluate(() => document.documentElement.style.getPropertyValue('--font-scale')),
      ).toBe('1');
      for (const [key, dx, dy] of [
        ['ArrowRight', -80, 0],
        ['ArrowRight', -80, 0],
        ['ArrowRight', -80, 0],
        ['ArrowDown', 0, -80],
        ['ArrowDown', 0, -80],
        ['ArrowLeft', 80, 0],
        ['ArrowUp', 0, 80],
      ] as const) {
        await page.keyboard.press(key);
        view = panBy(P, view, vp, dx, dy, MAX_SCALE);
      }
      await expect(zoomv(nav)).toHaveAttribute('data-state', 'ready', { timeout: 15_000 });
      // Two keys' worth right and one down of where it began: the tile now in the middle says so.
      expect(view.cx).toBeCloseTo(fit.cx + 160 / view.scale, 6);
      expect(view.cy).toBeCloseTo(fit.cy + 80 / view.scale, 6);
      await expectTile(page, view, vp, middleTile(view, vp));
    });

    await nav.step('- zooms out, = zooms in, 0 shows the whole sheet', async () => {
      await page.keyboard.press('-');
      view = zoomAbout(P, view, vp, 1 / STEP, vp.w / 2, vp.h / 2, MAX_SCALE);
      await expect(readout(nav)).toHaveText(percent(view));
      await page.keyboard.press('=');
      view = zoomAbout(P, view, vp, STEP, vp.w / 2, vp.h / 2, MAX_SCALE);
      await expect(readout(nav)).toHaveText(percent(view));
      await page.keyboard.press('0');
      await expect(readout(nav)).toHaveText(percent(fit));
      await expectTile(page, fit, vp, { z: levelForView(P, fit, vp, 1, MAX_VISIBLE), x: 0, y: 0 });
      // What a screen reader hears: the readout, once the view has come to rest.
      await expect(zoomv(nav).locator('.visually-hidden[role="status"]')).toHaveText(percent(fit));
    });

    await nav.step('the buttons act once each, and the view’s keys are not theirs', async () => {
      const zoomIn = bar(nav).getByRole('button', { name: 'Zoom in' });
      await back(zoomIn);
      await page.keyboard.press('Enter');
      view = zoomAbout(P, fit, vp, STEP, vp.w / 2, vp.h / 2, MAX_SCALE);
      await expect(readout(nav)).toHaveText(percent(view));
      await expect(zoomIn).toBeFocused();
      // An arrow on a button is not the sheet's: nothing moves.
      await page.keyboard.press('ArrowRight');
      await page.keyboard.press('Tab');
      await expect(bar(nav).getByRole('button', { name: 'Zoom out' })).toBeFocused();
      await page.keyboard.press('Space');
      await expect(readout(nav)).toHaveText(percent(fit));
      await page.keyboard.press('Tab');
      await page.keyboard.press('Tab');
      await page.keyboard.press('Tab');
      await expect(bar(nav).getByRole('button', { name: 'Rotate' })).toBeFocused();
      await page.keyboard.press('Space');
      // One quarter turn, not two: on its side the sheet fits at a larger scale.
      const turned = fitView(P, vp, 90, MAX_SCALE);
      await expect(readout(nav)).toHaveText(`${percent(turned)}, turned 90°`);
      // Turned clockwise, the sheet's top left tile is at the view's top right.
      const z = levelForView(P, turned, vp, 1, MAX_VISIBLE);
      const corner = tileAt(turned, vp, { z, x: 0, y: 0 });
      expect(corner.x).toBeGreaterThan(vp.w / 2);
      expect(corner.y).toBeLessThan(vp.h / 2);
      await expect(zoomv(nav)).toHaveAttribute('data-state', 'ready', { timeout: 15_000 });
      await expectTile(page, turned, vp, { z, x: 0, y: 0 });
      await page.keyboard.press('Shift+Tab');
      await expect(bar(nav).getByRole('button', { name: 'Reset' })).toBeFocused();
      await page.keyboard.press('Enter');
      await expect(readout(nav)).toHaveText(percent(fit));
    });

    await nav.step(
      'Tab walks through the view and out of it; Close gives the preview back',
      async () => {
        await sheet(nav).focus();
        await page.keyboard.press('Tab');
        expect(
          await page.evaluate(() => !!document.activeElement?.closest('.zoomv')),
          'Tab left the view',
        ).toBe(false);
        await page.keyboard.press('Shift+Tab');
        await expect(sheet(nav)).toBeFocused();
        await page.keyboard.press('Shift+Tab');
        await expect(bar(nav).getByRole('button', { name: 'Close' })).toBeFocused();
        await page.keyboard.press('Enter');
        await expect(zoomv(nav)).toHaveCount(0);
        await expect(nav.main.getByRole('img', { name: /^Preview of Puako/ })).toBeVisible();
        await expect(offer(nav)).toBeFocused();
        // And it opens again.
        await page.keyboard.press('Enter');
        await expect(zoomv(nav)).toHaveAttribute('data-state', 'ready', { timeout: 15_000 });
        await expectTile(page, fit, vp, {
          z: levelForView(P, fit, vp, 1, MAX_VISIBLE),
          x: 0,
          y: 0,
        });
      },
    );
  });

  test('fills the screen and leaves it again with Esc', async ({ page, nav }) => {
    await openView(nav);
    test.skip(
      !(await page.evaluate(() => document.fullscreenEnabled)),
      'this browser gives a page no full screen',
    );
    const full = bar(nav).getByRole('button', { name: 'Full screen' });
    const before = await viewport(nav);
    await full.click();
    const entered = await page
      .waitForFunction(() => !!document.fullscreenElement, null, { timeout: 3000 })
      .then(
        () => true,
        () => false,
      );
    test.skip(!entered, 'this headless browser refuses full screen');
    expect(await page.evaluate(() => document.fullscreenElement?.className)).toBe('zoomv');
    await expect(full).toHaveAttribute('aria-pressed', 'true');
    // The view took the room it was given: the sheet is drawn to the new size, whole.
    await expect.poll(async () => (await viewport(nav)).h).not.toBe(before.h);
    const vp = await viewport(nav);
    const fit = fitView(P, vp, 0, MAX_SCALE);
    await expect(readout(nav)).toHaveText(percent(fit));
    await expect(zoomv(nav)).toHaveAttribute('data-state', 'ready', { timeout: 15_000 });
    await expectTile(page, fit, vp, { z: levelForView(P, fit, vp, 1, MAX_VISIBLE), x: 0, y: 0 });
    await sheet(nav).focus();
    await page.keyboard.press('Escape');
    await expect.poll(() => page.evaluate(() => document.fullscreenElement)).toBeNull();
    await expect(full).toHaveAttribute('aria-pressed', 'false');
  });

  test('closing the view or leaving the page cancels the tiles on their way', async ({
    page,
    nav,
  }) => {
    const cancelled: string[] = [];
    const asked: string[] = [];
    const address = (url: string) => new URL(url).pathname + new URL(url).search;
    page.on('request', (r) => {
      if (r.url().includes('/tiles/')) asked.push(address(r.url()));
    });
    page.on('requestfailed', (r) => {
      if (r.url().includes('/tiles/')) cancelled.push(address(r.url()));
    });
    // A library that never answers a tile.
    await page.route('**/v1/files/*/tiles/**', () => new Promise(() => undefined));
    await nav.open(SHEET);
    await offer(nav).click();
    await expect(zoomv(nav)).toHaveAttribute('data-state', 'loading');
    // The preview stands in: the view is not blank while nothing has arrived.
    const vp = await viewport(nav);
    const fit = fitView(P, vp, 0, MAX_SCALE);
    const first = visibleTiles(P, fit, vp, levelForView(P, fit, vp, 1, MAX_VISIBLE)).length;
    expect(first).toBeLessThanOrEqual(6);
    await expect.poll(() => pixel(page, vp.w / 2, vp.h / 2)).toEqual(SHEET_PREVIEW_COLOUR);
    await expect(zoomv(nav).locator('.zoomv-loading')).toBeVisible();
    await expect.poll(() => asked.length).toBe(first);

    await bar(nav).getByRole('button', { name: 'Close' }).click();
    await expect.poll(() => [...cancelled].sort()).toEqual([...asked].sort());

    // Again, and this time the reader walks away.
    await offer(nav).click();
    await expect.poll(() => asked.length).toBe(2 * first);
    // Zoomed in, more tiles are wanted than may be out at once: six are, and the first of the
    // list (the nearest the middle), while the rest wait their turn.
    let view = fit;
    for (let i = 0; i < 4; i += 1) {
      await bar(nav).getByRole('button', { name: 'Zoom in' }).click();
      view = zoomAbout(P, view, vp, STEP, vp.w / 2, vp.h / 2, MAX_SCALE);
    }
    const wanted = visibleTiles(P, view, vp, levelForView(P, view, vp, 1, MAX_VISIBLE));
    expect(wanted.length).toBeGreaterThan(6);
    const out = () => asked.filter((a) => !cancelled.includes(a));
    await expect
      .poll(() => out().sort())
      .toEqual(
        wanted
          .slice(0, 6)
          .map((t) => `${FILES}/tiles/${t.z}/${t.x}/${t.y}.jpg?v=mock`)
          .sort(),
      );
    // The tiles of the level it left were cancelled, every one.
    expect(cancelled.length).toBe(asked.length - 6);
    await nav.open('wsp://about');
    await expect.poll(() => cancelled.length).toBe(asked.length);
  });
});

test.describe('when the library cannot give what the view asks for', () => {
  // The browser logs each refused request itself; nothing else may reach the console.
  test.use({ allowConsole: [/status of (404|503)/] });

  test('a busy library (503) is tried again, then said; "Try again" works once it answers', async ({
    page,
    nav,
  }) => {
    let failing = true;
    const asked = new Map<string, number>();
    await page.route('**/v1/files/*/tiles/**', (route) => {
      const url = new URL(route.request().url());
      const path = url.pathname + url.search;
      asked.set(path, (asked.get(path) ?? 0) + 1);
      return failing
        ? route.fulfill({
            status: 503,
            headers: { 'Retry-After': '0', 'Content-Type': 'application/json' },
            body: '{"error":{"code":"busy","message":"the tile renderer is busy"}}',
          })
        : route.continue();
    });
    await nav.open(SHEET);
    await offer(nav).click();
    const notice = zoomv(nav).locator('.zoomv-trouble');
    // In the page from the start, and empty: the words arrive in a live region that is there.
    await expect(notice.getByRole('status')).toBeAttached();
    await expect(notice).toHaveClass(/is-on/, { timeout: 15_000 });
    await expect(zoomv(nav)).toHaveAttribute('data-state', 'trouble');
    await expect(notice.getByRole('status')).toHaveText(
      'Some of the sheet could not be read: the library is busy or the file is unreachable.',
    );
    // Each tile was asked for three times (once, and twice more after the wait), then left alone.
    const vp = await viewport(nav);
    const fit = fitView(P, vp, 0, MAX_SCALE);
    const wanted = visibleTiles(P, fit, vp, levelForView(P, fit, vp, 1, MAX_VISIBLE));
    const thrice = Object.fromEntries(
      wanted.map((t) => [`${FILES}/tiles/${t.z}/${t.x}/${t.y}.jpg?v=mock`, 3]),
    );
    await expect.poll(() => Object.fromEntries(asked)).toEqual(thrice);
    // The view is not blank: the preview is what it shows.
    expect(await pixel(page, vp.w / 2, vp.h / 2)).toEqual(SHEET_PREVIEW_COLOUR);
    // Moving the view (a little closer: the same four tiles are still the ones it needs) does
    // not say it again or lose it while the tiles are still missing.
    await sheet(nav).hover();
    await page.keyboard.down('Control');
    await page.mouse.wheel(0, -50);
    await page.keyboard.up('Control');
    const view = zoomAbout(P, fit, vp, Math.exp(0.125), vp.w / 2, vp.h / 2, MAX_SCALE);
    expect(view.scale).toBeGreaterThan(fit.scale);
    expect(visibleTiles(P, view, vp, levelForView(P, view, vp, 1, MAX_VISIBLE)).length).toBe(
      wanted.length,
    );
    await expect(readout(nav)).toHaveText(percent(view));
    await expect(notice).toHaveClass(/is-on/);
    // And the tiles given up on stay given up on. A fourth try would come within the longest
    // wait (under half a second here): time itself is the condition, so the test lets it pass.
    await page.evaluate(() => new Promise((done) => setTimeout(done, 1500)));
    expect(Object.fromEntries(asked)).toEqual(thrice);
    await expect(notice).toHaveClass(/is-on/);

    failing = false;
    await notice.getByRole('button', { name: 'Try again' }).click();
    await expect(notice).not.toHaveClass(/is-on/, { timeout: 15_000 });
    await expect(notice.getByRole('status')).toBeEmpty();
    await expect(notice.getByRole('button', { name: 'Try again' })).toBeHidden();
    await expect(zoomv(nav)).toHaveAttribute('data-state', 'ready');
    await expect(sheet(nav)).toBeFocused(); // the button it was on is gone
    const z = levelForView(P, view, vp, 1, MAX_VISIBLE);
    await expectTile(page, view, vp, { z, x: 0, y: 0 });
    await expectTile(page, view, vp, { z, x: 1, y: 1 });
  });

  test('closing the view ends its waits too: no retry, no request for a view it was moving to', async ({
    page,
    nav,
  }) => {
    const asked: string[] = [];
    await page.route('**/v1/files/*/tiles/**', (route) => {
      asked.push(new URL(route.request().url()).pathname);
      return route.fulfill({ status: 503, headers: { 'Retry-After': '1' }, body: 'busy' });
    });
    await nav.open(SHEET);
    await offer(nav).click();
    await expect(zoomv(nav)).toHaveAttribute('data-state', 'loading');
    const vp = await viewport(nav);
    const fit = fitView(P, vp, 0, MAX_SCALE);
    const first = visibleTiles(P, fit, vp, levelForView(P, fit, vp, 1, MAX_VISIBLE)).length;
    await expect.poll(() => asked.length).toBe(first);
    // Each tile is now waiting a second or more to be tried again, and the view is on its way
    // to a closer level whose tiles it would ask for in a tenth of a second.
    await sheet(nav).press('+');
    await sheet(nav).press('+');
    await bar(nav).getByRole('button', { name: 'Close' }).click();
    await expect(zoomv(nav)).toHaveCount(0);
    // Longer than either wait: nothing more is asked of the library.
    await page.evaluate(() => new Promise((done) => setTimeout(done, 2200)));
    expect(asked).toHaveLength(first);
  });

  test('when the description read afresh is refused, the notice says that', async ({
    page,
    nav,
  }) => {
    let described = 0;
    await page.route('**/v1/files/*/tiles.json', async (route) => {
      described += 1;
      const answer = await route.fetch();
      const json = await answer.json();
      return route.fulfill({
        response: answer,
        json:
          described === 1
            ? { ...json, url_template: json.url_template.replace('v=mock', 'v=older') }
            : { ...json, tile_size: 4096, levels: 2 },
      });
    });
    const warned: string[] = [];
    page.on('console', (m) => {
      if (m.type() === 'warning') warned.push(m.text());
    });
    await nav.open(SHEET);
    await offer(nav).click();
    const notice = zoomv(nav).locator('.zoomv-trouble');
    await expect(notice).toHaveClass(/is-on/, { timeout: 15_000 });
    const tiles: string[] = [];
    page.on('request', (r) => {
      if (r.url().includes('/tiles/')) tiles.push(r.url());
    });
    await notice.getByRole('button', { name: 'Try again' }).click();
    await expect(notice.getByRole('status')).toHaveText(
      'The library describes this sheet in a way this view does not accept, so it cannot be zoomed into here.',
    );
    await expect(notice).toHaveClass(/is-on/);
    expect(described).toBe(2);
    expect(warned.filter((w) => w.includes('Sheet view'))).toHaveLength(1);
    // The view keeps what it has (the preview), and asks for no tile of the stale description.
    const vp = await viewport(nav);
    expect(await pixel(page, vp.w / 2, vp.h / 2)).toEqual(SHEET_PREVIEW_COLOUR);
    expect(tiles).toEqual([]);
  });

  test('a file that has no tiles after all says so in a sentence and keeps its preview', async ({
    nav,
  }) => {
    await nav.open(NO_TILES);
    const preview = nav.main.getByRole('img', { name: /^Preview of Kohala/ });
    await expect(preview).toBeVisible();
    await offer(nav).click();
    const note = nav.main.locator('.original-zoom-note');
    await expect(note).toHaveText(
      'This sheet has no closer view: the picture above is all there is.',
    );
    await expect(note).toHaveAttribute('role', 'status');
    await expect(preview).toBeVisible();
    await expect(offer(nav)).toHaveCount(0);
    await expect(nav.main.locator('canvas')).toHaveCount(0);
    await expect(nav.main.locator('.original-zoom-offer')).toBeFocused();
  });

  test('a pyramid that cannot be fetched now leaves the offer to try again', async ({
    page,
    nav,
  }) => {
    let failing = true;
    await page.route('**/v1/files/*/tiles.json', (route) =>
      failing ? route.fulfill({ status: 503, body: 'busy' }) : route.continue(),
    );
    await nav.open(SHEET);
    await offer(nav).click();
    await expect(nav.main.locator('.original-zoom-note')).toContainText(
      'busy or cannot be reached',
    );
    await expect(nav.main.getByRole('img', { name: /^Preview of Puako/ })).toBeVisible();
    failing = false;
    await offer(nav).click();
    await expect(zoomv(nav)).toHaveAttribute('data-state', 'ready', { timeout: 15_000 });
  });
});

test.describe('a description that breaks the contract', () => {
  const warnings = (page: Page): string[] => {
    const seen: string[] = [];
    page.on('console', (m) => {
      if (m.type() === 'warning') seen.push(m.text());
    });
    return seen;
  };
  const GOOD = {
    width: 5000,
    height: 6100,
    tile_size: 512,
    levels: 5,
    dpi: 576,
    url_template: `${FILES}/tiles/{z}/{x}/{y}.jpg?v=mock`,
  };

  test('an answer that is not JSON has its own sentence and leaves a line on the console', async ({
    page,
    nav,
  }) => {
    const warned = warnings(page);
    const seen = requestLog(page);
    await page.route('**/v1/files/*/tiles.json', (route) =>
      route.fulfill({ status: 200, contentType: 'text/html', body: '<html>Bad gateway</html>' }),
    );
    await nav.open(SHEET);
    await offer(nav).click();
    await expect(nav.main.locator('.original-zoom-note')).toHaveText(
      'The library’s description of this sheet could not be read, so it cannot be zoomed into here.',
    );
    await expect(nav.main.getByRole('img', { name: /^Preview of Puako/ })).toBeVisible();
    await expect(nav.main.locator('canvas')).toHaveCount(0);
    expect(warned.filter((w) => w.includes('Sheet view'))).toEqual([
      `Sheet view: the answer of ${FILES}/tiles.json is not JSON.`,
    ]);
    expect(seen.filter((s) => s.includes('/tiles/'))).toEqual([]);
  });

  for (const [what, bad] of [
    ['a sheet of a billion pixels', { ...GOOD, width: 1_000_000_000 }],
    ['forty levels', { ...GOOD, levels: 40 }],
    ['tiles of 4096 pixels', { ...GOOD, tile_size: 4096, levels: 2 }],
    ['a level 0 larger than a tile', { ...GOOD, levels: 3 }],
    [
      'tiles of another document',
      { ...GOOD, url_template: '/v1/files/wsp%3Aopenstax%2Fpdf-harbours/tiles/{z}/{x}/{y}.jpg' },
    ],
    [
      'tiles up and out of the directory',
      { ...GOOD, url_template: `${FILES}/tiles/../{z}/{x}/{y}` },
    ],
    [
      'an address that leaves the directory once its parts are filled in',
      { ...GOOD, url_template: `${FILES}/tiles/%{z}e./%{x}e./%{y}e./evil` },
    ],
    [
      'a step up hidden in its first part',
      { ...GOOD, url_template: `${FILES}/tiles/.%{z}e/{x}/{y}.jpg` },
    ],
    [
      'tiles on another site',
      { ...GOOD, url_template: 'https://tiles.example.net/{z}/{x}/{y}.jpg' },
    ],
  ] as const) {
    test(`a pyramid with ${what} is refused in a sentence of its own, and nothing is fetched`, async ({
      page,
      nav,
    }) => {
      const warned = warnings(page);
      const seen = requestLog(page);
      await page.route('**/v1/files/*/tiles.json', (route) => route.fulfill({ json: bad }));
      await nav.open(SHEET);
      await offer(nav).click();
      await expect(nav.main.locator('.original-zoom-note')).toHaveText(
        'The library describes this sheet in a way this view does not accept, so it cannot be zoomed into here.',
      );
      await expect(nav.main.getByRole('img', { name: /^Preview of Puako/ })).toBeVisible();
      await expect(nav.main.locator('canvas')).toHaveCount(0);
      await expect(offer(nav)).toHaveCount(0);
      expect(warned.filter((w) => w.includes('Sheet view'))).toEqual([
        `Sheet view: the pyramid of ${FILES}/tiles.json is not one this view accepts.`,
      ]);
      expect(seen.filter((s) => s.includes('/tiles/'))).toEqual([]);
    });
  }
});

test.describe('when a tile the pyramid promised is not there', () => {
  test.use({ allowConsole: [/status of 404/] });

  test('it is said, and "Try again" reads the description afresh (a sheet read in again)', async ({
    page,
    nav,
  }) => {
    const seen = requestLog(page);
    // The first description is of an older reading of the file: its tiles carry a version the
    // library no longer serves.
    let described = 0;
    await page.route('**/v1/files/*/tiles.json', async (route) => {
      described += 1;
      if (described > 1) return route.continue();
      const answer = await route.fetch();
      const json = await answer.json();
      return route.fulfill({
        response: answer,
        json: { ...json, url_template: json.url_template.replace('v=mock', 'v=older') },
      });
    });
    await nav.open(SHEET);
    await offer(nav).click();
    const notice = zoomv(nav).locator('.zoomv-trouble');
    await expect(notice).toHaveClass(/is-on/, { timeout: 15_000 });
    await expect(notice.getByRole('status')).toHaveText(
      'Some of the sheet could not be read: the library is busy or the file is unreachable.',
    );
    const vp = await viewport(nav);
    const fit = fitView(P, vp, 0, MAX_SCALE);
    const z = levelForView(P, fit, vp, 1, MAX_VISIBLE);
    const wanted = visibleTiles(P, fit, vp, z);
    // Each was asked for once, with the version it was given, and not again by itself.
    await expect
      .poll(() => seen.filter((s) => s.includes('/tiles/')).sort())
      .toEqual(wanted.map((t) => `404 ${FILES}/tiles/${t.z}/${t.x}/${t.y}.jpg?v=older`).sort());
    expect(await pixel(page, vp.w / 2, vp.h / 2)).toEqual(SHEET_PREVIEW_COLOUR);

    await notice.getByRole('button', { name: 'Try again' }).click();
    await expect(notice).not.toHaveClass(/is-on/, { timeout: 15_000 });
    await expect(zoomv(nav)).toHaveAttribute('data-state', 'ready');
    expect(described).toBe(2);
    for (const t of wanted) await expectTile(page, fit, vp, t);
    expect(seen.filter((s) => s.includes('/tiles/') && s.startsWith('200')).sort()).toEqual(
      wanted.map((t) => `200 ${FILES}/tiles/${t.z}/${t.x}/${t.y}.jpg?v=mock`).sort(),
    );
  });
});

test.describe('when the view’s own code does not arrive', () => {
  test.use({ allowConsole: [/zoomview|Failed to load resource|Failed to fetch dynamically/] });

  test('a sentence says so, the preview stays, and a reload brings the view', async ({
    page,
    nav,
  }) => {
    await page.route('**/assets/zoomview-*.js', (route) => route.abort('failed'));
    await nav.open(SHEET);
    await offer(nav).click();
    await expect(nav.main.locator('.original-zoom-note')).toHaveText(
      'The sheet viewer could not be loaded. Reload the page to try again.',
    );
    await expect(nav.main.getByRole('img', { name: /^Preview of Puako/ })).toBeVisible();
    await expect(nav.main.locator('canvas')).toHaveCount(0);
    await expect(offer(nav)).toBeVisible();
    await page.unroute('**/assets/zoomview-*.js');
    await page.reload();
    await nav.settled();
    await offer(nav).click();
    await expect(zoomv(nav)).toHaveAttribute('data-state', 'ready', { timeout: 15_000 });
    const vp = await viewport(nav);
    const fit = fitView(P, vp, 0, MAX_SCALE);
    await expectTile(page, fit, vp, { z: levelForView(P, fit, vp, 1, MAX_VISIBLE), x: 0, y: 0 });
  });
});

test('a run of the wheel asks only for the tiles of the level it ends on', async ({
  page,
  nav,
}) => {
  const asked: string[] = [];
  page.on('request', (r) => {
    const url = new URL(r.url());
    if (url.pathname.includes('/tiles/')) asked.push(url.pathname + url.search);
  });
  await openView(nav);
  const vp = await viewport(nav);
  let view = fitView(P, vp, 0, MAX_SCALE);
  const first = visibleTiles(P, view, vp, levelForView(P, view, vp, 1, MAX_VISIBLE));
  expect(asked).toHaveLength(first.length);
  await sheet(nav).focus();
  // From the whole sheet to the closest view, through every level between. The sixteen notches
  // are delivered in one task of the page, as a fast wheel delivers them: no machine is slow
  // enough to let the view settle between two of them.
  await sheet(nav).evaluate(
    (el, [x, y]) => {
      const box = el.getBoundingClientRect();
      for (let i = 0; i < 16; i += 1)
        el.dispatchEvent(
          new WheelEvent('wheel', {
            deltaY: -100,
            clientX: box.left + el.clientLeft + x!,
            clientY: box.top + el.clientTop + y!,
            bubbles: true,
            cancelable: true,
          }),
        );
    },
    [vp.w / 2, vp.h / 2],
  );
  const through = new Set<number>();
  for (let i = 0; i < 16; i += 1) {
    view = zoomAbout(P, view, vp, Math.exp(0.25), vp.w / 2, vp.h / 2, MAX_SCALE);
    through.add(levelForView(P, view, vp, 1, MAX_VISIBLE));
  }
  expect(view.scale).toBe(MAX_SCALE);
  // It passed through levels it asks nothing of.
  expect([...through].sort()).toEqual(expect.arrayContaining([2, 3, 4]));
  await expect(readout(nav)).toHaveText(percent(view));
  await expect(zoomv(nav)).toHaveAttribute('data-state', 'ready', { timeout: 15_000 });
  // Exactly the tiles of the last view, each once: none of the levels the wheel passed through.
  const last = visibleTiles(P, view, vp, 4);
  expect(last.length).toBeGreaterThan(0);
  expect(asked.slice(first.length).sort()).toEqual(
    last.map((t) => `${FILES}/tiles/${t.z}/${t.x}/${t.y}.jpg?v=mock`).sort(),
  );
  expect(asked.filter((a) => /\/tiles\/[23]\//.test(a))).toEqual([]);
  // A tile is wider than the view here: the one over the middle of the view shows there.
  const mid = middleTile(view, vp);
  await expect
    .poll(() => pixel(page, vp.w / 2, vp.h / 2))
    .toEqual(sheetTileColour(mid.z, mid.x, mid.y));
});

test('the buttons say their limits, are large enough to press, and full screen says when it is refused', async ({
  page,
  nav,
}) => {
  await openView(nav);
  const vp = await viewport(nav);
  const fit = fitView(P, vp, 0, MAX_SCALE);
  const zoomIn = bar(nav).getByRole('button', { name: 'Zoom in' });
  const zoomOut = bar(nav).getByRole('button', { name: 'Zoom out' });
  // The whole sheet: no further out. The button says so, keeps the focus, and does nothing.
  await expect(zoomOut).toHaveAttribute('aria-disabled', 'true');
  await expect(zoomIn).not.toHaveAttribute('aria-disabled', 'true');
  await zoomOut.focus();
  await page.keyboard.press('Enter');
  await expect(zoomOut).toBeFocused();
  await expect(readout(nav)).toHaveText(percent(fit));
  await sheet(nav).focus();
  for (let i = 0; i < 10; i += 1) await page.keyboard.press('+');
  await expect(readout(nav)).toHaveText('400% of full detail (576 dpi scan)');
  await expect(zoomIn).toHaveAttribute('aria-disabled', 'true');
  await expect(zoomOut).not.toHaveAttribute('aria-disabled', 'true');
  await zoomIn.focus();
  await page.keyboard.press('Enter');
  await expect(zoomIn).toBeFocused();
  await expect(readout(nav)).toHaveText('400% of full detail (576 dpi scan)');
  await zoomOut.click();
  await expect(zoomIn).not.toHaveAttribute('aria-disabled', 'true');

  const heights = await bar(nav).evaluate((el) =>
    [...el.querySelectorAll('button:not([hidden]), a')].map(
      (b) => b.getBoundingClientRect().height,
    ),
  );
  expect(heights.length).toBeGreaterThanOrEqual(7);
  expect(Math.min(...heights)).toBeGreaterThanOrEqual(24);

  // A browser (or a frame's policy) that refuses full screen: said, not swallowed.
  await page.evaluate(() => {
    Element.prototype.requestFullscreen = () => Promise.reject(new TypeError('not allowed'));
  });
  const full = bar(nav).getByRole('button', { name: 'Full screen' });
  await full.click();
  await expect(bar(nav).locator('.zoomv-said')).toHaveText(
    'The browser did not allow full screen.',
  );
  await expect(bar(nav).locator('.zoomv-said')).toHaveAttribute('role', 'status');
  await expect(full).toHaveAttribute('aria-pressed', 'false');
});

/** Where the page area, the bar, its buttons and the view are in the window, the bar at the top. */
function layout(root: Locator) {
  return root.evaluate((el) => {
    el.scrollIntoView({ block: 'start' });
    const rect = (node: Element | null) => node!.getBoundingClientRect();
    const full = document.fullscreenElement === el;
    const area = full
      ? { top: 0, bottom: innerHeight, left: 0, right: innerWidth }
      : rect(el.closest('main, [role="main"]'));
    const bar = rect(el.querySelector('.zoomv-bar'));
    const view = rect(el.querySelector('.zoomv-view'));
    const buttons = [...el.querySelectorAll('.zoomv-bar button:not([hidden]), .zoomv-bar a')].map(
      (b) => rect(b),
    );
    return {
      top: area.top,
      bottom: area.bottom,
      left: area.left,
      right: area.right,
      bar: bar.top,
      view: view.top,
      end: view.bottom,
      tall: view.height,
      buttons: buttons.map((b) => ({ top: b.top, bottom: b.bottom, left: b.left, right: b.right })),
    };
  });
}

for (const size of [
  { width: 1280, height: 900 },
  { width: 1280, height: 720 },
]) {
  test(`in a ${size.width} by ${size.height} window the bar and the whole view are on screen together`, async ({
    page,
    nav,
  }) => {
    await page.setViewportSize(size);
    await openView(nav);
    const got = await layout(zoomv(nav));
    expect(got.bar).toBeGreaterThanOrEqual(got.top - 1);
    expect(got.view).toBeGreaterThan(got.bar);
    expect(got.end).toBeLessThanOrEqual(got.bottom + 1);
    // And it is still a view worth having, most of the page area.
    expect(got.tall).toBeGreaterThan((got.bottom - got.top) * 0.6);
    const vp = await viewport(nav);
    const fit = fitView(P, vp, 0, MAX_SCALE);
    await expectTile(page, fit, vp, { z: levelForView(P, fit, vp, 1, MAX_VISIBLE), x: 0, y: 0 });
  });
}

for (const size of [
  { width: 844, height: 390, what: 'a phone on its side' },
  { width: 390, height: 844, what: 'a phone upright' },
]) {
  test(`${size.what} (${size.width} by ${size.height}): every button is on screen and the sheet keeps a floor, in and out of full screen`, async ({
    page,
    nav,
  }) => {
    await page.setViewportSize(size);
    await openView(nav);
    /** The whole sheet is drawn: from its tiles, or, in a view so small that the preview is as
     * sharp as the level it needs, from the preview alone (no tile is fetched for it). */
    const drawn = async (fit: View, vp: Size) => {
      const z = levelForView(P, fit, vp, 1, MAX_VISIBLE);
      if (levelSize(P, z).w > 410) await expectTile(page, fit, vp, { z, x: 0, y: 0 });
      else await expect.poll(() => pixel(page, vp.w / 2, vp.h / 2)).toEqual(SHEET_PREVIEW_COLOUR);
    };
    const check = async () => {
      const got = await layout(zoomv(nav));
      expect(got.buttons.length).toBeGreaterThanOrEqual(7);
      for (const b of got.buttons) {
        expect(b.top).toBeGreaterThanOrEqual(got.top - 1);
        expect(b.bottom).toBeLessThanOrEqual(got.bottom + 1);
        expect(b.left).toBeGreaterThanOrEqual(got.left - 1);
        expect(b.right).toBeLessThanOrEqual(got.right + 1);
      }
      expect(got.tall).toBeGreaterThanOrEqual(160);
      expect(got.view).toBeGreaterThan(got.bar);
      return got;
    };
    await check();
    // The sheet is drawn in whatever room it got.
    let vp = await viewport(nav);
    let fit = fitView(P, vp, 0, MAX_SCALE);
    await drawn(fit, vp);

    const keys = zoomv(nav).locator('.zoomv-keys');
    await expect(keys).toBeVisible();
    await bar(nav).getByRole('button', { name: 'Full screen' }).click();
    const entered = await page
      .waitForFunction(() => !!document.fullscreenElement, null, { timeout: 3000 })
      .then(
        () => true,
        () => false,
      );
    test.skip(!entered, 'this headless browser refuses full screen');
    const got = await check();
    // In full screen the key list gives its room to the sheet, and still describes it.
    await expect(keys).toBeHidden();
    await expect(sheet(nav)).toHaveAccessibleDescription(/arrow keys move/);
    expect(got.end).toBeLessThanOrEqual(got.bottom + 1);
    vp = await viewport(nav);
    fit = fitView(P, vp, 0, MAX_SCALE);
    await expect(zoomv(nav)).toHaveAttribute('data-state', 'ready', { timeout: 15_000 });
    await drawn(fit, vp);
  });
}

test('an arrow key the sheet cannot follow is the page’s: it scrolls, as the wheel does there', async ({
  page,
  nav,
}) => {
  await openView(nav);
  const vp = await viewport(nav);
  const fit = fitView(P, vp, 0, MAX_SCALE);
  const scrolled = () => nav.main.evaluate((el) => el.scrollTop);
  await nav.main.evaluate((el) => el.scrollTo(0, 0));
  await sheet(nav).focus();
  // The whole sheet is in view: there is nowhere down to go.
  await page.keyboard.press('ArrowDown');
  await expect.poll(scrolled).toBeGreaterThan(0);
  await expect(readout(nav)).toHaveText(percent(fit));
  // Closer in there is: the key moves the sheet and the page stays.
  await nav.main.evaluate((el) => el.scrollTo(0, 0));
  await sheet(nav).focus({ timeout: 1000 });
  for (let i = 0; i < 4; i += 1) await page.keyboard.press('+');
  let view = fit;
  for (let i = 0; i < 4; i += 1) view = zoomAbout(P, view, vp, STEP, vp.w / 2, vp.h / 2, MAX_SCALE);
  await expect(readout(nav)).toHaveText(percent(view));
  const before = await scrolled();
  await page.keyboard.press('ArrowDown');
  view = panBy(P, view, vp, 0, -80, MAX_SCALE);
  await expect(zoomv(nav)).toHaveAttribute('data-state', 'ready', { timeout: 15_000 });
  await expectTile(page, view, vp, middleTile(view, vp));
  expect(await scrolled()).toBe(before);
});

test('tiles of the view it left, arriving in a drip, do not put off the tiles of the view it went to', async ({
  page,
  nav,
}) => {
  await openView(nav);
  const vp = await viewport(nav);
  const fit = fitView(P, vp, 0, MAX_SCALE);
  let close = fit;
  for (let i = 0; i < 5; i += 1)
    close = zoomAbout(P, close, vp, STEP, vp.w / 2, vp.h / 2, MAX_SCALE);
  const wanted = visibleTiles(P, close, vp, levelForView(P, close, vp, 1, MAX_VISIBLE));
  expect(wanted.length).toBeGreaterThanOrEqual(8);
  // From here on the library answers one tile every 70 ms: closer together than the view's wait.
  let drip = Promise.resolve();
  const answered: string[] = [];
  const cancelled: string[] = [];
  page.on('requestfailed', (r) => {
    if (r.url().includes('/tiles/')) cancelled.push(r.url());
  });
  await page.route('**/v1/files/*/tiles/**', async (route) => {
    // One answer every 70 ms, however the requests arrive: each waits for the one before it.
    drip = drip.then(() => new Promise<void>((done) => setTimeout(done, 70)));
    await drip;
    answered.push(route.request().url());
    await route.continue().catch(() => undefined); // cancelled meanwhile: nothing to continue
  });
  await sheet(nav).focus();
  for (let i = 0; i < 5; i += 1) await page.keyboard.press('+');
  // Its tiles have begun to arrive...
  await expect.poll(() => answered.length).toBeGreaterThanOrEqual(2);
  // ...and the reader goes back to the whole sheet, whose tiles are in hand. The closer view's
  // tiles are no longer wanted, and the ones still on their way are cancelled: at once, not when
  // the last of the drip is in.
  const before = answered.length;
  await page.keyboard.press('0');
  await expect(readout(nav)).toHaveText(percent(fit));
  await expect.poll(() => cancelled.length, { timeout: 2000 }).toBeGreaterThanOrEqual(1);
  // Within the view's own wait (100 ms) and a little: three answers of the drip at most. A wait
  // begun again by every arriving tile would have let the whole drip in first.
  expect(answered.length - before).toBeLessThanOrEqual(4);
  await expect(zoomv(nav)).toHaveAttribute('data-state', 'ready');
});

test('leaving the page while tiles are on their way frees every bitmap, the late ones too', async ({
  page,
  nav,
}) => {
  await page.addInitScript(() => {
    const counts = { made: 0, closed: 0 };
    (globalThis as unknown as { tileCounts: typeof counts }).tileCounts = counts;
    const make = globalThis.createImageBitmap.bind(globalThis) as (
      ...args: unknown[]
    ) => Promise<ImageBitmap>;
    (globalThis as unknown as { createImageBitmap: unknown }).createImageBitmap = (
      ...args: unknown[]
    ) =>
      make(...args).then((bitmap) => {
        counts.made += 1;
        return bitmap;
      });
    const close = ImageBitmap.prototype.close;
    ImageBitmap.prototype.close = function (this: ImageBitmap) {
      counts.closed += 1;
      close.call(this);
    };
  });
  const counts = () =>
    page.evaluate(
      () => (globalThis as unknown as { tileCounts: { made: number; closed: number } }).tileCounts,
    );
  await openView(nav);
  // The closer level's tiles come slowly, one after another.
  let nth = 0;
  await page.route('**/v1/files/*/tiles/**', async (route) => {
    nth += 1;
    await new Promise((done) => setTimeout(done, 120 * nth));
    await route.continue().catch(() => undefined);
  });
  await sheet(nav).focus();
  for (let i = 0; i < 5; i += 1) await page.keyboard.press('+');
  const first = (await counts()).made;
  expect(first).toBeGreaterThanOrEqual(4);
  // Some have arrived, most have not: the reader leaves.
  await expect.poll(async () => (await counts()).made).toBeGreaterThan(first);
  await expect(zoomv(nav)).toHaveAttribute('data-state', 'loading');
  await nav.open('wsp://about');
  // Every bitmap made is closed, and stays so while the answers still in the pipe run out.
  await expect.poll(counts).toMatchObject({ closed: (await counts()).made });
  await page.evaluate(() => new Promise((done) => setTimeout(done, 1500)));
  const end = await counts();
  expect(end.closed).toBe(end.made);
  expect(end.made).toBeGreaterThan(first);
});

test('a reader who asked for less motion gets each step at once', async ({ page, nav }) => {
  await openView(nav);
  const vp = await viewport(nav);
  const fit = fitView(P, vp, 0, MAX_SCALE);
  const once = zoomAbout(P, fit, vp, STEP, vp.w / 2, vp.h / 2, MAX_SCALE);
  const twice = zoomAbout(P, once, vp, STEP, vp.w / 2, vp.h / 2, MAX_SCALE);
  /** Press Zoom in and read the readout two frames later (a glide takes about ten). */
  const step = () =>
    page.evaluate(async () => {
      const frame = () => new Promise((r) => requestAnimationFrame(r));
      [...document.querySelectorAll<HTMLElement>('.zoomv-bar button')]
        .find((b) => b.textContent === 'Zoom in')!
        .click();
      await frame();
      await frame();
      return document.querySelector('.zoomv-readout')!.textContent;
    });
  // With motion, two frames on, the glide is still under way.
  expect(await step()).not.toBe(percent(once));
  await expect(readout(nav)).toHaveText(percent(once));
  await page.emulateMedia({ reducedMotion: 'reduce' });
  expect(await step()).toBe(percent(twice));
});

test('closing the view frees every bitmap it decoded', async ({ page, nav }) => {
  await page.addInitScript(() => {
    const counts = { made: 0, closed: 0 };
    (globalThis as unknown as { tileCounts: typeof counts }).tileCounts = counts;
    const make = globalThis.createImageBitmap.bind(globalThis) as (
      ...args: unknown[]
    ) => Promise<ImageBitmap>;
    (globalThis as unknown as { createImageBitmap: unknown }).createImageBitmap = (
      ...args: unknown[]
    ) =>
      make(...args).then((bitmap) => {
        counts.made += 1;
        return bitmap;
      });
    const close = ImageBitmap.prototype.close;
    ImageBitmap.prototype.close = function (this: ImageBitmap) {
      counts.closed += 1;
      close.call(this);
    };
  });
  const counts = () =>
    page.evaluate(
      () => (globalThis as unknown as { tileCounts: { made: number; closed: number } }).tileCounts,
    );
  await openView(nav);
  for (let i = 0; i < 4; i += 1) await bar(nav).getByRole('button', { name: 'Zoom in' }).click();
  await expect(zoomv(nav)).toHaveAttribute('data-state', 'ready', { timeout: 15_000 });
  const open = await counts();
  expect(open.made).toBeGreaterThanOrEqual(5); // the first level's tiles and the closer one's
  expect(open.closed).toBe(0);
  await bar(nav).getByRole('button', { name: 'Close' }).click();
  await expect(zoomv(nav)).toHaveCount(0);
  expect(await counts()).toEqual({ made: open.made, closed: open.made });
});

test.describe('on a dense, very large screen', () => {
  test.use({ deviceScaleFactor: 2, viewport: { width: 1280, height: 2600 } });

  test('the canvas is held to its limit, and the sheet is drawn in the right place all the same', async ({
    page,
    nav,
  }) => {
    await openView(nav);
    const vp = await viewport(nav);
    const canvas = await zoomv(nav)
      .locator('canvas')
      .evaluate((c: HTMLCanvasElement) => ({ w: c.width, h: c.height }));
    // Twice the density would be more than the limit: the canvas is as large as the limit allows.
    expect(vp.w * vp.h * 4).toBeGreaterThan(8_300_000);
    expect(canvas.w * canvas.h).toBeLessThanOrEqual(8_300_000 * 1.001);
    expect(canvas.w * canvas.h).toBeGreaterThan(8_300_000 * 0.99);
    const density = canvas.w / vp.w;
    expect(density).toBeGreaterThan(1);
    expect(density).toBeLessThan(2);
    const fit = fitView(P, vp, 0, MAX_SCALE / density);
    await expect(readout(nav)).toHaveText(
      `${Math.round(fit.scale * density * 100)}% of full detail (576 dpi scan)`,
    );
    const z = levelForView(P, fit, vp, density, MAX_VISIBLE);
    for (const t of visibleTiles(P, fit, vp, z).slice(0, 4)) {
      const at = tileAt(fit, vp, t);
      await expect
        .poll(() => pixel(page, at.x, at.y), `tile ${t.z}/${t.x}/${t.y}`)
        .toEqual(at.colour);
    }
  });
});

test.describe('on a touch screen', () => {
  test.use({ hasTouch: true });

  test('a finger scrolls the page until the sheet is tapped; then one finger moves it and two zoom it', async ({
    page,
    nav,
  }) => {
    await openView(nav);
    const cdp = await page.context().newCDPSession(page);
    type Point = { x: number; y: number; id?: number };
    const touch = (type: 'touchStart' | 'touchMove' | 'touchEnd', points: Point[]) =>
      cdp.send('Input.dispatchTouchEvent', {
        type,
        touchPoints: points.map((p) => ({ x: Math.round(p.x), y: Math.round(p.y), id: p.id ?? 0 })),
      });
    /** One finger from `from` by (`dx`, `dy`), in steps, then lifted. */
    const swipe = async (from: Point, dx: number, dy: number) => {
      await touch('touchStart', [from]);
      for (let i = 1; i <= 8; i += 1)
        await touch('touchMove', [{ x: from.x + (dx * i) / 8, y: from.y + (dy * i) / 8 }]);
      await touch('touchEnd', []);
    };
    const scrolled = () => nav.main.evaluate((el) => el.scrollTop);
    const middle = async () => {
      const box = (await sheet(nav).boundingBox())!;
      const edge = await sheet(nav).evaluate((el) => ({ x: el.clientLeft, y: el.clientTop }));
      const vp = await viewport(nav);
      return { x: box.x + edge.x + vp.w / 2, y: box.y + edge.y + vp.h / 2 };
    };
    const vp = await viewport(nav);
    let view = fitView(P, vp, 0, MAX_SCALE);
    /** A tap on the sheet until it is engaged. A tap that lands while the page is still coasting
     * from a swipe only stops the coasting (the browser's rule): the reader taps again. */
    const engage = () =>
      expect(async () => {
        const at = await middle();
        await page.touchscreen.tap(at.x, at.y);
        await expect(sheet(nav)).toHaveClass(/is-engaged/, { timeout: 500 });
      }).toPass({ timeout: 5_000 });
    /** Back to the top, once the page has stopped coasting from the swipe (a finger lifted in
     * motion leaves the page moving for a while, and a tap in that while only stops it). */
    const still = async () => {
      await nav.main.evaluate(async (el) => {
        for (let last = -1, same = 0; same < 8; ) {
          await new Promise((frame) => requestAnimationFrame(frame));
          same = el.scrollTop === last ? same + 1 : 0;
          last = el.scrollTop;
        }
        el.scrollTo(0, 0);
      });
      await expect.poll(scrolled).toBe(0);
    };

    await nav.step(
      'just opened: the view has the keyboard but is not engaged, and a finger scrolls the page',
      async () => {
        await expect(sheet(nav)).toBeFocused();
        await expect(sheet(nav)).not.toHaveClass(/is-engaged/);
        expect(await sheet(nav).evaluate((el) => getComputedStyle(el).touchAction)).toBe('auto');
        const at = await middle();
        const before = await scrolled();
        await swipe({ x: at.x, y: at.y + 150 }, 0, -300);
        await expect.poll(scrolled).toBeGreaterThan(before + 100);
        await expect(readout(nav)).toHaveText(percent(view));
        await expect(sheet(nav)).not.toHaveClass(/is-engaged/);
        await still();
      },
    );

    // Closer in, so there is somewhere to move the sheet to.
    for (let i = 0; i < 3; i += 1) {
      await bar(nav).getByRole('button', { name: 'Zoom in' }).tap();
      view = zoomAbout(P, view, vp, STEP, vp.w / 2, vp.h / 2, MAX_SCALE);
    }
    await expect(readout(nav)).toHaveText(percent(view));

    await nav.step('zoomed in and still not engaged: a finger still scrolls the page', async () => {
      const at = await middle();
      const before = await scrolled();
      await swipe({ x: at.x, y: at.y + 150 }, 0, -300);
      await expect.poll(scrolled).toBeGreaterThan(before + 100);
      await expect(readout(nav)).toHaveText(percent(view));
      await expect(zoomv(nav)).toHaveAttribute('data-state', 'ready', { timeout: 15_000 });
      await expectTile(page, view, vp, middleTile(view, vp));
      await still();
    });

    await nav.step(
      'a tap engages the sheet; one finger then moves it and the page stays',
      async () => {
        await engage();
        expect(await sheet(nav).evaluate((el) => getComputedStyle(el).touchAction)).toBe('none');
        const at = await middle();
        const before = await scrolled();
        await swipe(at, -160, -120);
        view = panBy(P, view, vp, -160, -120, MAX_SCALE);
        await expect(zoomv(nav)).toHaveAttribute('data-state', 'ready', { timeout: 15_000 });
        await expectTile(page, view, vp, middleTile(view, vp));
        // The page stayed: not the 120 px the finger went (a pixel of settling was seen once in
        // six runs on a loaded machine, so the bound is two, against the hundred of a scroll).
        expect(Math.abs((await scrolled()) - before)).toBeLessThanOrEqual(2);
        await expect(readout(nav)).toHaveText(percent(view));
      },
    );

    await nav.step(
      'a tap on the view’s own bar does not let the sheet go: the finger that comes back moves it',
      async () => {
        await bar(nav).getByRole('button', { name: 'Rotate' }).tap();
        await bar(nav).getByRole('button', { name: 'Reset' }).tap();
        await expect(sheet(nav)).toHaveClass(/is-engaged/);
        expect(await sheet(nav).evaluate((el) => getComputedStyle(el).touchAction)).toBe('none');
        // Back where the test was: closer in, engaged, the page at its top.
        view = fitView(P, vp, 0, MAX_SCALE);
        for (let i = 0; i < 3; i += 1) {
          await bar(nav).getByRole('button', { name: 'Zoom in' }).tap();
          view = zoomAbout(P, view, vp, STEP, vp.w / 2, vp.h / 2, MAX_SCALE);
        }
        await expect(readout(nav)).toHaveText(percent(view));
        await expect(sheet(nav)).toHaveClass(/is-engaged/);
      },
    );

    await nav.step(
      'two fingers drawn apart zoom the sheet about the point between them',
      async () => {
        const at = await middle();
        const a = { x: at.x - 60, y: at.y, id: 1 };
        const b = { x: at.x + 60, y: at.y, id: 2 };
        await touch('touchStart', [a]);
        await touch('touchStart', [a, b]);
        for (let i = 1; i <= 6; i += 1)
          await touch('touchMove', [
            { ...a, x: a.x - 10 * i },
            { ...b, x: b.x + 10 * i },
          ]);
        await touch('touchEnd', []);
        // From 120 pixels apart to 240: twice as close, and the middle of the view where it was.
        view = zoomAbout(P, view, vp, 2, vp.w / 2, vp.h / 2, MAX_SCALE);
        await expect(readout(nav)).toHaveText(percent(view));
        await expect(zoomv(nav)).toHaveAttribute('data-state', 'ready', { timeout: 15_000 });
        await expectTile(page, view, vp, middleTile(view, vp));
        await expect(sheet(nav)).not.toHaveClass(/is-dragging/);
      },
    );

    await nav.step('a tap outside lets the sheet go: a finger scrolls the page again', async () => {
      // Outside the whole view, its bar included: the page's own heading.
      await nav.main.locator('h1').first().tap();
      await expect(sheet(nav)).not.toHaveClass(/is-engaged/);
      const at = await middle();
      const before = await scrolled();
      await swipe({ x: at.x, y: at.y + 150 }, 0, -300);
      await expect.poll(scrolled).toBeGreaterThan(before + 100);
      await expect(readout(nav)).toHaveText(percent(view));
    });
  });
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

for (const palette of PALETTES) {
  test(`${palette.name}: the frame wears the palette, the sheet is drawn as scanned`, async ({
    page,
    nav,
  }) => {
    await page.addInitScript((prefs) => {
      localStorage.setItem('wsp.navigator.prefs', JSON.stringify(prefs));
    }, palette.prefs);
    await openView(nav);
    await expect(page.locator('html')).toHaveAttribute('data-theme', palette.prefs.theme);
    const vp = await viewport(nav);
    let view = fitView(P, vp, 0, MAX_SCALE);

    await nav.step('the bar and the ground are the palette’s', async () => {
      const got = await bar(nav).evaluate((el) => {
        const s = getComputedStyle(el);
        const button = getComputedStyle(el.querySelector('button')!);
        const link = getComputedStyle(el.querySelector('a')!);
        return { bg: s.backgroundColor, fg: s.color, button: button.color, link: link.color };
      });
      expect(got.bg).toBe(await token(zoomv(nav), '--chrome-bg'));
      const fg = rgb(await token(zoomv(nav), '--chrome-fg'));
      expect(rgb(got.fg)).toEqual(fg);
      expect(rgb(got.button)).toEqual(fg);
      expect(rgb(got.link)).toEqual(fg);
      expect(await pixel(page, 3, vp.h / 2)).toEqual(rgb(await token(zoomv(nav), '--page-bg')));
    });

    await nav.step(
      'the sheet’s own colours are untouched: no filter, the tiles as sent',
      async () => {
        const filters = await zoomv(nav).evaluate((el) =>
          [el, ...el.querySelectorAll('.zoomv-stage, .zoomv-view, canvas')].map(
            (node) => getComputedStyle(node).filter,
          ),
        );
        expect(new Set(filters)).toEqual(new Set(['none']));
        const z = levelForView(P, view, vp, 1, MAX_VISIBLE);
        await expectTile(page, view, vp, { z, x: 0, y: 0 });
        await expectTile(page, view, vp, { z, x: 1, y: 1 });
        // Closer in, on the largest level, the same.
        for (let i = 0; i < 5; i += 1) {
          await bar(nav).getByRole('button', { name: 'Zoom in' }).click();
          view = zoomAbout(P, view, vp, STEP, vp.w / 2, vp.h / 2, MAX_SCALE);
        }
        await expect(readout(nav)).toHaveText(percent(view));
        await expect(zoomv(nav)).toHaveAttribute('data-state', 'ready', { timeout: 15_000 });
        expect(levelForView(P, view, vp, 1, MAX_VISIBLE)).toBe(4);
        await expectTile(page, view, vp, middleTile(view, vp));
      },
    );

    await nav.step('axe finds nothing in the view', async () => {
      const results = await new AxeBuilder({ page }).include('.zoomv').analyze();
      expect(
        results.violations.map(
          (v) => `${v.id}: ${v.nodes.map((n) => n.target.join(' ')).join(', ')}`,
        ),
      ).toEqual([]);
    });

    if (SHOTS) {
      mkdirSync(SHOTS, { recursive: true });
      await zoomv(nav).scrollIntoViewIfNeeded();
      await page.screenshot({ path: join(SHOTS, `mock-${palette.name}.png`) });
    }
    await nav.snapshot(`zoom-view-${palette.name}`);
  });
}

test('a palette chosen while the view is open repaints the ground, never the sheet', async ({
  page,
  nav,
}) => {
  await openView(nav);
  const vp = await viewport(nav);
  const fit = fitView(P, vp, 0, MAX_SCALE);
  const z = levelForView(P, fit, vp, 1, MAX_VISIBLE);
  const ground = async () => rgb(await token(zoomv(nav), '--page-bg'));
  const light = await ground();
  expect(await pixel(page, 3, vp.h / 2)).toEqual(light);
  for (const choice of ["Mosaic '93", 'Phosphor (Green)', 'Always Dark']) {
    await nav.menu('View', choice);
    const now = await ground();
    await expect.poll(() => pixel(page, 3, vp.h / 2), choice).toEqual(now);
    await expectTile(page, fit, vp, { z, x: 0, y: 0 });
    await expectTile(page, fit, vp, { z, x: 1, y: 1 });
  }
  expect(await ground()).not.toEqual(light);
});

test('the offer and its sentences pass the accessibility check too', async ({ page, nav }) => {
  await nav.open(SHEET);
  await expect(offer(nav)).toBeVisible();
  const results = await new AxeBuilder({ page }).include('.original').analyze();
  expect(results.violations.map((v) => v.id)).toEqual([]);
});
