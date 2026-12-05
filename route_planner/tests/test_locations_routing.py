"""Tests for start/finish parsing and the routing client (no real network calls)."""

from unittest import mock

import requests
from django.conf import settings
from django.core.cache import cache
from django.test import SimpleTestCase, override_settings

from route_planner.exceptions import LocationError, RouteNotFoundError, RoutingServiceError
from route_planner.services.locations import resolve_location
from route_planner.services.routing import decode_polyline, get_route


def fake_response(status=200, payload=None):
    resp = mock.Mock(status_code=status)
    resp.json.return_value = payload if payload is not None else {}
    resp.raise_for_status.side_effect = None if status < 400 else requests.HTTPError(str(status))
    return resp


class ResolveLocationOfflineTests(SimpleTestCase):
    """City/state and coordinates must resolve with ZERO network calls."""

    def setUp(self):
        patcher = mock.patch("route_planner.services.locations.requests.get",
                             side_effect=AssertionError("no network call expected"))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_city_state_formats(self):
        for text in ["Chicago, IL", "chicago il", "Chicago, Illinois", "Chicago, IL, USA"]:
            loc = resolve_location(text, "start")
            self.assertEqual(loc.label, "Chicago, IL", text)
            self.assertEqual(loc.method, "city_state")
            self.assertEqual(loc.external_api_calls, 0)

    def test_spelling_variants(self):
        self.assertEqual(resolve_location("Saint Louis, MO", "start").label, "St. Louis, MO")
        self.assertEqual(resolve_location("Santa Fe New Mexico", "start").label, "Santa Fe, NM")

    def test_unique_city_without_state(self):
        self.assertEqual(resolve_location("Albuquerque", "start").label, "Albuquerque, NM")

    def test_ambiguous_city_without_state_asks_for_state(self):
        with self.assertRaisesMessage(LocationError, "Add the state"):
            resolve_location("Springfield", "start")

    def test_coordinates_both_orders_and_object(self):
        a = resolve_location("41.8781,-87.6298", "start")
        b = resolve_location("-87.6298,41.8781", "start")        # lon,lat by mistake
        c = resolve_location({"lat": 41.8781, "lon": -87.6298}, "start")
        for loc in (a, b, c):
            self.assertAlmostEqual(loc.lat, 41.8781)
            self.assertAlmostEqual(loc.lon, -87.6298)

    def test_rejects_outside_usa(self):
        for value in ["43.6532,-79.3832", "19.4326,-99.1332", "51.5,-0.12", "Toronto, ON", "Atlantis, ZZ"]:
            with self.assertRaises(LocationError, msg=value):
                resolve_location(value, "start")

    def test_rejects_alaska_and_hawaii(self):
        for value in ["Anchorage, AK", "Honolulu, Hawaii", "Hilo", "21.3069,-157.8583"]:
            with self.assertRaisesMessage(LocationError, "contiguous USA"):
                resolve_location(value, "start")

    def test_rejects_empty_and_bad_values(self):
        for value in ["", "   ", None, 42, {"lat": 1}]:
            with self.assertRaises(LocationError, msg=repr(value)):
                resolve_location(value, "start")


@override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}})
class ResolveLocationGeocoderTests(SimpleTestCase):
    def setUp(self):
        cache.clear()

    @mock.patch("route_planner.services.locations.requests.get")
    def test_street_address_uses_one_geocoder_call_then_cache(self, get):
        get.return_value = fake_response(payload=[{
            "lat": "38.8977", "lon": "-77.0365", "display_name": "White House, Washington, DC",
            "address": {"country_code": "us", "ISO3166-2-lvl4": "US-DC"},
        }])
        first = resolve_location("1600 Pennsylvania Ave NW, Washington, DC", "start")
        second = resolve_location("1600 Pennsylvania Ave NW, Washington, DC", "start")
        self.assertEqual(get.call_count, 1)
        self.assertEqual((first.external_api_calls, second.external_api_calls), (1, 0))
        self.assertEqual(get.call_args.kwargs["params"]["countrycodes"], "us")

    @mock.patch("route_planner.services.locations.requests.get")
    def test_town_not_in_list_must_be_a_settlement_in_that_state(self, get):
        get.return_value = fake_response(payload=[{
            "lat": "32.29", "lon": "-106.74", "display_name": "Somewhere, Texas",
            "address": {"country_code": "us", "ISO3166-2-lvl4": "US-TX"},
        }])
        with self.assertRaisesMessage(LocationError, "not found in NM"):
            resolve_location("Austin, NM", "start")
        self.assertEqual(get.call_args.kwargs["params"]["featureType"], "settlement")

    @mock.patch("route_planner.services.locations.requests.get", side_effect=requests.Timeout())
    def test_geocoder_down_gives_clear_400(self, _get):
        with self.assertRaisesMessage(LocationError, "could not be looked up"):
            resolve_location("Mount Rushmore", "start")


