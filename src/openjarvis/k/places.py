"""Find places near a location with free OpenStreetMap services.

Geocoding uses Nominatim and the place search uses the Overpass API. Both are
free and need no account. Their usage policies ask for an identifying
User-Agent, at most one Nominatim request a second, and caching of repeated
lookups, so this module throttles and caches.
"""

from __future__ import annotations

import logging
import math
import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Optional

logger = logging.getLogger(__name__)

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
# Public Overpass servers, tried in order. The main one is often overloaded,
# so each gets a short timeout and the one that answers is tried first next
# time.
OVERPASS_URLS = [
    "https://overpass-api.de/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
]
_OVERPASS_TIMEOUT_S = 12.0
USER_AGENT = "K-assistant/1.0 (personal voice assistant built on OpenJarvis)"
DEFAULT_LOCATION = "Singapore"
DEFAULT_RADIUS_M = 1500
_TIMEOUT_S = 20.0

# category -> list of (OSM key, value regex). Several entries are OR'd.
CATEGORIES: dict[str, list[tuple[str, str]]] = {
    "restaurant": [("amenity", "restaurant")],
    "food": [("amenity", "restaurant|food_court|fast_food|cafe")],
    "eatery": [("amenity", "restaurant|fast_food|food_court")],
    "hawker": [("amenity", "food_court|marketplace")],
    "fast_food": [("amenity", "fast_food")],
    "cafe": [("amenity", "cafe")],
    "bar": [("amenity", "bar|pub|biergarten")],
    "bakery": [("shop", "bakery")],
    "dessert": [("shop", "ice_cream|pastry|confectionery"), ("amenity", "ice_cream")],
    "supermarket": [("shop", "supermarket|convenience")],
    "pharmacy": [("amenity", "pharmacy"), ("shop", "chemist")],
    "clinic": [("amenity", "clinic|doctors")],
    "hospital": [("amenity", "hospital")],
    "atm": [("amenity", "atm")],
    "bank": [("amenity", "bank")],
    "petrol": [("amenity", "fuel")],
    "parking": [("amenity", "parking")],
    "gym": [("leisure", "fitness_centre|sports_centre")],
    "park": [("leisure", "park")],
    "mall": [("shop", "mall|department_store")],
    "cinema": [("amenity", "cinema")],
    "hotel": [("tourism", "hotel|hostel")],
    "museum": [("tourism", "museum|gallery")],
    "attraction": [("tourism", "attraction|viewpoint|zoo|theme_park")],
    "station": [("railway", "station"), ("public_transport", "station")],
    "toilet": [("amenity", "toilets")],
}

# Words people say -> category. Checked longest first.
CATEGORY_WORDS: dict[str, str] = {
    "restaurants": "restaurant",
    "restaurant": "restaurant",
    "places to eat": "food",
    "place to eat": "food",
    "somewhere to eat": "food",
    "food": "food",
    "dinner": "restaurant",
    "lunch": "food",
    "breakfast": "cafe",
    "brunch": "cafe",
    "hawker centres": "hawker",
    "hawker centre": "hawker",
    "hawker centers": "hawker",
    "hawker center": "hawker",
    "hawker": "hawker",
    "food courts": "hawker",
    "food court": "hawker",
    "fast food": "fast_food",
    "cafes": "cafe",
    "cafe": "cafe",
    "coffee shops": "cafe",
    "coffee shop": "cafe",
    "coffee": "cafe",
    "bars": "bar",
    "bar": "bar",
    "pubs": "bar",
    "pub": "bar",
    "drinks": "bar",
    "bakeries": "bakery",
    "bakery": "bakery",
    "dessert": "dessert",
    "desserts": "dessert",
    "ice cream": "dessert",
    "supermarkets": "supermarket",
    "supermarket": "supermarket",
    "grocery store": "supermarket",
    "groceries": "supermarket",
    "convenience store": "supermarket",
    "pharmacies": "pharmacy",
    "pharmacy": "pharmacy",
    "chemist": "pharmacy",
    "clinics": "clinic",
    "clinic": "clinic",
    "doctor": "clinic",
    "gp": "clinic",
    "hospitals": "hospital",
    "hospital": "hospital",
    "atms": "atm",
    "atm": "atm",
    "cash machine": "atm",
    "banks": "bank",
    "bank": "bank",
    "petrol station": "petrol",
    "petrol": "petrol",
    "gas station": "petrol",
    "car park": "parking",
    "carpark": "parking",
    "parking": "parking",
    "gyms": "gym",
    "gym": "gym",
    "parks": "park",
    "park": "park",
    "malls": "mall",
    "mall": "mall",
    "shopping centre": "mall",
    "shopping center": "mall",
    "cinemas": "cinema",
    "cinema": "cinema",
    "movie theatre": "cinema",
    "hotels": "hotel",
    "hotel": "hotel",
    "museums": "museum",
    "museum": "museum",
    "things to do": "attraction",
    "attractions": "attraction",
    "mrt station": "station",
    "mrt": "station",
    "train station": "station",
    "toilets": "toilet",
    "toilet": "toilet",
}

