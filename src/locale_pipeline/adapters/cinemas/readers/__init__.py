"""One reader per cinema website family: `(fetch, cinema, today) -> CinemaRead`."""

from __future__ import annotations

from datetime import date
from typing import Callable

from locale_pipeline.adapters.cinemas.models import Cinema, CinemaRead, Fetch
from locale_pipeline.adapters.cinemas.readers.castle import read_castle
from locale_pipeline.adapters.cinemas.readers.garden import read_garden
from locale_pipeline.adapters.cinemas.readers.genesis import read_genesis
from locale_pipeline.adapters.cinemas.readers.princecharles import read_prince_charles
from locale_pipeline.adapters.cinemas.readers.savoy import read_savoy

Reader = Callable[[Fetch, Cinema, date], CinemaRead]

READERS: dict[str, Reader] = {
    "savoy": read_savoy,
    "prince_charles": read_prince_charles,
    "genesis": read_genesis,
    "castle": read_castle,
    "garden": read_garden,
}
