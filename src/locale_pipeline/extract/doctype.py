"""Content-type dispatch at fetch time.

Venues publish event data as PDFs and images, not only HTML, and a server
serving either routinely mislabels it `application/octet-stream`
(seen on a real council leisure-centre site). Feeding those bytes to `lxml.html.fromstring` decodes a PDF as
mojibake and parses it as markup: it fails silently rather than loudly,
which is worse than an explicit skip.

Magic bytes are the authority. They are checked first and, when
conclusive, override whatever the `Content-Type` header or the URL claims.
The header is consulted only when the bytes are inconclusive (there is no
magic number for HTML/plain text), and a URL extension is the last resort of
the three, never the first signal trusted, since a `.pdf`-looking URL can
just as easily serve an HTML error page.
"""

from __future__ import annotations

from enum import StrEnum


class DocKind(StrEnum):
    HTML = "html"
    PDF = "pdf"
    IMAGE = "image"
    UNKNOWN = "unknown"


_PDF_MAGIC = b"%PDF-"
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_JPEG_MAGIC = b"\xff\xd8\xff"


def sniff_magic_bytes(body: bytes) -> DocKind | None:
    """`None` means inconclusive, the caller falls back to the
    `Content-Type` header, then the URL. Deliberately never guesses HTML
    from bytes alone: there is no reliable magic number for it, and
    misclassifying a non-HTML document as HTML is exactly the silent-mojibake
    failure this module exists to stop."""
    if body.startswith(_PDF_MAGIC):
        return DocKind.PDF
    if body.startswith(_PNG_MAGIC) or body.startswith(_JPEG_MAGIC):
        return DocKind.IMAGE
    return None


def _from_content_type(content_type: str | None) -> DocKind | None:
    if not content_type:
        return None
    mime = content_type.split(";", 1)[0].strip().lower()
    if mime == "application/pdf":
        return DocKind.PDF
    if mime.startswith("image/"):
        return DocKind.IMAGE
    if mime in ("text/html", "application/xhtml+xml"):
        return DocKind.HTML
    return None


def _from_url(url: str) -> DocKind | None:
    path = url.split("?", 1)[0].split("#", 1)[0].lower()
    if path.endswith(".pdf"):
        return DocKind.PDF
    if path.endswith((".png", ".jpg", ".jpeg")):
        return DocKind.IMAGE
    if path.endswith((".html", ".htm")):
        return DocKind.HTML
    return None


def classify_document(*, body: bytes, content_type: str | None = None, url: str = "") -> DocKind:
    """The single dispatch point fetch/extract code calls: magic bytes, then
    the `Content-Type` header, then the URL, each consulted only if the
    previous step was inconclusive. Returns `UNKNOWN`, never a guess,
    when none of the three signals resolve, so an unrecognised type can be
    skipped explicitly and counted, rather than handed to the HTML parser."""
    if (kind := sniff_magic_bytes(body)) is not None:
        return kind
    if (kind := _from_content_type(content_type)) is not None:
        return kind
    if (kind := _from_url(url)) is not None:
        return kind
    return DocKind.UNKNOWN
