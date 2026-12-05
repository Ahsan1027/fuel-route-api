"""Tests for cleaning the fuel CSV and placing stations on the map."""

import io
import tempfile
from decimal import Decimal
from pathlib import Path

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase

from route_planner.data_prep import read_us_stations
from route_planner.geo_names import census_name_variants, display_name, normalize_place_name
from route_planner.models import FuelStation
from route_planner.services.geo import haversine_miles
from route_planner.services.places import find_place

CSV_HEADER = "OPIS Truckstop ID,Truckstop Name,Address,City,State,Rack ID,Retail Price\n"


class PlaceNameTests(SimpleTestCase):
    def test_spelling_variants_get_the_same_key(self):
        self.assertEqual(normalize_place_name("Saint Johns"), normalize_place_name("St. Johns"))
        self.assertEqual(normalize_place_name("Mc Calla"), normalize_place_name("McCalla"))
        self.assertEqual(normalize_place_name("S Coffeyville"), normalize_place_name("South Coffeyville"))
        self.assertEqual(normalize_place_name("Sault Sainte Marie"), normalize_place_name("Sault Ste. Marie"))

    def test_census_suffix_is_case_sensitive(self):
        # "Webster city" (a small city) must NOT become "Webster City" (a different town).
        self.assertEqual(census_name_variants("Webster city"), [("Webster", 0)])
        self.assertIn(("Webster City", 0), census_name_variants("Webster City city"))
        self.assertEqual(display_name("Abanda CDP"), "Abanda")

    def test_consolidated_city_names(self):
        variants = dict(census_name_variants("Nashville-Davidson metropolitan government (balance)"))
        self.assertEqual(variants["Nashville"], 1)
        self.assertEqual(dict(census_name_variants("Boise City city"))["Boise"], 1)


class ReadCsvTests(SimpleTestCase):
    def _read(self, body: str):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "prices.csv"
            path.write_text(CSV_HEADER + body, encoding="utf-8")
            return read_us_stations(path)

    def test_keeps_cheapest_price_per_station_and_drops_canada(self):
        stations, stats = self._read(
            '105,TA SAGINAW,"I-75, EXIT 144-B",Bridgeport,MI,260,3.339\n'
            '105,TA SAGINAW,"I-75, EXIT 144-B",Bridgeport,MI,260,3.269\n'
            '105,TA SAGINAW,"I-75, EXIT 144-B",Bridgeport,MI,260,3.429\n'
            "629,FLYING J #850,TCH-16,Edmonton,AB,80,4.39948962\n"
            "36,SHENANDOAH,US-11,Mount Jackson                 ,VA,60,2.899\n"
        )
        by_id = {s.opis_id: s for s in stations}
        self.assertEqual(set(by_id), {105, 36})
        self.assertEqual(by_id[105].price, Decimal("3.269"))
        self.assertEqual(by_id[105].price_rows, 3)
        self.assertEqual(by_id[36].city, "Mount Jackson")  # trailing spaces removed
        self.assertEqual(stats["non_us_rows"], 1)

    def test_skips_bad_rows(self):
        stations, stats = self._read("1,A,addr,Tomah,WI,1,not-a-price\n2,B,addr,Tomah,WI,1,0\n")
        self.assertEqual(stations, [])
        self.assertEqual(stats["bad_rows"], 2)


class FindPlaceTests(SimpleTestCase):
    def test_known_towns(self):
        self.assertAlmostEqual(find_place("Webster City", "IA").lat, 42.46, places=1)
        self.assertAlmostEqual(find_place("Kansas City", "MO").lon, -94.55, places=1)
        self.assertIsNotNone(find_place("Mc Calla", "AL"))
        self.assertIsNone(find_place("Not A Real Town", "TX"))

    def test_ambiguous_names_are_flagged(self):
        self.assertTrue(find_place("Liberty", "PA").ambiguous)  # two boroughs, 180 miles apart


class ImportStationsTests(TestCase):
    """Runs the real import against the real assessment file."""

    @classmethod
    def setUpTestData(cls):
        call_command("import_stations", stdout=io.StringIO())

    def test_every_us_station_is_imported_once(self):
        self.assertEqual(FuelStation.objects.count(), 6626)
        self.assertFalse(FuelStation.objects.filter(state__in=["AB", "ON", "BC"]).exists())

    def test_cheapest_price_is_kept(self):
        self.assertEqual(FuelStation.objects.get(opis_id=105).price, Decimal("3.269"))

    def test_ambiguous_town_uses_reviewed_location(self):
        # LIBERTY EXXON, US-15 & SR-414 -> Liberty, Tioga County (not Liberty near Pittsburgh)
        s = FuelStation.objects.get(opis_id=65533)
        self.assertLess(haversine_miles(s.latitude, s.longitude, 41.558, -77.105), 3)

    def test_all_coordinates_are_inside_the_lower_48(self):
        self.assertFalse(FuelStation.objects.exclude(latitude__range=(24, 50), longitude__range=(-125, -66)).exists())
