/**
 * The arithmetic of the sheet view (deep zoom), and nothing that touches the page: the pyramid the
 * library describes (`TilePyramid`, API/tiles.py), a view of it (centre, scale, rotation), and which
 * tiles of which level a view needs. tests/zoom-maths.test.ts feeds it numbers.
 *
 * Coordinates: "sheet" pixels are those of the largest level (`width` by `height`); "screen" pixels
 * are CSS pixels of the view, from its top left. A view's `scale` is screen pixels per sheet pixel.
 */

export interface Pyramid {
  /** Pixels of the largest level. */
  width: number;
  height: number;
  tileSize: number;
  /** Levels are numbered 0 (the whole sheet in one tile) to `levels - 1` (the largest). */
  levels: number;
  /** Pixels an inch of the sheet at the largest level. */
  dpi: number;
  /** A tile's address, with `{z}`, `{x}` and `{y}` to fill in. */
  template: string;
}

export type Rotation = 0 | 90 | 180 | 270;

export interface View {
  /** The sheet pixel at the middle of the view. */
  cx: number;
  cy: number;
  /** Screen pixels per sheet pixel. */
  scale: number;
  /** Clockwise, in quarter turns. */
  rotation: Rotation;
}

export interface Size {
  w: number;
  h: number;
}

export interface TileRef {
  z: number;
  x: number;
  y: number;
}

export interface Rect {
  x: number;
  y: number;
  w: number;
  h: number;
}

/** The limits a description must keep to be drawn: the API's own are 30,000 pixels and 7 levels. */
const MAX_SIDE = 65_536;
const MAX_LEVELS = 10;

const whole = (v: unknown, min: number, max: number): v is number =>
  typeof v === 'number' && Number.isInteger(v) && v >= min && v <= max;

