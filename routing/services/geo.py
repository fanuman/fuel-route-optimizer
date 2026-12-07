"""Pure geometry helpers (no Django imports, so they are easy to unit test).

All distances are in statute miles. Coordinates are (lat, lng) in degrees
unless a function says otherwise.
"""

from __future__ import annotations

import numpy as np
from scipy.spatial import cKDTree

EARTH_RADIUS_MILES = 3958.7613


def haversine_miles(lat1, lng1, lat2, lng2):
    """Great-circle distance in miles. Works on scalars or numpy arrays."""
    lat1, lng1, lat2, lng2 = map(np.radians, (lat1, lng1, lat2, lng2))
    dlat = lat2 - lat1
    dlng = lng2 - lng1
    a = np.sin(dlat / 2) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin(dlng / 2) ** 2
    return 2 * EARTH_RADIUS_MILES * np.arcsin(np.sqrt(np.clip(a, 0.0, 1.0)))


def to_unit_xyz(lat, lng) -> np.ndarray:
    """Convert lat/lng (degrees) to 3D points on the unit sphere.

    Euclidean (chord) distance between unit vectors is monotonic with the
    great-circle distance, which lets us use a fast KD-tree for "nearest
    point" questions without the usual problems of lat/lng near the poles or
    the antimeridian.
    """
    lat = np.radians(np.asarray(lat, dtype=float))
    lng = np.radians(np.asarray(lng, dtype=float))
    cos_lat = np.cos(lat)
    return np.column_stack((cos_lat * np.cos(lng), cos_lat * np.sin(lng), np.sin(lat)))


def miles_to_chord(miles: float) -> float:
    """Great-circle miles -> chord length on the unit sphere."""
    return 2.0 * np.sin(miles / (2.0 * EARTH_RADIUS_MILES))


def chord_to_miles(chord):
    return 2.0 * EARTH_RADIUS_MILES * np.arcsin(np.clip(np.asarray(chord) / 2.0, 0.0, 1.0))


def densify(coords_lnglat: np.ndarray, max_step_miles: float = 0.5) -> np.ndarray:
    """Insert points so that no route segment is longer than ``max_step_miles``.

    Routing APIs return few vertices on long straight highways. Without
    densifying, a station right beside the road could look far from the route
    simply because the nearest *vertex* is miles away.

    ``coords_lnglat`` is an (N, 2) array of [lng, lat] (GeoJSON order).
    Returns an (M, 2) array in the same order.
    """
    coords = np.asarray(coords_lnglat, dtype=float)
    if len(coords) < 2:
        return coords
    seg = haversine_miles(coords[:-1, 1], coords[:-1, 0], coords[1:, 1], coords[1:, 0])
    pieces = np.maximum(1, np.ceil(seg / max_step_miles).astype(int))
    # Vectorised: for segment i we emit `pieces[i]` points at fractions
    # 0, 1/n, 2/n, ... (the segment's end is the next segment's start).
    seg_idx = np.repeat(np.arange(len(pieces)), pieces)
    first_out = np.repeat(np.cumsum(pieces) - pieces, pieces)
    t = (np.arange(len(seg_idx)) - first_out) / pieces[seg_idx]
    a, b = coords[seg_idx], coords[seg_idx + 1]
    return np.vstack((a + (b - a) * t[:, None], coords[-1:]))


def cumulative_miles(coords_lnglat: np.ndarray) -> np.ndarray:
    """Distance travelled from the first point to each point along the line."""
    coords = np.asarray(coords_lnglat, dtype=float)
    if len(coords) < 2:
        return np.zeros(len(coords))
    seg = haversine_miles(coords[:-1, 1], coords[:-1, 0], coords[1:, 1], coords[1:, 0])
    return np.concatenate(([0.0], np.cumsum(seg)))


def stations_along_route(
    route_lnglat: np.ndarray,
    station_lat: np.ndarray,
    station_lng: np.ndarray,
    corridor_miles: float,
    route_total_miles: float | None = None,
):
    """Find stations within ``corridor_miles`` of the route.

    Returns ``(indices, mile_markers, off_route_miles)``:
      * indices        - positions in the station arrays that are in the corridor
      * mile_markers   - how far along the route (miles from the start) each
                         station's nearest route point is
      * off_route_miles- straight-line distance from the station to the route

    Each station snaps to its nearest route point (points are <=0.5 mi apart,
    so the mile marker is within ~0.25 mi). On a route that passes the same
    place twice, the station gets one of the two passes; that's harmless for
    planning because either pass is a valid place to stop.

    If ``route_total_miles`` (the routing API's own distance) is given, mile
    markers are scaled so the last point equals it. The API's distance follows
    the real road; our haversine sum on a simplified line is slightly shorter.
    """
    dense = densify(route_lnglat)
    cum = cumulative_miles(dense)
    if route_total_miles and cum[-1] > 0:
        cum = cum * (route_total_miles / cum[-1])

    station_lat = np.asarray(station_lat, dtype=float)
    station_lng = np.asarray(station_lng, dtype=float)

    # Cheap bounding-box prefilter (1 degree of latitude is ~69 miles).
    pad_lat = corridor_miles / 69.0 + 0.01
    max_abs_lat = min(np.max(np.abs(dense[:, 1])) + pad_lat, 89.0)
    pad_lng = corridor_miles / (69.0 * np.cos(np.radians(max_abs_lat))) + 0.01
    in_box = (
        (station_lat >= dense[:, 1].min() - pad_lat)
        & (station_lat <= dense[:, 1].max() + pad_lat)
        & (station_lng >= dense[:, 0].min() - pad_lng)
        & (station_lng <= dense[:, 0].max() + pad_lng)
    )
    candidates = np.nonzero(in_box)[0]
    if len(candidates) == 0:
        empty = np.array([], dtype=int)
        return empty, np.array([]), np.array([])

    tree = cKDTree(to_unit_xyz(dense[:, 1], dense[:, 0]))
    dist, nearest = tree.query(
        to_unit_xyz(station_lat[candidates], station_lng[candidates]),
        distance_upper_bound=miles_to_chord(corridor_miles),
    )
    hit = np.isfinite(dist)
    return candidates[hit], cum[nearest[hit]], chord_to_miles(dist[hit])


def simplify_for_display(coords_lnglat: np.ndarray, max_points: int = 1500) -> list:
    """Thin out a long line for the JSON response / map (keeps both ends)."""
    coords = np.asarray(coords_lnglat, dtype=float)
    if len(coords) <= max_points:
        return np.round(coords, 5).tolist()
    idx = np.unique(np.linspace(0, len(coords) - 1, max_points).astype(int))
    return np.round(coords[idx], 5).tolist()