# Cuisine words narrow restaurants by OSM's ``cuisine`` tag.
CUISINES: dict[str, str] = {
    "sushi": "sushi|japanese",
    "japanese": "japanese|sushi|ramen",
    "ramen": "ramen|japanese",
    "korean": "korean",
    "chinese": "chinese|cantonese|dim_sum|szechuan",
    "dim sum": "dim_sum|cantonese|chinese",
    "thai": "thai",
    "vietnamese": "vietnamese",
    "indian": "indian",
    "malay": "malay|malaysian",
    "indonesian": "indonesian",
    "italian": "italian|pizza",
    "pizza": "pizza|italian",
    "burger": "burger",
    "burgers": "burger",
    "mexican": "mexican",
    "western": "western|american|steak_house|burger",
    "steak": "steak_house",
    "seafood": "seafood",
    "vegetarian": "vegetarian|vegan",
    "vegan": "vegan|vegetarian",
    "french": "french",
    "western food": "western|american",
}


@dataclass(frozen=True)
class Location:
    name: str
    lat: float
    lon: float
    country_code: str = ""


@dataclass(frozen=True)
class Place:
    name: str
    distance_m: float
    kind: str = ""
    cuisine: str = ""
    opening_hours: str = ""
    address: str = ""


class PlacesError(RuntimeError):
    """A lookup failed; the message is safe to show the user."""


_lock = threading.Lock()
_last_nominatim = 0.0
_geocode_cache: dict[tuple[str, str], Location] = {}


def _http() -> Any:
    import httpx

    return httpx.Client(timeout=_TIMEOUT_S, headers={"User-Agent": USER_AGENT})


