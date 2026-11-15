/**
 * pdf.js, with its library object on `globalThis.pdfjsLib`: the components build
 * (`web/pdf_viewer.mjs`) reads the library from that global when it is evaluated, so this module
 * must run first (components.ts imports it before the components).
 */
// The "legacy" build: the same library with the newest JavaScript it uses filled in. The plain
// build of 6.5.438 calls Map.prototype.getOrInsertComputed (Chrome 145+) and stops with a TypeError
// on anything older, the Chromium of the e2e suite (140) included. 70 KB gz more, for a view that
// opens on every browser the Navigator itself runs on.
import * as pdfjsLib from 'pdfjs-dist/legacy/build/pdf.mjs';

(globalThis as { pdfjsLib?: unknown }).pdfjsLib = pdfjsLib;

export { pdfjsLib };
