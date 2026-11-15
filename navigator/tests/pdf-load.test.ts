import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  CLOSE_WAIT_MS,
  classify,
  fetchRange,
  openWith,
  PdfError,
  type PdfLib,
  probe,
  RANGE_PARALLEL,
  rangeFeed,
  readWhole,
  startWorker,
  wholeFileVerdict,
} from '../src/pdf/load.ts';
import { WHOLE_FILE_ASK, WHOLE_FILE_MAX } from '../src/pdf/options.ts';

class FakeWorker extends EventTarget {
  static last: FakeWorker | null = null;
  static throwOnCreate = false;
  terminated = false;
  url: string;
  options: unknown;
  constructor(url: string, options: unknown) {
    super();
    if (FakeWorker.throwOnCreate) throw new Error('SecurityError');
    this.url = url;
    this.options = options;
    FakeWorker.last = this;
  }
  terminate(): void {
    this.terminated = true;
  }
  say(data: unknown): void {
    this.dispatchEvent(new MessageEvent('message', { data }));
  }
  fail(): void {
    this.dispatchEvent(new Event('error'));
  }
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
  FakeWorker.throwOnCreate = false;
});

const kindOf = (p: Promise<unknown>) =>
  p.then(
    () => 'resolved',
    (e: unknown) => (e instanceof PdfError ? e.kind : `other: ${String(e)}`),
  );

describe('the PDF parser runs in a real worker or not at all', () => {
  it('is a module worker, ready only once the script itself says so', async () => {
    vi.stubGlobal('Worker', FakeWorker);
    const starting = startWorker('/assets/pdf.worker.min-x.js');
    const w = FakeWorker.last!;
    expect(w.url).toBe('/assets/pdf.worker.min-x.js');
    expect(w.options).toEqual({ type: 'module' });
    let done = false;
    void starting.then(() => {
      done = true;
    });
    w.say({ action: 'something else' });
    await Promise.resolve();
    expect(done).toBe(false);
    w.say({ sourceName: 'worker', targetName: 'main', action: 'ready', data: new Uint8Array() });
    const running = await starting;
    expect(running.worker).toBe(w);
    expect(w.terminated).toBe(false);
  });

  it('a worker script that does not load is an error, and the worker is ended', async () => {
    vi.stubGlobal('Worker', FakeWorker);
    const starting = startWorker('/assets/gone.js');
    FakeWorker.last!.fail();
    expect(await kindOf(starting)).toBe('worker');
    expect(FakeWorker.last!.terminated).toBe(true);
  });

  it('a worker the browser refuses to create is an error', async () => {
    vi.stubGlobal('Worker', FakeWorker);
    FakeWorker.throwOnCreate = true;
    expect(await kindOf(startWorker('blob:refused'))).toBe('worker');
  });

  it('a worker that never answers is an error after the wait', async () => {
    vi.useFakeTimers();
    vi.stubGlobal('Worker', FakeWorker);
    const outcome = kindOf(startWorker('/assets/slow.js', undefined, 1000));
    await vi.advanceTimersByTimeAsync(1001);
    expect(await outcome).toBe('worker');
    expect(FakeWorker.last!.terminated).toBe(true);
  });

  it('a page that goes away while the worker starts ends it and opens nothing', async () => {
    vi.stubGlobal('Worker', FakeWorker);
    const gone = new AbortController();
    const outcome = kindOf(startWorker('/assets/w.js', gone.signal));
    gone.abort();
    expect(await outcome).toBe('stopped');
    expect(FakeWorker.last!.terminated).toBe(true);
    // And one already gone makes no worker at all.
    FakeWorker.last = null;
    expect(await kindOf(startWorker('/assets/w.js', gone.signal))).toBe('stopped');
    expect(FakeWorker.last).toBeNull();
  });

  it('a worker that dies after starting rejects `died`', async () => {
    vi.stubGlobal('Worker', FakeWorker);
    const starting = startWorker('/assets/w.js');
    FakeWorker.last!.say({ action: 'ready' });
    const running = await starting;
    FakeWorker.last!.fail();
    expect(await kindOf(running.died)).toBe('worker');
  });
});

const life = () => new AbortController().signal;
const answer = (status: number, headers: Record<string, string>, body: string | null = 'x') =>
  vi.fn(async () => new Response(status === 204 ? null : body, { status, headers }));

