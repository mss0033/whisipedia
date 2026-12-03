/**
 * The sheet view's tiles: fetched, decoded, kept and thrown away. Everything here is bounded.
 *
 * - A tile is read with fetch(), so its answer is known: 503 is a library that is busy (its one
 *   render worker has a full queue, or its storage is slow: a real, expected state,
 *   API/tileroutes.py), tried again a couple of times after the wait it names, give or take (so a
 *   screenful of refused tiles does not come back in one burst). Anything else that is not a tile,
 *   and a 503 that stays, is a tile that could not be read, which the view says. That includes
 *   404: the view asks only for tiles the pyramid says exist, so a missing one means the
 *   description in hand is out of date (`missing`), and the view fetches it afresh.
 * - A tile is kept only when it is what its address promises, and each check comes before the
 *   cost it guards: the answer is read piece by piece and dropped past `bytes` (so an endless
 *   body is never held), its picture's declared size is read from its header (picture.ts) and
 *   must be exactly the pixels the pyramid gives that tile before anything is decoded (so a
 *   small file that claims 30,000 pixels a side is never unpacked), and the decoded bitmap is
 *   checked once more. The memory a tile takes is therefore the pyramid's arithmetic, never
 *   whatever an answer happened to contain.
 * - At most `flights` requests are out at once, and a request for a tile that left the view is
 *   cancelled, so a fast pan across a large sheet does not queue hundreds of renders.
 * - Decoded tiles are held least-recently-drawn-last up to `keep` of them (a 512 pixel tile is
 *   1 MB decoded) and closed when dropped: a bitmap's memory is freed when it is closed, not
 *   when the collector gets round to it.
 *
 * The network and the decoder are handed in (`TileDeps`), so tests/zoom-tiles.test.ts runs this
 * without a browser.
 */
import { type Size, type TileRef, tileKey } from './maths.ts';

/** What is kept of a decoded tile: enough to draw it and to free it. */
export interface TileImage {
  readonly width: number;
  readonly height: number;
  close(): void;
}

export interface TileDeps<I extends TileImage> {
  fetch: (url: string, init: { signal: AbortSignal }) => Promise<Response>;
  decode: (blob: Blob) => Promise<I>;
  /** The size a picture's bytes declare, without decoding them (picture.ts), or null. */
  measure: (bytes: Uint8Array) => Size | null;
  /** Resolves after `ms`; rejects when `signal` aborts first. */
  wait: (ms: number, signal: AbortSignal) => Promise<void>;
  /** A number from 0 up to 1, to spread the waits (default: Math.random). */
  jitter?: () => number;
}

export interface TileLimits {
  /** Requests out at once. */
  flights: number;
  /** Decoded tiles held. Also the most tiles one view may want. */
  keep: number;
  /** Bytes a tile's answer may have: a real 512 pixel JPEG is 30 to 90 kB. */
  bytes: number;
}

export const TILE_LIMITS: TileLimits = { flights: 6, keep: 96, bytes: 1024 * 1024 };

/**
 * An answer's body, read piece by piece, or null once it has more than `limit` bytes (the rest is
 * not read: the request is dropped).
 */
export async function readCapped(res: Response, limit: number): Promise<Uint8Array | null> {
  const reader = res.body?.getReader();
  if (!reader) return null;
  const pieces: Uint8Array[] = [];
  let total = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    total += value.byteLength;
    if (total > limit) {
      void reader.cancel().catch(() => undefined);
      return null;
    }
    pieces.push(value);
  }
  const whole = new Uint8Array(total);
  let at = 0;
  for (const piece of pieces) {
    whole.set(piece, at);
    at += piece.byteLength;
  }
  return whole;
}

/** Tries after the first for a tile the library was too busy to draw. */
export const BUSY_RETRIES = 2;
const BUSY_WAIT_DEFAULT = 2000;
const BUSY_WAIT_MAX = 10_000;
/** A wait is stretched by up to this part of itself, differently for each tile. */
const BUSY_JITTER = 0.5;

/** A `Retry-After` in seconds as milliseconds, within reason. (A date is not read: the wait would
 * hang on this machine's clock, which is not to be trusted.) */
export function busyWait(retryAfter: string | null): number {
  const s = retryAfter && /^\s*\d+\s*$/.test(retryAfter) ? Number(retryAfter) : Number.NaN;
  if (!Number.isFinite(s)) return BUSY_WAIT_DEFAULT;
  return Math.min(BUSY_WAIT_MAX, Math.max(250, s * 1000));
}

/** A real wait on the page's timer, ended at once by the signal. */
export function timerWait(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) {
      reject(signal.reason);
      return;
    }
    const stop = () => {
      clearTimeout(timer);
      reject(signal.reason);
    };
    const timer = setTimeout(() => {
      signal.removeEventListener('abort', stop);
      resolve();
    }, ms);
    signal.addEventListener('abort', stop, { once: true });
  });
}

/** `missing`: the library says it has no such tile, though the pyramid in hand says it has. */
type Failure = 'unreadable' | 'missing';

export class TileStore<I extends TileImage> {
  private readonly held = new Map<string, I>();
  private readonly flying = new Map<string, AbortController>();
  private readonly failed = new Map<string, Failure>();
  private wanted: TileRef[] = [];
  private wantedKeys = new Set<string>();
  private dead = false;

