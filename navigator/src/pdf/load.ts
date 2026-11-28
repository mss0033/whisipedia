/**
 * Before pdf.js sees a PDF: where its bytes come from, the worker that will parse them, and what
 * went wrong in the view's own words. No import of the library (open.ts hands these to it), so
 * tests/pdf-load.test.ts runs them without it.
 */
import { WHOLE_FILE_ASK, WHOLE_FILE_MAX } from './options.ts';

/** Why a PDF did not open, in the view's words (pdfview.ts turns each into a sentence). */
export type PdfFailure =
  | 'worker' // the parser's worker did not start, or died
  | 'missing' // 404
  | 'busy' // 503: the library is sending too many files
  | 'network' // any other failed request
  | 'damaged' // not a PDF, or one pdf.js cannot read
  | 'password' // locked, and no (right) password was given
  | 'large' // cannot be sent in pieces and is too big to read whole, or claims too many pages
  | 'stopped'; // the page went away

export class PdfError extends Error {
  readonly kind: PdfFailure;
  /** The file's size in bytes, when the server said. */
  readonly size: number | null;
  constructor(kind: PdfFailure, message: string, size: number | null = null) {
    super(message);
    this.name = 'PdfError';
    this.kind = kind;
    this.size = size;
  }
}

/** How long the worker has to say it is running. A cold 1.3 MB script from a busy NAS is slow. */
export const WORKER_START_MS = 30_000;

export interface RunningWorker {
  worker: Worker;
  /** Rejects with a PdfError('worker') if the worker dies later; never resolves. */
  died: Promise<never>;
}

/**
 * Start the parser as a real worker and wait until it says so. pdf.js, left to make its own worker,
 * answers a failed start by importing the worker script into the page and parsing there, silently:
 * the reader's tab would then parse a file from upstream on its main thread. Here a worker that
 * does not start is an error, and `GlobalWorkerOptions.workerSrc` is never set, so pdf.js has no
 * script to fall back to (its fallback throws instead).
 */
export function startWorker(
  url: string,
  life?: AbortSignal,
  timeoutMs = WORKER_START_MS,
): Promise<RunningWorker> {
  return new Promise((resolve, reject) => {
    if (life?.aborted) {
      reject(new PdfError('stopped', 'stopped'));
      return;
    }
    let worker: Worker;
    try {
      worker = new Worker(url, { type: 'module' });
    } catch (err) {
      reject(new PdfError('worker', `the PDF worker could not be created: ${String(err)}`));
      return;
    }
    let started = false;
    let dead: (err: PdfError) => void = () => undefined;
    const died = new Promise<never>((_, rej) => {
      dead = rej;
    });
    died.catch(() => undefined); // observed by the view; never an unhandled rejection
    const fail = (why: string) => {
      const err = new PdfError('worker', why);
      worker.terminate();
      if (started) dead(err);
      else reject(err);
    };
    const timer = setTimeout(() => broke('the PDF worker did not start in time'), timeoutMs);
    // The page went away while the script was still arriving: end it, open nothing.
    const stopped = () => {
      clearTimeout(timer);
      worker.terminate();
      reject(new PdfError('stopped', 'stopped'));
    };
    life?.addEventListener('abort', stopped, { once: true });
    const broke = (why: string) => {
      clearTimeout(timer);
      life?.removeEventListener('abort', stopped);
      fail(why);
    };
    worker.addEventListener('error', (ev) =>
      broke(`the PDF worker failed: ${ev.message || 'it could not be loaded'}`),
    );
    worker.addEventListener('messageerror', () =>
      broke('the PDF worker sent an unreadable message'),
    );
    // The worker script announces itself once it runs: { action: 'ready' } (pdf.worker.mjs).
    const hello = (ev: MessageEvent) => {
      if ((ev.data as { action?: unknown } | null)?.action !== 'ready') return;
      worker.removeEventListener('message', hello);
      clearTimeout(timer);
      life?.removeEventListener('abort', stopped);
      started = true;
      resolve({ worker, died });
    };
    worker.addEventListener('message', hello);
  });
}

export type Probe =
  /** The server sends byte ranges: pdf.js fetches what each page needs. */
  | { kind: 'range'; length: number }
  /** It sends the whole file only; `response` is that answer, its body not yet read. */
  | { kind: 'whole'; length: number | null; response: Response; stop: () => void };

function httpError(status: number): PdfError {
  if (status === 404 || status === 410)
    return new PdfError('missing', `the file is gone (${status})`);
  if (status === 503 || status === 429)
    return new PdfError('busy', `the library is busy (${status})`);
  return new PdfError('network', `the library answered ${status}`);
}

