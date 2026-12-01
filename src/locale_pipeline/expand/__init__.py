"""Turning a recurrence RULE into the occurrences that answer "is it on
tonight", always bounded, never materialised in full.

Kept apart from `parse/` on purpose: `parse.recurrence` reads text and
produces a rule, this package takes a rule and produces dated occurrences.
Neither knows where the rule came from; an RFC 5545 RRULE off an iCal feed
and a community-centre timetable cell both arrive here as the same thing.
"""
