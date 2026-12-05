# Fuel Route

A Django API that returns a U.S. driving route, fuel stops, gallons to buy, and trip fuel cost. It uses a 500-mile range and 10 miles per gallon, equivalent to a 50-gallon tank.

## Run locally

Install Python 3.12 or later and [uv](https://docs.astral.sh/uv/). The project pins Django 6.1.4 and includes a dependency lockfile.

```sh
uv sync --locked
uv run python manage.py runserver
```

Open [the API explorer](http://127.0.0.1:8000/) for an interactive map, HTTP status and timing, JSON inspection, and GeoJSON download. You can also import [the Postman collection](docs/Fuel-Route.postman_collection.json).

The repository runs with clearly labeled synthetic prices. For the assessment prices, save the original attachment as `data/fuel-prices-for-be-assessment.csv` before starting the server. To use a file elsewhere, set `FUEL_CSV=/path/to/fuel-prices-for-be-assessment.csv`. The response identifies which dataset was used.

## Request

```sh
curl --compressed http://127.0.0.1:8000/api/v1/routes/ \
  -H 'Content-Type: application/json' \
  -d '{"start":"Chicago, IL","finish":"Denver, CO"}'
```

Each endpoint accepts `City, ST`, a five-digit ZIP code, a U.S. street address, or a coordinate object such as `{"lat":41.8781,"lon":-87.6298}`. City and ZIP inputs use reference points. Street addresses use the U.S. Census geocoder. The response includes the resolved and road-snapped coordinates. GeoJSON coordinates are always longitude, latitude.

| Response field | Meaning |
| --- | --- |
| `trip` | OSRM route distance and duration, estimated detour and driving distance, stop count, and longest modeled leg. |
| `fuel.estimated_total_fuel_cost_usd` | Estimated value of starting fuel consumed plus fuel bought on the road, in U.S. dollars. |
| `fuel.en_route_fuel_spend_usd` | Cash spent at planned stops. A trip covered by the starting tank has zero en-route spend. |
| `fuel_stops` | Ordered stops with source, price, amount purchased, estimated access, and fuel on arrival and departure. |
| `map` | GeoJSON FeatureCollection with the OSRM route, endpoints, station points and estimated access lines. |
| `data` | Price dataset, station location coverage and the accuracy tier used for the plan. |

For billing, gallons are rounded to nine decimal places before multiplication by the per-gallon price. USD totals are summed in decimal and rounded half up to cents at the end. Individual receipt amounts can differ by a cent when summed. Errors are JSON with `error.code` and `error.message`. Common responses are `400` for invalid input, `422` for an unknown or outside-U.S. endpoint, no driving route, or a gap in priced-station coverage, and `502`–`504` for provider failures. The `Server-Timing` header reports application time.

## Fuel planning

- The vehicle begins with a full tank. Starting fuel consumed is valued at the nearest priced station within 50 miles, with the dataset median as fallback. The cost of the fixed starting fuel is separate from the optimizer's objective.
- The importer filters to U.S. records and uses the median of distinct prices for each station ID and locality. It matches stations to local OpenStreetMap fuel POIs using station name, store number, and proximity. An exact highway/exit reference or locality center can supply an explicitly labeled estimate when a station cannot be matched. Unlocated rows are counted and omitted.
- A spatial index narrows candidates along the OSRM geometry. Candidates are projected onto road-distance annotations and ordered by distance from the start. A route that leaves a station’s corridor and later passes it again offers a separate refueling opportunity on each pass. The planner uses mapped stations when they support the whole trip, adds estimated exits when required, and adds locality estimates if coverage is still insufficient.
- The optimizer minimizes fuel spend for the selected candidate set on the fixed route. Stops are optional, and partial purchases are allowed. At an optimum, a positive purchase can be chosen to either leave with a full tank or reach the next purchase with an empty tank. The dynamic program considers both states. For each station it indexes arrivals by remaining fuel, using prefix minima to price transitions without enumerating previous stop sequences. The test suite checks it against exhaustive enumeration on small routes.
- Access is modeled as a round trip at 1.5× straight-line distance each way. Exit estimates add half a mile of access each way. The planner charges that mileage for fuel and checks it against tank capacity. The access lines and miles are estimates. The route geometry follows OSRM and the public CSV can contain incomplete or stale station information.

## Routing and performance

A new city, ZIP or coordinate route uses one uncached [OSRM routing request](https://project-osrm.org/docs/). It requests gzip and the full-resolution six-decimal polyline, which the API decodes into GeoJSON. A new street address can add one [Census request](https://geocoding.geo.census.gov/geocoder/Geocoding_Services_API.html) per endpoint. City and ZIP geocoding, station matching, candidate lookup and optimization use local data. The browser fetches [OpenStreetMap tiles](https://www.openstreetmap.org/copyright) when displaying the map.

The demo uses the free, keyless [FOSSGIS OSRM endpoint](https://routing.openstreetmap.de/about.html). A process-local cache reuses routes for an hour, confirmed no-route results for five minutes, and resolved addresses for a day. The first station catalog load overlaps the routing request. Successful JSON responses up to 1 MiB are cached for up to five minutes in a separate 24-entry cache. Entries depend on the active fuel file revision, provider, and resolved endpoints, and expire when the underlying route does. Concurrent identical route misses are coalesced, and requests to the demo endpoint are spaced by one second in each process. For a multi-process deployment, configure your own OSRM endpoint with `OSRM_URL`, or coordinate shared caching and rate limits across workers.

In a local run with the assessment CSV, Chicago to Denver returned two stops, a longest modeled leg of 372.28 miles, and an estimated total cost of $332.94. See [testing and benchmarks](docs/verification.md) for the test suite, replay benchmarks, and modeling notes.

See [data provenance](data/README.md) for licensing and snapshot refresh commands.

```sh
uv run python manage.py check
uv run python manage.py test
```
