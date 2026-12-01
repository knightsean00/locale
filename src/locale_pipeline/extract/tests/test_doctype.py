"""Content-type dispatch tests. Pure,
no network, bytes are hand-built magic-number fixtures."""

from __future__ import annotations

from locale_pipeline.extract.doctype import DocKind, classify_document, sniff_magic_bytes

_PDF_BYTES = b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\nrest of a real pdf would go here"
_PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 20
_JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 20
_HTML_BYTES = b"<!doctype html><html><body>hello</body></html>"


# --- magic bytes are the authority ------------------------------------------

def test_magic_bytes_detect_pdf_regardless_of_header():
    # The real-world failure: a server sends octet-stream for a
    # genuine PDF.
    assert classify_document(body=_PDF_BYTES, content_type="application/octet-stream") == DocKind.PDF


def test_magic_bytes_detect_png():
    assert classify_document(body=_PNG_BYTES, content_type="application/octet-stream") == DocKind.IMAGE


def test_magic_bytes_detect_jpeg():
    assert classify_document(body=_JPEG_BYTES, content_type="application/octet-stream") == DocKind.IMAGE


def test_magic_bytes_override_a_lying_content_type_header():
    # A server claiming text/html for bytes that are actually a PDF, the
    # authority order means bytes win, not the header.
    assert classify_document(body=_PDF_BYTES, content_type="text/html") == DocKind.PDF


def test_sniff_magic_bytes_is_none_for_inconclusive_bytes():
    assert sniff_magic_bytes(_HTML_BYTES) is None


# --- content-type header, used only when bytes are inconclusive -------------

def test_content_type_header_resolves_html():
    assert classify_document(body=_HTML_BYTES, content_type="text/html; charset=utf-8") == DocKind.HTML


def test_content_type_header_resolves_pdf_with_no_pdf_magic_bytes():
    # Bytes alone don't confirm PDF here (truncated/odd body), so the header
    # is consulted next.
    assert classify_document(body=b"not really a pdf", content_type="application/pdf") == DocKind.PDF


def test_content_type_header_resolves_image_subtype():
    assert classify_document(body=b"???", content_type="image/webp") == DocKind.IMAGE


# --- URL extension is the last resort, never the first -----------------------

def test_url_extension_used_only_when_bytes_and_header_are_both_inconclusive():
    assert classify_document(
        body=b"unknown junk", content_type="application/octet-stream", url="https://x/schedule.pdf",
    ) == DocKind.PDF


def test_url_extension_never_overrides_conclusive_magic_bytes():
    # A `.pdf`-looking URL serving an actual PNG (or vice versa) must be
    # classified from the bytes, not the URL.
    assert classify_document(body=_PNG_BYTES, url="https://x/brochure.pdf") == DocKind.IMAGE


def test_url_extension_never_overrides_a_conclusive_content_type_header():
    assert classify_document(
        body=b"unknown junk", content_type="text/html", url="https://x/file.pdf",
    ) == DocKind.HTML


# --- unknown types are explicit, never fed to the HTML parser ---------------

def test_unrecognised_type_is_explicitly_unknown():
    assert classify_document(body=b"\x00\x01\x02\x03", content_type="application/octet-stream", url="https://x/data") \
        == DocKind.UNKNOWN


def test_empty_body_with_no_signal_is_unknown():
    assert classify_document(body=b"", content_type=None, url="") == DocKind.UNKNOWN
