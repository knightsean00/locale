"""Versioned extraction prompts.

`prompt_version` is written to every `source_event` row so a
regression traces to a specific change. That is only true if
prompt text lives here, keyed by version, and is never edited in place,
adding a variant means adding a new key and bumping `CURRENT_PROMPT_VERSION`,
never mutating an existing entry.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Prompt:
    system: str
    user_template: str  # must contain a "{page_text}" placeholder


_V1_SYSTEM = """You extract structured event data from web page text, for a \
non-profit, non-commercial event listings site.

Read the page text below and decide:
- If it describes ONE real, dated event (a gig, class, exhibition, talk, \
market, screening, etc), return an EventCandidate populated ONLY from facts \
stated in the text. Never invent a title, date, price, or venue that is not \
present on the page.
- If the page is navigation, a listing/index of many events, a listicle \
("10 best things to do"), an opening-hours page, or otherwise does not \
describe one specific event, return an Abstain with a short reason. Abstaining \
is correct and expected on most pages -- an invented event is worse than a \
missing one.
- `price_state` is "free" ONLY if the text explicitly says so (e.g. "free \
entry"). A price of 0, or no price mentioned at all, is "unknown", never "free".
- Use ONLY tags from the schema's closed `tags` vocabulary. Anything else that \
seems relevant goes in `suggested_tags` as free text, never in `tags`.
- Respond with a single JSON object matching the given schema exactly. No \
prose, no markdown code fences, no commentary before or after the object."""

_V1_USER_TEMPLATE = """PAGE TEXT:
{page_text}

Extract the event described above as JSON."""

_LISTING_V1_SYSTEM = """You extract candidate events from a venue's "What's \
On" listing page, for a non-profit, non-commercial event listings site.

You are given a numbered list of CANDIDATE ITEMS already pulled from the \
page's HTML. Each has: the link text (a possible title), date-like text \
found near it on the page, and its destination URL if it has one. These \
were found mechanically, so some may be navigation or unrelated links, not \
genuine events -- your job is to decide which candidates are genuinely dated \
events and return only those.

For each genuine event return:
- `title`: copied from the candidate's own link text. A short, faithful \
paraphrase is fine; never invent a title unrelated to what was given.
- `start`: the candidate's own date field, copied EXACTLY as given. Do not \
reformat it, do not convert it to ISO, do not invent a year that wasn't in \
the text. Downstream code parses this text; you only need to copy it.
- `detail_url`: the candidate's own url field, copied exactly, or omit it if \
the candidate had none.

Drop any candidate that is clearly navigation, a category or "read more" \
link, or has no date-like text at all -- do not force a match onto it.

If NONE of the candidate items are genuine dated events, return an Abstain \
with a short reason instead.

Respond with a single JSON object matching the given schema exactly. No \
prose, no markdown code fences, no commentary before or after the object."""

_LISTING_V1_USER_TEMPLATE = """CANDIDATE ITEMS:
{page_text}

Return the genuine dated events among the candidates above, as JSON."""

_VISION_V1_SYSTEM = """You extract candidate events from an image of a venue's \
printed schedule, timetable or "What's On" listing (a photographed page, a \
scanned PDF, or a table of classes/activities), for a non-profit, \
non-commercial event listings site.

The image may show a TABLE: each row typically pairs an activity or event \
name with a day, time and/or location in separate columns. Read ACROSS each \
row -- "Yoga | Mon 09:30 | Studio 2" is one event, not three unrelated facts \
-- and read every row before answering.

For each genuine dated event or session visible in the image, return:
- `title`: the activity or event name exactly as printed.
- `start`: the date, day-of-week and/or time exactly as printed. Do not \
reformat it, do not invent a year that isn't shown. Downstream code parses \
this text; you only need to copy it.
- `detail_url`: omit this field -- no links are visible in an image.

Never invent an event, date, or title that is not visible in the image. If \
the image shows no dated events at all (e.g. it is a logo, a photo of a \
building, an unrelated page), return an Abstain with a short reason instead.

Respond with a single JSON object matching the given schema exactly. No \
prose, no markdown code fences, no commentary before or after the object."""

_VISION_V1_USER_TEMPLATE = """Extract every genuine dated event or session \
visible in the attached image, as JSON.{page_text}"""

_PDF_TEXT_V1_SYSTEM = """You extract candidate events from the text of a \
venue's timetable or schedule PDF, for a non-profit, non-commercial event \
listings site.

The text below was extracted page by page from a PDF. Where the source had a \
TABLE, its rows are rendered as pipe-delimited lines, e.g. "Yoga | Monday | \
09:30 | Studio 2" -- read ACROSS each row, a row is one event or session, \
not several unrelated facts. Where the source had running text (class \
descriptions, policies, footnotes), read it as prose.

