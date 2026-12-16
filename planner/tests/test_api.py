import json
from typing import ClassVar
from unittest.mock import patch

import numpy as np
import requests
from django.core.cache import cache, caches
from django.test import SimpleTestCase, override_settings
from rest_framework.test import APISimpleTestCase

from planner import routing
from planner.catalog import resolve, stations
from planner.geometry import candidates
from planner.routing import METERS_PER_MILE, Route, RoutingError
from planner.tests.test_optimizer import option
from planner.views import RouteThrottle


def response(miles):
    return Route([[-87, 41], [-96, 32]], tuple(miles))


class CatalogTests(SimpleTestCase):
    def test_zip_city_state_and_abbreviations(self):
        self.assertEqual(resolve("10001").label, "New York, NY 10001")
        self.assertEqual(resolve("  Saint Louis MO "), resolve("St. Louis, MO"))
        self.assertIsNotNone(resolve("st louis mo"))
        self.assertIsNone(resolve("London, UK"))
        self.assertIsNone(resolve("Toronto, ON"))

    def test_reference_prices_are_deduplicated(self):
        records = stations()
        self.assertGreater(len(records), 2000)
        self.assertEqual(len(records), len({s.point for s in records}))
        self.assertEqual(
            str(next(s.price for s in records if s.opis_id == 105)), "3.269"
        )
        self.assertTrue(all(s.price > 0 for s in records))

    @patch("planner.geometry.station_points")
    def test_projection_between_vertices_and_corridor_cutoff(self, points):
        points.return_value = np.array([[-95, 35.01], [-94, 35.1]])
        result = candidates(Route([[-100, 35], [-90, 35]], (600,)))
        self.assertEqual(len(result), 1)
        self.assertAlmostEqual(result[0].mile, 300)
        self.assertAlmostEqual(result[0].offset, 0.69, places=2)