/**
 * Ask for the first byte to learn whether the server sends ranges. `/v1/files` does, and since
 * 2026-11 so does `/v1/assets` for a PDF inside an archive (206 with the total in Content-Range): a
 * PDF is then read in pieces from either. A server that answers 200 with the whole file (an older
 * API, something between that drops Range) is read from this same answer (asked twice, it would
 * send the file twice; only a file large enough that the reader is asked first is requested again
 * after the answer).
 */
export async function probe(
  url: string,
  life: AbortSignal,
  fetcher: typeof fetch = fetch,
): Promise<Probe> {
  if (life.aborted) throw new PdfError('stopped', 'stopped');
  const stopper = new AbortController();
  const onEnd = () => stopper.abort();
  life.addEventListener('abort', onEnd, { once: true });
  // Ends the request (or its unread body) and forgets the page's life.
  const stop = () => {
    life.removeEventListener('abort', onEnd);
    stopper.abort();
  };
  let response: Response;
  try {
    response = await fetcher(url, {
      headers: { Range: 'bytes=0-0' },
      signal: stopper.signal,
      credentials: 'same-origin',
      redirect: 'error', // a file never redirects; a redirect could leave our origin
    });
  } catch (err) {
    life.removeEventListener('abort', onEnd);
    if (life.aborted) throw new PdfError('stopped', 'stopped');
    throw new PdfError('network', `the file could not be requested: ${String(err)}`);
  }
  if (response.status === 206) {
    const total = /^bytes 0-0\/(\d+)$/.exec(response.headers.get('Content-Range') ?? '');
    const encoded = response.headers.get('Content-Encoding');
    stop();
    if (total && !encoded) return { kind: 'range', length: Number(total[1]) };
    throw new PdfError('network', 'the library sent a range it did not describe');
  }
  if (response.status !== 200) {
    stop();
    throw httpError(response.status);
  }
  // Content-Length counts encoded bytes; with an encoding the real size is not known in advance.
  const declared = Number(response.headers.get('Content-Length'));
  const length =
    response.headers.get('Content-Encoding') || !Number.isFinite(declared) || declared <= 0
      ? null
      : declared;
  return { kind: 'whole', length, response, stop };
}

/** May a whole file of this size be read without asking the reader? (Unknown sizes ask.) */
export function wholeFileVerdict(length: number | null): 'read' | 'ask' | 'refuse' {
  if (length === null) return 'ask';
  if (length > WHOLE_FILE_MAX) return 'refuse';
  return length > WHOLE_FILE_ASK ? 'ask' : 'read';
}

/**
 * Read a whole answer into memory, never past `limit` bytes whatever the header said. With the
 * size known (`expected`) the bytes go straight into one buffer; otherwise they are gathered and
 * joined, which holds the file twice for a moment.
 */
export async function readWhole(
  response: Response,
  limit: number,
  onProgress: (loaded: number) => void,
  life: AbortSignal,
  expected: number | null = null,
): Promise<Uint8Array> {
  const reader = response.body?.getReader();
  if (!reader) throw new PdfError('network', 'the library sent an empty answer');
  let whole: Uint8Array | null = null;
  const chunks: Uint8Array[] = [];
  let loaded = 0;
  try {
    // Inside the try: memory that cannot be had ends the request too, not just the read.
    if (expected !== null && expected <= limit) whole = new Uint8Array(expected);
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      const at = loaded;
      loaded += value.byteLength;
      if (loaded > limit)
        throw new PdfError('large', 'the file is larger than the view reads', loaded);
      if (whole && loaded > whole.length)
        throw new PdfError('network', 'the library sent more than it said it would');
      if (whole) whole.set(value, at);
      else chunks.push(value);
      onProgress(loaded);
    }
  } catch (err) {
    void reader.cancel().catch(() => undefined);
    if (err instanceof PdfError) throw err;
    if (life.aborted) throw new PdfError('stopped', 'stopped');
    if (err instanceof RangeError)
      throw new PdfError('large', 'there is not enough memory to hold the file', expected);
    throw new PdfError('network', `the file stopped arriving: ${String(err)}`);
  }
  if (whole) {
    if (loaded !== whole.length) throw new PdfError('network', 'the file arrived cut short');
    return whole;
  }
  const out = new Uint8Array(loaded);
  let at = 0;
  for (const c of chunks) {
    out.set(c, at);
    at += c.byteLength;
  }
  return out;
}

/** What pdf.js said, as one of ours. */
export function classify(err: unknown): PdfError {
  if (err instanceof PdfError) return err;
  const name = (err as { name?: unknown } | null)?.name;
  const message = String((err as { message?: unknown } | null)?.message ?? err);
  if (name === 'PasswordException') return new PdfError('password', message);
  if (name === 'InvalidPDFException' || name === 'FormatError' || name === 'XRefParseException')
    return new PdfError('damaged', message);
  if (name === 'ResponseException') {
    const status = Number((err as { status?: unknown }).status);
    return status ? httpError(status) : new PdfError('network', message);
  }
  if (name === 'AbortException') return new PdfError('stopped', message);
  // "Worker was destroyed", "Setting up fake worker failed", 'No "GlobalWorkerOptions.workerSrc"'.
  if (/worker/i.test(message)) return new PdfError('worker', message);
  return new PdfError('damaged', message);
}

