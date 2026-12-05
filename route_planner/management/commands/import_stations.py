"""Load the fuel price CSV into the database, with coordinates for every station.

Works fully offline using two files committed to the repo:
  data/us_places.csv                    US Census place coordinates (~97% of stations)
  data/station_geocode_overrides.csv    reviewed answers for missing/weak/ambiguous towns (win)

Safe to run again: it replaces the station table inside one transaction.

Usage:  python manage.py import_stations [--csv path/to/fuel-prices.csv]
"""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from route_planner.data_prep import read_us_stations
from route_planner.management.commands.geocode_missing_stations import load_overrides
from route_planner.models import FuelStation
from route_planner.services.places import find_place

# Rough box around the 50 US states - catches any coordinate that is clearly wrong.
US_LAT_RANGE = (18.0, 72.0)
US_LON_RANGE = (-180.0, -65.0)


class Command(BaseCommand):
    help = "Import fuel stations (US only, one row per station, cheapest price) with coordinates."

    def add_arguments(self, parser):
        parser.add_argument(
            "--csv", default=str(settings.BASE_DIR / "data" / "fuel-prices-for-be-assessment.csv")
        )

    def handle(self, *args, **opts):
        raw_stations, stats = read_us_stations(opts["csv"])
        overrides = load_overrides()

        to_create, unlocated = [], []
        counts = {FuelStation.LocationSource.CENSUS: 0, FuelStation.LocationSource.NOMINATIM: 0}
        for s in raw_stations:
            # Reviewed overrides win: they exist exactly where the Census list is missing,
            # weak (county division only) or ambiguous (same name twice in one state).
            override = overrides.get((s.city.lower(), s.state))
            place = find_place(s.city, s.state)
            if override:
                lat, lon = float(override["lat"]), float(override["lon"])
                source = FuelStation.LocationSource.NOMINATIM
            elif place:
                lat, lon, source = place.lat, place.lon, FuelStation.LocationSource.CENSUS
            else:
                unlocated.append(f"{s.opis_id} {s.city}, {s.state}")
                continue
            if not (US_LAT_RANGE[0] <= lat <= US_LAT_RANGE[1] and US_LON_RANGE[0] <= lon <= US_LON_RANGE[1]):
                raise CommandError(f"Station {s.opis_id} got coordinates outside the US: {lat}, {lon}")
            counts[source] += 1
            to_create.append(FuelStation(
                opis_id=s.opis_id, name=s.name, address=s.address, city=s.city, state=s.state,
                rack_id=s.rack_id, price=s.price, price_rows=s.price_rows,
                latitude=lat, longitude=lon, location_source=source,
            ))

        with transaction.atomic():
            FuelStation.objects.all().delete()
            FuelStation.objects.bulk_create(to_create, batch_size=1000)

        self.stdout.write(
            f"CSV rows: {stats['rows']} | skipped non-US rows: {stats['non_us_rows']} | "
            f"bad rows: {stats['bad_rows']} | unique US stations: {stats['unique_us_stations']}"
        )
        self.stdout.write(
            f"Located via Census: {counts['census']} | via saved geocodes: {counts['nominatim']} | "
            f"not located: {len(unlocated)}"
        )
        if unlocated:
            self.stdout.write(self.style.WARNING("Not imported (no coordinates): " + "; ".join(unlocated)))
            self.stdout.write("Run `python manage.py geocode_missing_stations` to fix, then import again.")
        self.stdout.write(self.style.SUCCESS(f"Imported {len(to_create)} stations."))
