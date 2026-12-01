# expand

Turns a recurrence rule into dated occurrences, always bounded by a horizon and never materialised in full. It takes a rule from either an RFC 5545 RRULE (iCal feeds) or `parse/recurrence.py` (timetables) and does not know which. Used by the ical and timetables adapters.

- `recurrence.py`: `expand_rrule`, `default_horizon` and the recurrence policy.

No make target.
