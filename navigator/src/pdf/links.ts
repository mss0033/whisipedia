/**
 * Where a link out of a PDF goes. Plain DOM (no pdf.js), so tests/pdf-links.test.ts runs it.
 */
import { type LinkContext, rewriteAnchor } from '../core/links.ts';

/** The address as shown to a reader: no user name or password in it, and not endless. */
export function displayUrl(url: string): string {
  let shown = url;
  try {
    const parsed = new URL(url);
    if (parsed.username || parsed.password) {
      parsed.username = '';
      parsed.password = '';
      shown = parsed.href;
    }
  } catch {
    /* shown as written */
  }
  return shown.length > 200 ? `${shown.slice(0, 200)}…` : shown;
}

/**
 * Links out of a PDF go where every link in the library goes: through the app. A web address
 * becomes the library's own page for it, or the "not in the library" page; it is never a bare
 * `<a href="https://…">`. Anything that is not http(s) (mailto:, file:, javascript:, a relative
 * path) is no link at all. A link in a PDF is an empty box over the page, so it is named by where
 * it goes.
 */
export function pdfLinkAttributes(
  link: HTMLAnchorElement,
  url: unknown,
  ctx: Pick<LinkContext, 'sourceId' | 'docId'>,
): void {
  link.removeAttribute('target');
  link.removeAttribute('rel');
  link.removeAttribute('title');
  link.removeAttribute('aria-label');
  link.onclick = null;
  if (typeof url !== 'string' || !/^https?:\/\/[^/\s]/i.test(url)) {
    link.removeAttribute('href');
    return;
  }
  // Without the table of a page's own links or its site: only "held" or "not held".
  const target = rewriteAnchor(link, url, {
    sourceId: ctx.sourceId,
    nativeId: '',
    docId: ctx.docId,
  });
  if (target.kind !== 'local' && target.kind !== 'missing') {
    // Not something a web address can become; were it ever to, it is not followed.
    link.removeAttribute('href');
    link.removeAttribute('download');
    link.removeAttribute('target');
    delete link.dataset.pdf;
    return;
  }
  const shown = displayUrl(url);
  const name = target.kind === 'missing' ? `Not in library: ${shown}` : shown;
  link.setAttribute('aria-label', name);
  link.title = name; // over rewriteAnchor's own, which keeps the address as written
  if (target.kind === 'missing') link.dataset.missing = shown;
}