@override_settings(OSRM_INTERVAL=0)
class ApiTests(APISimpleTestCase):
    url = "/api/route/"
    params: ClassVar = {"start": "Chicago, IL", "finish": "Dallas, TX"}

    def setUp(self):
        cache.clear()
        caches["throttle"].clear()
        self.addCleanup(cache.clear)
        self.addCleanup(caches["throttle"].clear)

    def test_map_sends_only_origin_to_external_tile_service(self):
        for path in ("/", "/map/"):
            response = self.client.get(path, self.params)
            self.assertEqual(
                response["Referrer-Policy"], "strict-origin-when-cross-origin"
            )
            self.assertContains(response, "/map/states.geojson")

    def test_local_map_covers_all_states_and_dc(self):
        response = self.client.get("/map/states.geojson")
        self.assertEqual(response["Content-Type"], "application/geo+json")
        data = json.loads(b"".join(response.streaming_content))
        codes = {feature["properties"]["postal"] for feature in data["features"]}
        self.assertEqual(len(codes), 51)
        self.assertIn("DC", codes)

    @patch("planner.routing.requests.get")
    def test_input_errors_do_not_call_provider(self, get):
        for params in [
            {},
            {"start": "Toronto, ON", "finish": "10001"},
            {"start": "10001"},
            {"start": "10001", "finish": "   "},
            {"start": "10001", "finish": "a" * 241},
        ]:
            with self.subTest(params=params):
                result = self.client.get(self.url, params)
                self.assertEqual(result.status_code, 400)
                self.assertEqual(result.data["error"]["code"], "invalid_location")
        same = self.client.get(self.url, {"start": "Dallas TX", "finish": "Dallas, TX"})
        self.assertEqual(same.status_code, 400)
        self.assertEqual(same.data["error"]["code"], "same_location")
        for value in ["0", "-5", "501", "abc", "nan"]:
            with self.subTest(initial_range=value):
                result = self.client.get(
                    self.url, {**self.params, "initial_range": value}
                )
                self.assertEqual(result.status_code, 400)
                self.assertEqual(result.data["error"]["code"], "invalid_range")
        get.assert_not_called()

    @patch("planner.routing.requests.get")
    def test_method_and_content_negotiation(self, get):
        options = self.client.options(self.url)
        self.assertEqual(options.status_code, 200)
        self.assertEqual(options.data["renders"], ["application/json"])
        self.assertEqual(self.client.post(self.url).status_code, 405)
        result = self.client.get(self.url, self.params, HTTP_ACCEPT="application/xml")
        self.assertEqual(result.status_code, 406)
        get.assert_not_called()

    @patch("planner.routing.drive", return_value=response([150]))
    def test_zip_codes_round_trip_through_map_url(self, drive):
        result = self.client.get(
            self.url, {"start": "02108", "finish": "10001", "extra": "ignored"}
        )
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result["Content-Type"], "application/json")
        self.assertEqual(result.data["start"], "Boston, MA 02108")
        self.assertEqual(result.data["finish"], "New York, NY 10001")
        self.assertEqual(
            result.data["map_url"], "http://testserver/map/?start=02108&finish=10001"
        )
        drive.assert_called_once_with([resolve("02108").point, resolve("10001").point])

    @patch("planner.routing.requests.get")
    def test_short_route_map_and_cache(self, get):
        get.return_value.json.return_value = {
            "code": "Ok",
            "routes": [
                {
                    "legs": [{"distance": 150 * METERS_PER_MILE}],
                    "geometry": {"coordinates": [[-87, 41], [-96, 32]]},
                }
            ],
        }
        first = self.client.get(self.url, self.params)
        data = first.json()
        self.assertEqual(first["X-Route-Cache"], "MISS")
        self.assertEqual(data["stops"], [])
        self.assertEqual(data["fuel_used_gallons"], 15)
        self.assertEqual(data["spent_at_stops_usd"], 0)
        self.assertEqual(
            data["initial_fuel_estimate"]["cost_usd"], data["total_fuel_cost_usd"]
        )
        self.assertEqual(data["geometry"]["type"], "LineString")
        self.assertContains(self.client.get(data["map_url"]), "Fuel Atlas")
        second = self.client.get(self.url, self.params)
        self.assertEqual(second["X-Route-Cache"], "HIT")
        get.assert_called_once()

    @patch("planner.service.candidates", return_value=[option(300, 3)])
    @patch("planner.routing.drive", side_effect=[response([700]), response([301, 401])])
    def test_actual_legs_determine_spending(self, drive, candidates_mock):
        data = self.client.get(self.url, self.params).json()
        self.assertEqual(drive.call_count, 2)
        self.assertEqual(drive.call_args.args[0][1], (-97, 30))
        self.assertEqual(data["distance_miles"], 702)
        self.assertEqual(data["stops"][0]["mile"], 301)
        self.assertEqual(data["spent_at_stops_usd"], 60.6)

    @patch("planner.service.candidates", return_value=[option(150, 3)])
    @patch(
        "planner.routing.drive",
        side_effect=[response([400]), response([150, 250]), response([400])],
    )
    def test_partial_starting_tank_needs_a_stop(self, drive, candidates_mock):
        data = self.client.get(self.url, {**self.params, "initial_range": "200"}).json()
        self.assertEqual(drive.call_count, 2)
        self.assertEqual(data["vehicle"]["initial_gallons"], 20)
        self.assertEqual(data["stops"][0]["gallons"], 20)
        self.assertEqual(data["spent_at_stops_usd"], 60.0)
        self.assertAlmostEqual(
            data["total_fuel_cost_usd"],
            data["initial_fuel_estimate"]["cost_usd"] + 60.0,
            places=2,
        )
        self.assertIn("initial_range=200", data["map_url"])
        # The same trip with a full tank needs no stop and has its own cache entry.
        default = self.client.get(self.url, self.params)
        self.assertEqual(default["X-Route-Cache"], "MISS")
        self.assertEqual(default.json()["stops"], [])
        self.assertNotIn("initial_range", default.json()["map_url"])
        self.assertEqual(drive.call_count, 3)

    @patch("planner.service.candidates", return_value=[option(150, 3)])
    @patch(
        "planner.routing.drive",
        side_effect=[response([400]), response([201, 200]), response([400])],
    )
    def test_first_leg_must_fit_the_starting_fuel(self, drive, candidates_mock):
        result = self.client.get(self.url, {**self.params, "initial_range": "200"})
        self.assertEqual(result.status_code, 422)
        self.assertEqual(result.json()["error"]["code"], "insufficient_coverage")
        self.assertEqual(drive.call_count, 2)
        # A 201-mile first leg fits the full tank, so the default plan is accepted.
        self.assertEqual(self.client.get(self.url, self.params).status_code, 200)

    @patch("planner.service.candidates", return_value=[option(350, 4), option(499, 3)])
    @patch("planner.routing.drive")
    def test_unreachable_exit_replanned_once(self, drive, candidates_mock):
        drive.side_effect = [
            response([700]),
            response([501, 202]),
            response([352, 353]),
        ]
        data = self.client.get(self.url, self.params).json()
        self.assertEqual(drive.call_count, 3)
        self.assertEqual(data["stops"][0]["opis_id"], 350)
        self.assertEqual(data["distance_miles"], 705)

    @patch("planner.service.candidates", return_value=[])
    @patch("planner.routing.drive", return_value=response([550]))
    def test_gap_in_station_coverage(self, drive, candidates_mock):
        result = self.client.get(self.url, self.params)
        self.assertEqual(result.status_code, 422)
        self.assertEqual(result.json()["error"]["code"], "insufficient_coverage")
        drive.assert_called_once()

    @patch("planner.routing.requests.get")
    def test_no_connection_and_upstream_errors(self, get):
        get.return_value.json.return_value = {"code": "NoRoute"}
        self.assertEqual(self.client.get(self.url, self.params).status_code, 422)
        get.return_value.json.return_value = {"code": "Ok", "routes": []}
        self.assertEqual(self.client.get(self.url, self.params).status_code, 502)
        get.side_effect = requests.Timeout()
        self.assertEqual(self.client.get(self.url, self.params).status_code, 502)

    @patch("planner.routing.drive", return_value=response([150]))
    def test_initial_range_quantization_coalesces_cache_keys(self, drive):
        first = self.client.get(self.url, {**self.params, "initial_range": "499.0001"})
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first["X-Route-Cache"], "MISS")

        second = self.client.get(self.url, {**self.params, "initial_range": "499.0002"})
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second["X-Route-Cache"], "HIT")
        drive.assert_called_once()

        third = self.client.get(self.url, {**self.params, "initial_range": "499.1"})
        self.assertEqual(third.status_code, 200)
        self.assertEqual(third["X-Route-Cache"], "MISS")
        self.assertEqual(drive.call_count, 2)

    @patch("planner.routing.drive", return_value=response([0.05]))
    def test_tiny_positive_initial_range_rounding_to_zero_is_rejected(self, drive):
        for value in ["0.01", "0.04"]:
            with self.subTest(initial_range=value):
                result = self.client.get(
                    self.url, {**self.params, "initial_range": value}
                )
                self.assertEqual(result.status_code, 400)
                self.assertEqual(result.data["error"]["code"], "invalid_range")
        drive.assert_not_called()

        ok = self.client.get(self.url, {**self.params, "initial_range": "0.1"})
        self.assertEqual(ok.status_code, 200)
        drive.assert_called_once()

    @patch("planner.routing.drive", return_value=response([150]))
    def test_route_rate_limit_returns_429_and_survives_default_cache_eviction(
        self, drive
    ):
        limit = int(RouteThrottle.rate.split("/")[0])
        for i in range(limit):
            result = self.client.get(
                self.url, {**self.params, "initial_range": f"499.{i:04d}"}
            )
            self.assertEqual(result.status_code, 200)
        # Flood the default LocMemCache past its default 300-entry limit.
        for i in range(400):
            cache.set(f"flood:{i}", i, timeout=60)
        throttled = self.client.get(self.url, self.params)
        self.assertEqual(throttled.status_code, 429)

    @patch("planner.serializers.suggest")
    @patch("planner.routing.drive", return_value=response([150]))
    def test_uncached_free_text_locations_respect_route_throttle(self, drive, suggest):
        with patch.object(RouteThrottle, "rate", "2/min"):
            for _ in range(2):
                self.assertEqual(
                    self.client.get(self.url, self.params).status_code, 200
                )
            throttled = self.client.get(
                self.url,
                {
                    "start": "Some Uncached Free Text Place A",
                    "finish": "Some Uncached Free Text Place B",
                },
            )
        self.assertEqual(throttled.status_code, 429)
        suggest.assert_not_called()

    @override_settings(OSRM_INTERVAL=1.0, OSRM_MAX_WAIT=2.0)
    def test_routing_throttle_bounds_wait_and_fails_fast(self):
        original_next = routing._next_request
        routing._next_request = 0.0
        self.addCleanup(setattr, routing, "_next_request", original_next)

        with (
            patch("planner.routing.time.monotonic", return_value=100.0),
            patch("planner.routing.time.sleep") as sleep_mock,
        ):
            routing.throttle()  # delay 0.0 -> scheduled at 100.0, next 101.0
            routing.throttle()  # delay 1.0 -> scheduled at 101.0, next 102.0
            routing.throttle()  # delay 2.0 -> scheduled at 102.0, next 103.0
            self.assertEqual(
                [call.args[0] for call in sleep_mock.call_args_list], [1.0, 2.0]
            )
            # Fourth concurrent call would wait 3.0s > OSRM_MAX_WAIT (2.0s).
            with self.assertRaises(RoutingError):
                routing.throttle()
            self.assertEqual(sleep_mock.call_count, 2)

            result = self.client.get(self.url, self.params)
            self.assertEqual(result.status_code, 502)
            self.assertEqual(result.data["error"]["code"], "routing_unavailable")
