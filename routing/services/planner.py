"""Glue: locations -> route (1 API call) -> stations on the route -> fuel plan.

Everything after the routing call is in-memory math on numpy arrays.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time

import numpy as np
from django.conf import settings
from django.core.cache import cache

from . import locations, ors
from .geo import simplify_for_display, stations_along_route
from .optimizer import NoFeasiblePlan, Station, plan_fuel_stops
from .station_index import get_station_index

logger = logging.getLogger("routing")


def _key(*parts) -> str:
    raw = json.dumps(parts, sort_keys=True, default=str).lower()
    return "fro:" + hashlib.sha256(raw.encode()).hexdigest()[:32]


def plan_trip(start: str, finish: str, start_fuel_gallons: float | None = None) -> dict:
    """Return the full response payload for a trip. Raises ors.RoutingError."""
    t0 = time.perf_counter()
    if start_fuel_gallons is not None:
        start_fuel_gallons = float(start_fuel_gallons)  # 50 and 50.0 share a cache key
    index = get_station_index()
    if len(index) == 0:
        raise ors.RoutingError("No fuel stations loaded. Run `python manage.py load_data`.", 500)

    norm = lambda s: " ".join((s or "").split())  # noqa: E731
    # Everything that changes the answer is in the key: inputs, vehicle and
    # corridor settings, routing profile, and the station data version.
    plan_key = _key(
        "plan", norm(start), norm(finish), start_fuel_gallons,
        settings.VEHICLE_RANGE_MILES, settings.VEHICLE_MPG, settings.CORRIDOR_MILES,
        settings.ORS_PROFILE, index.version,
    )
    cached = cache.get(plan_key)
    if cached is not None:
        result = json.loads(cached)
        result["meta"].update(
            cached=True, routing_api_calls=0, geocoding_api_calls=0,
            timing_ms={"total": round((time.perf_counter() - t0) * 1000, 1)},
        )
        return result

    timing = {}
    geocode_calls = 0

    # 1) Where are we going?
    t = time.perf_counter()
    origin = locations.resolve(start)
    destination = locations.resolve(finish)
    geocode_calls += sum(loc.resolved_by == "ors_geocoding" for loc in (origin, destination))
    timing["resolve_locations"] = _ms(t)

    # 2) The route: one call to the routing API (or the cache).
    t = time.perf_counter()
    route_key = _key("route", settings.ORS_PROFILE,
                     round(origin.lat, 5), round(origin.lng, 5),
                     round(destination.lat, 5), round(destination.lng, 5))
    route_cached = cache.get(route_key)
    if route_cached is not None:
        coords = np.asarray(route_cached["coordinates"])
        distance, duration = route_cached["distance_miles"], route_cached["duration_seconds"]
        routing_calls = 0
    else:
        route = ors.directions(origin.lat, origin.lng, destination.lat, destination.lng)
        coords, distance, duration = route.coordinates, route.distance_miles, route.duration_seconds
        cache.set(route_key, {"coordinates": coords.tolist(), "distance_miles": distance,
                              "duration_seconds": duration})
        routing_calls = 1
    timing["routing_api"] = _ms(t)

    # 3) Which stations are close to the route, and how far along it?
    t = time.perf_counter()
    idx, mile_markers, off_route = stations_along_route(
        coords, index.lat, index.lng, settings.CORRIDOR_MILES, route_total_miles=distance
    )
    timing["find_stations"] = _ms(t)

    # 4) Cheapest fuel plan.
    t = time.perf_counter()
    candidates = [
        Station(key=int(i), mile=float(m), price=float(index.price[i]))
        for i, m in zip(idx, mile_markers)
    ]
    off_by_station = {int(i): float(o) for i, o in zip(idx, off_route)}
    try:
        plan = plan_fuel_stops(
            candidates, distance,
            range_miles=settings.VEHICLE_RANGE_MILES, mpg=settings.VEHICLE_MPG,
            start_fuel_gallons=start_fuel_gallons,
        )
    except NoFeasiblePlan as exc:
        raise ors.RoutingError(str(exc), 422) from exc
    timing["optimize"] = _ms(t)

    stops = []
    for n, p in enumerate(plan.purchases, start=1):
        d = index.details[p.station.key]
        stops.append({
            "stop_number": n,
            "opis_id": d["opis_id"],
            "name": d["name"],
            "address": d["address"],
            "city": d["city"],
            "state": d["state"],
            "price_per_gallon": round(p.station.price, 3),
            "mile_marker": round(p.station.mile, 1),
            "distance_off_route_miles": round(off_by_station[p.station.key], 1),
            "fuel_on_arrival_gallons": round(p.fuel_before_gallons, 2),
            "gallons": round(p.gallons, 2),
            "cost_usd": round(p.cost, 2),
            "location": {"lat": d["latitude"], "lng": d["longitude"]},
        })

    result = {
        "start": origin.as_dict(),
        "finish": destination.as_dict(),
        "route": {
            "distance_miles": round(distance, 1),
            "duration_hours": round(duration / 3600, 2),
            "profile": settings.ORS_PROFILE,
        },
        "fuel": {
            "vehicle_range_miles": settings.VEHICLE_RANGE_MILES,
            "miles_per_gallon": settings.VEHICLE_MPG,
            "start_fuel": "empty" if start_fuel_gallons is None else start_fuel_gallons,
            # Empty start: fuel used to reach the first station, priced there.
            "initial_fuel": {
                "gallons": round(plan.initial_fuel_gallons, 2),
                "cost_usd": round(plan.initial_fuel_cost, 2),
            } if start_fuel_gallons is None else None,
            "total_gallons": round(plan.total_gallons, 2),
            # Includes initial_fuel (if any) plus every stop's cost.
            "total_cost_usd": round(plan.total_cost, 2),
            "average_price_per_gallon": round(plan.total_cost / plan.total_gallons, 3)
            if plan.total_gallons else None,
            "number_of_stops": len(stops),
            "fuel_left_at_finish_gallons": round(plan.fuel_left_gallons, 2),
        },
        "fuel_stops": stops,
        "map": {
            "geojson": _geojson(coords, origin, destination, stops),
        },
        "meta": {
            "stations_in_corridor": int(len(idx)),
            "corridor_miles": settings.CORRIDOR_MILES,
        },
    }
    cache.set(plan_key, json.dumps(result))

    result["meta"].update(
        cached=False,
        routing_api_calls=routing_calls,
        geocoding_api_calls=geocode_calls,
        timing_ms={**timing, "total": _ms(t0)},
    )
    logger.info("Planned %s -> %s: %.0f mi, %d stops, $%.2f, %s ms",
                origin.label, destination.label, distance, len(stops),
                plan.total_cost, timing)
    return result


def _geojson(coords, origin, destination, stops) -> dict:
    features = [
        {
            "type": "Feature",
            "geometry": {"type": "LineString", "coordinates": simplify_for_display(coords)},
            "properties": {"kind": "route"},
        },
        _point(origin.lng, origin.lat, {"kind": "start", "label": origin.label}),
        _point(destination.lng, destination.lat, {"kind": "finish", "label": destination.label}),
    ]
    for s in stops:
        features.append(_point(s["location"]["lng"], s["location"]["lat"], {
            "kind": "fuel_stop",
            "stop_number": s["stop_number"],
            "name": s["name"],
            "city": f'{s["city"]}, {s["state"]}',
            "price_per_gallon": s["price_per_gallon"],
            "gallons": s["gallons"],
            "cost_usd": s["cost_usd"],
            "mile_marker": s["mile_marker"],
        }))
    return {"type": "FeatureCollection", "features": features}


def _point(lng, lat, props):
    return {"type": "Feature", "geometry": {"type": "Point", "coordinates": [lng, lat]},
            "properties": props}


def _ms(t: float) -> float:
    return round((time.perf_counter() - t) * 1000, 1)
