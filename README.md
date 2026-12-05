# Fuel Route API

A Django REST API that takes a **start and finish in the USA** and returns the driving route,
the **cheapest places to buy fuel** along it, and the **total fuel cost**. The truck has a
500-mile range and gets 10 mpg.

![Chicago to Dallas: 3 fuel stops, $285.14](docs/map-chicago-dallas.jpg)

| | |
|---|---|
| Framework | Django 6.1.4 (latest stable) + Django REST Framework 3.18, Python 3.12+ |
| Routing API | **1 call per trip** (OSRM, free, no key; OpenRouteService optional) |
| Speed | ~1.2 s for a new trip (almost all of it the routing call), ~40 ms for a repeated trip |
| Optimiser | Exact dynamic program, checked against a MILP solver in the test suite |
| Tests | 52, all offline |

---

## Quick start

```bash
git clone <this repo> && cd fuel-route-api
python3.13 -m venv .venv && source .venv/bin/activate     # Python 3.12+ is required by Django 6
pip install -r requirements.txt
cp .env.example .env                                       # works as-is (uses OSRM, no key needed)
python manage.py migrate
python manage.py import_stations                           # loads 6,626 stations, offline, ~1 s
python manage.py runserver
```

Try it:

```bash
curl "http://127.0.0.1:8000/api/route/?start=Chicago,%20IL&finish=Dallas,%20TX"
```

…or open the map:
<http://127.0.0.1:8000/api/route/map/?start=Chicago,%20IL&finish=Dallas,%20TX>

A ready-made **Postman collection** is in [`postman/`](postman/).

---

## API

### `GET /api/route/` or `POST /api/route/`

```http
POST /api/route/
Content-Type: application/json

{ "start": "Chicago, IL", "finish": "Dallas, TX" }
```

| Field | Required | Description |
|---|---|---|
| `start`, `finish` | yes | `"Chicago, IL"`, `"Chicago Illinois"`, `"41.8781,-87.6298"`, `{"lat": 41.88, "lon": -87.63}`, or a street address / ZIP |
| `start_fuel_gallons` | no | Fuel already in the tank (0–50). Leave it out to **start empty** (see assumptions). |
| `stop_penalty` | no | Minimum saving (USD) that justifies an extra stop. Default `5`. `0` gives the absolute cheapest plan. |
| `max_off_route_miles` | no | How far from the road a station may be (0.5–25). Default `5`. |

GET takes the same fields as query parameters.

#### Response (shortened)

```jsonc
{
  "start":  { "label": "Chicago, IL", "lat": 41.83705, "lon": -87.68494, "resolved_by": "city_state" },
  "finish": { "label": "Dallas, TX",  "lat": 32.79333, "lon": -96.76651, "resolved_by": "city_state" },
  "summary": {
    "total_fuel_cost": 285.14, "currency": "USD",
    "total_gallons": 96.147, "fuel_used_gallons": 96.147,
    "number_of_stops": 3, "average_price_per_gallon": 2.966,
    "distance_miles": 961.5, "drive_time_hours": 17.0, "last_leg_miles": 161.0
  },
  "starting_fuel": { "mode": "empty", "miles_to_first_stop": 17.5, "gallons": 1.75, "cost": 5.42 },
  "fuel_stops": [
    { "stop": 1, "name": "RICKY ROCKETS FUEL CENTER", "address": "SR-50 & SR-83",
      "city": "Midlothian", "state": "IL", "lat": 41.62543, "lon": -87.72423,
      "price_per_gallon": 3.099, "route_mile": 17.5, "miles_since_previous_stop": 17.5,
      "fuel_on_arrival_gallons": 0.0, "gallons_purchased": 29.549, "fuel_on_departure_gallons": 29.55,
      "cost": 91.57 },
    { "stop": 2, "name": "HUCKS FOOD & FUEL #379", "city": "Marion", "state": "IL", "route_mile": 313.0,
      "price_per_gallon": 2.929, "gallons_purchased": 48.749, "cost": 142.79 /* ... */ },
    { "stop": 3, "name": "EXTRA MILE TRUCK STOP", "city": "Hooks", "state": "TX", "route_mile": 800.5,
      "price_per_gallon": 2.81733333, "gallons_purchased": 16.099, "cost": 45.36 /* ... */ }
  ],
  "route": { "provider": "osrm", "geometry": { "type": "LineString", "coordinates": [[-87.68494, 41.83705], "..."] } },
  "map_url": "http://127.0.0.1:8000/api/route/map/?start=Chicago%2C+IL&finish=Dallas%2C+TX",
  "meta": { "external_api_calls": 1, "routing_api_calls": 1, "route_from_cache": false,
            "stations_on_route": 163, "processing_ms": 1183.5 }
}
```

How the numbers fit together:
- The stop costs plus `starting_fuel.cost` add up to `total_fuel_cost`.
- Gallons bought equal `distance_miles / 10`.
- No leg is longer than 500 miles.

