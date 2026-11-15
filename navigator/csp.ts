/**
 * The two Content Security Policies a reader's browser enforces together (PLAN §10.1, §10.5), in one
 * place so the build, the preview server, the smoke test and the tests cannot drift apart.
 *
 * - HEADER_CSP is what the API sends on every response (`SECURITY_HEADERS` in
 *   packages/wsp-api/src/wsp_api/security.py). tests/csp.test.ts reads that file and fails when the
 *   two strings differ.
 * - META_CSP is the `<meta http-equiv>` the build writes into index.html: the second line of defence
 *   when dist/ is served by something else. A meta policy cannot carry `frame-ancestors`.
 *
 * A browser applies both and a request must pass each, so the reader's policy is their intersection.
 * `vite preview` (the mock e2e) and scripts/smoke-dist.mjs send the API's headers (API_HEADERS) with
 * the page, the built files and the mock's `/v1` answers, and serve the built index.html with
 * META_CSP in it: the page, its scripts and its workers run under the policy the reader gets, not a
 * neighbour of it (before 2026-11-14 the preview sent the meta string as its header, so `base-uri`
 * and `frame-ancestors` were never the API's in any test).
 *
 * The API gives `/v1/assets/` and `/v1/files/` responses policies of their own (`ASSET_CSP`,
 * `files_csp` in the Python). They govern those files opened as documents (in a frame or a tab), not
 * bytes a page reads with fetch(). The mock mirrors the one for PDFs (mock/files.ts), the only such
 * files it serves.
 *
 * Neither policy names `script-src` or `worker-src`: both fall back to `default-src 'self'`, so a
 * worker must be a same-origin file (never `blob:`), and there is no `'unsafe-eval'` and no
 * `'wasm-unsafe-eval'` (WebAssembly cannot be compiled). The PDF view is built to need none of them.
 */
export const HEADER_CSP = [
  "default-src 'self'",
  // The Atlas's map controls draw their icons from data: SVGs (maplibre-gl.css).
  "img-src 'self' data:",
  // The Screening Room's projection test plays a reel made in the page (a blob: URL).
  "media-src 'self' blob:",
  "frame-ancestors 'none'",
  "base-uri 'self'",
  "form-action 'self'",
].join('; ');

export const META_CSP = [
  "default-src 'self'",
  "img-src 'self' data:",
  "media-src 'self' blob:",
  "base-uri 'none'",
  "object-src 'none'",
  "form-action 'self'",
].join('; ');

/** Every security header the API sends on every response (`SECURITY_HEADERS`), policy included. */
export const API_HEADERS: Readonly<Record<string, string>> = {
  'Content-Security-Policy': HEADER_CSP,
  'X-Content-Type-Options': 'nosniff',
  'Referrer-Policy': 'no-referrer',
  'Cross-Origin-Opener-Policy': 'same-origin',
  'Cross-Origin-Resource-Policy': 'same-origin',
};

/** A policy string as directive name → source list (a repeated directive: the first, as browsers). */
export function parseCsp(policy: string): Map<string, string> {
  const out = new Map<string, string>();
  for (const part of policy.split(';')) {
    const [name, ...sources] = part.trim().split(/\s+/);
    if (name && !out.has(name.toLowerCase())) out.set(name.toLowerCase(), sources.join(' '));
  }
  return out;
}
