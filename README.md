# Fuel Route Optimizer

A Django REST API that takes a start and finish location in the USA and returns:

- the driving route (GeoJSON, plus a link to an interactive map),
- the **cheapest places to buy fuel** along the way for a truck with a **500-mile range** at **10 mpg**,
- how many gallons to buy at each stop, and the **total fuel cost**.

> **Demo video (Loom):** _link here_

Built with Django 6.1.4, Django REST Framework 3.18.3, drf-spectacular (Swagger UI), numpy and scipy.

The routing API is called **once per request**, and not at all for a repeated trip or for opening
its map (both are cached). Everything else runs in memory in about 20 ms.

| Trip | Distance | Stops | Fuel cost | Routing calls | Our processing |
|---|---|---|---|---|---|
| New York, NY → Los Angeles, CA | 2,793 mi | 11 | $831.01 | 1 | ~22 ms (+ ~1.4 s routing API) |
| Chicago, IL → Houston, TX | 1,092 mi | 10 | $320.96 | 1 | ~9 ms (+ ~0.5 s routing API) |
| Same request again | | | | 0 | < 1 ms (cached) |

## Quick start

Requires Python 3.12+.

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env            # put your free OpenRouteService key in ORS_API_KEY
python manage.py migrate
python manage.py load_data      # loads the prepared stations + places from data/
python manage.py runserver
```

```bash
curl -X POST http://127.0.0.1:8000/api/route/ \
  -H "Content-Type: application/json" \
  -d '{"start": "New York, NY", "finish": "Los Angeles, CA"}'
```

**Try it in the browser:** open http://127.0.0.1:8000/api/docs/ (Swagger UI). Pick an example on
`POST /api/route/`, click *Try it out* → *Execute*. Then open `map.url` from the response to see the
route and the numbered fuel stops. The OpenAPI schema is at `/api/schema/`; a Postman collection is
in `postman_collection.json`.

Tests (no network needed; the routing API is mocked):

```bash
pytest
```

## API

`POST /api/route/` (or `GET /api/route/?start=...&finish=...`)

| field | required | examples | notes |
|---|---|---|---|
| `start` | yes | `"Chicago, IL"`, `"41.88,-87.63"`, `"1600 Pennsylvania Ave, Washington DC"` | must be in the USA |
| `finish` | yes | `"Denver, CO"` | must be in the USA |
| `start_fuel_gallons` | no | `20` | fuel in the tank at the start (0–50). Omit to start empty |

Response (shortened):

```json
{
  "start":  {"label": "New York, NY", "lat": 40.662712, "lng": -73.938677, "resolved_by": "local_places"},
  "finish": {"label": "Los Angeles, CA", "lat": 34.019394, "lng": -118.410825, "resolved_by": "local_places"},
  "route":  {"distance_miles": 2793.0, "duration_hours": 53.61, "profile": "driving-hgv"},
  "fuel": {
    "start_fuel": "empty",
    "initial_fuel": {"gallons": 0.9, "cost_usd": 2.78},
    "total_gallons": 279.3,
    "total_cost_usd": 831.01,
    "average_price_per_gallon": 2.975,
    "number_of_stops": 11,
    "fuel_left_at_finish_gallons": 0.0,
    "vehicle_range_miles": 500.0, "miles_per_gallon": 10.0
  },
  "fuel_stops": [
    {"stop_number": 1, "name": "7-ELEVEN #40084", "city": "Palisades Park", "state": "NJ",
     "price_per_gallon": 3.099, "mile_marker": 9.0, "gallons": 46.23, "cost_usd": 143.27,
     "fuel_on_arrival_gallons": 0.0, "distance_off_route_miles": "...", "location": {"lat": "...", "lng": "..."}},
    "... 10 more stops"
  ],
  "map": {"url": "http://127.0.0.1:8000/api/route/map/?start=New+York%2C+NY&finish=...",
          "geojson": {"type": "FeatureCollection", "features": ["route line, start, finish, one point per stop"]}},
  "meta": {"routing_api_calls": 1, "geocoding_api_calls": 0, "cached": false, "stations_in_corridor": 411,
           "timing_ms": {"resolve_locations": 1.7, "routing_api": 1365.7, "find_stations": 18.8, "optimize": 1.0}}
}
```

`total_cost_usd` already includes `initial_fuel` (see assumptions) plus every stop's cost.
Values in the response are rounded for display; totals are computed before rounding.

`GET /api/route/map/?start=...&finish=...` renders the same trip as an HTML map (Leaflet +
OpenStreetMap tiles). It reuses the cached plan, so opening it makes no extra routing call. The API
response's `map.url` points here.

Errors are JSON with an `error` message (and `fields` for invalid input):

| status | when |
|---|---|
| 400 | invalid input, location not in the USA, or no drivable route between the points |
| 422 | somewhere on the route there is no fuel station within 500 miles |
| 500 | server misconfiguration (e.g. missing or rejected `ORS_API_KEY`) |
| 502 / 503 | routing service error, unreachable, or rate limited |

## How it works

```
request ─► resolve start/finish ─► 1 routing call ─► stations near route ─► cheapest plan ─► JSON + map
           (local lookup, 0 calls)   (OpenRouteService)  (KD-tree, in memory)  (greedy)
