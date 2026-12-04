#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p data/sources

curl -fLsS --max-time 120 https://download.geonames.org/export/dump/US.zip -o data/sources/geonames-US.zip
curl -fLsS --max-time 120 https://download.geonames.org/export/zip/US.zip -o data/sources/geonames-postal-US.zip
curl -fLsS --max-time 120 https://www2.census.gov/geo/tiger/GENZ2025/kml/cb_2025_us_state_5m.zip -o data/sources/census-states.zip
for query in osm-fuel osm-exits; do
  output="data/sources/${query}.csv"
  if [[ $query == osm-fuel ]]; then output="data/sources/osm-fuel-places.csv"; fi
  curl -fSsG --compressed --max-time 120 -H 'Accept: text/csv' \
    --data-urlencode "query@scripts/queries/${query}.rq" \
    https://qlever.dev/api/osm-planet -o "$output"
done
uv run python scripts/prepare_geodata.py
uv run python scripts/make_sample_prices.py
