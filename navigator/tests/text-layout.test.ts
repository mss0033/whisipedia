import { describe, expect, it } from 'vitest';
import { document as mockDocument } from '../mock/handler.ts';
import { renderPlainText } from '../src/core/text.ts';
import { renderBody } from '../src/pages/document.ts';

/** The mock's document for an address, as the page gets it. */
function fixture(id: string) {
  const doc = mockDocument(id, new URLSearchParams());
  if (!doc) throw new Error(`no fixture ${id}`);
  return doc;
}
const texts = (root: ParentNode, sel: string) =>
  [...root.querySelectorAll(sel)].map((e) => e.textContent ?? '');

describe('verse keeps its lines (trawl 2026-11-10, F5-1)', () => {
  it('shows a couplet as two lines and a blank line as the end of a stanza', () => {
    const el = renderPlainText('first hemistich\nsecond hemistich\n\nthird\nfourth', false, {
      layout: 'verse',
    });
    const stanzas = [...el.querySelectorAll('.stanza')];
    expect(stanzas.map((s) => texts(s, '.verse-line'))).toEqual([
      ['first hemistich', 'second hemistich'],
      ['third', 'fourth'],
    ]);
    // The two halves are never one run-on line: each is an element of its own, and the text of the
    // stanza has the line break between them (what a copy of it, or a translator, is given).
    expect(stanzas[0]!.textContent).toBe('first hemistich\nsecond hemistich');
    expect(stanzas[0]!.children).toHaveLength(2);
  });

  it('never makes a line of a poem a heading, whatever it ends in or however it is written', () => {
    const el = renderPlainText('Who goes there?\nSPEAK\nA friend:\n\nThen pass.', false, {
      layout: 'verse',
    });
    expect(el.querySelectorAll('h1, h2, h3, h4')).toHaveLength(0);
    expect(texts(el, '.verse-line')).toEqual([
      'Who goes there?',
      'SPEAK',
      'A friend:',
      'Then pass.',
    ]);
  });

  it('keeps a line’s indent and puts nothing between the lines but the line break', () => {
    const el = renderPlainText('Flush left\n    set in\n\tand a tab', false, { layout: 'verse' });
    expect(texts(el, '.verse-line')).toEqual(['Flush left', '    set in', '    and a tab']);
  });

  it('reads a text stored with a blank line after every line as lines, not as stanzas of one', () => {
    // ECPA as first refined; Ben-Yehuda's dump with three blank lines between lines.
    const single = renderPlainText('SONG.\n\nWHILE many a maid\n\nAttempts thy heart;', false, {
      layout: 'verse',
    });
    expect(single.querySelectorAll('.stanza')).toHaveLength(1);
    expect(texts(single, '.verse-line')).toHaveLength(3);
    const wide = renderPlainText(
      'Title\n\t\n\n\n\n\n\n\nline one\n\n\n\nline two\n\n\n\nline three\n\n\n\n\n\n\n\nCredit',
      false,
      { layout: 'verse' },
    );
    expect([...wide.querySelectorAll('.stanza')].map((s) => texts(s, '.verse-line'))).toEqual([
      ['Title'],
      ['line one', 'line two', 'line three'],
      ['Credit'],
    ]);
    // One stray pair of adjacent lines in such a text does not make every other line a stanza.
    const stray = renderPlainText(
      `${Array.from({ length: 12 }, (_, i) => `line ${i}`).join('\n\n')}\nline 12`,
      false,
      { layout: 'verse' },
    );
    expect(stray.querySelectorAll('.stanza')).toHaveLength(1);
    // A "verse" text that is prose after all (half of Ben-Yehuda's works) is reflowed as paragraphs.
    const para = 'A sentence of an essay that runs on well past any line of verse. '
      .repeat(4)
      .trim();
    const el = renderPlainText(`${para}\n\n${para}\n\n${para}`, false, { layout: 'verse' });
    expect(el.querySelector('.verse-line')).toBeNull();
    expect(el.querySelectorAll('.doc-prose > p')).toHaveLength(3);
  });

  it('gives each line its own direction only when the language says nothing', () => {
    const auto = renderPlainText('שורה\nline', false, { layout: 'verse', autoDir: true });
    expect([...auto.querySelectorAll('.verse-line')].map((l) => l.getAttribute('dir'))).toEqual([
      'auto',
      'auto',
    ]);
    const known = renderPlainText('שורה\nשורה', false, { layout: 'verse' });
    expect(known.querySelector('[dir]')).toBeNull(); // the page's own direction rules
  });

  it('a Persian ghazal from the library: couplets of two lines, right to left', () => {
    const doc = fixture(
      'wsp:ganjoor-persian-poetry/ganjoor:ganjoor-db/saeb/divan-saeb/ghazalkasa/sh118',
    );
    const { node } = renderBody(doc);
    expect(node.dir).toBe('rtl');
    const stanzas = [...node.querySelectorAll('.stanza')];
    expect(stanzas).toHaveLength(11);
    for (const s of stanzas) expect(s.querySelectorAll('.verse-line')).toHaveLength(2);
    expect(node.querySelectorAll('h2, h3')).toHaveLength(0);
  });

  it('a Hebrew poem from a double-spaced dump: its twelve lines together, right to left', () => {
    const doc = fixture('wsp:benyehuda-hebrew/benyehuda:projectbenyehuda-public_domain_dump/m4339');
    const { node } = renderBody(doc);
    expect(node.dir).toBe('rtl');
    const sizes = [...node.querySelectorAll('.stanza')].map(
      (s) => s.querySelectorAll('.verse-line').length,
    );
    expect(Math.max(...sizes)).toBe(12);
  });

  it('the same English song as first refined and as refined again: lines either way', () => {
    const old = renderBody(fixture('wsp:ecpa-poetry/ecpa:bao18-w0300/bao18-w0300')).node;
    const again = renderBody(fixture('wsp:ecpa-poetry/ecpa:bao18-w0300/refined-again')).node;
    expect(texts(old, '.verse-line')).toEqual(texts(again, '.verse-line'));
    expect(texts(old, '.verse-line')).toHaveLength(13);
    // Only the re-refined text knows its stanzas: a title and three quatrains.
    expect(again.querySelectorAll('.stanza')).toHaveLength(4);
    expect(old.querySelectorAll('.stanza')).toHaveLength(1);
  });
});

