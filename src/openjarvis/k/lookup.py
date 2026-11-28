"""Live lookups K does before (or instead of) asking the language model.

A small local model can't reliably decide to call tools, so obvious requests
are spotted here with plain patterns:

* "restaurants near me", "best sushi in Tampines", "find a pharmacy" ->
  OpenStreetMap (free, no account) via :mod:`openjarvis.k.places`.
* "search the web for ...", "look up ...", "latest news on ..." ->
  the built-in ``web_search`` tool (free tiers, no account).

A plain "what's nearby" answer is spoken straight from the map data. Anything
that needs judgement ("best", web questions) is handed to the model as
context with an instruction to answer in at most two sentences.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, Callable, Optional

from openjarvis.k import places as _places

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class LookupResult:
    """``answer`` is spoken as is; otherwise ``context`` goes to the model."""

    answer: Optional[str] = None
    context: Optional[str] = None


_HERE = (
    r"near me|nearby|near here|around here|around me|close by|close to me|"
    r"in the area|in my area|round here|walking distance"
)
_HERE_RE = re.compile(rf"\b(?:{_HERE})\b")
_PLACE_RE = re.compile(
    r"\b(?:near|around|in|at|close to|by)\s+(?!me\b|here\b|the area\b|my area\b)"
    r"([a-z0-9][a-z0-9 '&.-]{1,60}?)\s*(?:\b(?:tonight|today|now|please|open)\b.*)?$"
)
_FIND_RE = re.compile(
    r"^(?:find|show|list|recommend|suggest|any|where(?:'s| is| are| can)|"
    r"what(?:'s| is| are)|are there|is there|i need|i want|i'm looking for|"
    r"looking for|best|good|nearest|closest|top)\b"
)
_BEST_RE = re.compile(r"\b(?:best|good|great|top|recommend|nice|popular|worth)\b")
_NEAREST_RE = re.compile(r"\b(?:nearest|closest)\b")

_WEB_RE = re.compile(
    r"^(?:(?:can you |could you |please )?(?:search|look)(?: up)?"
    r"(?: the web| online| the internet| on google| google)?(?: for)?|"
    r"google|look up|find out|check online(?: for)?)\s+(.+)$"
)
_FRESH_RE = re.compile(
    r"\b(?:latest|news|headlines|this week|right now|currently|who won|"
    r"score of|results? of|release date|price of|stock price)\b"
)
_NOT_WEB_RE = re.compile(r"\b(?:weather|forecast|rain|temperature|time|timer|remind)\b")

_MAX_SNIPPET = 280
_MAX_RESULTS = 4


def _clean(text: str) -> str:
    text = text.lower().strip()
    text = re.sub(r"^(?:hey |ok |okay |hi )?(?:k|kay)[,.!]?\s+", "", text)
    text = re.sub(r"^(?:please|can you|could you|would you)\s+", "", text)
    text = re.sub(r"[?!.]+$", "", text)
    return re.sub(r"\s+", " ", text).strip()


def parse_places(text: str) -> Optional[dict[str, Any]]:
    """Spot a nearby-places request. Returns its parts, or None."""
    cleaned = _clean(text)
    category, cuisine = _places.match_category(cleaned)
    if category is None:
        return None
    here = bool(_HERE_RE.search(cleaned))
    place_match = None if here else _PLACE_RE.search(cleaned)
    place = place_match.group(1).strip() if place_match else ""
    # "a good place for dinner" without a location still counts if it starts
    # like a request; "I had food" doesn't.
    if not (here or place or _FIND_RE.match(cleaned) or _NEAREST_RE.search(cleaned)):
        return None
    return {
        "category": category,
        "cuisine": cuisine,
        "place": place,
        "best": bool(_BEST_RE.search(cleaned)) and not _NEAREST_RE.search(cleaned),
        "query": cleaned,
    }


def parse_web(text: str) -> Optional[str]:
    """Spot an explicit or obviously-current web question. Returns the query."""
    cleaned = _clean(text)
    match = _WEB_RE.match(cleaned)
    if match:
        return match.group(1).strip()
    if _FRESH_RE.search(cleaned) and not _NOT_WEB_RE.search(cleaned):
        return cleaned
    return None


def _web_results(query: str, search: Callable[[str], Any]) -> str:
    result = search(query)
    content = getattr(result, "content", "") or ""
    if not getattr(result, "success", False) or not content.strip():
        return ""
    lines = []
    for block in re.split(r"\n\s*---\s*\n", content)[:_MAX_RESULTS]:
        block = re.sub(r"(?m)^#+\s*", "", block)
        block = re.sub(r"(?m)^Source:.*$", "", block)
        block = re.sub(r"\s+", " ", block).strip()
        if block:
            lines.append("- " + block[:_MAX_SNIPPET])
    return "\n".join(lines)


def _default_search(query: str) -> Any:
    from openjarvis.tools.web_search import WebSearchTool

    return WebSearchTool(max_results=_MAX_RESULTS).execute(query=query)


def _instruction(source: str) -> str:
    return (
        f"[Live {source} for the request above. Use them to answer in at most two "
        "short spoken sentences, naming one to three options. No lists, URLs or "
        "Markdown. If they don't answer it, say so briefly.]"
    )


def _place_line(p: _places.Place) -> str:
    extra = ", ".join(
        x for x in (p.cuisine, p.opening_hours and f"hours {p.opening_hours}") if x
    )
    away = f"{_places.spoken_distance(p.distance_m)} away"
    return f"- {p.name} ({away}; {extra})" if extra else f"- {p.name} ({away})"


def _spoken_list(found: list[_places.Place]) -> str:
    named = [f"{p.name}, {_places.spoken_distance(p.distance_m)}" for p in found[:3]]
    if len(named) == 1:
        return named[0]
    return "; ".join(named[:-1]) + "; and " + named[-1]


def lookup(
    text: str,
    home: str = _places.DEFAULT_LOCATION,
    *,
    search: Callable[[str], Any] = _default_search,
) -> Optional[LookupResult]:
    """Run the live lookup ``text`` asks for, or return None if it isn't one."""
    explicit_web = _WEB_RE.match(_clean(text)) is not None
    request = None if explicit_web else parse_places(text)
    if request is not None:
        return _places_lookup(request, home, search)
    query = parse_web(text)
    if query is not None:
        snippets = _web_results(query, search)
        if not snippets:
            return LookupResult(
                answer="I couldn't reach the web just now, sir. Try again in a moment."
            )
        return LookupResult(
            context=(
                f"Web results for '{query}':\n{snippets}\n"
                + _instruction("web results")
            )
        )
    return None


