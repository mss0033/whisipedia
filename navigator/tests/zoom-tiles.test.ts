// @vitest-environment node
import { afterEach, describe, expect, it, vi } from 'vitest';
import { flatPng } from '../mock/files.ts';
import type { TileRef } from '../src/zoom/maths.ts';
import { pictureSize } from '../src/zoom/picture.ts';
import {
  BUSY_RETRIES,
  busyWait,
  readCapped,
  type TileDeps,
  type TileImage,
  TileStore,
  timerWait,
} from '../src/zoom/tiles.ts';

class Picture implements TileImage {
  closed = false;
  constructor(
    readonly name: string,
    readonly width = 512,
    readonly height = 512,
  ) {}
  close(): void {
    this.closed = true;
  }
}

type Answer = { status: number; retryAfter?: string } | 'hang' | 'drop';

/** A library made of a script: what it answers for each tile, and what was asked of it. */
function library(script: (url: string, nth: number) => Answer) {
  const asked: string[] = [];
  const cancelled: string[] = [];
  const made: Picture[] = [];
  const waits: number[] = [];
  let out = 0;
  let most = 0;
  const deps: TileDeps<Picture> = {
    fetch: (url, { signal }) => {
      const nth = asked.filter((u) => u === url).length;
      asked.push(url);
      out += 1;
      most = Math.max(most, out);
      const answer = script(url, nth);
      return new Promise<Response>((resolve, reject) => {
        signal.addEventListener('abort', () => {
          cancelled.push(url);
          out -= 1;
          reject(new DOMException('cancelled', 'AbortError'));
        });
        if (answer === 'hang') return;
        // The answer arrives a turn later, as a real one would.
        setTimeout(() => {
          if (signal.aborted) return;
          out -= 1;
          if (answer === 'drop') reject(new TypeError('network'));
          else
            resolve(
              new Response(answer.status === 200 ? url : 'no', {
                status: answer.status,
                headers: answer.retryAfter ? { 'Retry-After': answer.retryAfter } : {},
              }),
            );
        }, 0);
      });
    },
    decode: async (blob) => {
      const picture = new Picture(await blob.text());
      made.push(picture);
      return picture;
    },
    wait: (ms, signal) => {
      waits.push(ms);
      return timerWait(0, signal);
    },
    jitter: () => 0,
    // The made-up library's pictures all claim to be full tiles.
    measure: () => ({ w: 512, h: 512 }),
  };
  return { deps, asked, cancelled, made, waits, most: () => most };
}

const tile = (x: number, y = 0, z = 3): TileRef => ({ z, x, y });
const row = (n: number, y = 0): TileRef[] => Array.from({ length: n }, (_, x) => tile(x, y));
const urlOf = (t: TileRef) => `/t/${t.z}/${t.x}/${t.y}`;
/** Every tile of this made-up pyramid is a full one. */
const sizeOf = () => ({ w: 512, h: 512 });
/** Let every answer in the script arrive and be dealt with. */
const settle = async () => {
  for (let i = 0; i < 40; i += 1) await new Promise((r) => setTimeout(r, 0));
};

afterEach(() => {
  vi.useRealTimers();
});

