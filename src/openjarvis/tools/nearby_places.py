"""Nearby places tool: OpenStreetMap search around a location (free, no key)."""

from __future__ import annotations

from typing import Any

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.k import places as _places
from openjarvis.tools._stubs import BaseTool, ToolSpec


@ToolRegistry.register("nearby_places")
class NearbyPlacesTool(BaseTool):
    """Find restaurants, cafes, pharmacies and so on near a place."""

    tool_id = "nearby_places"
    is_local = False

    def __init__(self, home: str | None = None) -> None:
        if home is None:
            try:
                from openjarvis.core.config import load_config

                home = load_config().k.location
            except Exception:
                home = _places.DEFAULT_LOCATION
        self._home = home or _places.DEFAULT_LOCATION

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="nearby_places",
            description=(
                "Find places near the user or near a named place using "
                "OpenStreetMap, closest first. Gives names, distance, cuisine "
                "and opening hours, but no ratings."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "what": {
                        "type": "string",
                        "description": (
                            "What to find, e.g. 'restaurants', 'sushi', "
                            "'pharmacy', 'cafe', 'atm'."
                        ),
                    },
                    "near": {
                        "type": "string",
                        "description": "A place name. Omit for the user's location.",
                    },
                    "radius_m": {"type": "integer", "minimum": 100, "maximum": 5000},
                },
                "required": ["what"],
                "additionalProperties": False,
            },
            category="search",
            latency_estimate=3.0,
            timeout_seconds=45.0,
            required_capabilities=["network:fetch"],
            metadata={"provider": "openstreetmap", "requires_api_key": None},
        )

    def execute(self, **params: Any) -> ToolResult:
        what = str(params.get("what", "")).strip()
        category, cuisine = _places.match_category(what)
        if category is None:
            return ToolResult(
                tool_name="nearby_places",
                content=f"Unsupported place type '{what}'. Try web_search instead.",
                success=False,
            )
        radius = int(params.get("radius_m") or _places.DEFAULT_RADIUS_M)
        try:
            centre = _places.geocode(self._home)
            near = str(params.get("near") or "").strip()
            if near:
                centre = _places.geocode(near, centre.country_code)
            found = _places.find_nearby(category, centre, radius, cuisine)
        except _places.PlacesError as exc:
            return ToolResult(
                tool_name="nearby_places", content=str(exc), success=False
            )
        if not found:
            return ToolResult(
                tool_name="nearby_places", content="No matches found.", success=True
            )
        lines = [
            f"{p.name} — {_places.spoken_distance(p.distance_m)}"
            + (f", {p.cuisine}" if p.cuisine else "")
            + (f", hours {p.opening_hours}" if p.opening_hours else "")
            for p in found
        ]
        return ToolResult(
            tool_name="nearby_places",
            content="\n".join(lines),
            success=True,
            metadata={"near": centre.name, "count": len(found)},
        )


__all__ = ["NearbyPlacesTool"]
