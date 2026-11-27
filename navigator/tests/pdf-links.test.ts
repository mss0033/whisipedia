import { describe, expect, it } from 'vitest';
import { displayUrl, pdfLinkAttributes } from '../src/pdf/links.ts';

const ctx = { sourceId: 'openstax', docId: 'wsp:openstax/pdf-harbours' };
function link(url: unknown): HTMLAnchorElement {
  const a = document.createElement('a');
  // As pdf.js or a hostile caller might have left it.
  a.setAttribute('href', 'https://evil.example/');
  a.setAttribute('target', '_blank');
  a.setAttribute('rel', 'opener');
  a.onclick = () => false;
  pdfLinkAttributes(a, url, ctx);
  return a;
}

describe('links out of a PDF go through the app', () => {
  it('a web address the library does not hold becomes its "not held" page, named by the address', () => {
    const a = link('https://example.org/harbours?x=1');
    expect(a.getAttribute('href')).toMatch(/^#wsp:\/\/offline/);
    expect(a.dataset.wsp).toMatch(/^wsp:\/\/offline/);
    expect(a.dataset.missing).toBe('https://example.org/harbours?x=1');
    expect(a.getAttribute('aria-label')).toBe('Not in library: https://example.org/harbours?x=1');
    expect(a.hasAttribute('target')).toBe(false);
    expect(a.hasAttribute('rel')).toBe(false);
    expect(a.onclick).toBeNull();
  });

  it('a Wikipedia address the library holds becomes that page, and still has a name', () => {
    const a = link('https://en.wikipedia.org/wiki/Tide');
    expect(a.getAttribute('href')).toMatch(/^#wsp:\/\//);
    expect(a.dataset.missing).toBeUndefined();
    expect(a.getAttribute('aria-label')).toBe('https://en.wikipedia.org/wiki/Tide');
    expect(a.title).toBe('https://en.wikipedia.org/wiki/Tide');
  });

  it('no href is ever a bare web address, whatever the address', () => {
    for (const url of [
      'https://example.org/',
      'HTTP://EXAMPLE.ORG/A',
      'https://user:secret@example.org/private',
      `https://example.org/${'a'.repeat(5000)}`,
      'https://en.wikipedia.org/wiki/Tide',
    ]) {
      const href = link(url).getAttribute('href') ?? '';
      expect(href, url).toMatch(/^#wsp:\/\//);
    }
  });

  it('anything that is not http(s) is no link at all', () => {
    for (const url of [
      'javascript:alert(1)',
      'JaVaScRiPt:alert(1)',
      'data:text/html,<script>alert(1)</script>',
      'mailto:someone@example.org',
      'file:///etc/passwd',
      'ftp://example.org/x',
      '//example.org/x',
      '/v1/assets/s/1/x.pdf',
      '../other.pdf',
      'https://',
      'https:// example.org',
      '',
      null,
      undefined,
      42,
      { toString: () => 'https://example.org/' },
    ]) {
      const a = link(url);
      expect(a.hasAttribute('href'), String(url)).toBe(false);
      expect(a.dataset.wsp, String(url)).toBeUndefined();
      expect(a.hasAttribute('target')).toBe(false);
      expect(a.hasAttribute('download')).toBe(false);
      expect(a.onclick).toBeNull();
    }
  });

  it('a name and password in an address are not shown, and a long address is cut', () => {
    expect(displayUrl('https://user:secret@example.org/private')).toBe(
      'https://example.org/private',
    );
    const a = link('https://user:secret@example.org/private');
    expect(a.getAttribute('aria-label')).toBe('Not in library: https://example.org/private');
    // Nowhere a reader sees (the tooltip, the status bar) shows the name and password.
    expect(a.title).toBe('Not in library: https://example.org/private');
    expect(a.dataset.missing).toBe('https://example.org/private');
    expect(displayUrl(`https://example.org/${'a'.repeat(500)}`)).toHaveLength(201);
    expect(displayUrl('not a url')).toBe('not a url');
  });
});