describe('the sheet view’s tiles', () => {
  it('fetches what the view wants, most wanted first, never more than six at once', async () => {
    const lib = library(() => ({ status: 200 }));
    const changed = vi.fn();
    const store = new TileStore(urlOf, sizeOf, changed, lib.deps);
    store.want(row(20));
    expect(lib.asked).toEqual(row(6).map(urlOf));
    expect(store.loading).toBe(true);
    await settle();
    expect(lib.most()).toBe(6);
    expect(lib.asked).toEqual(row(20).map(urlOf));
    expect(store.loading).toBe(false);
    expect(store.trouble).toBe(false);
    expect(store.get(tile(19))?.name).toBe('/t/3/19/0');
    expect(changed).toHaveBeenCalledTimes(20);
    // A tile in hand is not fetched again.
    store.want(row(20));
    await settle();
    expect(lib.asked).toHaveLength(20);
  });

  it('cancels the requests for tiles that left the view', async () => {
    const lib = library((url) => (url.endsWith('/0') ? 'hang' : { status: 200 }));
    const store = new TileStore(urlOf, sizeOf, () => undefined, lib.deps);
    store.want(row(4));
    expect(store.counts.flying).toBe(4);
    store.want(row(2, 1));
    expect(lib.cancelled).toEqual(row(4).map(urlOf));
    await settle();
    expect(store.counts).toEqual({ held: 2, flying: 0 });
    expect(store.get(tile(0, 0))).toBeUndefined();
  });

  it('tries a busy library again after the wait it names, then gives the tile up', async () => {
    const lib = library((url, nth) =>
      url === '/t/3/0/0' && nth < 2 ? { status: 503, retryAfter: '5' } : { status: 200 },
    );
    const store = new TileStore(urlOf, sizeOf, () => undefined, lib.deps);
    store.want([tile(0)]);
    await settle();
    expect(lib.asked).toHaveLength(3);
    expect(lib.waits).toEqual([5000, 5000]);
    expect(store.get(tile(0))?.name).toBe('/t/3/0/0');
    expect(store.trouble).toBe(false);

    const busy = library(() => ({ status: 503, retryAfter: '1' }));
    const changed = vi.fn();
    const stuck = new TileStore(urlOf, sizeOf, changed, busy.deps);
    stuck.want([tile(1)]);
    await settle();
    // The first try and two more, then no more: a busy library is not hammered.
    expect(busy.asked).toHaveLength(1 + BUSY_RETRIES);
    expect(stuck.trouble).toBe(true);
    expect(stuck.loading).toBe(false);
    expect(changed).toHaveBeenCalledTimes(1);
    stuck.want([tile(1)]);
    await settle();
    expect(busy.asked).toHaveLength(1 + BUSY_RETRIES); // a failed tile is not asked for by itself

    // "Try again" asks once more.
    stuck.retry();
    expect(stuck.loading).toBe(true);
    await settle();
    expect(busy.asked).toHaveLength(2 * (1 + BUSY_RETRIES));
    // And a failure is forgotten when its tile leaves the view.
    stuck.want([]);
    expect(stuck.trouble).toBe(false);
  });

  it('reads a wait within reason', () => {
    expect(busyWait('5')).toBe(5000);
    expect(busyWait('3600')).toBe(10_000);
    expect(busyWait('0')).toBe(250);
    expect(busyWait(null)).toBe(2000);
    expect(busyWait('Wed, 21 Oct 2026 07:28:00 GMT')).toBe(2000);
    expect(busyWait('-4')).toBe(2000);
  });

  it('a tile the pyramid promised and the library refuses is trouble, and marks the pyramid stale', async () => {
    const lib = library((url) =>
      url === '/t/3/0/0'
        ? { status: 404 }
        : url === '/t/3/1/0'
          ? { status: 500 }
          : url === '/t/3/2/0'
            ? 'drop'
            : url === '/t/3/4/0'
              ? { status: 422 }
              : { status: 200 },
    );
    const store = new TileStore(urlOf, sizeOf, () => undefined, lib.deps);
    store.want([tile(0)]);
    await settle();
    // 404 for a tile the view was told exists: said, and the description is suspect.
    expect(store.trouble).toBe(true);
    expect(store.missing).toBe(true);
    expect(store.loading).toBe(false);
    expect(lib.asked).toHaveLength(1); // not tried again by itself
    store.want([tile(4)]);
    await settle();
    expect(store.missing).toBe(true); // 422: the same
    store.want([tile(1)]);
    await settle();
    expect(store.trouble).toBe(true); // 500: said, but the description is not in doubt
    expect(store.missing).toBe(false);
    expect(lib.asked.filter((u) => u === '/t/3/1/0')).toHaveLength(1);
    store.want([tile(2)]);
    await settle();
    expect(store.trouble).toBe(true); // no answer at all
    store.want([tile(3)]);
    await settle();
    expect(store.trouble).toBe(false);
  });

  it('never asks for a tile the pyramid does not have', async () => {
    const lib = library(() => ({ status: 200 }));
    const store = new TileStore(
      urlOf,
      () => null,
      () => undefined,
      lib.deps,
    );
    store.want([tile(0)]);
    await settle();
    expect(lib.asked).toEqual([]);
    expect(store.trouble).toBe(true);
  });

  it('spreads the waits of a busy library, each tile by its own amount', async () => {
    const lib = library((_url, nth) =>
      nth < 1 ? { status: 503, retryAfter: '4' } : { status: 200 },
    );
    const spread = [0, 0.5, 0.999];
    const store = new TileStore(urlOf, sizeOf, () => undefined, {
      ...lib.deps,
      jitter: () => spread.shift() ?? 0,
    });
    store.want(row(3));
    await settle();
    // Four seconds, stretched by up to half as much again: never sooner than the library asked.
    expect(lib.waits).toEqual([4000, 5000, 5998]);
    expect(store.counts.held).toBe(3);
  });

  it('starts from nothing when its pyramid is replaced', async () => {
    const lib = library((url) => (url.endsWith('/1') ? 'hang' : { status: 200 }));
    const store = new TileStore(urlOf, sizeOf, () => undefined, lib.deps);
    store.want([...row(2), ...row(2, 1)]);
    await settle();
    store.reset();
    expect(store.counts).toEqual({ held: 0, flying: 0 });
    expect(lib.made.every((p) => p.closed)).toBe(true);
    expect(lib.cancelled).toHaveLength(2);
    // And it goes on working.
    store.want(row(1));
    await settle();
    expect(store.counts.held).toBe(1);
  });

  it('keeps a tile only at exactly the pixels the pyramid gives it, and decodes no other', async () => {
    const lib = library(() => ({ status: 200 }));
    /** What each answer's header claims, and what it turns out to be when decoded. */
    const pictures: Record<string, { claims: [number, number] | null; is?: [number, number] }> = {
      '/t/3/0/0': { claims: [30_000, 30_000] }, // a picture far larger than any tile
      '/t/3/1/0': { claims: [256, 256] }, // smaller
      '/t/3/2/0': { claims: [512, 511] }, // one row short
      '/t/3/3/0': { claims: [392, 468] }, // right, for a tile of the last column and row
      '/t/3/4/0': { claims: [512, 512] }, // wrong, for that same tile
      '/t/3/5/0': { claims: null }, // no picture this view reads
      '/t/3/6/0': { claims: [392, 468], is: [4000, 4000] }, // a header that lies
    };
    const name = (bytes: Uint8Array) => new TextDecoder().decode(bytes);
    const decoded: string[] = [];
    const deps: TileDeps<Picture> = {
      ...lib.deps,
      measure: (bytes) => {
        const claims = pictures[name(bytes)]!.claims;
        return claims && { w: claims[0], h: claims[1] };
      },
      decode: async (blob) => {
        const which = await blob.text();
        decoded.push(which);
        const made = pictures[which]!;
        const picture = new Picture(which, ...(made.is ?? made.claims!));
        lib.made.push(picture);
        return picture;
      },
    };
    const narrow = (t: TileRef) => (t.x >= 3 ? { w: 392, h: 468 } : { w: 512, h: 512 });
    const store = new TileStore(urlOf, narrow, () => undefined, deps);
    store.want(row(7));
    await settle();
    // Only the two whose headers claimed the right size were decoded at all.
    expect(decoded.sort()).toEqual(['/t/3/3/0', '/t/3/6/0']);
    expect(store.counts.held).toBe(1);
    expect(store.get(tile(3))?.name).toBe('/t/3/3/0');
    // And the one whose header lied was closed, not left to the collector.
    expect(lib.made.filter((p) => p.closed).map((p) => p.name)).toEqual(['/t/3/6/0']);
    expect(store.trouble).toBe(true);
    expect(store.missing).toBe(false);
  });

  it('reads a real picture’s header: a tile of the mock library, and one of another size', async () => {
    const answers: Record<string, Buffer> = {
      '/t/3/0/0': flatPng(512, 512, [1, 2, 3]),
      '/t/3/1/0': flatPng(512, 300, [1, 2, 3]),
    };
    const decoded: number[] = [];
    const deps: TileDeps<Picture> = {
      fetch: async (url) =>
        new Response(new Uint8Array(answers[url]!), { headers: { 'Content-Type': 'image/png' } }),
      decode: async (blob) => {
        decoded.push(blob.size);
        expect(blob.type).toBe('image/png');
        return new Picture('real');
      },
      wait: timerWait,
      measure: pictureSize,
    };
    const store = new TileStore(urlOf, sizeOf, () => undefined, deps);
    store.want(row(2));
    await settle();
    expect(decoded).toEqual([answers['/t/3/0/0']!.length]);
    expect(store.counts.held).toBe(1);
    expect(store.trouble).toBe(true);
  });

  it('stops reading an answer larger than a tile can be, with or without its length', async () => {
    const decoded: string[] = [];
    let pulled = 0;
    let cancelled = 0;
    /** A body without end: a megabyte more every time it is asked. */
    const endless = () =>
      new ReadableStream<Uint8Array>({
        pull(controller) {
          pulled += 1;
          controller.enqueue(new Uint8Array(1024));
        },
        cancel() {
          cancelled += 1;
        },
      });
    const deps: TileDeps<Picture> = {
      fetch: async (url) =>
        url.endsWith('/0/0')
          ? // It says how large it is: refused on its word, its body unread.
            new Response('small', { headers: { 'Content-Length': '99999999' } })
          : new Response(endless()), // it does not say: dropped when it has run past the limit
      decode: async (blob) => {
        decoded.push(await blob.text());
        return new Picture('x');
      },
      wait: timerWait,
      measure: () => ({ w: 512, h: 512 }),
    };
    const store = new TileStore(urlOf, sizeOf, () => undefined, deps, {
      flights: 6,
      keep: 8,
      bytes: 10 * 1024,
    });
    store.want(row(2));
    await settle();
    expect(decoded).toEqual([]);
    expect(store.counts.held).toBe(0);
    expect(store.trouble).toBe(true);
    // Read to just past the limit and no further, and the stream was told to stop.
    expect(pulled).toBeGreaterThanOrEqual(11);
    expect(pulled).toBeLessThan(40);
    expect(cancelled).toBe(1);
    expect(await readCapped(new Response('12345'), 5)).toEqual(new TextEncoder().encode('12345'));
    expect(await readCapped(new Response('123456'), 5)).toBeNull();
  });

  it('fetches nothing for a tile whose address is refused', async () => {
    const lib = library(() => ({ status: 200 }));
    const store = new TileStore(
      () => null,
      sizeOf,
      () => undefined,
      lib.deps,
    );
    store.want(row(2));
    await settle();
    expect(lib.asked).toEqual([]);
    expect(store.trouble).toBe(true);
  });

  it('holds a bounded number of tiles and closes the ones it drops, least recently drawn first', async () => {
    const lib = library(() => ({ status: 200 }));
    const store = new TileStore(urlOf, sizeOf, () => undefined, lib.deps, {
      flights: 6,
      keep: 8,
      bytes: 1024,
    });
    store.want(row(8));
    await settle();
    expect(store.counts.held).toBe(8);
    // Drawn again: tile 0 becomes the most recently used.
    expect(store.get(tile(0))).toBeDefined();
    store.want(row(4, 1));
    await settle();
    expect(store.counts.held).toBe(8);
    const dropped = lib.made.filter((p) => p.closed).map((p) => p.name);
    expect(dropped).toEqual(['/t/3/1/0', '/t/3/2/0', '/t/3/3/0', '/t/3/4/0']);
    expect(store.get(tile(0))).toBeDefined();
    expect(store.get(tile(1))).toBeUndefined();
    // More wanted than can be held: the list is cut, not the store grown.
    store.want(row(30, 2));
    await settle();
    expect(store.counts.held).toBe(8);
    expect(lib.made.filter((p) => !p.closed)).toHaveLength(8);
  });

  it('ends cleanly: requests cancelled, every bitmap closed, nothing fetched afterwards', async () => {
    const lib = library((url) => (url.endsWith('/1') ? 'hang' : { status: 200 }));
    const changed = vi.fn();
    const store = new TileStore(urlOf, sizeOf, changed, lib.deps);
    store.want([...row(3), ...row(2, 1)]);
    await settle();
    expect(store.counts).toEqual({ held: 3, flying: 2 });
    const calls = changed.mock.calls.length;
    store.destroy();
    expect(lib.cancelled).toHaveLength(2);
    expect(lib.made.every((p) => p.closed)).toBe(true);
    expect(store.counts).toEqual({ held: 0, flying: 0 });
    store.want(row(5, 2));
    store.retry();
    await settle();
    expect(lib.asked).toHaveLength(5);
    expect(changed.mock.calls.length).toBe(calls);
  });

  it('closes a tile that arrives after its request was cancelled', async () => {
    let release: (p: Picture) => void = () => undefined;
    const late = new Picture('late');
    const lib = library(() => ({ status: 200 }));
    const deps: TileDeps<Picture> = {
      ...lib.deps,
      decode: () =>
        new Promise<Picture>((resolve) => {
          release = resolve;
        }),
    };
    const store = new TileStore(urlOf, sizeOf, () => undefined, deps);
    store.want([tile(0)]);
    await settle();
    store.want([]); // the tile left the view while it was being decoded
    release(late);
    await settle();
    expect(late.closed).toBe(true);
    expect(store.counts.held).toBe(0);
  });

  it('a wait ends at once when its request is cancelled', async () => {
    vi.useFakeTimers();
    const ac = new AbortController();
    const waited = timerWait(60_000, ac.signal).then(
      () => 'done',
      () => 'cancelled',
    );
    ac.abort();
    expect(await waited).toBe('cancelled');
    expect(vi.getTimerCount()).toBe(0);
    const whole = timerWait(500, new AbortController().signal).then(() => 'done');
    await vi.advanceTimersByTimeAsync(500);
    expect(await whole).toBe('done');
  });
});
