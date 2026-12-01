"""Stage 1: the `source_event` -> `event` + `event_occurrence` projection.

`event`'s own DDL calls itself a pure projection of `event_source_link` +
`source_event.payload` + `event_override` (db/migrations/00006_event.sql),
this package is that projection, implemented in Python rather than plpgsql
(the field-precedence rules need unit tests and will grow; see
`recompute.py`'s module docstring).

Dedup (fuzzy blocking/scoring/merge) is Stage 2 and lives elsewhere; Stage 1
only links what's already unambiguous; exact source-native ids
(`match_method='exact_id'`), so this package must never make Stage 2 harder:
every merge decision it makes here (an `event_source_link` row) must stay
sound once fuzzy matching also starts writing to the same tables.
"""
