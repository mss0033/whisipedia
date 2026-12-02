from wsp_api import pdftext
from wsp_api.testing.zims import tiny_pdf


def test_text_reads_as_the_refiner_reads_it() -> None:
    """The USDA canning guide's tables space their words with glyphs mapped to no character: served
    pages read "Recommended�process�time" (2026-10-17)."""
    assert pdftext.clean("Recommended�process�time") == "Recommended process time"
    assert pdftext.clean("fol￾\r\nlowing the line") == "following the line"
    assert pdftext.clean("hyphen­ated\r\nnext") == "hyphenated\nnext"


def test_pages_are_read_with_a_form_feed_between() -> None:
    assert pdftext.pdf_text(tiny_pdf(["Green beans", "Pressure canner"])) == "Green beans\fPressure canner"
    assert pdftext.pdf_text(b"not a pdf") == ""


def test_pdfium_is_entered_by_one_thread_at_a_time() -> None:
    """The archive reader runs on the NAS pool's threads while a map preview renders on another:
    pdfium allows neither, so both wait for one lock (wsp_api.pdfiumlock)."""
    import io
    import threading

    from PIL import Image

    from wsp_api.pdfiumlock import PDFIUM

    data = io.BytesIO()
    Image.new("RGB", (200, 100), (10, 20, 30)).save(data, "PDF")
    done = threading.Event()
    result: list[str] = []

    def read() -> None:
        result.append(pdftext.pdf_text(data.getvalue()))
        done.set()

    with PDFIUM:  # another thread is in pdfium (a preview being rendered)
        threading.Thread(target=read, daemon=True).start()
        assert not done.wait(0.3)  # the reader waits; before, it went in beside it
    assert done.wait(10)
    assert result == [""]  # a picture has no text; read without error once the lock was free
