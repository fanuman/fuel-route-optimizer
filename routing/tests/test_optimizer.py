import random

import numpy as np
import pytest
from scipy.optimize import linprog

from routing.services.optimizer import NoFeasiblePlan, Station, plan_fuel_stops


def S(mile, price, key=None):
    return Station(key=key if key is not None else mile, mile=mile, price=price)


def test_short_trip_buys_only_what_it_needs_at_first_station():
    plan = plan_fuel_stops([S(5, 3.0)], route_miles=300)
    assert len(plan.purchases) == 1
    assert plan.total_gallons == pytest.approx(30.0)  # 300 miles / 10 mpg
    assert plan.total_cost == pytest.approx(90.0)
    assert plan.fuel_left_gallons == pytest.approx(0.0)


def test_buys_just_enough_to_reach_cheaper_station():
    # Expensive at mile 0, cheap at mile 200: buy 20 gal, then the rest cheap.
    plan = plan_fuel_stops([S(0, 4.0), S(200, 3.0)], route_miles=600)
    by_mile = {p.station.mile: p for p in plan.purchases}
    assert by_mile[0].gallons == pytest.approx(20.0)
    assert by_mile[200].gallons == pytest.approx(40.0)
    assert plan.total_cost == pytest.approx(20 * 4.0 + 40 * 3.0)


def test_fills_up_when_current_station_is_cheapest():
    # Cheap at 0, expensive later: fill the tank (50 gal) and top up as little as possible.
    plan = plan_fuel_stops([S(0, 3.0), S(400, 5.0)], route_miles=700)
    by_mile = {p.station.mile: p for p in plan.purchases}
    assert by_mile[0].gallons == pytest.approx(50.0)
    assert by_mile[400].gallons == pytest.approx(20.0)


def test_gap_longer_than_range_raises():
    with pytest.raises(NoFeasiblePlan):
        plan_fuel_stops([S(0, 3.0), S(600, 3.0)], route_miles=900)


def test_start_fuel_trip_needs_no_stop():
    plan = plan_fuel_stops([S(10, 3.0)], route_miles=300, start_fuel_gallons=50)
    assert plan.purchases == []
    assert plan.fuel_left_gallons == pytest.approx(20.0)


def test_empty_start_pays_for_drive_to_first_station():
    plan = plan_fuel_stops([S(8, 3.0)], route_miles=100)
    assert plan.initial_fuel_gallons == pytest.approx(0.8)
    assert plan.total_gallons == pytest.approx(10.0)


def test_empty_start_first_station_beyond_range_raises():
    with pytest.raises(NoFeasiblePlan):
        plan_fuel_stops([S(600, 3.0)], route_miles=1000)


def test_no_purchase_exceeds_tank_with_empty_start():
    # First station 50 mi out: 5 gal of initial fuel + at most 50 gal there.
    plan = plan_fuel_stops([S(50, 3.0), S(540, 4.0)], route_miles=900)
    assert plan.initial_fuel_gallons == pytest.approx(5.0)
    assert max(p.gallons for p in plan.purchases) <= 50.0 + 1e-9
    assert plan.total_gallons == pytest.approx(90.0)


def test_station_exactly_at_range_with_float_noise_is_reachable():
    plan = plan_fuel_stops([S(0, 3.0), S(500.0000001, 3.0)], route_miles=900)
    assert plan.total_gallons == pytest.approx(90.0)


def _lp_optimum(stations, route_miles, range_miles, mpg, start_fuel_miles):
    """Reference answer from a linear program (independent of the greedy)."""
    stops = sorted(stations, key=lambda s: s.mile)
    n = len(stops)
    c = np.array([s.price / mpg for s in stops])  # cost per mile of range
    A, b = [], []
    # Arrive at each station / the finish with fuel >= 0.
    points = [s.mile for s in stops] + [route_miles]
    for k, m in enumerate(points):
        row = np.zeros(n)
        row[:k] = -1.0  # -(fuel bought before this point)
        A.append(row)
        b.append(start_fuel_miles - m)
    # Tank after buying at station k must be <= range.
    for k, s in enumerate(stops):
        row = np.zeros(n)
        row[: k + 1] = 1.0
        A.append(row)
        b.append(range_miles - start_fuel_miles + s.mile)
    res = linprog(c, A_ub=np.array(A), b_ub=np.array(b), bounds=[(0, None)] * n)
    return res.fun if res.success else None


@pytest.mark.parametrize("seed", range(200))
def test_greedy_matches_linear_program(seed):
    rng = random.Random(seed)
    route = rng.uniform(100, 2500)
    stations = [S(0.0, rng.uniform(2.7, 4.5), key="first")] if rng.random() < 0.5 else []
    stations += [
        S(rng.uniform(0, route), round(rng.uniform(2.7, 4.5), 3), key=i)
        for i in range(rng.randint(3, 40))
    ]
    start = rng.choice([None, 0.0, 10.0, 50.0])
    first = min(stations, key=lambda s: (s.mile, s.price), default=None)
    if start is None:
        # "Start empty" == start with exactly the fuel to reach the first
        # station, priced at that station.
        if first is None or first.mile > 500:
            with pytest.raises(NoFeasiblePlan):
                plan_fuel_stops(stations, route)
            return
        start_miles = first.mile
        extra = first.mile / 10 * first.price
    else:
        start_miles, extra = start * 10, 0.0
    try:
        plan = plan_fuel_stops(stations, route, start_fuel_gallons=start)
    except NoFeasiblePlan:
        assert _lp_optimum(stations, route, 500, 10, start_miles) is None
        return
    lp = _lp_optimum(stations, route, 500, 10, start_miles)
    assert lp is not None
    expected = lp + extra
    assert all(p.gallons <= 50 + 1e-6 for p in plan.purchases)
    assert plan.total_cost == pytest.approx(expected, rel=1e-6, abs=1e-6)
    bought_miles = (plan.total_gallons - plan.initial_fuel_gallons) * 10
    assert bought_miles + start_miles == pytest.approx(route + plan.fuel_left_gallons * 10)
