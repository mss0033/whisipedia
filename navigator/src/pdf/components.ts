/** The pdf.js viewer components, evaluated after lib.ts has put the library where they look. */
import './lib.ts';

export {
  EventBus,
  FindState,
  PDFFindController,
  PDFLinkService,
  PDFViewer,
} from 'pdfjs-dist/legacy/web/pdf_viewer.mjs';
