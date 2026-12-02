/** Formulas written as TeX in a page's text are typeset once the page is shown, by a module loaded
 * only for such a page (`texrender.ts`, with Temml). `data-typesetting` is set meanwhile.
 *
 * `\\(…\\)` and `\\[…\\]` on any page. `$…$` only on a page whose document says its source writes
 * formulas so (`math: "dollars"`, a registry key: ProofWiki, the Stacks project, the mathematical
 * Stack Exchange sites): anywhere else a dollar sign is money, and is never touched. */
export function hasTex(html: string, math?: string | null): boolean {
  return html.includes('\\(') || html.includes('\\[') || (math === 'dollars' && html.includes('$'));
}

/** `page`: the page as stored, when its source writes dollar formulas: its own MathJax
 * configuration is read for the macros its formulas use (never run). */
export function typesetSoon(root: HTMLElement, page?: { dollars: boolean; html: string }): void {
  root.dataset.typesetting = '1';
  void import('./texrender.ts')
    .then((m) => {
      const opts = page?.dollars ? { dollars: true, macros: m.pageMacros(page.html) } : {};
      root.dataset.formulas = String(m.typeset(root, opts));
    })
    .catch(() => undefined)
    .finally(() => {
      delete root.dataset.typesetting;
    });
}
