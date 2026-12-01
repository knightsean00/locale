# parse

Deterministic, model-free normalisation of text a source publishes. Dates and weekday/time rules are parsed in code and never taken from the LLM. Fed by extracted candidates; its output (dates, recurrence rules) goes to `expand/` and to the adapters that persist observations.

- `dates.py`: date and date-range phrases to dates.
- `recurrence.py`: "MONDAY, 9:30-10:25am" style timetable cells to a recurrence rule.

No make target.
