// @vitest-environment node
import { describe, expect, it } from 'vitest';
import {
  addressUnder,
  between,
  chooseLevel,
  clampView,
  countVisible,
  descriptionAddress,
  fitScale,
  fitView,
  levelForView,
  levelSize,
  type Pyramid,
  panBy,
  parsePyramid,
  rotated,
  tilePath,
  tilePixels,
  tileRect,
  toScreen,
  toSheet,
  type View,
  visibleTiles,
  zoomAbout,
} from '../src/zoom/maths.ts';

/** A real sheet: 9432 by 11448 pixels at 576 dpi, six levels. */
const REAL = {
  width: 9432,
  height: 11448,
  tile_size: 512,
  levels: 6,
  dpi: 576,
  url_template: '/v1/files/wsp%3Ausgs%2Fx/tiles/{z}/{x}/{y}.jpg?v=abc',
};
const TILES = '/v1/files/wsp%3Ausgs%2Fx/tiles.json';
const P = parsePyramid(REAL, TILES)!;
/** The mock's sheet: 5000 by 6100, five levels, a last column 392 pixels wide. */
const SMALL: Pyramid = {
  width: 5000,
  height: 6100,
  tileSize: 512,
  levels: 5,
  dpi: 576,
  template: '/t/{z}/{x}/{y}.jpg',
};
const VP = { w: 1000, h: 700 };
const MAX = 4;

