"""Read-only GraphQL requests against Sportas's public-site API.

Both queries are the ones the public site's own bundle sends, cut down to
game-level fields. No player, user or host field is ever selected. The API
answers GET as well as POST, so the shared GET-only fetcher is enough.
"""

from __future__ import annotations

import json
from urllib.parse import urlencode

GRAPHQL_URL = "https://api.sportas.co.uk/graphql"
SITE_URL = "https://sportas.co.uk"

PAGE_SIZE = 50

GAME_FIELDS = """
  id
  listingId
  title
  description
  started_at
  ended_at
  price
  skill
  number_of_players
  sport { name }
  location { name latitude longitude }
  is_approved
  is_rejected
  disabled
"""

SEARCH_GAMES_QUERY = f"""
query SEARCH_GAMES($filters: GamesFilters, $first: Int!, $cursor: Int) {{
  paginatedGames: games(input: {{ filters: $filters, first: $first, cursor: $cursor }}) {{
    pageInfo {{ endCursor hasNextPage }}
    games: nodes {{ {GAME_FIELDS} }}
  }}
}}
"""

CITIES_QUERY = """
query GetCities {
  cities: getCities(onlyActive: true) { id active name slug }
}
"""


def request_url(query: str, variables: dict | None = None) -> str:
    params = {"query": query}
    if variables:
        params["variables"] = json.dumps(variables, separators=(",", ":"))
    return f"{GRAPHQL_URL}?{urlencode(params)}"


def games_url(city_id: int, *, cursor: int | None = None, first: int = PAGE_SIZE) -> str:
    variables: dict = {"first": first, "filters": {"cityId": city_id}}
    if cursor is not None:
        variables["cursor"] = cursor
    return request_url(SEARCH_GAMES_QUERY, variables)


def game_page_url(game_id: int | str) -> str:
    return f"{SITE_URL}/games/{game_id}"


def parse_response(body: bytes) -> dict:
    """The `data` object; a GraphQL error or a missing `data` raises."""
    payload = json.loads(body)
    if payload.get("errors") or not isinstance(payload.get("data"), dict):
        raise ValueError(f"GraphQL error: {str(payload.get('errors'))[:200]}")
    return payload["data"]
