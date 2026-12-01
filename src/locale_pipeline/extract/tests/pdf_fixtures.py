"""Generates tiny PDF fixtures at test time rather than
checking in binary files. `reportlab`
(BSD, dev-only dependency, never imported by production code) is used only
here to build inputs; the code under test never imports it."""

from __future__ import annotations

import io

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Table, TableStyle

TIMETABLE_ROWS = [
    ["Activity", "Day", "Time", "Room"],
    ["Yoga", "Monday", "09:30", "Studio 2"],
    ["Pilates", "Tuesday", "18:00", "Studio 1"],
    ["Swimming Club", "Wednesday", "07:00", "Pool"],
]


def build_table_pdf(rows: list[list[str]] = TIMETABLE_ROWS, *, title: str = "Firstenburg Timetable") -> bytes:
    """A one-page PDF with a genuine ruled table (grid lines), which is what
    `pdfplumber`'s default table-detection strategy looks for."""
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4)
    styles = getSampleStyleSheet()
    table = Table(rows)
    table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.black)]))
    doc.build([Paragraph(title, styles["Title"]), table])
    return buf.getvalue()


WEEKDAY_TIMETABLE_ROWS = [
    ["", "MONDAY", "TUESDAY", "WEDNESDAY"],
    ["", "8-9am Boomer Strength", "8-9am Balance Strength", "8-9am Boomer Strength"],
    ["", "5:30-6:25pm Zumba Hollie", "5:30-6:25pm Zumba Brandy", ""],
]


def build_weekday_timetable_pdf(tables: int = 1) -> bytes:
    """A one-page PDF whose table(s) are WEEKDAY-COLUMN timetables, cells
    keyed by which column they sit in, the shape `parse.recurrence.
    timetable_cells` reads. `TIMETABLE_ROWS` above is the other shape
    (one activity per row, with its own day column) and stays as it is:
    both are real, and only this one has a grid to ground against."""
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4)
    styles = getSampleStyleSheet()
    flowables = [Paragraph("Firstenburg Group Exercise Schedule", styles["Title"])]
    for _ in range(tables):
        table = Table(WEEKDAY_TIMETABLE_ROWS)
        table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.black)]))
        flowables += [table, Paragraph("Classes in the Community Room", styles["Normal"])]
    doc.build(flowables)
    return buf.getvalue()


def build_text_pdf(text: str = "AGM Notification 7pm 17th October 2024") -> bytes:
    """A one-page PDF with plain text and no table; the text-layer path
    with nothing for `pdfplumber.extract_tables()` to find."""
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4)
    styles = getSampleStyleSheet()
    doc.build([Paragraph(text, styles["Normal"])])
    return buf.getvalue()


def build_scanned_pdf(source_pdf: bytes | None = None) -> bytes:
    """A one-page PDF carrying only a rendered IMAGE of a page, no text
    layer at all, which is the scanned-PDF case the vision path exists for.
    Built by rendering `source_pdf` (or the table fixture) to PNG with
    `pypdfium2` and re-embedding that image as the entire page, so
    `pdfplumber.extract_text()` returns empty on it."""
    from reportlab.pdfgen import canvas

    import pypdfium2 as pdfium

    source_pdf = source_pdf if source_pdf is not None else build_table_pdf()
    pdf = pdfium.PdfDocument(source_pdf)
    try:
        page_image = pdf[0].render(scale=2.0).to_pil()
    finally:
        pdf.close()

    img_buf = io.BytesIO()
    page_image.save(img_buf, format="PNG")
    img_buf.seek(0)

    out_buf = io.BytesIO()
    c = canvas.Canvas(out_buf, pagesize=A4)
    width, height = A4
    from reportlab.lib.utils import ImageReader

    c.drawImage(ImageReader(img_buf), 0, 0, width=width, height=height)
    c.save()
    return out_buf.getvalue()


def build_small_png(size: tuple[int, int] = (200, 100)) -> bytes:
    """A minimal standalone PNG image fixture; used by the vision-path
    tests that don't go via a PDF at all."""
    from PIL import Image, ImageDraw

    img = Image.new("RGB", size, color="white")
    draw = ImageDraw.Draw(img)
    draw.text((5, 5), "Yoga Mon 09:30", fill="black")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()