describe('the pyramid the library describes', () => {
  it('is read with every number checked', () => {
    expect(P).toMatchObject({ width: 9432, height: 11448, tileSize: 512, levels: 6, dpi: 576 });
    expect(tilePath(P, { z: 5, x: 18, y: 22 })).toBe(
      '/v1/files/wsp%3Ausgs%2Fx/tiles/5/18/22.jpg?v=abc',
    );
    for (const bad of [
      null,
      'x',
      { ...REAL, width: 0 },
      { ...REAL, height: 1e9 },
      { ...REAL, width: 100.5 },
      { ...REAL, tile_size: 0 },
      // The library's tiles are 512 pixels: any other size is not its pyramid (and 2048 would
      // make every held tile sixteen times the memory).
      { ...REAL, tile_size: 256 },
      { ...REAL, tile_size: 2048, levels: 4 },
      { ...REAL, levels: 0 },
      { ...REAL, levels: 40 },
      // Level 0 must fit one tile: five levels of this sheet leave 716 pixels.
      { ...REAL, levels: 5 },
      { ...REAL, url_template: 'https://elsewhere.example/{z}/{x}/{y}.jpg' },
      { ...REAL, url_template: '//elsewhere.example/{z}/{x}/{y}.jpg' },
      { ...REAL, url_template: '/v1/files/wsp%3Ausgs%2Fx/tiles/{z}/{x}.jpg' },
      // Only under the sheet's own tiles: not another document's, not another route, no step out.
      { ...REAL, url_template: '/v1/files/wsp%3Ausgs%2Fother/tiles/{z}/{x}/{y}.jpg' },
      { ...REAL, url_template: '/v1/admin/{z}/{x}/{y}' },
      { ...REAL, url_template: '/v1/files/wsp%3Ausgs%2Fx/tiles/../../{z}/{x}/{y}.jpg' },
      { ...REAL, url_template: '/v1/files/wsp%3Ausgs%2Fx/tiles/%2e%2E/{z}/{x}/{y}.jpg' },
      { ...REAL, url_template: '/v1/files/wsp%3Ausgs%2Fx/tiles/{z}\\{x}/{y}.jpg' },
      { ...REAL, url_template: '/v1/files/wsp%3Ausgs%2Fx/tiles/{z}/{x}/{y}/{z}.jpg' },
      { ...REAL, url_template: '/v1/files/wsp%3Ausgs%2Fx/tiles/{z}/{x}.jpg?y={y}' },
      { ...REAL, url_template: '/v1/files/wsp%3Ausgs%2Fx/tiles.json/{z}/{x}/{y}.jpg' },
      // No `..` until the three parts are filled in: tile 2/2/2 of this is `/v1/evil`.
      { ...REAL, url_template: '/v1/files/wsp%3Ausgs%2Fx/tiles/%{z}e./%{x}e./%{y}e./evil' },
      { ...REAL, url_template: '/v1/files/wsp%3Ausgs%2Fx/tiles/.%{z}e/{x}/{y}.jpg' },
      // Nothing but the three parts, `.jpg` and a version of plain characters.
      { ...REAL, url_template: '/v1/files/wsp%3Ausgs%2Fx/tiles/{z}/{x}/{y}.png' },
      { ...REAL, url_template: '/v1/files/wsp%3Ausgs%2Fx/tiles/{z}/{y}/{x}.jpg' },
      { ...REAL, url_template: '/v1/files/wsp%3Ausgs%2Fx/tiles/a/{z}/{x}/{y}.jpg' },
      { ...REAL, url_template: '/v1/files/wsp%3Ausgs%2Fx/tiles/{z}/{x}/{y}.jpg?v=a&next=//evil' },
      { ...REAL, url_template: '/v1/files/wsp%3Ausgs%2Fx/tiles/{z}/{x}/{y}.jpg?v=' },
      {
        ...REAL,
        url_template: `/v1/files/wsp%3Ausgs%2Fx/tiles/{z}/{x}/{y}.jpg?v=${'a'.repeat(65)}`,
      },
      { ...REAL, url_template: '/v1/files/wsp%3Ausgs%2Fx/tiles/{z}/{x}/{y}.jpg#frag' },
      { ...REAL, url_template: 7 },
    ])
      expect(parsePyramid(bad, TILES), JSON.stringify(bad)).toBeNull();
    // A sheet without a known density still zooms.
    expect(parsePyramid({ ...REAL, dpi: null }, TILES)!.dpi).toBe(0);
    // The address the description was asked at may carry a query of its own.
    expect(parsePyramid(REAL, `${TILES}?fresh=1`)).not.toBeNull();
    // A description that did not come from a sheet's tiles.json describes no sheet.
    expect(parsePyramid(REAL, '/v1/files/wsp%3Ausgs%2Fx/other.json')).toBeNull();
    expect(parsePyramid(REAL, 'https://elsewhere.example/v1/files/x/tiles.json')).toBeNull();
    expect(parsePyramid(REAL, '/v1/files/a/b/tiles.json')).toBeNull();
    // With no version at all it is still a pyramid.
    const bare = { ...REAL, url_template: '/v1/files/wsp%3Ausgs%2Fx/tiles/{z}/{x}/{y}.jpg' };
    expect(tilePath(parsePyramid(bare, TILES)!, { z: 0, x: 0, y: 0 })).toBe(
      '/v1/files/wsp%3Ausgs%2Fx/tiles/0/0/0.jpg',
    );
  });

  it('holds a built address to the pyramid’s own directory, as the browser resolves it', () => {
    const page = 'http://lib.test/#wsp://usgs/x';
    const at = '/v1/files/wsp%3Ausgs%2Fx/tiles.json';
    expect(addressUnder('/v1/files/wsp%3Ausgs%2Fx/tiles/2/3/4.jpg?v=abc', at, page)).toBe(
      'http://lib.test/v1/files/wsp%3Ausgs%2Fx/tiles/2/3/4.jpg?v=abc',
    );
    for (const out of [
      // What the two attack templates build for tile 2/2/2.
      '/v1/files/wsp%3Ausgs%2Fx/tiles/%2e./%2e./%2e./evil',
      '/v1/files/wsp%3Ausgs%2Fx/tiles/.%2e/2/2.jpg',
      '/v1/files/wsp%3Ausgs%2Fx/tiles/../../other/tiles/0/0/0.jpg',
      '/v1/files/wsp%3Ausgs%2Fother/tiles/0/0/0.jpg',
      '/v1/files/wsp%3Ausgs%2Fx/tilesX/0/0/0.jpg',
      '//elsewhere.example/v1/files/wsp%3Ausgs%2Fx/tiles/0/0/0.jpg',
      '/\\elsewhere.example/v1/files/wsp%3Ausgs%2Fx/tiles/0/0/0.jpg',
      'https://elsewhere.example/v1/files/wsp%3Ausgs%2Fx/tiles/0/0/0.jpg',
      'http://[bad',
    ])
      expect(addressUnder(out, at, page), out).toBeNull();
    // An address that was not a pyramid's has no directory to be under.
    expect(addressUnder('/v1/files/x/tiles/0/0/0.jpg', '/v1/files/x/preview', page)).toBeNull();
  });

  it('fetches a description only from a sheet’s tiles.json on the library’s own origin', () => {
    const page = 'http://127.0.0.1:8737/#wsp://usgs/x';
    const same = (path: string) => path;
    expect(descriptionAddress(TILES, same, page)).toBe(`http://127.0.0.1:8737${TILES}`);
    // A library served from elsewhere (a development proxy): its origin is where `/v1/` is.
    const apart = (path: string) => `http://lib.test${path}`;
    expect(descriptionAddress(TILES, apart, page)).toBe(`http://lib.test${TILES}`);
    for (const bad of [
      '/\\elsewhere.example/tiles.json',
      '/\\elsewhere.example/v1/files/x/tiles.json',
      '//elsewhere.example/v1/files/x/tiles.json',
      'https://elsewhere.example/v1/files/x/tiles.json',
      '/v1/files/x/../../admin/tiles.json',
      '/v1/files/x/y/tiles.json',
      '/v1/files/x/tiles.json/../../../evil',
      '/v1/files/x/preview',
      '/v1/files//tiles.json',
      '/v1/files/x/tiles.json?x=/../..//elsewhere.example/', // no query: the address is a bare path
      '/v1/files/x/tiles.json#/v1/files/y/tiles.json',
      'javascript:alert(1)//v1/files/x/tiles.json',
      '',
    ]) {
      expect(descriptionAddress(bad, same, page), bad).toBeNull();
      expect(descriptionAddress(bad, apart, page), bad).toBeNull();
    }
  });

  it('halves each level, rounding up, down to one tile', () => {
    expect(levelSize(P, 5)).toEqual({ w: 9432, h: 11448 });
    expect(levelSize(P, 4)).toEqual({ w: 4716, h: 5724 });
    expect(levelSize(P, 2)).toEqual({ w: 1179, h: 1431 });
    expect(levelSize(P, 0)).toEqual({ w: 295, h: 358 });
    expect(levelSize(SMALL, 0)).toEqual({ w: 313, h: 382 }); // 312.5 and 381.25, rounded up
  });

  it('knows the pixels of each tile, and that there are none beyond the level', () => {
    expect(tilePixels(SMALL, { z: 4, x: 0, y: 0 })).toEqual({ w: 512, h: 512 });
    expect(tilePixels(SMALL, { z: 4, x: 9, y: 11 })).toEqual({ w: 392, h: 468 });
    expect(tilePixels(SMALL, { z: 0, x: 0, y: 0 })).toEqual({ w: 313, h: 382 });
    for (const none of [
      { z: 4, x: 10, y: 0 },
      { z: 4, x: 0, y: 12 },
      { z: 5, x: 0, y: 0 },
      { z: -1, x: 0, y: 0 },
      { z: 4, x: -1, y: 0 },
      { z: 4, x: 0.5, y: 0 },
    ])
      expect(tilePixels(SMALL, none), JSON.stringify(none)).toBeNull();
  });

  it('places a tile on the sheet, the last column and row narrower', () => {
    expect(tileRect(SMALL, { z: 4, x: 0, y: 0 })).toEqual({ x: 0, y: 0, w: 512, h: 512 });
    expect(tileRect(SMALL, { z: 4, x: 9, y: 11 })).toEqual({ x: 4608, y: 5632, w: 392, h: 468 });
    expect(tileRect(SMALL, { z: 4, x: 10, y: 0 })).toBeNull();
    expect(tileRect(SMALL, { z: 5, x: 0, y: 0 })).toBeNull();
    expect(tileRect(SMALL, { z: 0, x: 0, y: 0 })).toEqual({ x: 0, y: 0, w: 5000, h: 6100 });
    // A coarser level's tile covers the sheet by the two sizes' ratio, and its last one ends
    // exactly at the sheet's edge although the level's size was rounded up.
    const last = tileRect(SMALL, { z: 1, x: 1, y: 1 })!;
    expect(last.x + last.w).toBeCloseTo(5000, 6);
    expect(last.y + last.h).toBeCloseTo(6100, 6);
  });
});