def _places_lookup(
    request: dict[str, Any], home: str, search: Callable[[str], Any]
) -> LookupResult:
    try:
        centre = _places.geocode(home)
        if request["place"]:
            centre = _places.geocode(request["place"], centre.country_code)
        found = _places.find_nearby(
            request["category"], centre, cuisine=request["cuisine"]
        )
    except _places.PlacesError as exc:
        logger.info("Places lookup failed: %s", exc)
        return LookupResult(answer=str(exc))

    where = request["place"].title() if request["place"] else "you"
    if not found:
        return LookupResult(answer=f"I couldn't find any on the map near {where}, sir.")
    if not request["best"]:
        return LookupResult(answer=f"Closest to {where}: {_spoken_list(found)}.")

    # "Best" needs opinions, which the map doesn't have: add web results.
    area = request["place"] or home
    web_query = re.sub(r"\s+", " ", _HERE_RE.sub(" ", request["query"])).strip()
    if not request["place"]:
        web_query += f" in {area}"
    snippets = _web_results(web_query, search)
    context = "Places on the map near " + (request["place"] or home) + ":\n"
    context += "\n".join(_place_line(p) for p in found)
    if snippets:
        context += f"\nWhat reviews on the web say:\n{snippets}"
    return LookupResult(context=f"{context}\n{_instruction('map and web results')}")


__all__ = ["LookupResult", "lookup", "parse_places", "parse_web"]
