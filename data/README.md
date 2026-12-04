# Data provenance

| File | Source and terms |
| --- | --- |
| `osm-fuel.csv.gz` and `osm-exits.csv.gz` | © OpenStreetMap contributors. Fuel POIs and tagged motorway junctions, reduced to point locations from the [OSM Planet QLever endpoint](https://qlever.dev/osm-planet) in December 2026. Available under the [Open Database License 1.0](https://opendatacommons.org/licenses/odbl/1-0/). See [OpenStreetMap copyright and attribution](https://www.openstreetmap.org/copyright). |
| `us-places.csv.gz` and `us-postal.csv.gz` | U.S. [GeoNames](https://www.geonames.org/) populated places and postal-code points, subset and reformatted, under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). [Download source](https://download.geonames.org/export/dump/). |
| `us-states.geojson.gz` | U.S. Census Bureau 2025 1:5,000,000 state cartographic boundary KML, converted to GeoJSON and limited to the 50 states and D.C. [Census boundary files](https://www.census.gov/geographies/mapping-files/time-series/geo/cartographic-boundary.2025.html). |
| `sample-prices.csv` | A geographic sample of OpenStreetMap station points with synthetic fuel prices. OSM points and identifiers are under [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/). Prices are reproducibly generated from station identifiers. |
| `fuel-prices-for-be-assessment.csv` | The Spotter assessment attachment. Place your copy here to run with the supplied prices. It is excluded from Git. |

The reference snapshots are included for immediate startup. Run `scripts/fetch_geodata.sh` to refresh them. The two SPARQL queries used for the OpenStreetMap snapshots are in `scripts/queries/`. The runtime does not call QLever, GeoNames, or the Census boundary downloads.

The offline route tests use `tests/fixtures/osrm-replay.json.gz`, derived from driving routes fetched from the FOSSGIS OSRM service in December 2026. Route data © OpenStreetMap contributors under the [Open Database License](https://opendatacommons.org/licenses/odbl/1-0/). Chicago–Denver, Seattle–Miami and the four additional long routes in the verification notes include captured OSRM responses. Other connected routes use provider-shaped fixtures built from saved geometry, duration and annotated road distances. Two disconnected cases preserve the recorded no-route outcomes. Each test reads fuel prices from its configured CSV at runtime.