/** Ranges asked of the library at once: half of its 8 transfer slots, the rest stay for others. */
export const RANGE_PARALLEL = 4;
/** Waits before asking again for a range the library was too busy to send. */
export const RANGE_RETRY_MS = [400, 1500];

/**
 * Bytes [begin, end) of a file of `total` bytes. The answer must be exactly that range (206, the
 * Content-Range to the byte, the body's length): a server that answers 200 with the whole file, or
 * a different range, is refused, so no path reads more than was asked for.
 */
export async function fetchRange(
  url: string,
  begin: number,
  end: number,
  total: number,
  signal: AbortSignal,
  fetcher: typeof fetch = fetch,
): Promise<Uint8Array> {
  let response: Response;
  try {
    response = await fetcher(url, {
      headers: { Range: `bytes=${begin}-${end - 1}` },
      signal,
      credentials: 'same-origin',
      redirect: 'error',
    });
  } catch (err) {
    if (signal.aborted) throw new PdfError('stopped', 'stopped');
    throw new PdfError('network', `a part of the file could not be requested: ${String(err)}`);
  }
  if (response.status !== 206) {
    void response.body?.cancel().catch(() => undefined);
    throw response.status === 200
      ? new PdfError('network', 'the library sent the whole file where a part was asked for')
      : httpError(response.status);
  }
  const want = `bytes ${begin}-${end - 1}/${total}`;
  if (response.headers.get('Content-Range') !== want || response.headers.get('Content-Encoding')) {
    void response.body?.cancel().catch(() => undefined);
    throw new PdfError('network', 'the library sent a different part than was asked for');
  }
  try {
    return await readWhole(response, end - begin, () => undefined, signal, end - begin);
  } catch (err) {
    // More bytes than the range holds is a wrong answer, not a large file.
    if (err instanceof PdfError && err.kind === 'large')
      throw new PdfError('network', 'the library sent more than the part asked for');
    throw err;
  }
}

export interface RangeFeed {
  /** Ask for bytes [begin, end); they arrive through `deliver`. */
  request(begin: number, end: number): void;
  /** Drop what is queued and end what is on its way. */
  stop(): void;
}

/**
 * The ranges pdf.js asks for, fetched by us: a few at a time, each checked, a busy library asked
 * again after a pause. pdf.js left to fetch by URL starts with a request for the whole file and
 * decides from its headers whether to go on in ranges; if it decides not to, it reads the whole
 * file with no limit. Here nothing but the ranges asked for is ever read.
 */
export function rangeFeed(
  url: string,
  total: number,
  deliver: (begin: number, chunk: Uint8Array) => void,
  onError: (err: PdfError) => void,
  fetcher: typeof fetch = fetch,
  retryMs: readonly number[] = RANGE_RETRY_MS,
): RangeFeed {
  const ending = new AbortController();
  const queue: Array<[number, number]> = [];
  let running = 0;
  const one = async (begin: number, end: number): Promise<void> => {
    for (let attempt = 0; ; attempt += 1) {
      try {
        const chunk = await fetchRange(url, begin, end, total, ending.signal, fetcher);
        if (!ending.signal.aborted) deliver(begin, chunk);
        return;
      } catch (err) {
        const e = err instanceof PdfError ? err : new PdfError('network', String(err));
        const wait = retryMs[attempt];
        if (e.kind !== 'busy' || wait === undefined || ending.signal.aborted) throw e;
        await new Promise((resolve) => setTimeout(resolve, wait));
      }
    }
  };
  const pump = () => {
    while (running < RANGE_PARALLEL && queue.length && !ending.signal.aborted) {
      const [begin, end] = queue.shift()!;
      running += 1;
      one(begin, end)
        .catch((err: PdfError) => {
          if (ending.signal.aborted || err.kind === 'stopped') return;
          ending.abort();
          queue.length = 0;
          onError(err);
        })
        .finally(() => {
          running -= 1;
          pump();
        });
    }
  };
  return {
    request(begin, end) {
      if (ending.signal.aborted) return;
      if (!(begin >= 0 && end > begin && end <= total)) {
        ending.abort();
        onError(new PdfError('damaged', `the reader asked for bytes ${begin}-${end} of ${total}`));
        return;
      }
      queue.push([begin, end]);
      pump();
    },
    stop() {
      queue.length = 0;
      ending.abort();
    },
  };
}

/** How long a document's own goodbye to its worker may take before the worker is ended anyway. */
export const CLOSE_WAIT_MS = 1500;

