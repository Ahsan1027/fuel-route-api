"""ONE-TIME data prep: build data/us_places.csv from the US Census Gazetteer.

The output file is committed to the repo, so you normally never need to run this.
It is the offline "phone book" of ~US city/town coordinates used to:
  * place each fuel station on the map (the fuel CSV has no coordinates), and
  * turn a request like "Dallas, TX" into coordinates without any external API call.

Source (public domain): https://www.census.gov/geographies/reference-files/time-series/geo/gazetteer-files.html
"""

import csv
import io
import zipfile
from pathlib import Path

import requests
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from route_planner.geo_names import US_STATES, display_name
from route_planner.services.geo import haversine_miles

GAZETTEER_BASE = "https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2024_Gazetteer"
SOURCES = [
    # (file, rank) - lower rank wins when two places share a name in one state.
    ("2024_Gaz_place_national", "place"),      # incorporated places + CDPs
    ("2024_Gaz_cousubs_national", "cousub"),   # towns/townships (New England, PA, MI, ...)
]
CDP_LSAD = "57"
# A township within this distance of a same-named city is the same town listed twice.
DUPLICATE_RADIUS_MILES = 10


STATISTICAL_SUFFIXES = (" CCD", " UT", " precinct", " district", " subarea")


def rank_for(source: str, lsad: str, name: str) -> int:
    """0 city/town, 1 CDP, 2 township/New England town, 3 statistical area only (weak)."""
    if source == "place":
        return 1 if lsad == CDP_LSAD else 0
    return 3 if name.endswith(STATISTICAL_SUFFIXES) else 2


class Command(BaseCommand):
    help = "Build data/us_places.csv (US place names -> coordinates) from the Census Gazetteer."

    def add_arguments(self, parser):
        parser.add_argument("--source-dir", help="Folder with already-downloaded Gazetteer .txt files (optional).")
        parser.add_argument("--output", default=str(settings.BASE_DIR / "data" / "us_places.csv"))

    def handle(self, *args, **opts):
        rows = []
        places_by_name: dict[tuple[str, str], list[tuple[float, float]]] = {}
        for filename, source in SOURCES:
            text = self._read_gazetteer(filename, opts.get("source_dir"))
            count = 0
            for raw in csv.DictReader(io.StringIO(text), delimiter="\t"):
                r = {k.strip(): (v or "").strip() for k, v in raw.items()}
                state = r["USPS"]
                if state not in US_STATES:
                    continue  # skip Puerto Rico etc.
                name = r["NAME"]
                lat, lon = float(r["INTPTLAT"]), float(r["INTPTLONG"])
                key = (display_name(name).lower(), state)
                if source == "place":
                    places_by_name.setdefault(key, []).append((lat, lon))
                elif any(haversine_miles(lat, lon, plat, plon) < DUPLICATE_RADIUS_MILES
                         for plat, plon in places_by_name.get(key, [])):
                    continue  # same town already listed in the places file
                rows.append({
                    "name": name,
                    "state": state,
                    "lat": f"{lat:.5f}",
                    "lon": f"{lon:.5f}",
                    "rank": rank_for(source, r.get("LSAD", ""), name),
                })
                count += 1
            self.stdout.write(f"{filename}: {count} rows")

        out = Path(opts["output"])
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=["name", "state", "lat", "lon", "rank"])
            writer.writeheader()
            writer.writerows(rows)
        self.stdout.write(self.style.SUCCESS(f"Wrote {len(rows)} places to {out}"))

    def _read_gazetteer(self, filename: str, source_dir: str | None) -> str:
        if source_dir:
            path = Path(source_dir) / f"{filename}.txt"
            if not path.exists():
                raise CommandError(f"Missing {path}")
            return path.read_text(encoding="latin-1")
        url = f"{GAZETTEER_BASE}/{filename}.zip"
        self.stdout.write(f"Downloading {url} ...")
        resp = requests.get(url, timeout=120)
        resp.raise_for_status()
        with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
            return zf.read(f"{filename}.txt").decode("latin-1")
