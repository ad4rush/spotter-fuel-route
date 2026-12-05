# Testing and performance notes

The automated test suite validates correctness offline using the bundled synthetic dataset (`data/sample-prices.csv`) and captured OSRM replay fixtures (`tests/fixtures/osrm-replay.json.gz`). When `data/fuel-prices-for-be-assessment.csv` is present locally, the route replay suite also validates all 42 scenarios against the supplied assessment prices.

## Running the suite

```sh
uv sync --locked
uv run --locked python manage.py check
uv run --locked python manage.py test
```

You can also run targeted suites or the replay benchmark script directly:

```sh
uv run --locked python manage.py test tests.test_fuel_grid tests.test_optimizer
uv run --locked python manage.py test tests.test_route_replays
uv run --locked python -m scripts.benchmark_replay interior
uv run --locked python -m scripts.benchmark_replay coast_to_coast --gzip
```

## Test coverage

| Area | What is verified |
| --- | --- |
| Fuel-grid exact oracle (`tests/test_fuel_grid.py`) | Compares `choose_stops` against a brute-force discrete solver (`0..10` fuel units of 5 gallons each) across small station layouts covering ties, detours, absent stations, and infeasible gaps. |
| Optimizer properties (`tests/test_optimizer.py`) | Checks 1,200 generated trips across 12 scenarios (uniform/ascending/descending prices, clusters, wide gaps, large access detours, 500-mile boundary cases, high contrast) against an independent fixed-tour greedy oracle, verifying tank feasibility on every leg. |
| Spatial lookup & geometry (`tests/test_station_geometry.py`) | Validates STRtree corridor lookups against brute-force point-to-segment projections, split visits when a route leaves and re-enters a station corridor, antimeridian routes, exit/locality estimates, and starting fuel pricing. |
| Routing, upstream & HTTP caching (`tests/test_routing.py`, `tests/test_upstream.py`, `tests/test_http_cache.py`, `tests/test_locations.py`) | Covers OSRM polyline decoding, gzip response handling and malformed compressed bodies, negative-cache lifetimes for `NoRoute`, single-flight coalescing across concurrent identical requests, cache isolation across endpoints/providers/CSV edits, and cached gzip byte reuse (`TripGZipMiddleware`). |
| Full API & route replays (`tests/test_api.py`, `tests/test_route_replays.py`) | Exercises 42 U.S. routes (local, regional, coast-to-coast, ZIP codes, coordinates, street addresses, Alaska, Hawaiʻi, and disconnected cases), confirming receipt rounding, tank balance reconciliation, and provider call counts (`1` OSRM call cold, `0` on repeat). |
| Postman collection (`docs/Fuel-Route.postman_collection.json`) | Three end-to-end API assertions covering a multi-stop trip (`Chicago, IL` -> `Denver, CO`), a single-tank trip (`Chicago, IL` -> `Milwaukee, WI`), and a rejected non-U.S. coordinate (`422 outside_usa`). |

## Replay benchmarks

Using `scripts/benchmark_replay.py` locally with `data/fuel-prices-for-be-assessment.csv` and the saved OSRM fixture (excluding external network latency):

| Route | Encoding | Cold first request (incl. catalog load) | Warm recompute (`p50` / `p95`, 25 runs) | Cached repeat (`p50` / `p95`, 25 runs) | Provider calls |
| --- | --- | ---: | ---: | ---: | ---: |
| `Chicago -> Denver` (`interior`) | `identity` | 2,048 ms | 19.2 ms / 135.2 ms | 0.10 ms / 0.29 ms | 1 |
| `Seattle -> Miami` (`coast_to_coast`) | `gzip` | 2,169 ms | 199.7 ms / 213.7 ms | 0.43 ms / 0.56 ms | 1 |

Key latency choices:
- **Catalog preloading**: the station catalog builds in a background thread while the first uncached OSRM request is in flight.
- **Polyline + gzip upstream**: requesting OSRM's 6-decimal polyline format over gzip instead of uncompressed GeoJSON significantly shrinks upstream payload size on multi-thousand-mile routes.
- **Separate cache aliases + pre-compressed gzip cache**: routing, geocoding, raw JSON responses, and pre-compressed gzip responses use isolated Django `LocMemCache` stores, with `TripGZipMiddleware` reusing compressed bytes for repeat gzip clients.

## Modeling assumptions & trade-offs

- **Station confidence tiers**: the planner prefers matched OSM station points (`2`-mile corridor) when they cover the full trip, falling back to `osm_exit_estimate` (`2`-mile corridor + `0.5`-mile access) and then `locality_estimate` (`1.25`-mile corridor) only if coverage gaps remain, rather than mixing lower-confidence coordinate estimates into routes already covered by mapped stations.
- **Duplicate/multi-quote prices**: when multiple distinct prices exist for the same truckstop ID and locality, the loader uses the median price.
- **Estimated access**: access mileage to/from a station is modeled at `1.5x` straight-line distance each way (charged against both fuel spend and the 500-mile tank limit).
