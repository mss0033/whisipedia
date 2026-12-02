import { describe, expect, it } from 'vitest';
import { document as mockDocument } from '../mock/handler.ts';
import { findAnchor, revealAnchor, sanitizeDocumentHtml } from '../src/core/links.ts';

const ctx = { sourceId: 'wikipedia-en-zim', nativeId: 'Albert_Einstein', links: [] };
const render = (html: string): HTMLElement => {
  const div = document.createElement('div');
  div.append(sanitizeDocumentHtml(html, ctx).fragment);
  return div;
};
const EINSTEIN = mockDocument('wsp:wikipedia-en-zim/Albert_Einstein', new URLSearchParams())!.html!;
const LONG = `<p>${'A sentence of the article, long enough to count. '.repeat(60)}</p>`;
const sections = (n: number) =>
  LONG +
  Array.from(
    { length: n },
    (_, i) => `<h2 id="S${i + 1}">Section ${i + 1}</h2><p>Text ${i + 1}.</p>`,
  ).join('');

describe('a long wiki article (trawl 2026-11-10, F5-3)', () => {
  it('gets a contents box built from its headings: a navigation landmark, folded, with a way past', () => {
    const page = render(EINSTEIN);
    const nav = page.querySelector('nav[data-wsp-role="contents"]')!;
    expect(nav.getAttribute('aria-label')).toBe('Contents');
    const box = nav.querySelector('details')!;
    expect(box.hasAttribute('open')).toBe(false);
    expect(box.querySelector('summary')!.textContent).toBe('Contents (10 sections)');
    const top = [...nav.querySelectorAll('details > ol > li > a')].map((a) => a.textContent);
    expect(top).toEqual([
      'Life and career',
      'Scientific career',
      'Personal views',
      'Legacy',
      'See also',
    ]);
    const under = [...nav.querySelectorAll('details > ol > li:first-child ol a')].map(
      (a) => a.textContent,
    );
    expect(under).toEqual([
      'Childhood, youth and education',
      'Marriages, relationships and children',
      'Patent office',
    ]);
    // Every entry leads to its heading, by the id the heading has in the page.
    for (const a of nav.querySelectorAll<HTMLAnchorElement>('ol a')) {
      const target = page.querySelector(`[id="${a.dataset.anchor}"]`);
      expect(target?.localName, a.textContent ?? '').toMatch(/^h[23]$/);
      expect(target!.textContent!.replace(/\s+/g, ' ').trim()).toBe(a.textContent);
      expect(a.getAttribute('href')).toBe(`#${a.dataset.anchor}`);
    }
    // A heading with no id of its own is given one in the reader's namespace.
    const seeAlso = [...page.querySelectorAll('h2')].find((h) => h.textContent === 'See also')!;
    expect(seeAlso.id).toBe('pg-toc-1');
    // The way past the box: a link, first in it, to a place right after it.
    const skip = box.querySelector<HTMLAnchorElement>('p > a')!;
    expect(skip.textContent).toBe('Skip the contents');
    expect(nav.nextElementSibling?.id).toBe(skip.dataset.anchor);
    // The box stands before the first heading, after the lead.
    const order = [...page.querySelectorAll('p, nav, h2')];
    expect(order.indexOf(nav)).toBeGreaterThan(
      order.findIndex((e) => e.textContent?.startsWith('Albert Einstein (14 March')),
    );
    expect(order.indexOf(nav)).toBeLessThan(order.findIndex((e) => e.localName === 'h2'));
  });

  it('builds no contents box for a short page, nor for one that brings its own', () => {
    expect(render(sections(3)).querySelector('nav')).toBeNull();
    expect(render(sections(4)).querySelectorAll('nav[data-wsp-role="contents"]')).toHaveLength(1);
    expect(
      render(
        `<div id="toc"><ul><li><a href="#S1">1</a></li><li><a href="#S2">2</a></li></ul></div>${sections(6)}`,
      ).querySelector('nav'),
    ).toBeNull();
    expect(
      render(
        `<details id="man-sections"><summary>Sections (6)</summary></details>${sections(6)}`,
      ).querySelector('nav'),
    ).toBeNull();
    // Headings inside a table or a folded navigation box are not sections of the page.
    const boxed = render(
      `${sections(3)}<table><tr><td><h2>In a table</h2></td></tr></table><div class="navbox"><h2>In a navbox</h2><h2>Another</h2></div>`,
    );
    expect(boxed.querySelector('nav')).toBeNull();
  });

  it('never reuses an id the page already has, and a page cannot forge the boxes', () => {
    const page = render(
      `${LONG}<h2 id="toc-1">Taken</h2><h2>A</h2><h2>B</h2><h2>C</h2><span id="toc-end">theirs</span>`,
    );
    const ids = [...page.querySelectorAll('[id]')].map((e) => e.id);
    expect(new Set(ids).size).toBe(ids.length);
    expect([...page.querySelectorAll('h2')].map((h) => h.id)).toEqual([
      'pg-toc-1',
      'pg-toc-2',
      'pg-toc-3',
      'pg-toc-4',
    ]);
    const forged = render(
      '<div data-wsp-role="contents">x</div><div data-wsp-role="infobox">y</div><p data-wsp-role="thread-score">3</p>',
    );
    expect(
      forged.querySelector('[data-wsp-role="contents"], [data-wsp-role="infobox"]'),
    ).toBeNull();
    expect(forged.querySelector('[data-wsp-role="thread-score"]')).not.toBeNull();
  });

  it('lists every section once, each reachable, whatever the page does with its headings', () => {
    // Two sections of one name, and one with an empty id: each entry leads to its own heading.
    const twice = render(
      `${LONG}<h2 id="History">History</h2><h2 id="History">History</h2><h2 id="">Empty</h2><h2 id="Last">Last [edit]</h2>`,
    );
    const links = [...twice.querySelectorAll<HTMLAnchorElement>('nav ol a')];
    expect(links.map((a) => a.textContent)).toEqual(['History', 'History', 'Empty', 'Last']);
    const targets = links.map((a) => twice.querySelector(`[id="${a.dataset.anchor}"]`));
    expect(new Set(targets).size).toBe(4);
    expect(links.every((a) => a.hasAttribute('href'))).toBe(true);
    expect(targets.map((h) => h?.id)).toEqual(['pg-History', 'pg-toc-1', 'pg-toc-2', 'pg-Last']);
    // A subsection before any section stands beside the others, not under the first of them.
    const early = render(`${LONG}<h3>a</h3><h3>b</h3><h3>c</h3><h2>Only</h2><h3>under</h3>`);
    expect(
      [...early.querySelectorAll('nav details > ol > li > a')].map((a) => a.textContent),
    ).toEqual(['a', 'b', 'c', 'Only']);
    expect(early.querySelector('nav details > ol > li:last-child ol a')?.textContent).toBe('under');
  });

  it('stands outside a link, a list or a folded block that holds the first heading', () => {
    for (const first of [
      '<a href="#S1"><h2 id="S1">One</h2></a>',
      '<ul><li><h2>One</h2></li></ul>',
      '<details><summary>Spoiler</summary><h2>One</h2></details>',
      '<blockquote><h2>One</h2></blockquote>',
    ]) {
      const page = render(`${LONG}${first}<h2>Two</h2><h2>Three</h2><h2>Four</h2>`);
      const nav = page.querySelector('nav[data-wsp-role="contents"]')!;
      expect(nav.parentElement, first).toBe(page);
      expect(nav.closest('a, li, details, blockquote'), first).toBeNull();
    }
  });

  it('is not built for a page of a few lines, nor for a thread of posts', () => {
    const entry =
      '<h2>English</h2><h3>Noun</h3><p>A word.</p><h3>Verb</h3><p>To word.</p><h3>See also</h3>';
    expect(render(entry).querySelector('nav')).toBeNull();
    expect(render(LONG + entry).querySelector('nav')).not.toBeNull();
    const thread = `${LONG}<h2>Question</h2><small data-wsp-role="thread-score">3</small><h2>Answer</h2><h2>Answer</h2><h2>Answer</h2>`;
    expect(render(thread).querySelector('nav')).toBeNull();
    // A bare place named "toc" is not a table of contents.
    expect(render(`<a name="toc"></a>${sections(5)}`).querySelector('nav')).not.toBeNull();
  });

  it('says its own words in English, and leaves them out of a translation of the page', () => {
    const page = render(sections(5));
    const nav = page.querySelector('nav[data-wsp-role="contents"]')!;
    expect(nav.hasAttribute('data-mt')).toBe(true);
    expect(nav.querySelector('summary bdi')?.getAttribute('lang')).toBe('en');
    expect(nav.querySelector('p a bdi')?.textContent).toBe('Skip the contents');
    expect(nav.querySelector('ol a')?.getAttribute('dir')).toBe('auto');
  });

  it('puts the infobox after the lead paragraph, in a box of its own around the table’s scroll box', () => {
    const page = render(EINSTEIN);
    const info = page.querySelector('[data-wsp-role="infobox"]')!;
    expect(info.localName).toBe('div');
    expect(info.querySelector(':scope > [data-wsp-role="table-scroll"] > table')).not.toBeNull();
    const lead = info.previousElementSibling!;
    expect(lead.localName).toBe('p');
    expect(lead.textContent).toMatch(/^Albert Einstein \(14 March 1879/);
    // The second paragraph of the lead follows the box: only the box moved.
    expect(info.nextElementSibling?.textContent).toMatch(/^Born in the German Empire/);
    expect(page.querySelectorAll('[data-wsp-role="infobox"]')).toHaveLength(1);
    // An infobox that already follows the text, or has no paragraph after it, stays where it is.
    const late = render(
      '<p>A lead paragraph that is long enough to be the lead of a page.</p><table class="infobox"><tr><td>x</td></tr></table><h2>H</h2><p>After the heading, a paragraph of some length.</p>',
    );
    expect(late.querySelector('[data-wsp-role="infobox"]')!.previousElementSibling?.localName).toBe(
      'p',
    );
    expect(late.querySelector('[data-wsp-role="infobox"]')!.nextElementSibling?.localName).toBe(
      'h2',
    );
  });

  it('keeps hidden what the page’s own site hides, brackets and all', () => {
    const page = render(EINSTEIN);
    const text = page.textContent ?? '';
    expect(text).not.toContain('1879-03-14');
    expect(text).not.toContain('1955-04-18');
    expect(text).not.toContain('()');
    expect(text).toContain('14 March 1879');
    expect(text).toContain('18 April 1955 (aged 76)');
    // A hidden element that is a place links lead to stays a place.
    const target = render(
      '<p><a href="#tgt">go</a></p><span class="mw-empty-elt" id="tgt"></span>',
    );
    expect(target.querySelector('a')?.dataset.anchor).toBe('pg-tgt');
    expect(target.querySelector('#pg-tgt')).not.toBeNull();
    // Not by a removed style: a block the page folds to open by script is still content.
    const folded = render(
      '<p>Shown</p><div class="mw-collapsible mw-collapsed">Opened by script upstream</div><span class="noprint">on screen, not on paper</span>',
    );
    expect(folded.textContent).toContain('Opened by script upstream');
    expect(folded.textContent).toContain('on screen, not on paper');
    // Only that shape. Brackets that hold words keep them and the date; a date a page shows in the
    // element itself (hCalendar) is the page's text; so is a date class on its own.
    const words = render('<p><span>(born <span class="bday">1879-03-14</span>)</span></p>');
    expect(words.textContent).toBe('(born 1879-03-14)');
    const shown = render(
      '<p>Concert: <abbr class="dtstart" title="2007-10-05">October 5</abbr> <span>(<span class="dtstart">doors at eight</span>)</span> <span class="bday">1879-03-14</span></p>',
    );
    expect(shown.textContent).toBe('Concert: October 5 (doors at eight) 1879-03-14');
  });

  it('drops a machine date only in its brackets, and moves only an infobox that stands before the lead', () => {
    // 2026-12-02 verification: each of these dates was deleted from the page.
    const bare = render(
      '<p>On <span><span class="dtstart">2007-10-05</span></span> it opened.</p>',
    );
    expect(bare.textContent).toBe('On 2007-10-05 it opened.');
    const half = render(
      '<p>Film <span>(<span class="dtstart">2007-10-05</span></span> it opened.</p>',
    );
    expect(half.textContent).toContain('2007-10-05');
    const abbr = render(
      '<p>Film <span>(<abbr class="dtstart" title="2007-10-05">2007-10-05</abbr>)</span></p>',
    );
    expect(abbr.textContent).toBe('Film (2007-10-05)');
    // The shape the hidden wrapper has still goes, spaces and all.
    const hidden = render(
      '<p>Born 14 March 1879<span>\u00a0( <span class="bday dtstart">1879-03-14</span> )</span> in Ulm.</p>',
    );
    expect(hidden.textContent).toBe('Born 14 March 1879 in Ulm.');
    const noted = render(
      '<p>Born 14 March 1879<span> (<!-- machine date --><span class="bday">1879-03-14</span>)</span> in Ulm.</p>',
    );
    expect(noted.textContent).toBe('Born 14 March 1879 in Ulm.');

    const P = (t: string) => `<p>${t} is a paragraph long enough to be taken for the lead.</p>`;
    const IB = '<table class="infobox"><tr><td>BOX</td></tr></table>';
    const order = (html: string): string =>
      [...render(html).children]
        .map((e) =>
          e.matches('[data-wsp-role="infobox"]') ? 'BOX' : (e.textContent ?? '').slice(0, 2),
        )
        .join(' ');
    // Already after the lead: it went one paragraph further down.
    expect(order(P('P1') + IB + P('P2') + P('P3'))).toBe('P1 BOX P2 P3');
    // In a later section: the same.
    expect(order(`${P('P1')}<h2>H2</h2>${IB}${P('P2')}${P('P3')}`)).toBe('P1 H2 BOX P2 P3');
    // Never past a block that holds a section, nor past a list.
    expect(order(`${IB}<div><h2>S1</h2>${P('in')}</div>${P('P9')}`)).toBe('BOX S1 P9');
    expect(order(`${IB}<ul><li>li</li></ul>${P('P9')}`)).toBe('BOX li P9');
    // The page's title above the box is no section, and a hatnote written as a list of one
    // definition is no list of the article's.
    expect(order(`<h1>T1</h1>${IB}${P('P1')}${P('P2')}`)).toBe('T1 P1 BOX P2');
    expect(order(`${IB}<dl><dd>dd</dd></dl>${P('P1')}${P('P2')}`)).toBe('dd P1 BOX P2');
    // Before the lead, a hatnote between them: after the lead.
    expect(order(`${IB}<div>hn</div>${P('P1')}${P('P2')}`)).toBe('hn P1 BOX P2');
  });

  it('names a contents entry by its heading’s own words, and lists no heading without any', () => {
    const page = render(
      `${LONG}<h2 id="a">Sources [Edition of 1902]</h2><h2 id="b">Text [edited by J. Smith]</h2>` +
        '<h2 id="c"><a href="x">[edit]</a></h2><h2 id="d">History [ edit | edit source ]</h2>' +
        '<h2 id="e">Works[edit]</h2><h2 id="f">Legacy 😀</h2>',
    );
    const nav = page.querySelector('nav[data-wsp-role="contents"]')!;
    expect([...nav.querySelectorAll('ol a')].map((a) => a.textContent)).toEqual([
      'Sources [Edition of 1902]',
      'Text [edited by J. Smith]',
      'History',
      'Works',
      'Legacy 😀',
    ]);
    expect(nav.querySelector('summary')!.textContent).toBe('Contents (5 sections)');
  });

  it('opens the folded sections around a place when the reader lands on it', () => {
    const html = `${sections(2)}<details><summary><h2 id="Folded">Folded</h2></summary><p>Inside.</p><details><summary><h3 id="Deep">Deep</h3></summary><p id="para">Deeper.</p></details></details><h2 id="Last">Last</h2>`;
    const page = render(html);
    const outer = page.querySelector<HTMLDetailsElement>('details:not(nav details)')!;
    expect(outer.open).toBe(false);
    // The contents box stands before the folded section, not inside its summary.
    expect(page.querySelector('summary nav')).toBeNull();
    revealAnchor(findAnchor(page, 'para')!);
    expect(outer.open).toBe(true);
    expect(outer.querySelector('details')!.open).toBe(true);
    // The contents box itself is not opened by landing on a section.
    expect(page.querySelector<HTMLDetailsElement>('nav details')!.open).toBe(false);
  });
});