  constructor(
    /** The tile's address, or null when the address built for it is not one to fetch. */
    private readonly urlOf: (t: TileRef) => string | null,
    /** The pixels the pyramid gives a tile, or null for a tile it does not have. */
    private readonly sizeOf: (t: TileRef) => Size | null,
    /** A tile arrived or was given up on: the view draws again and looks at `loading`/`trouble`. */
    private readonly changed: () => void,
    private readonly deps: TileDeps<I>,
    private readonly limits: TileLimits = TILE_LIMITS,
  ) {}

  /** A held tile, marked as just used. */
  get(t: TileRef): I | undefined {
    const key = tileKey(t);
    const image = this.held.get(key);
    if (image) {
      this.held.delete(key);
      this.held.set(key, image);
    }
    return image;
  }

  /**
   * The tiles the view needs now, the most wanted first. Requests for any other tile are cancelled,
   * and a failure of any other tile is forgotten (it is tried afresh when it is next in view).
   */
  want(tiles: readonly TileRef[]): void {
    if (this.dead) return;
    this.wanted = tiles.slice(0, this.limits.keep);
    this.wantedKeys = new Set(this.wanted.map(tileKey));
    for (const [key, flight] of this.flying) {
      if (this.wantedKeys.has(key)) continue;
      this.flying.delete(key);
      flight.abort();
    }
    for (const key of this.failed.keys()) if (!this.wantedKeys.has(key)) this.failed.delete(key);
    this.pump();
  }

  /** Try the tiles that could not be read once more. */
  retry(): void {
    this.failed.clear();
    this.pump();
  }

  /** A wanted tile is still on its way. */
  get loading(): boolean {
    for (const key of this.wantedKeys)
      if (!this.held.has(key) && !this.failed.has(key)) return true;
    return false;
  }

  /** A wanted tile could not be read. */
  get trouble(): boolean {
    for (const key of this.wantedKeys) if (this.failed.has(key)) return true;
    return false;
  }

  /** A wanted tile is one the library says it does not have: the pyramid in hand may be stale. */
  get missing(): boolean {
    for (const key of this.wantedKeys) if (this.failed.get(key) === 'missing') return true;
    return false;
  }

  /** Everything held and under way is of a pyramid that was replaced: start again from nothing. */
  reset(): void {
    for (const flight of this.flying.values()) flight.abort();
    this.flying.clear();
    for (const image of this.held.values()) image.close();
    this.held.clear();
    this.failed.clear();
    this.wanted = [];
    this.wantedKeys = new Set();
  }

  /** For tests and the curious: how much is held and in flight. */
  get counts(): { held: number; flying: number } {
    return { held: this.held.size, flying: this.flying.size };
  }

  /** The end of the view: every request cancelled, every bitmap freed. */
  destroy(): void {
    this.dead = true;
    this.reset();
  }

  private pump(): void {
    if (this.dead) return;
    for (const t of this.wanted) {
      if (this.flying.size >= this.limits.flights) return;
      const key = tileKey(t);
      if (this.held.has(key) || this.flying.has(key) || this.failed.has(key)) continue;
      const flight = new AbortController();
      this.flying.set(key, flight);
      void this.load(t, key, flight);
    }
  }

  private async load(t: TileRef, key: string, flight: AbortController): Promise<void> {
    const signal = flight.signal;
    let failure: Failure | null = 'unreadable';
    try {
      const url = this.urlOf(t);
      const size = this.sizeOf(t);
      for (let tries = 0; url !== null && size; tries += 1) {
        const res = await this.deps.fetch(url, { signal });
        const length = Number(res.headers.get('Content-Length') ?? 0);
        if (res.ok && !(length > this.limits.bytes)) {
          const bytes = await readCapped(res, this.limits.bytes);
          const claims = bytes && this.deps.measure(bytes);
          if (!bytes || !claims || claims.w !== size.w || claims.h !== size.h) break;
          const type = res.headers.get('Content-Type') ?? '';
          const image = await this.deps.decode(new Blob([bytes as BlobPart], { type }));
          // Exactly the tile the pyramid describes, or it is not kept.
          if (signal.aborted || image.width !== size.w || image.height !== size.h) image.close();
          else {
            this.keep(key, image);
            failure = null;
          }
          break;
        }
        // An answer that is not a tile is not read: its connection is free for the next request.
        void res.body?.cancel().catch(() => undefined);
        if (res.status === 404 || res.status === 410 || res.status === 422) failure = 'missing';
        const busy = res.status === 503 || res.status === 429;
        if (!busy || tries >= BUSY_RETRIES) break;
        const pause = busyWait(res.headers.get('Retry-After'));
        const spread = (this.deps.jitter ?? Math.random)() * BUSY_JITTER;
        await this.deps.wait(Math.round(pause * (1 + spread)), signal);
      }
    } catch {
      // No answer, an answer cut short, bytes that are no picture: unreadable. (Or cancelled.)
    }
    // Cancelled (by want() or destroy(), which took the slot back themselves): nothing to record.
    if (signal.aborted || this.flying.get(key) !== flight) return;
    this.flying.delete(key);
    if (failure) this.failed.set(key, failure);
    this.changed();
    this.pump();
  }

  private keep(key: string, image: I): void {
    this.held.get(key)?.close();
    this.held.delete(key);
    this.held.set(key, image);
    // Drop the least recently drawn, but never one the view wants now: dropping it would only
    // fetch it again. `want()` holds the wanted to `keep`, so the store never holds more than that.
    for (const [old, was] of this.held) {
      if (this.held.size <= this.limits.keep) break;
      if (this.wantedKeys.has(old)) continue;
      this.held.delete(old);
      was.close();
    }
  }
}
