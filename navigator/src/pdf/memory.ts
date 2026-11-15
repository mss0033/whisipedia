/**
 * Where the reader was in each PDF, for this session only (sessionStorage: a tab's own, gone when it
 * closes). Never relied on: a browser without storage opens every PDF at its start.
 */
import { type KeyValueStore, SafeStorage } from '../core/storage.ts';

export interface PdfPlace {
  page: number;
  /** A zoom factor, or one of the two fits. */
  scale: number | 'page-width' | 'page-fit';
  /** Quarter turns the reader added: 0, 90, 180, 270. */
  rotation: number;
}

/** Most documents remembered; the oldest is dropped. */
export const MAX_PLACES = 50;

function sessionStore(): KeyValueStore | null {
  try {
    return globalThis.sessionStorage ?? null;
  } catch {
    return null;
  }
}

export function isPlace(v: unknown): v is PdfPlace {
  if (typeof v !== 'object' || v === null) return false;
  const p = v as Record<string, unknown>;
  const scaleOk =
    p.scale === 'page-width' ||
    p.scale === 'page-fit' ||
    (typeof p.scale === 'number' && Number.isFinite(p.scale) && p.scale >= 0.1 && p.scale <= 10);
  return (
    Number.isInteger(p.page) &&
    (p.page as number) >= 1 &&
    scaleOk &&
    [0, 90, 180, 270].includes(p.rotation as number)
  );
}

const isPlaces = (v: unknown): v is Array<[string, PdfPlace]> =>
  Array.isArray(v) &&
  v.every((e) => Array.isArray(e) && e.length === 2 && typeof e[0] === 'string' && isPlace(e[1]));

export class PdfMemory {
  private readonly storage: SafeStorage;
  constructor(store: KeyValueStore | null = sessionStore()) {
    this.storage = new SafeStorage(store);
  }
  private all(): Array<[string, PdfPlace]> {
    return this.storage.read<Array<[string, PdfPlace]>>('pdf.places', [], isPlaces);
  }
  get(key: string): PdfPlace | null {
    return this.all().find(([k]) => k === key)?.[1] ?? null;
  }
  set(key: string, place: PdfPlace): void {
    if (!isPlace(place)) return;
    const rest = this.all().filter(([k]) => k !== key);
    rest.push([key, place]);
    this.storage.write('pdf.places', rest.slice(-MAX_PLACES));
  }
}