describe('where the bytes come from', () => {
  it('asks for one byte, same origin, and refuses redirects', async () => {
    const fetcher = answer(206, { 'Content-Range': 'bytes 0-0/9000000' });
    const found = await probe('/v1/files/x', life(), fetcher as unknown as typeof fetch);
    expect(found).toEqual({ kind: 'range', length: 9_000_000 });
    const init = (fetcher.mock.calls[0] as unknown as [string, RequestInit])[1];
    expect(init.headers).toEqual({ Range: 'bytes=0-0' });
    expect(init.credentials).toBe('same-origin');
    expect(init.redirect).toBe('error');
  });

  it('a 200 is a whole file with its declared size', async () => {
    const fetcher = answer(200, { 'Content-Length': '4411' });
    const found = await probe('/v1/assets/s/1/a.pdf', life(), fetcher as unknown as typeof fetch);
    expect(found.kind).toBe('whole');
    if (found.kind === 'whole') expect(found.length).toBe(4411);
  });

  it('an encoded or unsized answer has no known size', async () => {
    for (const headers of [{ 'Content-Length': '10', 'Content-Encoding': 'gzip' }, {}] as Array<
      Record<string, string>
    >) {
      const found = await probe('/u', life(), answer(200, headers) as unknown as typeof fetch);
      expect(found.kind === 'whole' && found.length).toBeNull();
    }
  });

  it('names what went wrong', async () => {
    const f = (s: number) => answer(s, {}) as unknown as typeof fetch;
    expect(await kindOf(probe('/u', life(), f(404)))).toBe('missing');
    expect(await kindOf(probe('/u', life(), f(503)))).toBe('busy');
    expect(await kindOf(probe('/u', life(), f(500)))).toBe('network');
    expect(await kindOf(probe('/u', life(), answer(206, {}) as unknown as typeof fetch))).toBe(
      'network',
    );
    const down = vi.fn(async () => {
      throw new TypeError('Failed to fetch');
    }) as unknown as typeof fetch;
    expect(await kindOf(probe('/u', life(), down))).toBe('network');
    const gone = new AbortController();
    gone.abort();
    expect(await kindOf(probe('/u', gone.signal, down))).toBe('stopped');
  });

  it('the size guard: read, ask, refuse', () => {
    expect(wholeFileVerdict(1)).toBe('read');
    expect(wholeFileVerdict(WHOLE_FILE_ASK)).toBe('read');
    expect(wholeFileVerdict(WHOLE_FILE_ASK + 1)).toBe('ask');
    expect(wholeFileVerdict(WHOLE_FILE_MAX)).toBe('ask');
    expect(wholeFileVerdict(WHOLE_FILE_MAX + 1)).toBe('refuse');
    expect(wholeFileVerdict(null)).toBe('ask');
  });

  it('reads a whole answer, reporting progress', async () => {
    const seen: number[] = [];
    const bytes = await readWhole(new Response('hello world'), 100, (n) => seen.push(n), life());
    expect(new TextDecoder().decode(bytes)).toBe('hello world');
    expect(seen.at(-1)).toBe(11);
  });

  it('with the size known, the bytes land in place in one buffer, chunk by chunk', async () => {
    const parts = [new Uint8Array([1, 2, 3]), new Uint8Array([4, 5]), new Uint8Array([6])];
    const body = () =>
      new ReadableStream<Uint8Array>({
        pull(c) {
          const next = parts.shift();
          if (next) c.enqueue(next);
          else c.close();
        },
      });
    const bytes = await readWhole(new Response(body()), 100, () => undefined, life(), 6);
    expect([...bytes]).toEqual([1, 2, 3, 4, 5, 6]);
    // A body shorter or longer than the size given is a wrong answer.
    const short = readWhole(new Response('abc'), 100, () => undefined, life(), 6);
    expect(await kindOf(short)).toBe('network');
    const long = readWhole(new Response('abcdefgh'), 100, () => undefined, life(), 6);
    expect(await kindOf(long)).toBe('network');
  });

  it('stops at the limit whatever the header promised', async () => {
    const body = new ReadableStream<Uint8Array>({
      pull(c) {
        c.enqueue(new Uint8Array(64));
      },
    });
    const outcome = readWhole(new Response(body), 200, () => undefined, life());
    expect(await kindOf(outcome)).toBe('large');
  });
});

