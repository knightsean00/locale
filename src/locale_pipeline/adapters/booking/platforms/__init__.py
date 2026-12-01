"""The booking platforms with a reader, by widget key. Importing a reader module
here is what adds the platform; no other code names one."""

from __future__ import annotations

from locale_pipeline.adapters.booking.platforms import bookwhen, glofox, ticketsource, tickettailor
from locale_pipeline.adapters.booking.platforms.base import Platform

PLATFORMS: dict[str, Platform] = {p.key: p for p in (glofox.PLATFORM, tickettailor.PLATFORM, bookwhen.PLATFORM, ticketsource.PLATFORM)}
