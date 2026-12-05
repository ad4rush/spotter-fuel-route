"""Run from the repository root with python -m scripts.benchmark_replay."""
import argparse
import gzip
import json
import math
import os
from pathlib import Path
from statistics import median
from time import perf_counter
from unittest.mock import patch

import django
from django.conf import settings
from django.core.cache import caches
from django.test import Client, override_settings


def main():
    parser = argparse.ArgumentParser(description="Measure the route API offline with a saved OSRM response.")
    parser.add_argument("route", choices=("interior", "coast_to_coast"), default="interior", nargs="?")
    parser.add_argument("--samples", type=int, default=25)
    parser.add_argument("--gzip", action="store_true", help="Request gzip-compressed API responses")
    args = parser.parse_args()
    if args.samples < 1:
        parser.error("--samples must be positive")
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "fuelroute.settings")
    django.setup()
    path = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "osrm-replay.json.gz"
    with gzip.open(path, "rt") as source:
        case = json.load(source)[args.route]

    client = Client()
    headers = {"Accept-Encoding": "gzip" if args.gzip else "identity"}

    def timed_request():
        start = perf_counter()
        response = client.post("/api/v1/routes/", case["request"], content_type="application/json", headers=headers)
        elapsed = (perf_counter() - start) * 1000
        if response.status_code != 200:
            raise RuntimeError(f"HTTP {response.status_code}: {response.content[:200]!r}")
        return elapsed

    with override_settings(ALLOWED_HOSTS=["testserver"]), patch(
        "fuelroute.routing.get_json", return_value=case["routing"],
    ) as provider:
        print(f"{args.route}, {settings.FUEL_CSV.name}, {headers['Accept-Encoding']}")
        print(f"First request in fresh process: {timed_request():.2f} ms (fixture transport)")
        for stage in ("recompute with cached route", "repeat response"):
            samples = []
            for _ in range(args.samples):
                if stage == "recompute with cached route":
                    caches["trip_responses"].clear()
                samples.append(timed_request())
            p95 = sorted(samples)[math.ceil(len(samples) * .95) - 1]
            print(f"{stage} ({len(samples)} samples): p50 {median(samples):.2f} ms, p95 {p95:.2f} ms")
        print(f"Routing provider calls across all requests: {provider.call_count}")
        if provider.call_count != 1:
            raise RuntimeError("Expected one routing call across the cold request and all repeats")


if __name__ == "__main__":
    main()