describe('what pdf.js said, in the view’s words', () => {
  const named = (name: string, extra: object = {}) =>
    Object.assign(new Error('m'), { name }, extra);
  it('sorts pdf.js’s exceptions', () => {
    expect(classify(named('PasswordException')).kind).toBe('password');
    expect(classify(named('InvalidPDFException')).kind).toBe('damaged');
    expect(classify(named('ResponseException', { status: 404 })).kind).toBe('missing');
    expect(classify(named('ResponseException', { status: 503 })).kind).toBe('busy');
    expect(classify(named('ResponseException', { status: 0 })).kind).toBe('network');
    expect(classify(new Error('Worker was destroyed')).kind).toBe('worker');
    // pdf.js's own fallback to the main thread has no script to load: it surfaces as this.
    expect(classify(new Error('No "GlobalWorkerOptions.workerSrc" specified.')).kind).toBe(
      'worker',
    );
    expect(classify(new Error('Setting up fake worker failed: "x".')).kind).toBe('worker');
    expect(classify(new PdfError('busy', 'b')).kind).toBe('busy');
    expect(classify('odd').kind).toBe('damaged');
  });
});

/** A 206 whose every byte is its own offset in the file (mod 251), so a misplaced byte shows. */
const part = (begin: number, end: number, total: number, bytes = end - begin) =>
  new Response(
    Uint8Array.from({ length: bytes }, (_, i) => (begin + i) % 251),
    {
      status: 206,
      headers: { 'Content-Range': `bytes ${begin}-${end - 1}/${total}` },
    },
  );

describe('a part of a file is exactly the part asked for', () => {
  it('asks for the bytes, same origin, no redirects', async () => {
    const fetcher = vi.fn(async () => part(100, 200, 1000));
    const bytes = await fetchRange('/v1/files/x', 100, 200, 1000, life(), fetcher as never);
    expect(bytes.length).toBe(100);
    expect([bytes[0], bytes[1], bytes[99]]).toEqual([100, 101, 199]);
    const init = (fetcher.mock.calls[0] as unknown as [string, RequestInit])[1];
    expect(init.headers).toEqual({ Range: 'bytes=100-199' });
    expect(init.redirect).toBe('error');
    expect(init.credentials).toBe('same-origin');
  });

  it('refuses the whole file, another range, another total, a short or long body', async () => {
    const got = (r: Response) =>
      kindOf(fetchRange('/u', 100, 200, 1000, life(), (async () => r) as never));
    expect(await got(new Response(new Uint8Array(1000), { status: 200 }))).toBe('network');
    expect(await got(part(0, 100, 1000))).toBe('network');
    expect(await got(part(100, 200, 5000))).toBe('network');
    expect(await got(part(100, 200, 1000, 50))).toBe('network');
    expect(await got(part(100, 200, 1000, 500))).toBe('network');
    expect(await got(new Response('busy', { status: 503 }))).toBe('busy');
    expect(await got(new Response('gone', { status: 404 }))).toBe('missing');
  });
});

describe('the ranges pdf.js asks for are fetched by us', () => {
  it('a few at a time, delivered where they belong', async () => {
    let open = 0;
    let most = 0;
    const fetcher = vi.fn(async (_url: string, init: RequestInit) => {
      open += 1;
      most = Math.max(most, open);
      await new Promise((r) => setTimeout(r, 5));
      open -= 1;
      const m = /bytes=(\d+)-(\d+)/.exec((init.headers as Record<string, string>).Range!)!;
      return part(Number(m[1]), Number(m[2]) + 1, 10_000);
    });
    const got: number[] = [];
    const errors: PdfError[] = [];
    const feed = rangeFeed(
      '/u',
      10_000,
      (begin, chunk) => got.push(begin, chunk.length),
      (e) => errors.push(e),
      fetcher as never,
    );
    for (let i = 0; i < 10; i += 1) feed.request(i * 1000, (i + 1) * 1000);
    await vi.waitFor(() => expect(got).toHaveLength(20));
    expect(most).toBe(RANGE_PARALLEL);
    expect(errors).toEqual([]);
    expect(got.filter((_, i) => i % 2 === 1).every((n) => n === 1000)).toBe(true);
  });

  it('asks a busy library again, then gives up with the reason', async () => {
    let calls = 0;
    const flaky = vi.fn(async () => {
      calls += 1;
      return calls < 3 ? new Response('busy', { status: 503 }) : part(0, 10, 100);
    });
    const got: number[] = [];
    rangeFeed(
      '/u',
      100,
      (b) => got.push(b),
      () => undefined,
      flaky as never,
      [1, 1],
    ).request(0, 10);
    await vi.waitFor(() => expect(got).toEqual([0]));
    expect(calls).toBe(3);

    const errors: PdfError[] = [];
    const always = vi.fn(async () => new Response('busy', { status: 503 }));
    const feed = rangeFeed(
      '/u',
      100,
      () => undefined,
      (e) => errors.push(e),
      always as never,
      [1, 1],
    );
    feed.request(0, 10);
    await vi.waitFor(() => expect(errors).toHaveLength(1));
    expect(errors[0]!.kind).toBe('busy');
    expect(always).toHaveBeenCalledTimes(3);
    feed.request(10, 20); // after a failure nothing more is asked
    await new Promise((r) => setTimeout(r, 10));
    expect(always).toHaveBeenCalledTimes(3);
  });

  it('refuses a range outside the file, and stops when told', async () => {
    const fetcher = vi.fn(async () => part(0, 10, 100));
    const errors: PdfError[] = [];
    rangeFeed(
      '/u',
      100,
      () => undefined,
      (e) => errors.push(e),
      fetcher as never,
    ).request(90, 200);
    expect(errors[0]?.kind).toBe('damaged');
    expect(fetcher).not.toHaveBeenCalled();
    const feed = rangeFeed(
      '/u',
      100,
      () => undefined,
      () => undefined,
      fetcher as never,
    );
    feed.stop();
    feed.request(0, 10);
    expect(fetcher).not.toHaveBeenCalled();
  });
});

