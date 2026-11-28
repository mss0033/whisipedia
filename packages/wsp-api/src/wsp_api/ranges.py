"""``Range`` for files read out of ZIM archives: parsing, validators, and which types are sent how.

A recording, a film or a PDF inside an archive is read in slices through the ZIM worker pool
(:func:`wsp_api.zimread.read_slice`) and sent as it is read, so a request holds one slice, not the
entry, and a player can seek. Everything here is pure; the route is in :mod:`wsp_api.browse`.
"""

from __future__ import annotations

import hashlib
import re

# Bytes one ranged response carries at most. A player that asks for "bytes=0-" gets the first 8 MiB
# and a Content-Range saying so, and asks again. A request without a Range (a download) is sent
# whole, a chunk at a time and only as fast as it is taken: up to zimread.MAX_SEND_BYTES, one read
# turn per chunk, given up between chunks.
MAX_RANGE_BYTES = 8 * 1024 * 1024

# Types a browser plays in the page: sent ``inline`` under their own type. Any other recording or
# film (MIDI, RealAudio, AVI) is a download.
INLINE_MEDIA = frozenset(
    {
        "audio/mpeg",
        "audio/mp3",
        "audio/mp4",
        "audio/x-m4a",
        "audio/aac",
        "audio/ogg",
        "audio/opus",
        "audio/webm",
        "audio/wav",
        "audio/wave",
        "audio/x-wav",
        "audio/flac",
        "audio/x-flac",
        "video/mp4",
        "video/webm",
        "video/ogg",
    }
)
# Other files read in slices instead of whole (they are large and already compressed): downloads.
_SLICED = frozenset(
    {
        "application/pdf",
        "application/epub+zip",
        "application/zip",
        "application/x-zip-compressed",
        "application/x-rar-compressed",
        "application/vnd.rar",
        "application/x-7z-compressed",
        "application/gzip",
        "application/x-gzip",
        "application/x-tar",
        "application/x-bzip2",
        "application/x-xz",
        "application/zstd",
        "application/octet-stream",
    }
)
# What the gzip middleware must leave alone (wsp_api.app): a recording gains nothing from zlib, and a
# compressed body has no length for a player to seek by.
NEVER_COMPRESSED = ("audio/*", "video/*", *sorted(_SLICED))

# Never an asset, by rule and not by list (the list was nine exact, case-sensitive names: a ZIM entry
# typed ``Text/JavaScript`` or ``text/x-javascript``, both of which a browser runs, passed it;
# 2026-11-10 trawl, api-perf-security 04). Every JavaScript MIME type of the WHATWG list contains one
# of these words; "html" covers pages, XHTML and oddities such as ``text/fragment+html``.
_CODE_WORDS = ("javascript", "ecmascript", "jscript", "livescript")
# "html" as a type of its own, not inside another word: ``application/vnd.ms-htmlhelp`` (a .chm) is
# a download.
_HTML = re.compile(r"(?:^|[/+.,\s-])x?html(?:$|[+.,;\s-])")
_PLAIN = re.compile(r"[\x20-\x7e]{1,200}")
_BYTES_UNIT = re.compile(r"\s*bytes\s*=", re.IGNORECASE)
_CODE_TYPES = frozenset({"text/css", "application/wasm", "text/vbscript", "text/xsl"})
_TYPE = re.compile(r"[a-z0-9][a-z0-9!#$&^_.+-]{0,126}/[a-z0-9][a-z0-9!#$&^_.+-]{0,126}")
_RANGE = re.compile(r"bytes=(\d{0,18})-(\d{0,18})", re.IGNORECASE)


def kind_of(mimetype: str) -> str:
    """The type without parameters, lower case (``Text/HTML; charset=x`` is ``text/html``)."""
    return mimetype.split(";", 1)[0].strip().lower()


def is_code(kind: str) -> bool:
    """A page, a script or a stylesheet: never served from an archive at our origin. ``kind`` is
    :func:`kind_of`'s."""
    return kind in _CODE_TYPES or any(word in kind for word in _CODE_WORDS) or _HTML.search(kind) is not None


def is_plain(mimetype: str) -> bool:
    """Printable ASCII only: safe to send as a header value as it stands."""
    return _PLAIN.fullmatch(mimetype) is not None


def is_byte_range(header: str) -> bool:
    """A ``Range`` in bytes. Any other unit is ignored, as RFC 9110 says: the whole file is sent."""
    return _BYTES_UNIT.match(header) is not None


def is_xml(kind: str) -> bool:
    """XML other than an SVG picture: sent as bytes of no type, so no browser reads it as a document."""
    if kind == "image/svg+xml":
        return False
    return kind in ("text/xml", "application/xml") or kind.endswith("+xml")


def is_sliced(kind: str) -> bool:
    """Read in slices and sent with ``Range`` support (recordings, films, PDFs, compressed files)."""
    return kind.startswith(("audio/", "video/")) or kind in _SLICED


def sent_type(kind: str) -> str:
    """The ``Content-Type`` for a file that is not a picture: its own type when that is a plain type
    name, else ``application/octet-stream`` (XML, or whatever an archive wrote there)."""
    if is_xml(kind) or _TYPE.fullmatch(kind) is None:
        return "application/octet-stream"
    return kind


def disposition(kind: str) -> str:
    return "inline" if kind == "application/pdf" or kind in INLINE_MEDIA else "attachment"


def etag_of(archive: str, path: str, size: int) -> str:
    """A strong validator: the archive's own identity (its UUID), the entry and its size. The same
    bytes always answer under it, and a new release of the archive has another UUID."""
    digest = hashlib.sha256(f"{archive}\0{path}\0{size}".encode("utf-8", "surrogatepass")).hexdigest()
    return f'"{digest[:32]}"'


def none_match(header: str | None, etag: str) -> bool:
    """``If-None-Match`` names this representation (weak comparison, as the header asks)."""
    if header is None:
        return False
    tags = [t.strip() for t in header.split(",")]
    return "*" in tags or any(t.removeprefix("W/") == etag for t in tags)


def if_range_holds(header: str | None, etag: str) -> bool:
    """A ``Range`` may be honoured: there is no ``If-Range``, or it is exactly our validator (strong
    comparison; a date never matches: these files carry no ``Last-Modified``)."""
    return header is None or header.strip() == etag


class Unsatisfiable(ValueError):  # noqa: N818 - the HTTP name (416 Range Not Satisfiable)
    """The ``Range`` header cannot be answered for this file (HTTP 416)."""


def parse_range(header: str, size: int, cap: int = MAX_RANGE_BYTES) -> tuple[int, int]:
    """``(start, length)`` for a ``Range`` header on a file of ``size`` bytes, at most ``cap`` long.

    One byte range only: ``bytes=a-b``, ``bytes=a-`` or ``bytes=-n``. Several ranges, a range that
    starts at or past the end, ``a > b`` and anything malformed raise
    :class:`Unsatisfiable`: nothing here builds ``multipart/byteranges``, and a strict answer costs
    no read. ``b`` past the end is cut to the end (RFC 9110)."""
    m = _RANGE.fullmatch(header.strip())
    if m is None or size <= 0:
        raise Unsatisfiable(header)
    first, last = m.group(1), m.group(2)
    if not first:
        if not last or int(last) == 0:
            raise Unsatisfiable(header)
        start = max(0, size - int(last))
        end = size - 1
    else:
        start = int(first)
        end = min(int(last), size - 1) if last else size - 1
    if start >= size or start > end:
        raise Unsatisfiable(header)
    return start, min(end - start + 1, cap)
