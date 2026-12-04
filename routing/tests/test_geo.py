import numpy as np
import pytest

from routing.services.geo import (
    cumulative_miles,
    densify,
    haversine_miles,
    stations_along_route,
)


def test_haversine_known_distance():
    # New York City -> Los Angeles is about 2,445 miles as the crow flies.
    d = haversine_miles(40.7128, -74.0060, 34.0522, -118.2437)
    assert d == pytest.approx(2445, rel=0.01)


def test_densify_limits_segment_length():
    line = np.array([[-100.0, 40.0], [-99.0, 40.0]])  # ~53 miles east-west
    dense = densify(line, max_step_miles=0.5)
    seg = np.diff(cumulative_miles(dense))
    assert seg.max() <= 0.5 + 1e-6
    assert cumulative_miles(dense)[-1] == pytest.approx(cumulative_miles(line)[-1], rel=1e-3)


def test_stations_along_route_finds_corridor_and_mile_markers():
    # Straight road along latitude 40 from lng -100 to -98 (~106 miles).
    route = np.array([[-100.0, 40.0], [-98.0, 40.0]])
    lat = np.array([40.02, 40.0, 41.0])  # near, on route, far (~69 mi north)
    lng = np.array([-99.0, -98.5, -99.0])
    idx, miles, off = stations_along_route(route, lat, lng, corridor_miles=10)
    assert sorted(idx.tolist()) == [0, 1]
    m = dict(zip(idx.tolist(), miles.tolist()))
    assert m[0] == pytest.approx(53, abs=1)
    assert m[1] == pytest.approx(79.5, abs=1)
    assert off.max() < 2


def test_mile_markers_scaled_to_api_distance():
    route = np.array([[-100.0, 40.0], [-98.0, 40.0]])
    _, miles, _ = stations_along_route(
        route, np.array([40.0]), np.array([-98.0]), 5, route_total_miles=120.0
    )
    assert miles[0] == pytest.approx(120.0, abs=0.5)
