"""Turn the user's start/finish text into coordinates.

Order of attempts (cheapest first):
  1. "lat,lng"                    -> used directly            (0 API calls)
  2. "City, ST" / "City, State"   -> local Census place table (0 API calls)
  3. anything else                -> ORS geocoding            (1 API call)
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from stations.models import Place
from stations.normalize import normalize_place, parse_state

from . import ors

_LATLNG = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$")
_ZIP = re.compile(r"\s+\d{5}(?:-\d{4})?$")
_COUNTRY = {"USA", "US", "UNITED STATES", "UNITED STATES OF AMERICA"}


@dataclass
class Location:
    query: str
    label: str
    lat: float
    lng: float
    resolved_by: str  # "coordinates" | "local_places" | "ors_geocoding"

    def as_dict(self):
        return {
            "query": self.query,
            "label": self.label,
            "lat": round(self.lat, 6),
            "lng": round(self.lng, 6),
            "resolved_by": self.resolved_by,
        }


def in_usa(lat: float, lng: float) -> bool:
    """Rough bounding boxes: lower 48, Alaska, Hawaii."""
    return (
        (24.0 <= lat <= 49.6 and -125.0 <= lng <= -66.5)
        or (51.0 <= lat <= 71.6 and -180.0 <= lng <= -129.0)
        or (18.8 <= lat <= 22.4 and -160.5 <= lng <= -154.5)
    )


def resolve(text: str) -> Location:
    text = (text or "").strip()
    if not text:
        raise ors.RoutingError("Location must not be empty.", 400)

    m = _LATLNG.match(text)
    if m:
        lat, lng = float(m.group(1)), float(m.group(2))
        if not in_usa(lat, lng):
            raise ors.RoutingError(f"'{text}' is not inside the USA (expected 'lat,lng').", 400)
        return Location(text, f"{lat:.5f}, {lng:.5f}", lat, lng, "coordinates")

    place = _lookup_place(text)
    if place:
        return Location(text, f"{place.name}, {place.state}", place.latitude, place.longitude, "local_places")

    lat, lng, label = ors.geocode(text)
    if not in_usa(lat, lng):
        raise ors.RoutingError(f"'{text}' does not resolve to a place in the USA.", 400)
    return Location(text, label, lat, lng, "ors_geocoding")


def _lookup_place(text: str):
    parts = [p.strip() for p in text.split(",") if p.strip()]
    if parts and parts[-1].upper() in _COUNTRY:
        parts = parts[:-1]
    if len(parts) != 2:
        return None
    city, state_text = parts
    state = parse_state(_ZIP.sub("", state_text))
    if not state:
        return None
    norm = normalize_place(city)
    # Exact name first, then without spaces ("La Place" -> "LAPLACE").
    return (
        Place.objects.filter(state=state, name_normalized=norm).first()
        or Place.objects.filter(state=state, name_normalized=norm.replace(" ", "")).first()
    )