#### The map: `GET /api/route/map/?start=...&finish=...`

An interactive Leaflet/OpenStreetMap page showing:
- the route and the numbered fuel stops (click one for price, gallons and cost)
- every station the optimiser considered, coloured green (cheap) to red (expensive)
- a form for planning a new trip

The map reuses the cached route, so opening it does **not** call the routing API again.

#### Errors

All errors use one shape: `{"error": {"code": "...", "message": "...", "details": {...}}}`

| Status | `code` | When |
|---|---|---|
| 400 | `validation_error` / `parse_error` | Missing or invalid fields, bad JSON |
| 400 | `invalid_location` | Not found; outside the USA (e.g. `Toronto, ON`); Alaska/Hawaii; ambiguous (`Springfield`, which exists in 29 states); start = finish |
| 422 | `route_not_found` / `no_fuel_plan` | No road route, or a stretch longer than 500 mi with no station |
| 502 | `routing_service_error` | The routing API failed, timed out or rejected the key |
| 503 | `station_data_missing` | `import_stations` has not been run |

`GET /api/health/` returns `{"status": "ok"}`.

---

## How it works

```
"Chicago, IL"  ──►  1. resolve start/finish        offline US Census place list     0 API calls
"Dallas, TX"   ──►  2. driving route               OSRM / OpenRouteService          1 API call (cached)
                    3. stations along the route    KD-tree over the route, ~5 ms
                    4. cheapest fuel plan          exact dynamic program, ~5-30 ms
                    5. JSON + map                  Decimal money, simplified line
```

### 1. Start and finish: no API call for normal input

`"City, ST"`, `"City, State"`, a unique city name and `lat,lon` are all resolved **offline** from
`data/us_places.csv` (~56k US places from the US Census Gazetteer). Only free-form addresses,
ZIP codes and landmarks fall back to Nominatim (1 extra call, cached).

So a normal request makes **exactly one external call: the route**. Repeating a trip makes **zero**.

### 2. Routing

