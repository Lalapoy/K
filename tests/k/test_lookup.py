"""Tests for K's live lookups (no network)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from openjarvis.k import lookup as lk
from openjarvis.k import places


@pytest.mark.parametrize(
    "text,category,place,best",
    [
        ("What are the best restaurants nearby?", "restaurant", "", True),
        ("K, find a pharmacy near me", "pharmacy", "", False),
        ("good sushi in Tampines", "eatery", "tampines", True),
        ("where's the nearest MRT station", "station", "", False),
        ("any cafes around Orchard Road please", "cafe", "orchard road", False),
    ],
)
def test_parse_places(text, category, place, best):
    req = lk.parse_places(text)
    assert req is not None
    assert req["category"] == category
    assert req["place"] == place
    assert req["best"] is best


@pytest.mark.parametrize(
    "text",
    ["I had food earlier", "what's the time", "tell me a joke", "what's the weather"],
)
def test_not_places(text):
    assert lk.parse_places(text) is None


def test_parse_web():
    assert lk.parse_web("search the web for flights to Bali") == "flights to bali"
    assert lk.parse_web("Look up the Apple share price") == "the apple share price"
    assert lk.parse_web("what's the latest news on the F1") is not None
    assert lk.parse_web("what's the weather right now") is None
    assert lk.parse_web("tell me a joke") is None


def _fake_places(monkeypatch, found):
    home = places.Location("Singapore", 1.29, 103.85, "sg")
    monkeypatch.setattr(places, "geocode", lambda q, cc="": home)
    monkeypatch.setattr(places, "find_nearby", lambda *a, **k: found)


def test_nearby_answer_is_spoken_directly(monkeypatch):
    _fake_places(
        monkeypatch,
        [
            places.Place("Alpha", 120),
            places.Place("Beta", 640),
            places.Place("Gamma", 1400),
        ],
    )
    res = lk.lookup("find a pharmacy near me", search=lambda q: None)
    assert res.answer == (
        "Closest to you: Alpha, 100 metres; Beta, 650 metres; and Gamma, 1.4 km."
    )


def test_best_goes_to_model_with_web(monkeypatch):
    _fake_places(monkeypatch, [places.Place("Alpha", 120, cuisine="thai")])
    seen = {}

    def search(q):
        seen["q"] = q
        return SimpleNamespace(
            success=True, content="### Top 10\nSource: x\nSummary: Alpha is great"
        )

    res = lk.lookup("best restaurants nearby", search=search)
    assert res.answer is None
    assert "Alpha (100 metres away; thai)" in res.context
    assert "Alpha is great" in res.context
    assert seen["q"] == "best restaurants in Singapore"


def test_web_failure_is_spoken(monkeypatch):
    res = lk.lookup(
        "search for cheap flights",
        search=lambda q: SimpleNamespace(success=False, content=""),
    )
    assert res.answer and "couldn't reach the web" in res.answer


def test_overpass_parse_dedupes_and_sorts():
    payload = {
        "elements": [
            {"lat": 1.30, "lon": 103.85, "tags": {"name": "Far"}},
            {
                "center": {"lat": 1.2901, "lon": 103.85},
                "tags": {"name": "Near", "cuisine": "dim_sum"},
            },
            {"lat": 1.2902, "lon": 103.85, "tags": {"name": "Near"}},
            {"lat": 1.29, "lon": 103.85, "tags": {}},
        ]
    }
    out = places._parse_elements(payload, 1.29, 103.85)
    assert [p.name for p in out] == ["Near", "Far"]
    assert out[0].cuisine == "dim sum"


def test_query_shape():
    q = places.build_overpass_query("pharmacy", 1.29, 103.85, 1500)
    assert (
        'nwr["amenity"~"^(pharmacy)$"]["name"](around:1500,1.290000,103.850000);' in q
    )
    assert 'nwr["shop"~"^(chemist)$"]' in q


def test_explicit_web_beats_places():
    seen = {}

    def search(q):
        seen["q"] = q
        return SimpleNamespace(success=True, content="Summary: Maxwell")

    res = lk.lookup("search the web for best hawker food in Singapore", search=search)
    assert seen["q"] == "best hawker food in singapore"
    assert "Maxwell" in res.context


def test_overpass_falls_back_and_remembers(monkeypatch):
    import httpx

    calls = []

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, url, data):
            calls.append(url)
            if "mail.ru" not in url:
                raise httpx.ReadTimeout("slow")
            return SimpleNamespace(
                raise_for_status=lambda: None, json=lambda: {"elements": []}
            )

    monkeypatch.setattr(httpx, "Client", FakeClient)
    urls = list(places.OVERPASS_URLS)
    monkeypatch.setattr(places, "OVERPASS_URLS", urls)
    assert places._overpass("q") == {"elements": []}
    assert "mail.ru" in urls[0]
    calls.clear()
    places._overpass("q")
    assert len(calls) == 1 and "mail.ru" in calls[0]