/** A sheet's pyramid is described at `/v1/files/<one segment>/tiles.json`, and nowhere else. */
export const TILES_PATH = /^\/v1\/files\/[^/\\\s?#]+\/tiles\.json$/;
/** What may follow the tiles directory in a template: the three parts, and a version. */
const TEMPLATE_TAIL = /^\{z\}\/\{x\}\/\{y\}\.jpg(\?v=[A-Za-z0-9._-]{1,64})?$/;

/**
 * The second line behind the template's check: an address, once built and resolved as the browser
 * will resolve it, must be on the same origin as `describedAt` (the address the description was
 * fetched from) and inside its tiles directory. Returns the address to fetch, or null.
 */
export function addressUnder(built: string, describedAt: string, page: string): string | null {
  try {
    const from = new URL(describedAt, page);
    const to = new URL(built, page);
    const dir = `${from.pathname.replace(/\.json$/, '')}/`;
    if (to.origin !== from.origin || !from.pathname.endsWith('/tiles.json')) return null;
    return to.pathname.startsWith(dir) && !to.pathname.slice(dir.length).includes('..')
      ? to.href
      : null;
  } catch {
    return null;
  }
}

/**
 * The address a sheet's description is fetched from, or null when `tilesPath` (as the document
 * gave it) is not a sheet's `tiles.json` on the library's own origin. `urlOf` turns an API path
 * into an address; the library's origin is wherever it puts `/v1/`. Judged before anything is
 * fetched: `/\elsewhere.example/tiles.json` is a path to the eye and another site to a browser.
 */
export function descriptionAddress(
  tilesPath: string,
  urlOf: (path: string) => string,
  page: string,
): string | null {
  if (!TILES_PATH.test(tilesPath)) return null; // the bare path: no query, no fragment
  try {
    const home = new URL(urlOf('/v1/'), page);
    const to = new URL(urlOf(tilesPath), page);
    const prefix = home.pathname.replace(/\/v1\/$/, '');
    if (to.origin !== home.origin || !to.pathname.startsWith(prefix)) return null;
    return TILES_PATH.test(to.pathname.slice(prefix.length)) ? to.href : null;
  } catch {
    return null;
  }
}

/** The library's tiles are this many pixels a side, always (API/tiles.py `TILE`). */
export const TILE_SIZE = 512;

/**
 * A pyramid from the library's answer to `tilesPath` (the sheet's `…/tiles.json`), or null when the
 * answer is not one this view will draw. Every number is checked, because every loop below runs as
 * far as they say and every bitmap is as large as they say: a level 0 that did not fit one tile
 * would ask for tiles without end, and a tile size other than the library's own would let one
 * answer set how much memory a held tile takes. The tiles' address must lie under the pyramid's
 * own (`…/tiles/`): a description cannot point the view at another file, another route or
 * another site.
 */
export function parsePyramid(json: unknown, tilesPath: string): Pyramid | null {
  if (!json || typeof json !== 'object') return null;
  const o = json as Record<string, unknown>;
  const { width, height, tile_size: tileSize, levels, dpi, url_template: template } = o;
  if (!whole(width, 1, MAX_SIDE) || !whole(height, 1, MAX_SIDE)) return null;
  if (tileSize !== TILE_SIZE || !whole(levels, 1, MAX_LEVELS)) return null;
  if (Math.ceil(Math.max(width, height) / 2 ** (levels - 1)) > tileSize) return null;
  // The tiles' address is the description's own directory followed by exactly `{z}/{x}/{y}.jpg`
  // and, at most, a version. Nothing else is accepted, because the address is judged here but
  // built later: a template such as `…/tiles/%{z}e./%{x}e./%{y}e./x` holds no `..` until its
  // three parts are filled in (`%2e.` is a step up), and then names a file outside the directory.
  const base = tilesPath.split(/[?#]/)[0] ?? '';
  if (!TILES_PATH.test(base)) return null;
  const under = `${base.slice(0, -'.json'.length)}/`;
  if (typeof template !== 'string' || !template.startsWith(under)) return null;
  if (!TEMPLATE_TAIL.test(template.slice(under.length))) return null;
  return {
    width,
    height,
    tileSize,
    levels,
    dpi: typeof dpi === 'number' && Number.isFinite(dpi) && dpi > 0 ? dpi : 0,
    template,
  };
}

export function tilePath(p: Pyramid, t: TileRef): string {
  return p.template
    .replace('{z}', String(t.z))
    .replace('{x}', String(t.x))
    .replace('{y}', String(t.y));
}

export const tileKey = (t: TileRef): string => `${t.z}/${t.x}/${t.y}`;

/** Pixels of level `z`: the largest halved `levels - 1 - z` times, rounded up (as the API does). */
export function levelSize(p: Pyramid, z: number): Size {
  const by = 2 ** (p.levels - 1 - z);
  return { w: Math.ceil(p.width / by), h: Math.ceil(p.height / by) };
}

/** The pixels of tile `t` itself (the last column and row are narrower), or null for no tile. */
export function tilePixels(p: Pyramid, t: TileRef): Size | null {
  if (![t.z, t.x, t.y].every(Number.isInteger) || t.z < 0 || t.z >= p.levels) return null;
  const level = levelSize(p, t.z);
  const left = t.x * p.tileSize;
  const top = t.y * p.tileSize;
  if (t.x < 0 || t.y < 0 || left >= level.w || top >= level.h) return null;
  return { w: Math.min(p.tileSize, level.w - left), h: Math.min(p.tileSize, level.h - top) };
}

/** Where tile `t` lies on the sheet, in sheet pixels, or null when the level has no such tile. */
export function tileRect(p: Pyramid, t: TileRef): Rect | null {
  if (t.z < 0 || t.z >= p.levels || t.x < 0 || t.y < 0) return null;
  const level = levelSize(p, t.z);
  const left = t.x * p.tileSize;
  const top = t.y * p.tileSize;
  if (left >= level.w || top >= level.h) return null;
  // A level is the whole sheet drawn smaller, so its pixels map back by the two sizes' ratio (not
  // by a power of two: a level's size is rounded up).
  const fx = p.width / level.w;
  const fy = p.height / level.h;
  return {
    x: left * fx,
    y: top * fy,
    w: Math.min(p.tileSize, level.w - left) * fx,
    h: Math.min(p.tileSize, level.h - top) * fy,
  };
}

/** Cosine and sine of a quarter-turn rotation, exactly. */
function turn(rotation: Rotation): [number, number] {
  if (rotation === 90) return [0, 1];
  if (rotation === 180) return [-1, 0];
  if (rotation === 270) return [0, -1];
  return [1, 0];
}

const sideways = (rotation: Rotation): boolean => rotation === 90 || rotation === 270;

/** Half the view's width and height, measured along the sheet's own x and y, in sheet pixels. */
function halfExtent(view: View, vp: Size): [number, number] {
  const hx = vp.w / (2 * view.scale);
  const hy = vp.h / (2 * view.scale);
  return sideways(view.rotation) ? [hy, hx] : [hx, hy];
}

/** The scale at which the whole sheet, turned by `rotation`, just fits the view. */
export function fitScale(p: Pyramid, vp: Size, rotation: Rotation): number {
  const w = sideways(rotation) ? p.height : p.width;
  const h = sideways(rotation) ? p.width : p.height;
  return Math.min(vp.w / w, vp.h / h);
}

/**
 * The smallest and largest scale a view may have: from the whole sheet in view up to `maxScale`.
 * A sheet smaller than the view is not blown up to fill it beyond `maxScale`.
 */
export function scaleLimits(
  p: Pyramid,
  vp: Size,
  rotation: Rotation,
  maxScale: number,
): { min: number; max: number } {
  return { min: Math.min(fitScale(p, vp, rotation), maxScale), max: maxScale };
}

/** The whole sheet in view, centred. */
export function fitView(p: Pyramid, vp: Size, rotation: Rotation, maxScale: number): View {
  return {
    cx: p.width / 2,
    cy: p.height / 2,
    scale: scaleLimits(p, vp, rotation, maxScale).min,
    rotation,
  };
}

/**
 * The nearest view that is allowed: the scale within its limits, and the sheet never dragged off.
 * Along an axis where the sheet is smaller than the view it is centred; where it is larger, its
 * edge stops at the view's edge.
 */
export function clampView(p: Pyramid, view: View, vp: Size, maxScale: number): View {
  if (!(vp.w > 0 && vp.h > 0)) return view;
  const { min, max } = scaleLimits(p, vp, view.rotation, maxScale);
  const scale = Math.min(max, Math.max(min, Number.isFinite(view.scale) ? view.scale : min));
  const [hx, hy] = halfExtent({ ...view, scale }, vp);
  const along = (c: number, half: number, size: number) =>
    2 * half >= size || !Number.isFinite(c) ? size / 2 : Math.min(size - half, Math.max(half, c));
  return {
    cx: along(view.cx, hx, p.width),
    cy: along(view.cy, hy, p.height),
    scale,
    rotation: view.rotation,
  };
}

/** The screen point a sheet pixel is drawn at. */
export function toScreen(view: View, vp: Size, x: number, y: number): [number, number] {
  const [cos, sin] = turn(view.rotation);
  const dx = (x - view.cx) * view.scale;
  const dy = (y - view.cy) * view.scale;
  return [vp.w / 2 + dx * cos - dy * sin, vp.h / 2 + dx * sin + dy * cos];
}

/** The sheet pixel under a screen point. */
export function toSheet(view: View, vp: Size, sx: number, sy: number): [number, number] {
  const [cos, sin] = turn(view.rotation);
  const ux = sx - vp.w / 2;
  const uy = sy - vp.h / 2;
  return [
    view.cx + (ux * cos + uy * sin) / view.scale,
    view.cy + (-ux * sin + uy * cos) / view.scale,
  ];
}

/** Zoom by `factor`, keeping the sheet pixel under the screen point (`sx`, `sy`) where it is. */
export function zoomAbout(
  p: Pyramid,
  view: View,
  vp: Size,
  factor: number,
  sx: number,
  sy: number,
  maxScale: number,
): View {
  const { min, max } = scaleLimits(p, vp, view.rotation, maxScale);
  const scale = Math.min(max, Math.max(min, view.scale * factor));
  const [x, y] = toSheet(view, vp, sx, sy);
  // With the new scale, the centre that puts (x, y) back under the same screen point.
  const [ox, oy] = toSheet({ ...view, cx: 0, cy: 0, scale }, vp, sx, sy);
  return clampView(p, { ...view, cx: x - ox, cy: y - oy, scale }, vp, maxScale);
}

/** Move the sheet by (`dx`, `dy`) screen pixels: what a drag does. */
export function panBy(
  p: Pyramid,
  view: View,
  vp: Size,
  dx: number,
  dy: number,
  maxScale: number,
): View {
  const [x, y] = toSheet(view, vp, vp.w / 2 - dx, vp.h / 2 - dy);
  return clampView(p, { ...view, cx: x, cy: y }, vp, maxScale);
}

/** A quarter turn clockwise about the middle of the view. */
export function rotated(p: Pyramid, view: View, vp: Size, maxScale: number): View {
  const rotation = ((view.rotation + 90) % 360) as Rotation;
  return clampView(p, { ...view, rotation }, vp, maxScale);
}

/** The view a part `t` (0 to 1) of the way from `a` to `b`: the scale moves by ratio, not by sum. */
export function between(a: View, b: View, t: number): View {
  return {
    cx: a.cx + (b.cx - a.cx) * t,
    cy: a.cy + (b.cy - a.cy) * t,
    scale: a.scale * (b.scale / a.scale) ** t,
    rotation: b.rotation,
  };
}

export const sameView = (a: View, b: View): boolean =>
  a.cx === b.cx && a.cy === b.cy && a.scale === b.scale && a.rotation === b.rotation;

/**
 * The level to draw a scale from: the smallest whose pixels are at least as many as the screen's
 * (`dpr` device pixels per CSS pixel), so nothing is drawn blurred while a sharper level exists and
 * nothing sharper than the screen can show is fetched.
 */
export function chooseLevel(p: Pyramid, scale: number, dpr: number): number {
  const need = scale * dpr; // device pixels per sheet pixel
  if (!(need > 0)) return 0;
  const z = p.levels - 1 + Math.ceil(Math.log2(need) - 1e-9);
  return Math.min(p.levels - 1, Math.max(0, z));
}

/** The columns and rows of level `z` a view touches, or null when it touches none. */
function tileSpan(
  p: Pyramid,
  view: View,
  vp: Size,
  z: number,
): { x0: number; x1: number; y0: number; y1: number } | null {
  if (!(vp.w > 0 && vp.h > 0 && view.scale > 0) || z < 0 || z >= p.levels) return null;
  const [hx, hy] = halfExtent(view, vp);
  const left = Math.max(0, view.cx - hx);
  const right = Math.min(p.width, view.cx + hx);
  const top = Math.max(0, view.cy - hy);
  const bottom = Math.min(p.height, view.cy + hy);
  if (!(left < right && top < bottom)) return null;
  const level = levelSize(p, z);
  // Sheet pixels a tile of this level covers (the last column and row cover less).
  const tw = (p.tileSize * p.width) / level.w;
  const th = (p.tileSize * p.height) / level.h;
  const cols = Math.ceil(level.w / p.tileSize);
  const rows = Math.ceil(level.h / p.tileSize);
  return {
    x0: Math.min(cols - 1, Math.floor(left / tw)),
    x1: Math.min(cols - 1, Math.ceil(right / tw) - 1),
    y0: Math.min(rows - 1, Math.floor(top / th)),
    y1: Math.min(rows - 1, Math.ceil(bottom / th) - 1),
  };
}

/** How many tiles of level `z` a view touches. */
export function countVisible(p: Pyramid, view: View, vp: Size, z: number): number {
  const s = tileSpan(p, view, vp, z);
  return s ? (s.x1 - s.x0 + 1) * (s.y1 - s.y0 + 1) : 0;
}

/** The tiles of level `z` a view touches, those nearest its middle first (they load first). */
export function visibleTiles(p: Pyramid, view: View, vp: Size, z: number): TileRef[] {
  const s = tileSpan(p, view, vp, z);
  if (!s) return [];
  const level = levelSize(p, z);
  const tw = (p.tileSize * p.width) / level.w;
  const th = (p.tileSize * p.height) / level.h;
  const out: Array<TileRef & { far: number }> = [];
  for (let y = s.y0; y <= s.y1; y += 1)
    for (let x = s.x0; x <= s.x1; x += 1)
      out.push({ z, x, y, far: Math.hypot((x + 0.5) * tw - view.cx, (y + 0.5) * th - view.cy) });
  out.sort((a, b) => a.far - b.far);
  return out.map(({ z, x, y }) => ({ z, x, y }));
}

/**
 * The level a view is drawn from: the one its scale asks for, or a coarser one when that would put
 * more than `maxTiles` tiles in view (a very large or very dense screen). The number of tiles in
 * view, and so the requests and the memory a view can ask for, never depend on the screen alone.
 */
export function levelForView(
  p: Pyramid,
  view: View,
  vp: Size,
  dpr: number,
  maxTiles: number,
): number {
  let z = chooseLevel(p, view.scale, dpr);
  while (z > 0 && countVisible(p, view, vp, z) > maxTiles) z -= 1;
  return z;
}
