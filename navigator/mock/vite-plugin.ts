/**
 * Vite plugin that serves the mock API under /v1 in `vite` (dev) and
 * `vite preview`. Disable with WSP_MOCK=0 to proxy a real daemon instead
 * (see vite.config.ts).
 */
import type { IncomingMessage, ServerResponse } from 'node:http';
import type { Connect, Plugin } from 'vite';
import { API_HEADERS } from '../csp.ts';
import { fileBinary } from './files.ts';
import { handle } from './handler.ts';
import { mapBinary } from './maps.ts';

async function readBody(req: IncomingMessage): Promise<unknown> {
  const chunks: Buffer[] = [];
  for await (const c of req) chunks.push(c as Buffer);
  if (chunks.length === 0) return undefined;
  try {
    return JSON.parse(Buffer.concat(chunks).toString('utf8'));
  } catch {
    return undefined;
  }
}

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

export function mockMiddleware(latencyMs = 25): Connect.NextHandleFunction {
  return (req: IncomingMessage, res: ServerResponse, next: Connect.NextFunction) => {
    const url = new URL(req.url ?? '/', 'http://mock.invalid');
    if (!url.pathname.startsWith('/v1/')) {
      next();
      return;
    }
    // As the API does on every response (security.py): the policy, nosniff and the rest.
    for (const [name, value] of Object.entries(API_HEADERS)) res.setHeader(name, value);
    // GET only, as the API's two routes are.
    const file =
      req.method === 'GET' ? fileBinary(url.pathname, req.headers.range, url.search) : null;
    if (file) {
      // A stored PDF: bytes, with ranges where the API sends ranges (mock/files.ts).
      res.writeHead(file.status, file.headers);
      if (!file.pieces) {
        res.end(file.body);
        return;
      }
      // A large body goes out piece by piece, and stops when the reader hangs up.
      const pieces = file.pieces();
      const send = () => {
        for (;;) {
          if (res.destroyed) return;
          const next = pieces.next();
          if (next.done) {
            res.end();
            return;
          }
          if (!res.write(next.value)) {
            res.once('drain', send);
            return;
          }
        }
      };
      send();
      return;
    }
    const binary = req.method === 'GET' ? mapBinary(url.pathname) : null;
    if (binary) {
      // Tiles, glyphs and sprites are bytes, not JSON.
      const headers: Record<string, string> = { 'Cache-Control': 'no-store' };
      if ('bytes' in binary) {
        headers['Content-Type'] = binary.contentType;
        if (binary.encoding) headers['Content-Encoding'] = binary.encoding;
      }
      res.writeHead(binary.status, headers);
      res.end('bytes' in binary ? binary.bytes : undefined);
      return;
    }
    void (async () => {
      const body = req.method === 'POST' ? await readBody(req) : undefined;
      const result = handle(req.method ?? 'GET', url.pathname, url.searchParams, body);
      await sleep(latencyMs);
      if ('hold' in result) {
        // The change feed: nothing new happens in the mock, so keep the stream open quietly.
        res.writeHead(200, { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-store' });
        res.write(`retry: ${result.retryMs}\n\n`);
        const beat = setInterval(() => res.write(': keepalive\n\n'), 15_000);
        req.on('close', () => clearInterval(beat));
        return;
      }
      if (!('json' in result)) {
        res.writeHead(result.status, { 'Cache-Control': 'no-store' });
        res.end();
        return;
      }
      res.writeHead(result.status, {
        'Content-Type': 'application/json; charset=utf-8',
        'Cache-Control': 'no-store',
      });
      res.end(JSON.stringify(result.json));
    })().catch((err: unknown) => {
      res.writeHead(500, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ error: { code: 'mock_error', message: String(err) } }));
    });
  };
}

export function wspMockApi(): Plugin {
  return {
    name: 'wsp-mock-api',
    configureServer(server) {
      server.middlewares.use(mockMiddleware());
    },
    configurePreviewServer(server) {
      server.middlewares.use(mockMiddleware());
    },
  };
}
