import json
from typing import ClassVar
from unittest.mock import patch

import numpy as np
import requests
from django.core.cache import cache
from django.test import SimpleTestCase, override_settings
from rest_framework.test import APISimpleTestCase

from planner.catalog import resolve, stations
from planner.geometry import candidates
from planner.routing import METERS_PER_MILE, Route
from planner.tests.test_optimizer import option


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
        self.addCleanup(cache.clear)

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
