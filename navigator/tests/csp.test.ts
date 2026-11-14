// @vitest-environment node
import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { API_HEADERS, HEADER_CSP, META_CSP, parseCsp } from '../csp.ts';
import config from '../vite.config.ts';

/** SECURITY_HEADERS read out of the Python source: each `(b"name", b"value" b"more")` pair, the
 * adjacent bytes literals of a value joined, comment lines dropped first. */
function apiHeaders(): Record<string, string> {
  const src = readFileSync(
    new URL('../../packages/wsp-api/src/wsp_api/security.py', import.meta.url),
    'utf8',
  );
  const start = src.indexOf('SECURITY_HEADERS: tuple');
  const end = src.indexOf('\n)\n', start);
  expect(start, 'SECURITY_HEADERS in security.py').toBeGreaterThan(-1);
  expect(end, 'the end of SECURITY_HEADERS').toBeGreaterThan(start);
  const body = src
    .slice(src.indexOf('(\n', start) + 1, end)
    .split('\n')
    .filter((line) => !line.trim().startsWith('#'))
    .join('\n');
  const out: Record<string, string> = {};
  for (const pair of body.matchAll(/\(\s*b"([a-z-]+)",((?:\s*b"[^"]*")+),?\s*\)/g))
    out[pair[1]!] = [...pair[2]!.matchAll(/b"([^"]*)"/g)].map((m) => m[1]).join('');
  return out;
}

describe('the policy the tests run under is the policy the reader gets', () => {
  it('HEADER_CSP is the string the API sends', () => {
    expect(apiHeaders()['content-security-policy']).toBe(HEADER_CSP);
  });

  it('API_HEADERS is every security header the API sends, name for name', () => {
    const lower = Object.fromEntries(
      Object.entries(API_HEADERS).map(([k, v]) => [k.toLowerCase(), v]),
    );
    expect(lower).toEqual(apiHeaders());
    expect(Object.keys(lower)).toHaveLength(5);
  });

  it('the preview server (mock e2e) sends the API headers, not the meta policy', () => {
    const headers = (config as { preview?: { headers?: Record<string, string> } }).preview?.headers;
    expect(headers).toEqual(API_HEADERS);
  });

  it('header and meta today: the three known differences, pinned', () => {
    const header = parseCsp(HEADER_CSP);
    const meta = parseCsp(META_CSP);
    // A meta policy cannot carry frame-ancestors (browsers ignore it there).
    expect(header.get('frame-ancestors')).toBe("'none'");
    expect(meta.has('frame-ancestors')).toBe(false);
    // The meta is stricter in two places; the reader gets the stricter of each (both apply).
    expect([header.get('base-uri'), meta.get('base-uri')]).toEqual(["'self'", "'none'"]);
    expect([header.get('object-src'), meta.get('object-src')]).toEqual([undefined, "'none'"]);
    // Everything else is the same directive with the same sources.
    const rest = (p: Map<string, string>) =>
      [...p]
        .filter(([k]) => !['frame-ancestors', 'base-uri', 'object-src'].includes(k))
        .sort(([a], [b]) => a.localeCompare(b));
    expect(rest(meta)).toEqual(rest(header));
  });

  it('neither policy lets a script, a worker or WebAssembly in from anywhere but our own files', () => {
    for (const policy of [HEADER_CSP, META_CSP]) {
      const p = parseCsp(policy);
      expect(p.get('default-src')).toBe("'self'");
      // Unset, these fall back to default-src 'self': no blob: worker, no eval, no wasm compile.
      for (const d of ['script-src', 'script-src-elem', 'worker-src', 'child-src', 'style-src'])
        expect(p.has(d), `${d} in "${policy}"`).toBe(false);
      expect(policy).not.toMatch(/unsafe-eval|wasm-unsafe-eval|unsafe-inline|\*/);
      const blob = [...p].filter(([, v]) => /\bblob:/.test(v)).map(([k]) => k);
      expect(blob).toEqual(['media-src']);
      const data = [...p].filter(([, v]) => /\bdata:/.test(v)).map(([k]) => k);
      expect(data).toEqual(['img-src']);
    }
  });
});
