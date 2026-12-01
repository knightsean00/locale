"""PDF ingestion: text-layer-vs-scanned routing and column-preserving table
rendering.

Licence. This project takes attribution/licensing seriously (e.g. the
CAMRA sub-licence). `pdfplumber` (MIT, wraps `pdfminer.six`, also MIT/BSD-ish
permissive) does text and table extraction; `pypdfium2` renders pages to
images for the vision path. `pypdfium2` is deliberately used instead of
PyMuPDF: PyMuPDF is AGPL, which is incompatible with a project that links it
into anything distributed, whereas `pypdfium2` wraps Google's `pdfium` and is
dual-licensed Apache-2.0/BSD-3-Clause.

A timetable's meaning is in its columns. "Yoga | Mon 09:30 | Studio 2" is
three related facts; flattened text extraction reads left-to-right then
top-to-bottom across a whole page and interleaves unrelated rows, the same
mistake `trafilatura` made on HTML listing pages (it left
"null" titles). `pdfplumber`'s table detection is used where it finds a table, and
tables are rendered as pipe-delimited rows so column membership survives into
the prompt, rather than being flattened into prose alongside `extract_text()`.
"""

from __future__ import annotations

import io
from dataclasses import dataclass, field

import pdfplumber
import pypdfium2 as pdfium

from locale_pipeline.parse.recurrence import (
    TimetableCell, looks_like_weekly_timetable, timetable_cells,
)

# Below this many extractable characters, a page is treated as scanned (no
# usable text layer) and routed to the vision path instead. Not calibrated
# against a labelled scanned-vs-text corpus, there isn't one yet, but
# chosen so a page carrying even a sparse heading and a couple of table rows
# clears it comfortably, while an actually-scanned page with zero OCR
# returns an empty or near-empty string and does not.
MIN_TEXT_CHARS_PER_PAGE = 40


@dataclass(frozen=True)
class PdfPage:
    """One page's extracted content, text and tables kept separate rather
    than pre-flattened, `render_page_for_prompt` decides how to recombine
    them."""
    page_number: int  # 1-based, matches pypdfium2/PDF-native page numbering
    text: str
    tables: list[list[list[str | None]]] = field(default_factory=list)

    @property
    def has_text_layer(self) -> bool:
        """The text-layer-vs-scanned heuristic."""
        return len(self.text.strip()) >= MIN_TEXT_CHARS_PER_PAGE


def extract_pdf_pages(data: bytes) -> list[PdfPage]:
    """One `PdfPage` per page: extracted text AND any detected tables. Pure
    over bytes already in memory; no fetching here."""
    pages: list[PdfPage] = []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for i, page in enumerate(pdf.pages, start=1):
            text = page.extract_text() or ""
            tables = [t for t in (page.extract_tables() or []) if t]
            pages.append(PdfPage(page_number=i, text=text, tables=tables))
    return pages


def render_table_for_prompt(table: list[list[str | None]]) -> str:
    """One pipe-delimited line per table row; preserves which cell belongs
    to which column, unlike `pdfplumber.extract_text()`'s reading order,
    which is exactly the flattening this module exists to avoid."""
    lines = []
    for row in table:
        cells = [(c or "").strip().replace("\n", " ") for c in row]
        lines.append(" | ".join(cells))
    return "\n".join(lines)


def render_page_for_prompt(page: PdfPage) -> str:
    """Tables first, in their preserved row/column shape, then any
    remaining running text (captions, policy footnotes); a timetable page
    is mostly table, and appending prose after it doesn't corrupt the
    columns above."""
    parts = [
        f"[table {i}]\n{render_table_for_prompt(table)}"
        for i, table in enumerate(page.tables, start=1)
    ]
    if page.text.strip():
        parts.append(page.text.strip())
    return "\n\n".join(parts)


def render_pdf_pages_for_prompt(pages: list[PdfPage]) -> str:
    return "\n\n".join(
        f"--- page {p.page_number} ---\n{render_page_for_prompt(p)}" for p in pages
    )


@dataclass(frozen=True)
class TimetableUnit:
    """One weekday-column timetable and the grid behind it: the text a model
    call gets, and the cells the guards ground that call's answers in."""
    text: str
    cells: tuple[TimetableCell, ...]


def timetable_units(page: PdfPage) -> list[TimetableUnit]:
    """One unit per weekday-column table on the page, NOT one per page.

    The reason this function exists: a page can hold two tables (e.g. a
    group-exercise page with an Aerobics/Dance Studio table, then a Community
    Room table). Handed both at once inside one page render, a small model
    extracted every session from the first and none from the second: it
    stopped at the blank line, well inside its completion budget, so no
    truncation signal fired and nothing looked wrong. Splitting per table also narrows each call's grid to the table it
    came from, so a title can no longer ground itself in a cell from a
    different table that happens to share a time.

    A page with no detected table but weekday-shaped text falls back to one
    unit over the whole page, with no grid; the guards then keep the
    model's own weekday reading (see `extract.guards.apply_timetable_guards`).
    """
    units = [
        TimetableUnit(text=render_table_for_prompt(table), cells=cells)
        for table in page.tables
        if (cells := timetable_cells(table))
    ]
    if units:
        return units
    if looks_like_weekly_timetable(page.text):
        return [TimetableUnit(text=page.text, cells=())]
    return []


def render_pdf_page_to_png(data: bytes, page_number: int, *, scale: float = 2.0) -> bytes:
    """Render one 1-based PAGE to PNG via `pypdfium2` (see module docstring
    for why not PyMuPDF). `scale` is a pdfium render scale (1.0 == 72 DPI);
    the vision path's own downscale-to-max-dimension happens afterwards in
    `extract.vision`, kept separate so callers wanting the two
    self-consistency passes at different fidelities only vary this number."""
    pdf = pdfium.PdfDocument(data)
    try:
        page = pdf[page_number - 1]
        bitmap = page.render(scale=scale)
        pil_image = bitmap.to_pil()
        buf = io.BytesIO()
        pil_image.save(buf, format="PNG")
        return buf.getvalue()
    finally:
        pdf.close()