OSRM_OK = {"code": "Ok", "routes": [{"distance": 1609.344 * 10, "duration": 3600,
                                      "geometry": "_p~iF~ps|U_ulLnnqC_mqNvxq`@"}]}


@override_settings(
    CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}},
    ROUTING={**settings.ROUTING, "PROVIDER": "osrm"},
)
class RoutingTests(SimpleTestCase):
    def setUp(self):
        cache.clear()

    def test_decode_polyline_matches_google_example(self):
        pts = decode_polyline("_p~iF~ps|U_ulLnnqC_mqNvxq`@", 5)
        self.assertEqual(pts.round(3).tolist(), [[38.5, -120.2], [40.7, -120.95], [43.252, -126.453]])

    @mock.patch("route_planner.services.routing.requests.request")
    def test_osrm_one_call_then_cached(self, request):
        request.return_value = fake_response(payload={**OSRM_OK, "routes": [{**OSRM_OK["routes"][0],
                                             "geometry": "_p~iF~ps|U_ulLnnqC_mqNvxq`@"}]})
        r1 = get_route(41.0, -87.0, 32.0, -96.0)
        r2 = get_route(41.0, -87.0, 32.0, -96.0)
        self.assertEqual(request.call_count, 1)
        self.assertEqual((r1.external_api_calls, r2.external_api_calls), (1, 0))
        self.assertAlmostEqual(r1.distance_miles, 10.0)
        url = request.call_args.args[1]
        self.assertIn("/route/v1/driving/-87.0,41.0;-96.0,32.0", url)   # OSRM wants lon,lat

    @mock.patch("route_planner.services.routing.requests.request")
    def test_osrm_no_route(self, request):
        request.return_value = fake_response(400, {"code": "NoRoute", "message": "Impossible route"})
        with self.assertRaises(RouteNotFoundError):
            get_route(41.0, -87.0, 32.0, -96.0)

    @mock.patch("route_planner.services.routing.requests.request", side_effect=requests.Timeout())
    def test_timeout_is_502(self, _request):
        with self.assertRaises(RoutingServiceError) as ctx:
            get_route(41.0, -87.0, 32.0, -96.0)
        self.assertEqual(ctx.exception.status_code, 502)

    @mock.patch("route_planner.services.routing.requests.request")
    def test_ors_uses_new_heigit_url_and_key(self, request):
        request.return_value = fake_response(payload={"routes": [{
            "summary": {"distance": 16093.44, "duration": 7200}, "geometry": "_p~iF~ps|U_ulLnnqC_mqNvxq`@"}]})
        with override_settings(ROUTING={**settings.ROUTING, "PROVIDER": "ors", "ORS_API_KEY": "k123"}):
            route = get_route(41.0, -87.0, 32.0, -96.0)
        method, url = request.call_args.args
        self.assertEqual(method, "POST")
        self.assertTrue(url.startswith("https://api.heigit.org/openrouteservice/v2/directions/"))
        self.assertEqual(request.call_args.kwargs["headers"]["Authorization"], "k123")
        self.assertAlmostEqual(route.distance_miles, 10.0)

    @mock.patch("route_planner.services.routing.requests.request")
    def test_ors_bad_key(self, request):
        request.return_value = fake_response(403, {"error": "Access to this API has been disallowed"})
        with (
            override_settings(ROUTING={**settings.ROUTING, "PROVIDER": "ors", "ORS_API_KEY": "bad"}),
            self.assertRaisesMessage(RoutingServiceError, "rejected the API key"),
        ):
            get_route(41.0, -87.0, 32.0, -96.0)