```

1. **Locations.** `"lat,lng"` is used directly; `"City, ST"` is looked up in a local table of US town
   centres from the Census Gazetteer. Only free-form addresses call the ORS geocoder (one extra call each).
2. **Route.** One OpenRouteService Directions call (truck profile `driving-hgv`) returns the road
   geometry and distance.
3. **Stations on the route.** The route line is densified to points at most 0.5 mi apart and put in a
   KD-tree on 3D unit-sphere coordinates. Every station within `CORRIDOR_MILES` (default 10) of the road
   gets a *mile marker*: how far along the route it is.
4. **Cheapest plan (the "gas station problem").** At each stop, look ahead one full tank (500 mi):
   - if a cheaper station is in reach, buy just enough to get to the nearest one;
   - otherwise this is the cheapest fuel in reach: buy enough to finish if the destination is in
     reach, else fill up and go to the cheapest station in reach.

   This greedy rule is optimal when each station has a fixed price. The tests check it against an
   independent linear-programming solver on 200 random trips.
5. **Speed.** About 6,600 stations live in memory as numpy arrays. Plans and routes are cached; the
   cache key includes the inputs, vehicle settings, routing profile and a hash of the station data.

## Data preparation (already done; outputs are committed)

The provided price file has **no coordinates**, so stations were geocoded once, offline:

```bash
python manage.py prepare_data   # writes data/us_places.csv, data/stations_geocoded.csv
```

- Canadian rows (620) are dropped: the task is USA-only.
- 487 US station IDs are listed more than once with different prices; each keeps its **lowest** price.
- Each station is placed at the **centre of its town**:
  - 6,283 stations matched the US Census 2025 Gazetteer directly;
  - 33 matched through a reviewed alias (e.g. "Augusta" → "Augusta-Richmond County",
    "Boise" → "Boise City"), tagged `gazetteer_alias`;
  - 302 were looked up once in OpenStreetMap Nominatim (validated to be a town in the right state,
    1 request/second, cached in `data/geocode_cache.json`).
- Result: **6,618 of 6,626** US stations located. The 8 not found are listed in
  `data/unlocated_stations.csv`.

## Assumptions and trade-offs

- **Start empty by default.** The truck leaves with just enough fuel to reach the first station on
  the route. That fuel is priced at the first station and reported as `initial_fuel`, so the total
  covers every mile of the trip. Pass `start_fuel_gallons` to start with fuel instead.
- **Cost-optimal, not stop-optimal.** The plan minimises money only. When prices fall gradually along
  the route it buys "just enough to reach the next cheaper station", which can mean many short stops
  (e.g. 11 for New York → Los Angeles). A per-stop cost or minimum purchase could be added to trade a
  few dollars for fewer stops.
- **Town-centre coordinates.** The price file gives highway exits ("I-44, EXIT 283"), not
  coordinates. Town centres are usually within a few miles of the exit, which is why the corridor is
  10 miles. Geocoding each exit exactly would be the next improvement.
- **Detours are not costed.** A station a few miles off the route is treated as on the route.
- **Cache** is Django's in-process memory cache (per worker). In production use Redis so all
  workers share it.

## Configuration (`.env`)

| variable | default | |
|---|---|---|
| `ORS_API_KEY` | (required) | free key from openrouteservice.org |
| `ORS_BASE_URL` | `https://api.heigit.org` | `api.openrouteservice.org` was retired on 2026-11-24 |
| `ORS_PROFILE` | `driving-hgv` | or `driving-car` |
| `ORS_SNAP_RADIUS_METERS` | `5000` | how far from a road a start/finish point may be |
| `CORRIDOR_MILES` | `10` | max distance of a station from the route |
| `ORS_TIMEOUT_SECONDS` | `15` | timeout for each routing/geocoding call |
| `VEHICLE_RANGE_MILES` / `VEHICLE_MPG` | `500` / `10` | |
| `DJANGO_DEBUG` | `1` | set `0` in production |
| `DJANGO_SECRET_KEY` | dev-only value | set a real secret in production |
| `DJANGO_ALLOWED_HOSTS` | `*` | comma-separated hosts in production |

The Django defaults are for local development and this assessment only.

## Project layout

```
config/                 Django settings and URLs
stations/               FuelStation + Place models, name normalisation,
                        prepare_data / load_data commands
routing/services/
  geo.py                distances, densify, stations along the route (KD-tree)
  optimizer.py          cheapest fuel plan (pure Python)
  ors.py                OpenRouteService client
  locations.py          start/finish -> coordinates
  station_index.py      stations in memory
  planner.py            puts it together: caching, timings, response
routing/views.py        API + map page
routing/tests/          optimizer, geometry and API tests
data/                   input prices + prepared CSVs
```

## Data sources

- Fuel prices: provided `fuel-prices-for-be-assessment.csv`.
- Town centres: US Census Bureau, 2025 Gazetteer Files (places).
- Geocoding fallback: Nominatim, © OpenStreetMap contributors (ODbL).
- Map tiles: © OpenStreetMap contributors.
- Routing: openrouteservice by HeiGIT.
