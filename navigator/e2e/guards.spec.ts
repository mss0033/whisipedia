/**
 * The guards guard themselves: each test here breaks a rule on purpose and is
 * marked test.fail(), so the suite goes red if a guard ever stops catching it.
 */
import { API_HEADERS, HEADER_CSP, META_CSP } from '../csp.ts';
import { expect, test } from './fixtures.ts';

test('the offline guard fails a test that reaches off the computer', async ({ page, nav }) => {
  test.fail();
  await nav.open('wsp://about');
  // The CSP should already block this; the guard must notice either way.
  await page.evaluate(() => fetch('https://example.invalid/beacon').catch(() => undefined));
  await expect(nav.heading).toBeVisible();
});

test('the console guard fails a test with an uncaught exception', async ({ page, nav }) => {
  test.fail();
  await nav.open('wsp://about');
  await page.evaluate(() => {
    setTimeout(() => {
      throw new Error('deliberate e2e guard check');
    });
  });
  await page.waitForTimeout(100);
});

test.describe('the policy the mock runs under is the reader’s', () => {
  // Runs against the live library too: the only place the real header meets HEADER_CSP.
  test('the page arrives with the API header policy and carries the meta policy', async ({
    page,
  }) => {
    const response = await page.goto('/');
    const headers = response?.headers() ?? {};
    for (const [name, value] of Object.entries(API_HEADERS))
      expect(headers[name.toLowerCase()], name).toBe(value);
    expect(headers['content-security-policy']).toBe(HEADER_CSP);
    await expect(page.locator('meta[http-equiv="Content-Security-Policy"]')).toHaveAttribute(
      'content',
      META_CSP,
    );
  });

  test('the mock API answers with the same headers', async ({ request, target }) => {
    test.skip(target !== 'mock', 'the mock’s own middleware');
    const response = await request.get('/v1/sources');
    for (const [name, value] of Object.entries(API_HEADERS))
      expect(response.headers()[name.toLowerCase()], name).toBe(value);
  });

  // frame-ancestors lives only in the header (a meta cannot carry it): before the preview sent the
  // API's header, the app could be framed in every test.
  test.describe('refusals', () => {
    // Chromium reports each refusal on the console; that is these tests' subject, not a failure.
    // One pattern in a one-item list: Playwright reads a longer list of objects as [value, options].
    test.use({
      allowConsole: [
        /frame-ancestors|chrome-error:\/\/chromewebdata|worker from 'blob:|WebAssembly\.compile\(\)|string as JavaScript|CSP violation: (script-src|worker-src|frame-ancestors)|'script-src' was not explicitly set/,
      ],
    });

    test('the app cannot be framed, even by itself', async ({ page, nav }) => {
      await nav.open('wsp://about');
      const framed = await page.evaluate(
        () =>
          new Promise<string>((resolve) => {
            const frame = document.createElement('iframe');
            frame.src = '/';
            frame.addEventListener('load', () => {
              let app: Element | null = null;
              try {
                app = frame.contentDocument?.querySelector('#app') ?? null;
              } catch {
                /* a refused frame is an opaque error page */
              }
              frame.remove();
              resolve(app ? 'framed' : 'refused');
            });
            setTimeout(() => resolve('silent'), 4000);
            document.body.append(frame);
          }),
      );
      expect(framed).toBe('refused');
    });

    test('a blob: worker, a WebAssembly compile and an eval are refused', async ({ page, nav }) => {
      await nav.open('wsp://about');
      const got = await page.evaluate(async () => {
        const blobWorker = await new Promise<string>((resolve) => {
          try {
            const url = URL.createObjectURL(
              new Blob(['postMessage(1)'], { type: 'text/javascript' }),
            );
            const w = new Worker(url);
            w.onmessage = () => resolve('ran');
            w.onerror = () => resolve('refused');
            setTimeout(() => resolve('silent'), 2000);
          } catch {
            resolve('refused');
          }
        });
        // The smallest module: the magic number and version 1.
        const wasm = await WebAssembly.compile(new Uint8Array([0, 97, 115, 109, 1, 0, 0, 0])).then(
          () => 'compiled',
          () => 'refused',
        );
        let evaluated = 'refused';
        try {
          // biome-ignore lint/security/noGlobalEval: the test proves the policy refuses it
          if (globalThis.eval('1 + 1') === 2) evaluated = 'ran';
        } catch {
          /* refused */
        }
        return { blobWorker, wasm, evaluated };
      });
      expect(got).toEqual({ blobWorker: 'refused', wasm: 'refused', evaluated: 'refused' });
    });
  });
});
