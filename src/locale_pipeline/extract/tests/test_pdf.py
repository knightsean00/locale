"""Pure tests for PDF text/table extraction and the text-layer-vs-scanned
heuristic. Fixtures are generated at test
time by `pdf_fixtures`, no checked-in binaries, no network."""

from __future__ import annotations

from locale_pipeline.extract.pdf import (
    extract_pdf_pages, render_page_for_prompt, render_pdf_page_to_png, render_table_for_prompt,
    timetable_units,
)

from .pdf_fixtures import (
    build_scanned_pdf, build_small_png, build_table_pdf, build_text_pdf,
    build_weekday_timetable_pdf,
)


# --- extract_pdf_pages / has_text_layer --------------------------------------

def test_table_pdf_has_a_text_layer_and_a_detected_table():
    pages = extract_pdf_pages(build_table_pdf())
    assert len(pages) == 1
    page = pages[0]
    assert page.has_text_layer
    assert len(page.tables) == 1


def test_table_rows_are_preserved_in_column_order():
    pages = extract_pdf_pages(build_table_pdf())
    table = pages[0].tables[0]
    header, yoga_row = table[0], table[1]
    assert header == ["Activity", "Day", "Time", "Room"]
    assert yoga_row == ["Yoga", "Monday", "09:30", "Studio 2"]


def test_text_only_pdf_has_a_text_layer_and_no_tables():
    pages = extract_pdf_pages(build_text_pdf("AGM Notification 7pm 17th October 2024 at the Community Hall"))
    assert pages[0].has_text_layer
    assert pages[0].tables == []
    assert "AGM Notification" in pages[0].text


def test_scanned_pdf_has_no_text_layer():
    # An image-only page (no text run at all) is exactly the heuristic's
    # target case, it must route to the vision path.
    pages = extract_pdf_pages(build_scanned_pdf())
    assert len(pages) == 1
    assert pages[0].text == ""
    assert not pages[0].has_text_layer
    assert pages[0].tables == []


def test_has_text_layer_heuristic_is_a_character_count_threshold():
    from locale_pipeline.extract.pdf import PdfPage

    assert not PdfPage(page_number=1, text="  \n ").has_text_layer
    assert not PdfPage(page_number=1, text="hi").has_text_layer
    assert PdfPage(page_number=1, text="x" * 40).has_text_layer


# --- rendering preserves table structure, doesn't flatten it -----------------

def test_render_table_for_prompt_keeps_columns_pipe_delimited():
    table = [["Activity", "Day", "Time"], ["Yoga", "Mon", "09:30"]]
    rendered = render_table_for_prompt(table)
    assert rendered == "Activity | Day | Time\nYoga | Mon | 09:30"


def test_render_page_for_prompt_puts_tables_before_trailing_text():
    pages = extract_pdf_pages(build_table_pdf())
    rendered = render_page_for_prompt(pages[0])
    table_pos = rendered.index("Yoga | Monday | 09:30 | Studio 2")
    title_pos = rendered.index("Firstenburg Timetable")
    assert table_pos < title_pos or "Firstenburg Timetable" not in rendered[table_pos:]
    # The row survives as ONE line with all four fields together, the
    # exact structure a flattened-text extraction would interleave away.
    assert "Yoga | Monday | 09:30 | Studio 2" in rendered


# --- rendering to PNG for the vision path ------------------------------------

def test_render_pdf_page_to_png_produces_a_real_png():
    png_bytes = render_pdf_page_to_png(build_table_pdf(), page_number=1)
    assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n")


def test_render_pdf_page_to_png_scale_changes_output_size():
    small = render_pdf_page_to_png(build_table_pdf(), page_number=1, scale=1.0)
    large = render_pdf_page_to_png(build_table_pdf(), page_number=1, scale=2.0)
    assert len(large) != len(small)


def test_build_small_png_fixture_is_a_real_png():
    # Sanity check on the standalone-image fixture used by the vision tests.
    assert build_small_png().startswith(b"\x89PNG\r\n\x1a\n")


# --- weekday-column timetables -----------------------

def test_each_weekday_table_is_its_own_unit_with_its_own_grid():
    # Handed two tables at once, the model extracted the first and
    # silently ignored the second, so a page is split per table, not sent
    # whole (see `timetable_units`).
    page = extract_pdf_pages(build_weekday_timetable_pdf(tables=2))[0]
    units = timetable_units(page)
    assert len(units) == 2
    assert all(len(unit.cells) == 5 for unit in units)   # 5 non-empty session cells each
    assert {cell.weekday for cell in units[0].cells} == {0, 1, 2}


def test_a_table_that_is_not_a_weekday_grid_yields_no_unit():
    # `TIMETABLE_ROWS` names the day in a COLUMN, not in the header, so there
    # is no grid to ground against and nothing here claims otherwise.
    page = extract_pdf_pages(build_table_pdf())[0]
    assert timetable_units(page) == []


def test_a_timetable_with_no_detected_table_falls_back_to_the_whole_page():
    page = extract_pdf_pages(build_text_pdf(
        "MONDAY TUESDAY WEDNESDAY THURSDAY - Flow Yoga runs 9:30-10:25am"
    ))[0]
    (unit,) = timetable_units(page)
    assert unit.cells == ()    # no grid: the model's own weekday reading stands
    assert "Flow Yoga" in unit.text