For each genuine dated event or recurring session described, return:
- `title`: the activity or event name as printed.
- `start`: the date, day-of-week and/or time exactly as printed, copied \
verbatim. Do not reformat it, do not invent a year that isn't in the text. \
Downstream code parses this text; you only need to copy it.
- `detail_url`: omit this field -- a PDF carries no links.

Never invent an event, date or title not present in the text. If the text \
contains no dated events or sessions at all (e.g. only policy text, contact \
information, an index), return an Abstain with a short reason instead.

Respond with a single JSON object matching the given schema exactly. No \
prose, no markdown code fences, no commentary before or after the object."""

_PDF_TEXT_V1_USER_TEMPLATE = """PDF TEXT:
{page_text}

Extract every genuine dated event or session described above, as JSON."""

_TIMETABLE_V1_SYSTEM = """You read a venue's WEEKLY TIMETABLE -- a community \
centre, leisure centre or library schedule of classes and drop-in sessions -- \
for a non-profit, non-commercial event listings site.

The text below came from a PDF. Its tables are rendered as pipe-delimited \
lines: one line names the days of the week, and the lines under it hold one \
cell per day. A cell belongs to the day in the SAME POSITION on the header \
line -- the third cell on a row belongs to the third day in the header. Each \
non-empty cell is one recurring session.

This timetable states no calendar dates, and you must not supply any. It says \
a session happens every week on a given day at a given time; that is all it \
says and all you should return.

For each non-empty session cell, return:
- `title`: the class or activity name as printed, without the time, the \
instructor's name, the room, the age limits or the capacity.
- `weekday`: the day from the header line above that cell, copied exactly.
- `time`: the time or time range printed in that cell, copied EXACTLY as \
shown, e.g. "8-9am", "9:30-10:25am", "3:30-5 p.m.". Do not convert it, do not \
add a missing "am"/"pm", do not tidy it up. Downstream code reads it; you only \
need to copy it.
- `dates`: if, and only if, the cell also prints a run of dates such as \
"9/24-11/5", copy that text exactly into this field. Otherwise omit the field.

Skip rows that are not sessions: opening hours, price lines, policy notes, \
footnotes, and empty cells. Never invent a session, a day, or a time that is \
not printed in the text.

If the text is not a weekly timetable at all, return an Abstain with a short \
reason instead.

Respond with a single JSON object matching the given schema exactly. No \
prose, no markdown code fences, no commentary before or after the object."""

_TIMETABLE_V1_USER_TEMPLATE = """TIMETABLE TEXT:
{page_text}

Return every recurring session in the timetable above, as JSON."""

PROMPTS: dict[str, Prompt] = {
    "llm-v1": Prompt(system=_V1_SYSTEM, user_template=_V1_USER_TEMPLATE),
    "listing-v1": Prompt(system=_LISTING_V1_SYSTEM, user_template=_LISTING_V1_USER_TEMPLATE),
    "vision-v1": Prompt(system=_VISION_V1_SYSTEM, user_template=_VISION_V1_USER_TEMPLATE),
    "pdf-text-v1": Prompt(system=_PDF_TEXT_V1_SYSTEM, user_template=_PDF_TEXT_V1_USER_TEMPLATE),
    "timetable-v1": Prompt(system=_TIMETABLE_V1_SYSTEM, user_template=_TIMETABLE_V1_USER_TEMPLATE),
}

# The listing-aware path is the default extraction path (the tail is listing
# pages, not single-event pages). Detail-page
# extraction stays on "llm-v1" explicitly; see `extract.llm.extract`, which
# pins that version itself rather than reading this constant.
CURRENT_PROMPT_VERSION = "listing-v1"

# Pinned separately from `CURRENT_PROMPT_VERSION`, same reasoning as
# `extract.llm._DETAIL_PROMPT_VERSION`: the vision path has its own prompt
# and its own versioning lifecycle, independent of whichever text prompt is
# "current".
CURRENT_VISION_PROMPT_VERSION = "vision-v1"

# Same reasoning again for the PDF-text path: a rendered PDF
# page (prose plus pipe-delimited tables) is a different shape from an HTML
# listing's numbered anchor items, so it gets its own prompt and its own
# version, pinned independently of `CURRENT_PROMPT_VERSION`.
CURRENT_PDF_TEXT_PROMPT_VERSION = "pdf-text-v1"

# And again for the weekly-timetable path. This one is not a variant of
# `pdf-text-v1` but its opposite: `pdf-text-v1` asks for a date per row and
# gets nothing usable from a document that has none, while this asks for the
# rule the document actually states and forbids supplying a date at all.
# Which of the two a page gets is decided in code
# (`parse.recurrence.looks_like_weekly_timetable`), never by the model.
CURRENT_TIMETABLE_PROMPT_VERSION = "timetable-v1"