describe('a text of one unit per line keeps them (trawl 2026-11-10, F5-1)', () => {
  it('gives every line its own paragraph and joins none', () => {
    const el = renderPlainText(
      'Do not use\nif you have ever had an allergic reaction\nright before surgery',
      false,
      {
        layout: 'lines',
      },
    );
    expect(texts(el, 'h3')).toEqual(['Do not use']);
    expect(texts(el, 'p.line')).toEqual([
      'if you have ever had an allergic reaction',
      'right before surgery',
    ]);
  });

  it('takes a short question for a heading, and a line leading into a list for what it is', () => {
    const el = renderPlainText(
      'A long opening sentence that says what the topic is about, in full.\n¿Qué es la terapia hormonal?\nLa menopausia es una etapa.\nThe chance is higher if you:\nare age 60 or older',
      false,
      { layout: 'lines' },
    );
    expect(texts(el, 'h3')).toEqual(['¿Qué es la terapia hormonal?']);
    expect(texts(el, 'p.line')).toContain('The chance is higher if you:');
  });

  it('makes a list of lines that carry a list mark, and drops the mark', () => {
    const el = renderPlainText(
      'Other information\n- store below 30°C\n-do not use if the seal is torn\n■ shake well\nKeep dry. -5 °C is too cold',
      false,
      { layout: 'lines' },
    );
    expect(texts(el, 'ul > li')).toEqual([
      'store below 30°C',
      'do not use if the seal is torn',
      'shake well',
    ]);
    expect(texts(el, 'p.line')).toEqual(['Keep dry. -5 °C is too cold']);
  });

  it('takes capitals for a heading only when they are words, and a mark for a list only when it is one', () => {
    const el = renderPlainText(
      'WARNINGS\nNDC 50804-180-01\nUSP\nN/A\n* Based on body weight\n– Dijo que no.\n7Select ibuprofen\n12\nKeep dry',
      false,
      { layout: 'lines' },
    );
    expect(texts(el, 'h2')).toEqual(['WARNINGS']);
    expect(texts(el, 'h3')).toEqual([]);
    expect(el.querySelector('ul')).toBeNull();
    expect(texts(el, 'p.line')).toEqual(
      expect.arrayContaining([
        'NDC 50804-180-01',
        'USP',
        'N/A',
        '* Based on body weight',
        '– Dijo que no.',
        '7Select ibuprofen',
      ]),
    );
  });

  it('takes no sentence for a heading: not one in capitals, not one that ends in a question', () => {
    // 2026-12-02 verification: each of these was a heading in the outline a screen reader reads.
    const el = renderPlainText(
      [
        'WARNINGS',
        'KEEP OUT OF REACH OF CHILDREN.',
        'TAMPER EVIDENT: DO NOT USE IF SEAL IS BROKEN.',
        'Tell your doctor if you are allergic. Are you pregnant?',
        'DO NOT USE IF SEAL IS BROKEN. ASK A DOCTOR',
        'Tome una tableta. ¿Por qué?',
        'What is ibuprofen?',
      ].join('\n\n'),
      false,
      { layout: 'lines' },
    );
    expect([...el.querySelectorAll('h2, h3')].map((h) => h.textContent)).toEqual([
      'WARNINGS',
      'What is ibuprofen?',
    ]);
    expect(el.querySelectorAll('p.line')).toHaveLength(5);
    // The same lines opening a block of several: no heading either.
    const blocks = renderPlainText(
      'Tell your doctor. Are you pregnant?\nSecond line of the block.\n\nKEEP OUT OF REACH OF CHILDREN!\nMore.',
      false,
      { layout: 'lines' },
    );
    expect(blocks.querySelectorAll('h2, h3')).toHaveLength(0);
    // An abbreviation or a label is no sentence break: these questions are headings still.
    const asked = [
      'What is St. John’s wort?',
      'What is the U.S. dose?',
      'What is hepatitis A vs. hepatitis B?',
      'FAQ: what is it?',
      '¿Qué es la diabetes?',
      'What are vitamins A, D, and E?',
      'High blood pressure: Can it be prevented?',
      '1. What is ibuprofen?',
      'Presión arterial alta: ¿se puede prevenir?',
    ];
    const heads = renderPlainText(asked.join('\n\n'), false, { layout: 'lines' });
    expect([...heads.querySelectorAll('h3')].map((h) => h.textContent)).toEqual(asked);
    // A title of a few words in capitals may end in a full stop; an Act's title may hold a semicolon.
    const titles = renderPlainText(
      'INDICATIONS AND USAGE.\n\nST. JOHN’S WORT\n\nPower to make regulations; supplementary\nThe Secretary of State may by regulations make provision.',
      false,
      { layout: 'lines' },
    );
    expect([...titles.querySelectorAll('h2, h3')].map((h) => h.textContent)).toEqual([
      'INDICATIONS AND USAGE.',
      'ST. JOHN’S WORT',
      'Power to make regulations; supplementary',
    ]);
  });

  it('reads a long label in time that grows with its length', () => {
    // 20,000 lines took 9 s: the children were counted again for every line.
    const t0 = performance.now();
    const label = renderPlainText(
      Array.from({ length: 20_000 }, (_, i) => `line ${i}`).join('\n'),
      false,
      { layout: 'lines' },
    );
    expect(label.querySelectorAll('p.line')).toHaveLength(20_000);
    expect(performance.now() - t0).toBeLessThan(3000);
  });

  it('sets a block that follows a blank line apart, whatever it starts with', () => {
    const el = renderPlainText(
      'Also called: HbA1C\n\nA sentence that opens the next block.\n\n- an item',
      false,
      {
        layout: 'lines',
      },
    );
    expect([...el.children].map((c) => `${c.localName}.${c.className}`)).toEqual([
      'p.line',
      'p.block-start line',
      'ul.block-start',
    ]);
  });

  it('puts a provision’s number, alone on its line, before the words it numbers', () => {
    const el = renderPlainText(
      '1Scheme to transfer assets of certain Church funds\n(1)\nThe trustee may make a scheme.\n(a)\nthe Investment Fund;\n(2)\nA scheme may include provision.',
      false,
      { layout: 'lines' },
    );
    expect(texts(el, 'h3')).toEqual(['1 Scheme to transfer assets of certain Church funds']);
    expect(texts(el, 'p.numbered')).toEqual([
      '(1) The trustee may make a scheme.',
      '(a) the Investment Fund;',
      '(2) A scheme may include provision.',
    ]);
    expect(el.querySelectorAll('p.numbered.sub')).toHaveLength(1);
  });

  it('an Act, a drug label and a health topic from the library', () => {
    const act = renderBody(fixture('wsp:legislation-gov-uk/uk-leg:ukcm-2025-2')).node;
    expect(texts(act, 'p.numbered')[0]).toMatch(
      /^\(1\) The trustee of a CBF Church of England Fund/,
    );
    expect(texts(act, 'h3')).toContain('1 Scheme to transfer assets of certain Church funds');
    expect(act.textContent).not.toMatch(/\(a\)\s*the CBF Church of England Investment Fund; \(b\)/);

    const label = renderBody(fixture('wsp:dailymed/8fc65767-1783-4f7f-8680-9e43ba4d5481')).node;
    expect(texts(label, 'h2')).toEqual(expect.arrayContaining(['USES', 'WARNINGS', 'PURPOSE']));
    expect(texts(label, 'p.line')).toEqual(
      expect.arrayContaining(['headache', 'toothache', 'backache', 'Allergy alert']),
    );

    const topic = renderBody(fixture('wsp:medlineplus/medlineplus:MPLUS_TOPICS/topic/2252')).node;
    expect(texts(topic, 'h3')).toEqual(
      expect.arrayContaining([
        '¿Qué es la terapia hormonal para la menopausia?',
        '¿Qué trata la terapia hormonal para la menopausia?',
      ]),
    );
    expect(texts(topic, 'p.line').some((t) => t.startsWith('La menopausia es la etapa'))).toBe(
      true,
    );
  });
});

describe('wrapped prose and code', () => {
  it('keeps a fenced block of code as code: its lines, its indents, no links made in it', () => {
    const text =
      'Install it,\nthen run:\n\n```sh\nfor f in *.txt; do\n    echo "$f"  # see https://example.org/x\ndone\n```\n\nThat is all.';
    for (const layout of ['wrapped', 'lines'] as const) {
      const el = renderPlainText(text, false, { layout });
      const pre = el.querySelector('pre.doc-code');
      expect(pre?.textContent).toBe(
        'for f in *.txt; do\n    echo "$f"  # see https://example.org/x\ndone',
      );
      expect(pre?.querySelector('a')).toBeNull();
      expect(el.textContent).toContain('That is all.');
      expect(el.textContent).not.toContain('```');
    }
    // Outside the fence a hard-wrapped paragraph is still joined when the source says nothing.
    expect(texts(renderPlainText(text, false), '.doc-prose > p')[0]).toBe('Install it, then run:');
    // A fence that never closes is the text it is.
    const open = renderPlainText('Before\n\n```\nnever closed\n\nAfter', false);
    expect(open.querySelector('pre')).toBeNull();
    expect(open.textContent).toContain('never closed');
    expect(open.textContent).toContain('After');
  });
});
