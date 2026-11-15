import { describe, expect, it } from 'vitest';
import { MemoryStore } from '../src/core/storage.ts';
import { isPlace, MAX_PLACES, PdfMemory } from '../src/pdf/memory.ts';

describe('the PDF view’s place in each document, for the session', () => {
  it('keeps page, zoom and rotation per document', () => {
    const m = new PdfMemory(new MemoryStore());
    expect(m.get('wsp:a/1')).toBeNull();
    m.set('wsp:a/1', { page: 7, scale: 1.5, rotation: 90 });
    m.set('wsp:a/2', { page: 1, scale: 'page-fit', rotation: 0 });
    expect(m.get('wsp:a/1')).toEqual({ page: 7, scale: 1.5, rotation: 90 });
    expect(m.get('wsp:a/2')).toEqual({ page: 1, scale: 'page-fit', rotation: 0 });
    m.set('wsp:a/1', { page: 8, scale: 'page-width', rotation: 0 });
    expect(m.get('wsp:a/1')?.page).toBe(8);
  });

  it('is the session’s store by default, not the preferences’', () => {
    sessionStorage.clear();
    localStorage.clear();
    new PdfMemory().set('k', { page: 2, scale: 1, rotation: 0 });
    expect(sessionStorage.getItem('wsp.navigator.pdf.places')).toContain('"k"');
    expect(localStorage.length).toBe(0);
    expect(new PdfMemory().get('k')?.page).toBe(2);
  });

  it('forgets the oldest beyond its limit', () => {
    const m = new PdfMemory(new MemoryStore());
    for (let i = 0; i < MAX_PLACES + 5; i += 1) m.set(`d${i}`, { page: 1, scale: 1, rotation: 0 });
    expect(m.get('d0')).toBeNull();
    expect(m.get('d5')).not.toBeNull();
    expect(m.get(`d${MAX_PLACES + 4}`)).not.toBeNull();
  });

  it('ignores what it did not write', () => {
    const store = new MemoryStore();
    store.setItem('wsp.navigator.pdf.places', '[["k",{"page":"3","scale":1,"rotation":0}]]');
    expect(new PdfMemory(store).get('k')).toBeNull();
    store.setItem('wsp.navigator.pdf.places', '{not json');
    expect(new PdfMemory(store).get('k')).toBeNull();
    for (const bad of [
      { page: 0, scale: 1, rotation: 0 },
      { page: 1.5, scale: 1, rotation: 0 },
      { page: 1, scale: 99, rotation: 0 },
      { page: 1, scale: 'auto', rotation: 0 },
      { page: 1, scale: 1, rotation: 45 },
      { page: 1, scale: Number.NaN, rotation: 0 },
      null,
      'x',
    ])
      expect(isPlace(bad), JSON.stringify(bad)).toBe(false);
    const m = new PdfMemory(store);
    m.set('k', { page: 0, scale: 1, rotation: 0 });
    expect(m.get('k')).toBeNull();
  });

  it('works without any storage', () => {
    const m = new PdfMemory(null);
    m.set('k', { page: 2, scale: 1, rotation: 0 });
    expect(m.get('k')).toBeNull();
  });
});