def geocode(query: str, country_code: str = "") -> Location:
    """Look a place name up with Nominatim (cached, max 1 request/second)."""
    global _last_nominatim
    key = (query.strip().lower(), country_code)
    cached = _geocode_cache.get(key)
    if cached is not None:
        return cached
    params = {"q": query, "format": "jsonv2", "limit": "1", "addressdetails": "1"}
    if country_code:
        params["countrycodes"] = country_code
    with _lock:
        wait = 1.0 - (time.monotonic() - _last_nominatim)
        if wait > 0:
            time.sleep(wait)
        try:
            with _http() as client:
                resp = client.get(NOMINATIM_URL, params=params)
                resp.raise_for_status()
                rows = resp.json()
        except Exception as exc:  # network, HTTP, JSON
            logger.info("Nominatim lookup for %r failed: %s", query, exc)
            raise PlacesError("I couldn't reach the map service just now.") from exc
        finally:
            _last_nominatim = time.monotonic()
    if not rows:
        raise PlacesError(f"I couldn't find anywhere called {query}.")
    row = rows[0]
    address = row.get("address") or {}
    loc = Location(
        name=str(row.get("name") or query),
        lat=float(row["lat"]),
        lon=float(row["lon"]),
        country_code=str(address.get("country_code", "")),
    )
    _geocode_cache[key] = loc
    return loc


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in metres."""
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def build_overpass_query(
    category: str, lat: float, lon: float, radius_m: int, cuisine: str = ""
) -> str:
    filters = CATEGORIES[category]
    cuisine_filter = f'["cuisine"~"{cuisine}",i]' if cuisine else ""
    parts = [
        f'nwr["{k}"~"^({v})$"]["name"]{cuisine_filter}'
        f"(around:{int(radius_m)},{lat:.6f},{lon:.6f});"
        for k, v in filters
    ]
    return f"[out:json][timeout:10];({''.join(parts)});out center tags 60;"


def _parse_elements(payload: dict[str, Any], lat: float, lon: float) -> list[Place]:
    places: dict[str, Place] = {}
    for el in payload.get("elements", []):
        tags = el.get("tags") or {}
        name = tags.get("name:en") or tags.get("name")
        if not name:
            continue
        plat = el.get("lat", (el.get("center") or {}).get("lat"))
        plon = el.get("lon", (el.get("center") or {}).get("lon"))
        if plat is None or plon is None:
            continue
        street = " ".join(
            p for p in (tags.get("addr:housenumber"), tags.get("addr:street")) if p
        )
        place = Place(
            name=str(name),
            distance_m=distance_m(lat, lon, float(plat), float(plon)),
            kind=str(
                tags.get("amenity")
                or tags.get("shop")
                or tags.get("leisure")
                or tags.get("tourism")
                or ""
            ),
            cuisine=str(tags.get("cuisine", "")).replace("_", " ").replace(";", ", "),
            opening_hours=str(tags.get("opening_hours", "")),
            address=street,
        )
        key = place.name.lower()
        if key not in places or place.distance_m < places[key].distance_m:
            places[key] = place
    return sorted(places.values(), key=lambda p: p.distance_m)


def _overpass(query: str) -> dict[str, Any]:
    """POST ``query`` to the first Overpass server that answers."""
    import httpx

    timeout = httpx.Timeout(_OVERPASS_TIMEOUT_S, connect=5.0)
    for url in list(OVERPASS_URLS):
        try:
            with httpx.Client(
                timeout=timeout, headers={"User-Agent": USER_AGENT}
            ) as client:
                resp = client.post(url, data={"data": query})
                resp.raise_for_status()
                payload = resp.json()
        except Exception as exc:
            logger.info("Overpass server %s failed: %s", url, exc)
            continue
        if url != OVERPASS_URLS[0]:
            OVERPASS_URLS.remove(url)
            OVERPASS_URLS.insert(0, url)
        return payload
    raise PlacesError("The map service didn't answer just now.")


def find_nearby(
    category: str,
    near: Location,
    radius_m: int = DEFAULT_RADIUS_M,
    cuisine: str = "",
    limit: int = 5,
) -> list[Place]:
    """Places of ``category`` around ``near``, closest first.

    Widens the radius once (to 3x) when nothing is found.
    """
    if category not in CATEGORIES:
        raise PlacesError(f"I don't know how to search for {category} yet.")
    for radius in (radius_m, radius_m * 3):
        query = build_overpass_query(category, near.lat, near.lon, radius, cuisine)
        payload = _overpass(query)
        found = _parse_elements(payload, near.lat, near.lon)
        if found:
            return found[:limit]
    return []


def spoken_distance(metres: float) -> str:
    if metres < 950:
        return f"{int(round(metres / 50.0) * 50) or 50} metres"
    return f"{metres / 1000:.1f} km"


def match_category(text: str) -> tuple[Optional[str], str]:
    """Return (category, cuisine regex) named in ``text``, if any."""
    lowered = f" {text.lower()} "
    cuisine = ""
    for word in sorted(CUISINES, key=len, reverse=True):
        if re.search(rf"\b{re.escape(word)}\b", lowered):
            cuisine = CUISINES[word]
            break
    for word in sorted(CATEGORY_WORDS, key=len, reverse=True):
        if re.search(rf"\b{re.escape(word)}\b", lowered):
            category = CATEGORY_WORDS[word]
            if cuisine and category in ("food", "restaurant", "fast_food"):
                category = "eatery"
            return category, cuisine
    if cuisine:
        return "eatery", cuisine
    return None, ""


__all__ = [
    "CATEGORIES",
    "DEFAULT_LOCATION",
    "Location",
    "Place",
    "PlacesError",
    "find_nearby",
    "geocode",
    "match_category",
    "spoken_distance",
]
