"""Generate synthetic prices for a sample of mapped OpenStreetMap fuel locations."""
import csv
import gzip
import hashlib
import math
from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / "data"


def main():
    cells = set()
    seen = set()
    with gzip.open(DATA / "osm-fuel.csv.gz", "rt", encoding="utf-8") as source:
        with (DATA / "sample-prices.csv").open("w", newline="", encoding="utf-8") as file:
            writer = csv.writer(file, lineterminator="\n")
            writer.writerow([
                "OPIS Truckstop ID", "Truckstop Name", "Address", "City", "State", "Rack ID",
                "Retail Price", "Latitude", "Longitude",
            ])
            for osm_id, name, _, city, state, lat, lon in csv.reader(source):
                cell = (math.floor(float(lat) * 10), math.floor(float(lon) * 10))
                if not city or cell in cells or osm_id in seen:
                    continue
                cells.add(cell)
                seen.add(osm_id)
                digest = hashlib.sha256(osm_id.encode()).digest()
                price = (285 + int.from_bytes(digest[:2], "big") % 170) / 100
                writer.writerow([osm_id, name, "", city, state, "sample", f"{price:.2f}", lat, lon])


if __name__ == "__main__":
    main()