[OSRM](https://project-osrm.org/) is the default: free and needs no key. Set `ORS_API_KEY` to use
[OpenRouteService](https://openrouteservice.org/) instead.

> **Note:** `api.openrouteservice.org` was retired on 2026-04-28. This project uses the current
> base URL, `https://api.heigit.org/openrouteservice`.

The route is requested as an encoded polyline (about 5× smaller than GeoJSON) and cached for 6 hours.

### 3. Which stations are on the route

- The route is resampled to a point every 0.5 mile, so long straight segments have no gaps.
- A KD-tree is built on 3-D unit-sphere coordinates, so distances are real Earth distances.
- All 6,626 stations are matched to their nearest route point in a single vectorised query.
- A station within 5 miles of the road counts as on the route.
- Its **route mile** is the distance along the road to that nearest point.

### 4. The cheapest plan (the core)

This is the classic *gas station problem*. The model:

- The tank holds 50 gal (500 mi). Each station has a fixed price.
- The truck never runs dry and never buys more fuel than the trip needs.
- Objective: **fuel cost + a small penalty per stop** (default $5).

**Why a penalty?** The mathematically cheapest plan stops for silly amounts, e.g. 0.3 gallons to
save 4 cents. On real routes the $5 penalty cuts the stops by about 60%, while the fuel bill goes
up only about 1%:

| Trip | Stops (`stop_penalty=0` → default $5) | Fuel cost |
|---|---|---|
| Chicago → Dallas | 8 → 3 | $283.21 → $285.14 (+0.7%) |
| New York → Los Angeles | 18 → 7 | $859.53 → $868.64 (+1.1%) |

Pass `stop_penalty=0` for the absolute cheapest plan.

**The algorithm.** A dynamic program over stops, from Khuller, Malekian & Mestre,
*"To fill or not to fill: the gas station problem"* (ACM TALG 2011). For any fixed sequence of
stops, an optimal plan buys at each stop either:

- **just enough** fuel to reach the next stop, if the next stop is cheaper, or
- **a full tank**, if the next stop is not cheaper.

So when the truck arrives at a stop, its tank is either empty, or holds what is left after
filling up at an earlier stop. That gives a small, exact state space, which `optimizer.py` solves
backwards with numpy.

**Verified, not just claimed.** `tests/test_optimizer_exact.py` writes the same problem as a
mixed-integer program, solves it with HiGHS (`scipy.optimize.milp`), and checks that our plan
costs the same on random trips. It also checks that both agree on which trips are impossible.
During development the two matched on more than 10,000 random trips, to within $0.00001.

### 5. Station coordinates (one-time data preparation)

The CSV has **no coordinates**, only text such as `"I-44, EXIT 283 & US-69"` plus a city and state.
Geocoding thousands of rows on every request would be slow and would break the API-call budget,
so every station is placed **once**, and the result is committed to the repo:

| Step | Result |
|---|---|
| Rows in CSV | 8,151 |
| Canadian rows removed (AB, ON, BC, …) | 620 |
| Same station listed with several prices | 597 stations: keep the **cheapest** |
| Unique US stations | **6,626** |
| Placed from US Census places/towns (offline) | 6,421 |
| Placed from reviewed geocodes (`data/station_geocode_overrides.csv`) | 205 |
| Not placed | 0 |

The overrides cover three cases:
- **Missing towns.** Small unincorporated places such as *Ruther Glen, VA*.
- **Weak matches.** The Census only had a county-division centre, e.g. *Pecos, TX*, whose centre is 12 mi from the town.
- **Ambiguous names.** Two towns with the same name in one state, e.g. two *Liberty* boroughs in PA, 180 mi apart. Each was resolved by hand from the station's highway exit, and the geocoder's answer was checked to be in that county.

`import_stations` reads only committed files, so setup needs no internet. Re-running
`build_us_places` or `geocode_missing_stations` is only needed if the CSV changes.

---

## Assumptions and limitations

- **Start empty (default).** The truck must fuel up within the first 25 miles; the optimiser chooses
  which station. The few miles driven to get there are charged at that station's price. So
  `total_fuel_cost` covers **all** the fuel the trip burns (miles ÷ 10), and short trips still get a
  real cost. Pass `start_fuel_gallons` to start with fuel that is already paid for.
- **Station location is town-level.** It is the town's centre, typically 0.5–3 miles from the
  station's real exit. `distance_from_route_miles` is therefore approximate, and detour miles are
  not added to fuel use. These are truck stops at highway exits, so real detours are small.
- **Price per station.** Where the CSV lists several prices for one station, the cheapest is used.
- **Contiguous USA only.** The fuel data covers the lower 48 states. Alaska needs a drive through
  Canada and Hawaii has no road link, so both are rejected with a clear message.
- **Border points.** A coordinate a few miles inside Canada or Mexico (e.g. Windsor, ON, next to
  Detroit) can pass the "in the USA" check, which uses distance to the nearest US town rather than
  the exact border shape.
- **Public OSRM server.** It is meant for light use. For production, use OpenRouteService with a
  key, or a self-hosted OSRM. The cache is in-memory (`LocMemCache`); use Redis with several workers.

---

## Tests

```bash
python manage.py test route_planner      # 52 tests, ~5 s, no network needed
```

| File | What it covers |
|---|---|
| `test_data_prep.py` | CSV cleaning (Canada, duplicates, bad rows), name matching ("Saint Johns" = "St. Johns", "Webster City" ≠ "Webster"), full import |
| `test_locations_routing.py` | Every input format, rejections, geocoder fallback, OSRM/ORS clients with mocked HTTP (call count, cache, timeouts, bad key) |
| `test_optimizer.py` | Hand-calculated plans, stop penalty, start fuel, impossible gaps, station search along a route |
| `test_optimizer_exact.py` | Optimiser equals an exact MILP solver (HiGHS) on random trips |
| `test_api.py` | End-to-end with real station data and a recorded real route: money/gallon/range invariants, errors, map page |

---

## Configuration (`.env`)

| Variable | Default | Meaning |
|---|---|---|
| `ORS_API_KEY` | empty | Set to use OpenRouteService; empty uses OSRM |
| `ROUTING_PROVIDER` | auto | `ors` or `osrm` |
| `VEHICLE_MAX_RANGE_MILES` / `VEHICLE_MPG` | 500 / 10 | Vehicle |
| `STOP_PENALTY_USD` | 5 | Default stop penalty |
| `MAX_OFF_ROUTE_MILES` | 5 | Default corridor width |
| `FIRST_STOP_WITHIN_MILES` | 25 | Start-empty window |
| `GEOCODER_FALLBACK_ENABLED` | True | Allow Nominatim for street addresses |

---

## Project layout

```
config/                       Django settings (env-driven), URLs, WSGI (warms data at startup)
route_planner/
  views.py, serializers.py    HTTP layer: GET/POST /api/route/, /api/route/map/, /api/health/
  exceptions.py               Error types + one JSON error format
  models.py                   FuelStation
  data_prep.py, geo_names.py  CSV cleaning, US place-name matching
  services/
    planner.py                Wires the steps together, builds the response (Decimal money)
    locations.py              Start/finish parsing (offline first)
    routing.py                OSRM / OpenRouteService client, polyline decoding, cache
    stations.py               Stations along the route (KD-tree)
    optimizer.py              Cheapest fuel plan (dynamic program)
    places.py, geo.py         Census place index, distances, line simplification
  management/commands/        import_stations, build_us_places, geocode_missing_stations
  templates/route_planner/    map.html (Leaflet)
  tests/
data/                         Fuel CSV + prepared coordinate files (committed)
postman/                      Postman collection
```
