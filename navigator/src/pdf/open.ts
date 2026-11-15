/**
 * Opening a PDF with pdf.js itself: load.ts's `openWith` given the real library, the worker's
 * script and the exact options. Part of the on-demand PDF chunk.
 */
import type { PDFDocumentProxy } from 'pdfjs-dist';
import workerUrl from 'pdfjs-dist/legacy/build/pdf.worker.min.mjs?worker&url';
import { pdfjsLib } from './lib.ts';
import { type Opened, type OpenOptions, openWith, type PdfLib, type PdfSource } from './load.ts';
import { documentOptions } from './options.ts';

export type OpenedPdf = Opened<PDFDocumentProxy>;

/** Open a document from ranges of a URL or from bytes in memory, in a worker of its own. */
export function openPdf(source: PdfSource, opts: OpenOptions): Promise<OpenedPdf> {
  const lib = {
    getDocument: (options: object) => pdfjsLib.getDocument(options),
    PDFWorker: pdfjsLib.PDFWorker,
    PDFDataRangeTransport: pdfjsLib.PDFDataRangeTransport,
    incorrectPassword: pdfjsLib.PasswordResponses.INCORRECT_PASSWORD,
    workerUrl,
    options: (from: { range: object } | { data: Uint8Array }, worker: object) =>
      documentOptions(from, worker, globalThis.location.origin),
  } as unknown as PdfLib<PDFDocumentProxy>;
  return openWith(lib, source, opts);
}
