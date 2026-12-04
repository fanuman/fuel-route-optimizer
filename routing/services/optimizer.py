"""Choose where to buy fuel, and how much, to minimise total cost.

This is the classic "gas station problem". With a fixed price per gallon at
each station, a greedy rule is optimal:

    At the station you are at, look ahead as far as a full tank can reach.
    * If a CHEAPER station is in reach, buy only enough fuel to get to the
      nearest such station, and drive there.
    * Otherwise this is the cheapest fuel you can reach, so if the destination
      is in reach buy just enough to finish; if not, FILL UP and drive to the
      cheapest station in reach.

Why it works: fuel bought here is never worse than fuel bought later unless
a cheaper station is reachable, and in that case you only need enough to get
there. Each station is visited at most once, so the plan is built in linear
time after sorting.

Everything here is plain Python (no Django) and works in "miles of range"
internally; gallons = miles / mpg.
"""

from __future__ import annotations

from dataclasses import dataclass, field


class NoFeasiblePlan(Exception):
    """A gap between fuel stations (or to the finish) is longer than the range."""


@dataclass(frozen=True)
class Station:
    key: object  # anything that identifies the station (e.g. its DB id)
    mile: float  # distance from the start along the route
    price: float  # USD per gallon


@dataclass
class Purchase:
    station: Station
    gallons: float
    cost: float
    fuel_before_gallons: float  # tank level on arrival


@dataclass
class FuelPlan:
    purchases: list[Purchase] = field(default_factory=list)
    # Empty-tank start only: fuel for the drive from the origin to the first
    # station, priced at that station (see plan_fuel_stops).
    initial_fuel_gallons: float = 0.0
    initial_fuel_cost: float = 0.0
    total_gallons: float = 0.0  # initial fuel + all purchases
    total_cost: float = 0.0
    fuel_left_gallons: float = 0.0


EPS = 1e-6  # mile scaling produces values like 500.0000001; don't let them flip a decision


def plan_fuel_stops(
    stations: list[Station],
    route_miles: float,
    range_miles: float = 500.0,
    mpg: float = 10.0,
    start_fuel_gallons: float | None = None,
) -> FuelPlan:
    """Return the cheapest set of purchases for a trip of ``route_miles``.

    ``start_fuel_gallons``:
      * ``None`` (default) - "start empty": the truck leaves the origin with
        exactly enough fuel to reach the first station on the route, priced
        at that station (reported as ``initial_fuel_*``), and arrives there
        empty. So the total cost covers every mile of the trip, and no single
        purchase ever exceeds the tank.
      * a number - the truck starts with that much fuel and only pays for what
        it buys on the way.

    Detours are not costed: a station up to the corridor width off the route
    is treated as if it were on it.
    """
    if range_miles <= 0 or mpg <= 0:
        raise ValueError("range_miles and mpg must be positive")

    # Sort by position; on equal position keep the cheaper first.
    stops = sorted(
        (s for s in stations if -EPS <= s.mile <= route_miles + EPS),
        key=lambda s: (s.mile, s.price),
    )

    plan = FuelPlan()
    bought: dict[int, Purchase] = {}  # index in `stops` -> purchase

    def buy(i: int, miles: float, fuel_before: float) -> None:
        if miles <= EPS:
            return
        gallons = miles / mpg
        if i in bought:
            bought[i].gallons += gallons
        else:
            bought[i] = Purchase(stops[i], gallons, 0.0, fuel_before / mpg)

    if start_fuel_gallons is None:
        if not stops:
            raise NoFeasiblePlan("No fuel stations found along the route.")
        if stops[0].mile > range_miles + EPS:
            raise NoFeasiblePlan(
                f"No fuel station within {range_miles:.0f} miles of the start."
            )
        deadhead = max(stops[0].mile, 0.0)
        plan.initial_fuel_gallons = deadhead / mpg
        plan.initial_fuel_cost = plan.initial_fuel_gallons * stops[0].price
        fuel = 0.0  # arrive at the first station empty
    else:
        fuel = min(max(start_fuel_gallons, 0.0) * mpg, range_miles)
        if fuel >= route_miles - EPS:
            _finish(plan, bought, fuel - route_miles, mpg)
            return plan
        # The origin sells nothing, so the greedy rule says: drive to the
        # nearest station and decide there.
        if not stops or stops[0].mile > fuel + EPS:
            raise NoFeasiblePlan(
                "Not enough starting fuel to reach the first station on the route."
            )
        fuel -= stops[0].mile

    pos_idx, pos_mile = 0, stops[0].mile

    while True:
        here = stops[pos_idx]
        reach = pos_mile + range_miles + EPS

        # 1) Nearest cheaper station within a full tank's reach (and before
        #    the destination). Also remember the cheapest one in reach.
        cheaper = None
        best = None
        j = pos_idx + 1
        while j < len(stops) and stops[j].mile <= reach and stops[j].mile < route_miles:
            if stops[j].price < here.price:
                cheaper = j
                break
            if best is None or stops[j].price < stops[best].price:
                best = j
            j += 1

        if cheaper is not None:
            dist = stops[cheaper].mile - pos_mile
            buy(pos_idx, dist - fuel, fuel)
            fuel = max(fuel, dist) - dist
            pos_idx, pos_mile = cheaper, stops[cheaper].mile
            continue

        # 2) No cheaper fuel ahead in reach.
        to_dest = route_miles - pos_mile
        if to_dest <= range_miles + EPS:
            buy(pos_idx, to_dest - fuel, fuel)
            fuel = max(fuel, to_dest) - to_dest
            _finish(plan, bought, fuel, mpg)
            return plan

        if best is None:
            raise NoFeasiblePlan(
                f"No fuel station within {range_miles:.0f} miles after mile "
                f"{round(pos_mile)} of the route."
            )

        buy(pos_idx, range_miles - fuel, fuel)  # fill the tank
        fuel = max(range_miles - (stops[best].mile - pos_mile), 0.0)
        pos_idx, pos_mile = best, stops[best].mile


def _finish(plan: FuelPlan, bought: dict, fuel_left_miles: float, mpg: float):
    for i in sorted(bought):
        p = bought[i]
        p.cost = p.gallons * p.station.price
        plan.purchases.append(p)
    plan.total_gallons = plan.initial_fuel_gallons + sum(p.gallons for p in plan.purchases)
    plan.total_cost = plan.initial_fuel_cost + sum(p.cost for p in plan.purchases)
    plan.fuel_left_gallons = max(fuel_left_miles, 0.0) / mpg