describe('a view of the sheet', () => {
  it('fits the whole sheet, centred, turned or not', () => {
    expect(fitScale(SMALL, VP, 0)).toBeCloseTo(700 / 6100, 9);
    expect(fitScale(SMALL, VP, 90)).toBeCloseTo(700 / 5000, 9); // on its side it is 6100 wide
    const fit = fitView(SMALL, VP, 0, MAX);
    expect(fit).toEqual({ cx: 2500, cy: 3050, scale: 700 / 6100, rotation: 0 });
    // The corners of the sheet are inside the view.
    const [left, top] = toScreen(fit, VP, 0, 0);
    const [right, bottom] = toScreen(fit, VP, 5000, 6100);
    expect(top).toBeCloseTo(0, 6);
    expect(bottom).toBeCloseTo(700, 6);
    expect(left).toBeGreaterThan(0);
    expect(right).toBeLessThan(1000);
    // A sheet smaller than the view is not blown up beyond the closest zoom.
    const tiny: Pyramid = { ...SMALL, width: 100, height: 100, levels: 1 };
    expect(fitView(tiny, VP, 0, MAX).scale).toBe(MAX);
  });

  it('is held to its limits: no closer than the maximum, no further than the whole sheet', () => {
    const fit = fitScale(SMALL, VP, 0);
    expect(clampView(SMALL, { cx: 2500, cy: 3050, scale: 99, rotation: 0 }, VP, MAX).scale).toBe(
      MAX,
    );
    expect(
      clampView(SMALL, { cx: 2500, cy: 3050, scale: 0.0001, rotation: 0 }, VP, MAX).scale,
    ).toBeCloseTo(fit, 9);
    expect(
      clampView(SMALL, { cx: Number.NaN, cy: 3050, scale: Number.NaN, rotation: 0 }, VP, MAX),
    ).toEqual({ cx: 2500, cy: 3050, scale: fit, rotation: 0 });
  });

  it('cannot be dragged off: an edge stops at the edge of the view, a smaller side is centred', () => {
    // At scale 1 the view shows 1000 by 700 sheet pixels.
    const far = clampView(SMALL, { cx: -5000, cy: 99999, scale: 1, rotation: 0 }, VP, MAX);
    expect(far).toEqual({ cx: 500, cy: 6100 - 350, scale: 1, rotation: 0 });
    // Turned a quarter, the view's width runs along the sheet's height.
    const turned = clampView(SMALL, { cx: -5000, cy: 99999, scale: 1, rotation: 90 }, VP, MAX);
    expect(turned).toEqual({ cx: 350, cy: 6100 - 500, scale: 1, rotation: 90 });
    // At scale 0.15 the sheet is 750 wide (centred in 1000) and 915 high (clamped in 700).
    const mixed = clampView(SMALL, { cx: 0, cy: 0, scale: 0.15, rotation: 0 }, VP, MAX);
    expect(mixed.cx).toBe(2500);
    expect(mixed.cy).toBeCloseTo(350 / 0.15, 6);
  });

  it('maps screen to sheet and back in every rotation', () => {
    for (const rotation of [0, 90, 180, 270] as const) {
      const view: View = { cx: 1234, cy: 2345, scale: 0.37, rotation };
      const [sx, sy] = toScreen(view, VP, 1500, 2000);
      const [x, y] = toSheet(view, VP, sx, sy);
      expect(x).toBeCloseTo(1500, 6);
      expect(y).toBeCloseTo(2000, 6);
    }
    // A quarter turn clockwise: what was to the right of the middle is now below it.
    const view: View = { cx: 1000, cy: 1000, scale: 1, rotation: 90 };
    expect(toScreen(view, VP, 1100, 1000)).toEqual([500, 450]);
    expect(toScreen(view, VP, 1000, 1100)).toEqual([400, 350]);
  });

  it('zooms about a point: the sheet under the cursor stays under it', () => {
    for (const rotation of [0, 90, 180, 270] as const) {
      const view: View = { cx: 2500, cy: 3000, scale: 0.5, rotation };
      const [x, y] = toSheet(view, VP, 300, 200);
      const closer = zoomAbout(SMALL, view, VP, 2, 300, 200, MAX);
      expect(closer.scale).toBe(1);
      const [sx, sy] = toScreen(closer, VP, x, y);
      expect(sx).toBeCloseTo(300, 6);
      expect(sy).toBeCloseTo(200, 6);
    }
    // At the closest zoom a further step changes nothing.
    const closest: View = { cx: 2500, cy: 3000, scale: MAX, rotation: 0 };
    expect(zoomAbout(SMALL, closest, VP, 2, 300, 200, MAX)).toEqual(closest);
  });

  it('pans by screen pixels, whichever way the sheet is turned', () => {
    const view: View = { cx: 2500, cy: 3000, scale: 2, rotation: 0 };
    // Dragging the sheet 100 to the right brings what was 50 sheet pixels to the left to the middle.
    expect(panBy(SMALL, view, VP, 100, 0, MAX)).toMatchObject({ cx: 2450, cy: 3000 });
    expect(panBy(SMALL, { ...view, rotation: 90 }, VP, 100, 0, MAX)).toMatchObject({
      cx: 2500,
      cy: 3050,
    });
    expect(panBy(SMALL, { ...view, rotation: 180 }, VP, 100, 0, MAX)).toMatchObject({
      cx: 2550,
      cy: 3000,
    });
  });

  it('turns in quarter turns about the middle of the view, and comes round', () => {
    let view: View = { cx: 2500, cy: 3000, scale: 1, rotation: 0 };
    const seen: number[] = [];
    for (let i = 0; i < 4; i += 1) {
      view = rotated(SMALL, view, VP, MAX);
      seen.push(view.rotation);
      expect(view).toMatchObject({ cx: 2500, cy: 3000, scale: 1 });
    }
    expect(seen).toEqual([90, 180, 270, 0]);
    // Turning the whole sheet on its side keeps it no further than the whole sheet.
    const fit = fitView(SMALL, VP, 0, MAX);
    expect(rotated(SMALL, fit, VP, MAX).scale).toBeCloseTo(fitScale(SMALL, VP, 90), 9);
  });

  it('glides by ratio: halfway from 1 to 4 is 2', () => {
    const a: View = { cx: 0, cy: 0, scale: 1, rotation: 0 };
    const b: View = { cx: 100, cy: 50, scale: 4, rotation: 0 };
    expect(between(a, b, 0.5)).toEqual({ cx: 50, cy: 25, scale: 2, rotation: 0 });
    expect(between(a, b, 1)).toEqual(b);
  });
});

