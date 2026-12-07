"""Thin client for OpenRouteService (https://openrouteservice.org).

Uses the api.heigit.org host (api.openrouteservice.org was retired on
2026-11-24 and now answers 410 Gone).

* ``directions`` - ONE call returns the full route line and its distance.
* ``geocode``    - only used when a location isn't "City, ST" or "lat,lng".
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass

import numpy as np
import requests
from django.conf import settings

logger = logging.getLogger("routing")

# One keep-alive session per thread: reusing the HTTPS connection saves a TLS
# handshake (~100-200 ms) per call, and requests.Session isn't guaranteed to be
# thread-safe, so threads don't share one.
_local = threading.local()


def _session() -> requests.Session:
    if not hasattr(_local, "session"):
        _local.session = requests.Session()
    return _local.session


class RoutingError(Exception):
    """Raised for routing/geocoding failures. ``status`` is the HTTP status
    our API should return."""

    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.message = message
        self.status = status


@dataclass
class Route:
    coordinates: np.ndarray  # (N, 2) [lng, lat]
    distance_miles: float
    duration_seconds: float


def _headers():
    if not settings.ORS_API_KEY:
        raise RoutingError(
            "ORS_API_KEY is not set. Add it to the .env file (see README).", status=500
        )
    return {"Authorization": settings.ORS_API_KEY, "Accept": "application/json, application/geo+json"}


def directions(start_lat: float, start_lng: float, end_lat: float, end_lng: float) -> Route:
    url = f"{settings.ORS_BASE_URL}/openrouteservice/v2/directions/{settings.ORS_PROFILE}/geojson"
    body = {
        "coordinates": [[start_lng, start_lat], [end_lng, end_lat]],
        "units": "mi",
        "instructions": False,
        # By default ORS only snaps a point to a road within 350 m; town
        # centres can be further than that, so allow a wider search.
        "radiuses": [settings.ORS_SNAP_RADIUS_METERS] * 2,
    }
    try:
        resp = _session().post(url, json=body, headers=_headers(), timeout=settings.ORS_TIMEOUT_SECONDS)
    except requests.RequestException as exc:
        logger.warning("ORS directions request failed: %s", exc)
        raise RoutingError("The routing service could not be reached. Try again.", 503) from exc
    _raise_for_status(resp)

    try:
        feature = resp.json()["features"][0]
        summary = feature["properties"].get("summary", {})
        coords = np.asarray(feature["geometry"]["coordinates"], dtype=float)[:, :2]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise RoutingError("The routing service returned an unexpected response.", 502) from exc
    return Route(
        coordinates=coords,
        distance_miles=float(summary.get("distance", 0.0)),
        duration_seconds=float(summary.get("duration", 0.0)),
    )


def geocode(text: str):
    """Free-text address -> (lat, lng, label) inside the USA."""
    url = f"{settings.ORS_BASE_URL}/pelias/v1/search"
    params = {"text": text, "boundary.country": "US", "size": 1}
    try:
        resp = _session().get(url, params=params, headers=_headers(), timeout=settings.ORS_TIMEOUT_SECONDS)
    except requests.RequestException as exc:
        raise RoutingError("The geocoding service could not be reached. Try again.", 503) from exc
    _raise_for_status(resp)
    try:
        features = resp.json().get("features") or []
    except ValueError as exc:
        raise RoutingError("The geocoding service returned an unexpected response.", 502) from exc
    if not features:
        raise RoutingError(f"Could not find a US location matching '{text}'.", 400)
    lng, lat = features[0]["geometry"]["coordinates"][:2]
    label = features[0]["properties"].get("label", text)
    return float(lat), float(lng), label


def _raise_for_status(resp) -> None:
    code = resp.status_code
    if code == 200:
        return
    if code in (401, 403):
        logger.error("ORS rejected the API key (HTTP %s)", code)
        raise RoutingError("Routing service rejected the API key; check ORS_API_KEY.", 500)
    if code == 429:
        raise RoutingError("Routing service rate limit reached. Try again shortly.", 503)
    # 400/404 from ORS mean the request itself can't be routed (e.g. no road
    # near a point, or the trip is too long): the caller's input problem.
    raise RoutingError(_error_message(resp), 400 if code in (400, 404) else 502)


def _error_message(resp) -> str:
    try:
        err = resp.json().get("error")
        if isinstance(err, dict):
            err = err.get("message")
        if err:
            return f"Routing service error: {err}"
    except ValueError:
        pass
    return f"Routing service returned HTTP {resp.status_code}."