/** A stand-in for pdf.js: records what it is given; its document opens when the test says. */
function fakeLib() {
  const seen = {
    options: null as Record<string, unknown> | null,
    destroyed: 0,
    workerDestroyed: 0,
    transport: null as { requestDataRange(b: number, e: number): void; got: number[] } | null,
    passwordCalls: [] as Array<string | Error>,
  };
  let settle!: { resolve: (doc: string) => void; reject: (err: unknown) => void };
  const task = {
    promise: new Promise<string>((resolve, reject) => {
      settle = { resolve, reject };
    }),
    onPassword: null as unknown,
    destroy: vi.fn(() => new Promise<void>(() => undefined)), // a worker that never answers
  };
  task.promise.catch(() => undefined);
  const lib: PdfLib<string> = {
    getDocument: (options) => {
      seen.options = options as Record<string, unknown>;
      return task;
    },
    PDFWorker: class {
      port: Worker;
      constructor(params: { port: Worker }) {
        this.port = params.port;
      }
      destroy() {
        seen.workerDestroyed += 1;
      }
    },
    PDFDataRangeTransport: class {
      length: number;
      got: number[] = [];
      constructor(length: number, _initial: null) {
        this.length = length;
        seen.transport = this as never;
      }
      onDataRange(begin: number, chunk: Uint8Array) {
        this.got.push(begin, chunk.length);
      }
      requestDataRange(_b: number, _e: number): void {
        throw new Error('abstract');
      }
      abort() {}
    },
    incorrectPassword: 2,
    workerUrl: '/assets/pdf.worker.min-x.js',
    options: (source, worker) => ({ ...source, worker }),
  };
  return { lib, seen, task, settle };
}

async function started<T>(opening: Promise<T>): Promise<FakeWorker> {
  await vi.waitFor(() => expect(FakeWorker.last).not.toBeNull());
  const w = FakeWorker.last!;
  w.say({ action: 'ready' });
  await Promise.resolve();
  void opening;
  return w;
}