describe('which tiles a view needs', () => {
  it('chooses the level for a zoom and a screen density', () => {
    // One sheet pixel a screen pixel: the largest level; and no level is larger than that.
    expect(chooseLevel(P, 1, 1)).toBe(5);
    expect(chooseLevel(P, 3, 1)).toBe(5);
    // Half: the level below. Just over half: still the largest, never a blurred smaller one.
    expect(chooseLevel(P, 0.5, 1)).toBe(4);
    expect(chooseLevel(P, 0.51, 1)).toBe(5);
    expect(chooseLevel(P, 0.25, 1)).toBe(3);
    // A screen twice as dense needs a level twice as large for the same view.
    expect(chooseLevel(P, 0.25, 2)).toBe(4);
    expect(chooseLevel(P, 0.5, 2)).toBe(5);
    expect(chooseLevel(P, 0.0001, 1)).toBe(0);
    expect(chooseLevel(P, 0, 1)).toBe(0);
  });

  it('lists the tiles in view, the nearest the middle first', () => {
    // Scale 1 at the top left: 1000 by 700 pixels of the largest level, two tiles by two.
    const corner: View = { cx: 500, cy: 350, scale: 1, rotation: 0 };
    const tiles = visibleTiles(SMALL, corner, VP, 4);
    expect(tiles).toHaveLength(4);
    expect(tiles[0]).toEqual({ z: 4, x: 0, y: 0 });
    expect(new Set(tiles.map((t) => `${t.x},${t.y}`))).toEqual(
      new Set(['0,0', '1,0', '0,1', '1,1']),
    );
    // The same view from the level below: one tile covers it.
    expect(visibleTiles(SMALL, corner, VP, 3)).toEqual([{ z: 3, x: 0, y: 0 }]);
    // Turned a quarter, the view is 700 wide and 1000 high on the sheet.
    const turned: View = { cx: 350, cy: 500, scale: 1, rotation: 90 };
    expect(new Set(visibleTiles(SMALL, turned, VP, 4).map((t) => `${t.x},${t.y}`))).toEqual(
      new Set(['0,0', '1,0', '0,1', '1,1']),
    );
  });

  it('stops at the narrow last column and row, and asks for nothing beyond the sheet', () => {
    const end: View = { cx: 5000 - 500, cy: 6100 - 350, scale: 1, rotation: 0 };
    const tiles = visibleTiles(SMALL, end, VP, 4);
    // Columns 7 to 9 (3584 to 5000), rows 10 and 11 (5120 to 6100). There is no column 10.
    expect(new Set(tiles.map((t) => `${t.x},${t.y}`))).toEqual(
      new Set(['7,10', '8,10', '9,10', '7,11', '8,11', '9,11']),
    );
    for (const t of tiles) expect(tileRect(SMALL, t)).not.toBeNull();
    // The whole sheet in view at each level: exactly the level's tiles, every one real.
    const fit = fitView(SMALL, VP, 0, MAX);
    expect(countVisible(SMALL, fit, VP, 0)).toBe(1);
    expect(countVisible(SMALL, fit, VP, 1)).toBe(4);
    expect(countVisible(SMALL, fit, VP, 4)).toBe(10 * 12);
    for (const t of visibleTiles(SMALL, fit, VP, 4)) expect(tileRect(SMALL, t)).not.toBeNull();
    expect(visibleTiles(SMALL, fit, { w: 0, h: 0 }, 4)).toEqual([]);
    expect(visibleTiles(SMALL, fit, VP, 9)).toEqual([]);
  });

  it('draws a coarser level rather than more tiles than the limit', () => {
    const fit = fitView(P, VP, 0, MAX);
    // The whole real sheet in a 1000 by 700 view is 0.061 of full size: level 1 (590 by 716).
    expect(levelForView(P, fit, VP, 1, 64)).toBe(1);
    expect(levelForView(P, fit, VP, 2, 64)).toBe(2);
    // A wall-sized, dense screen showing the sheet at full detail would be hundreds of tiles.
    const wall = { w: 7680, h: 4320 };
    const close: View = { cx: 4716, cy: 5724, scale: 1, rotation: 0 };
    expect(countVisible(P, close, wall, 5)).toBeGreaterThan(64);
    const z = levelForView(P, close, wall, 2, 64);
    expect(z).toBeLessThan(5);
    expect(countVisible(P, close, wall, z)).toBeLessThanOrEqual(64);
  });
});