/** The parts of pdf.js that opening a document uses (open.ts hands in the real ones). */
export interface PdfLib<Doc> {
  getDocument(options: object): {
    promise: Promise<Doc>;
    onPassword: unknown;
    destroy(): Promise<void>;
  };
  PDFWorker: new (params: { port: Worker }) => { destroy(): void };
  PDFDataRangeTransport: new (
    length: number,
    initialData: null,
  ) => {
    onDataRange(begin: number, chunk: Uint8Array): void;
    requestDataRange(begin: number, end: number): void;
    abort(): void;
  };
  /** `PasswordResponses.INCORRECT_PASSWORD`. */
  incorrectPassword: number;
  workerUrl: string;
  /** Builds the exact `getDocument` options (options.ts). */
  options(source: { range: object } | { data: Uint8Array }, worker: object): object;
}

export interface Opened<Doc> {
  doc: Doc;
  /** Rejects if, after the document opened, its worker dies or a part of the file cannot be read. */
  failed: Promise<never>;
  /** Ends the document, its requests and its worker. Safe to call twice; never hangs. */
  close(): Promise<void>;
}

export interface OpenOptions {
  /** The page's life: when it ends, everything is torn down. */
  life: AbortSignal;
  /** Asked when the file is locked; `again` when the last answer was wrong. Null gives up. */
  password?: (again: boolean) => Promise<string | null>;
  fetcher?: typeof fetch;
}

/** Where the bytes come from: ranges of a URL of known length, or the whole file in memory. */
export type PdfSource = { url: string; length: number } | { data: Uint8Array };

/** Open a document in a worker of its own, from ranges we fetch or from bytes in memory. */
export async function openWith<Doc>(
  lib: PdfLib<Doc>,
  source: PdfSource,
  opts: OpenOptions,
): Promise<Opened<Doc>> {
  const { life } = opts;
  const running = await startWorker(lib.workerUrl, life);
  if (life.aborted) {
    running.worker.terminate();
    throw new PdfError('stopped', 'stopped');
  }
  let workerDead = false;
  let fault: (err: PdfError) => void = () => undefined;
  const failed = new Promise<never>((_, reject) => {
    fault = reject;
  });
  failed.catch(() => undefined);
  running.died.catch((err: PdfError) => {
    workerDead = true;
    fault(err);
  });
  let pdfWorker: { destroy(): void };
  try {
    pdfWorker = new lib.PDFWorker({ port: running.worker });
  } catch (err) {
    running.worker.terminate(); // never a worker left running with nothing holding it
    throw classify(err);
  }
  let task: ReturnType<PdfLib<Doc>['getDocument']> | null = null;
  let feed: RangeFeed | null = null;
  let closed: Promise<void> | null = null;
  const close = (): Promise<void> => {
    closed ??= (async () => {
      life.removeEventListener('abort', onAbort);
      feed?.stop();
      // pdf.js says goodbye to its worker and waits for the answer. A worker that is dead, or busy
      // for good with a hostile file, never answers: wait a moment at most, then end it regardless.
      const goodbye = task ? task.destroy().catch(() => undefined) : Promise.resolve();
      if (!workerDead)
        await Promise.race([goodbye, new Promise((resolve) => setTimeout(resolve, CLOSE_WAIT_MS))]);
      try {
        pdfWorker.destroy();
      } catch {
        /* already gone */
      }
      running.worker.terminate();
    })();
    return closed;
  };
  const onAbort = () => void close();
  life.addEventListener('abort', onAbort, { once: true });
  try {
    let from: { range: object } | { data: Uint8Array };
    if ('url' in source) {
      const reader = rangeFeed(
        source.url,
        source.length,
        (begin, chunk) => transport.onDataRange(begin, chunk),
        fault,
        opts.fetcher,
      );
      feed = reader;
      class Feed extends lib.PDFDataRangeTransport {
        override requestDataRange(begin: number, end: number): void {
          reader.request(begin, end);
        }
        override abort(): void {
          reader.stop();
        }
      }
      const transport = new Feed(source.length, null);
      from = { range: transport };
    } else from = source;
    task = lib.getDocument(lib.options(from, pdfWorker));
    task.onPassword = (answer: (password: string | Error) => void, reason: number) => {
      const give = opts.password?.(reason === lib.incorrectPassword) ?? Promise.resolve(null);
      void give.then(
        (word) => answer(word ?? new PdfError('password', 'no password was given')),
        () => answer(new PdfError('password', 'no password was given')),
      );
    };
    const doc = await Promise.race([task.promise, failed]);
    if (life.aborted) throw new PdfError('stopped', 'stopped');
    return { doc, failed, close };
  } catch (err) {
    await close();
    throw life.aborted ? new PdfError('stopped', 'stopped') : classify(err);
  }
}