describe('opening a document', () => {
  it('hands pdf.js our worker and our bytes, never a URL', async () => {
    vi.stubGlobal('Worker', FakeWorker);
    FakeWorker.last = null;
    const { lib, seen, settle } = fakeLib();
    const fetcher = vi.fn(async () => part(0, 10, 100));
    const opening = openWith(
      lib,
      { url: '/v1/files/x', length: 100 },
      { life: life(), fetcher: fetcher as never },
    );
    const w = await started(opening);
    await vi.waitFor(() => expect(seen.options).not.toBeNull());
    expect('url' in seen.options!).toBe(false);
    expect(seen.options!.range).toBe(seen.transport);
    expect((seen.options!.worker as { port: unknown }).port).toBe(w);
    // A range pdf.js asks of the transport is fetched by us and handed back.
    seen.transport!.requestDataRange(0, 10);
    await vi.waitFor(() => expect(seen.transport!.got).toEqual([0, 10]));
    settle.resolve('the document');
    expect((await opening).doc).toBe('the document');
  });

  it('close never waits on a worker that does not answer, and always ends it', async () => {
    vi.useFakeTimers();
    vi.stubGlobal('Worker', FakeWorker);
    FakeWorker.last = null;
    const { lib, seen, task, settle } = fakeLib();
    const opening = openWith(lib, { data: new Uint8Array(3) }, { life: life() });
    const w = await started(opening);
    await vi.advanceTimersByTimeAsync(1);
    settle.resolve('doc');
    const opened = await opening;
    let closed = false;
    void opened.close().then(() => {
      closed = true;
    });
    await vi.advanceTimersByTimeAsync(CLOSE_WAIT_MS - 10);
    expect(closed).toBe(false);
    expect(w.terminated).toBe(false);
    await vi.advanceTimersByTimeAsync(20);
    expect(closed).toBe(true);
    expect(task.destroy).toHaveBeenCalledTimes(1);
    expect(seen.workerDestroyed).toBe(1);
    expect(w.terminated).toBe(true);
    await opened.close(); // twice is once
    expect(task.destroy).toHaveBeenCalledTimes(1);
  });

  it('a worker that dies while the file loads is an error at once, not a hang', async () => {
    vi.stubGlobal('Worker', FakeWorker);
    FakeWorker.last = null;
    const { lib, seen } = fakeLib();
    const opening = openWith(lib, { data: new Uint8Array(3) }, { life: life() });
    const outcome = kindOf(opening);
    const w = await started(opening);
    await vi.waitFor(() => expect(seen.options).not.toBeNull());
    w.fail();
    expect(await outcome).toBe('worker');
    expect(w.terminated).toBe(true);
    expect(seen.workerDestroyed).toBe(1);
  });

  it('the page going away ends the worker even while a file is being parsed', async () => {
    vi.useFakeTimers();
    vi.stubGlobal('Worker', FakeWorker);
    FakeWorker.last = null;
    const { lib, seen } = fakeLib();
    const gone = new AbortController();
    const opening = openWith(lib, { data: new Uint8Array(3) }, { life: gone.signal });
    const outcome = kindOf(opening);
    const w = await started(opening);
    await vi.advanceTimersByTimeAsync(1);
    expect(seen.options).not.toBeNull();
    gone.abort();
    await vi.advanceTimersByTimeAsync(CLOSE_WAIT_MS + 10);
    expect(w.terminated).toBe(true);
    // The document that never opened is reported as stopped once pdf.js lets go.
    void outcome;
  });

  it('a part that cannot be read after opening rejects `failed` with the reason', async () => {
    vi.stubGlobal('Worker', FakeWorker);
    FakeWorker.last = null;
    const { lib, seen, settle } = fakeLib();
    const fetcher = vi.fn(async () => new Response('gone', { status: 404 }));
    const opening = openWith(
      lib,
      { url: '/u', length: 100 },
      { life: life(), fetcher: fetcher as never },
    );
    await started(opening);
    await vi.waitFor(() => expect(seen.options).not.toBeNull());
    settle.resolve('doc');
    const opened = await opening;
    seen.transport!.requestDataRange(0, 10);
    expect(await kindOf(opened.failed)).toBe('missing');
  });

  it('asks for a password through the view, says when the last one was wrong, and can give up', async () => {
    vi.stubGlobal('Worker', FakeWorker);
    FakeWorker.last = null;
    const { lib, seen, task } = fakeLib();
    const asked: boolean[] = [];
    const words: Array<string | null> = ['first', null];
    const opening = openWith(
      lib,
      { data: new Uint8Array(3) },
      {
        life: life(),
        password: async (again) => {
          asked.push(again);
          return words.shift() ?? null;
        },
      },
    );
    await started(opening);
    await vi.waitFor(() => expect(seen.options).not.toBeNull());
    const answers: Array<string | Error> = [];
    const ask = task.onPassword as (a: (w: string | Error) => void, reason: number) => void;
    ask((w) => answers.push(w), 1);
    ask((w) => answers.push(w), 2);
    await vi.waitFor(() => expect(answers).toHaveLength(2));
    expect(asked).toEqual([false, true]);
    expect(answers[0]).toBe('first');
    expect(answers[1]).toBeInstanceOf(PdfError);
    expect((answers[1] as PdfError).kind).toBe('password');
  });
});
