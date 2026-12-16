from unittest.mock import patch
from urllib.parse import urlsplit

import requests
from django.conf import settings
from django.core.cache import cache
from django.test import override_settings
from rest_framework.test import APISimpleTestCase

from .test_api import response


def feature(name, country, point):
    return {
        "properties": {"name": name, "countrycode": country, "state": "Florida"},
        "geometry": {"coordinates": point},
    }


class PlaceSearchTests(APISimpleTestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    @patch("planner.geocoding.requests.get")
    @patch("planner.routing.drive", return_value=response([10]))
    def test_exact_selection_and_map_link_do_not_geocode_again(self, drive, get):
        mall = [-80.38, 25.79]
        get.return_value.json.return_value = {
            "features": [
                feature("Foreign result", "CA", [-79.38, 43.65]),
                feature("Dolphin Mall", "US", mall),
            ]
        }
        found = self.client.get("/api/places/", {"q": "Dolphin Ma"})
        (choice,) = found.data["results"]
        self.assertEqual(choice["label"], "Dolphin Mall, Florida")
        self.assertEqual(get.call_args.kwargs["params"]["countrycode"], "US")
        params = {
            "start": "33142",
            "finish": choice["label"],
            "finish_token": choice["token"],
        }
        trip = self.client.get("/api/route/", params)
        self.assertEqual(trip.status_code, 200)
        self.assertEqual(drive.call_args.args[0][-1], tuple(mall))
        link = urlsplit(trip.data["map_url"])
        self.assertEqual(self.client.get(f"/api/route/?{link.query}").status_code, 200)
        params["finish"] = "Edited label"
        self.assertEqual(self.client.get("/api/route/", params).status_code, 400)
        get.assert_called_once()

    @patch("planner.geocoding.requests.get")
    @patch("planner.routing.drive", return_value=response([10]))
    def test_free_text_is_resolved_and_cached(self, drive, get):
        get.return_value.json.return_value = {
            "features": [feature("Miami International Airport", "US", [-80.29, 25.79])]
        }
        params = {"start": "Miami International Airport", "finish": "33142"}
        for _ in range(2):
            trip = self.client.get("/api/route/", params)
            self.assertEqual(trip.data["start"], "Miami International Airport, Florida")
        get.assert_called_once()
        drive.assert_called_once()

    @patch("planner.geocoding.requests.get")
    @patch("planner.routing.drive", return_value=response([10]))
    def test_place_qualified_by_another_country_is_rejected(self, drive, get):
        get.return_value.json.return_value = {
            "features": [
                feature("Toronto", "CA", [-79.38, 43.65]),
                feature("Toronto Paseo", "US", [-117.23, 34.06]),
            ]
        }
        rejected = self.client.get("/api/places/", {"q": "Toronto, Ontario"})
        self.assertEqual(rejected.data, {"results": []})
        self.assertNotIn("countrycode", get.call_args.kwargs["params"])
        trip = self.client.get(
            "/api/route/", {"start": "Toronto, Ontario", "finish": "33142"}
        )
        self.assertEqual(trip.status_code, 400)
        self.assertEqual(trip.data["error"]["code"], "invalid_location")
        get.assert_called_once()
        drive.assert_not_called()

    @patch("planner.geocoding.requests.get")
    def test_us_places_keep_their_results(self, get):
        get.return_value.json.return_value = {
            "features": [
                feature("Rome", "IT", [12.49, 41.89]),
                feature("Rome", "US", [-85.16, 41.81]),
            ]
        }
        found = self.client.get("/api/places/", {"q": "Rome"}).data["results"]
        self.assertEqual([p["label"] for p in found], ["Rome, Florida"])
        self.assertEqual(get.call_args.kwargs["params"]["countrycode"], "US")
        get.return_value.json.return_value = {
            "features": [feature("Miami", "US", [-80.19, 25.76])]
        }
        found = self.client.get("/api/places/", {"q": "Miami, Florida"}).data["results"]
        self.assertEqual(len(found), 1)
        self.assertNotIn("countrycode", get.call_args.kwargs["params"])

    @patch("planner.geocoding.requests.get", side_effect=requests.Timeout)
    def test_upstream_timeout_and_validation(self, get):
        self.assertEqual(self.client.get("/api/places/", {"q": "Mi"}).status_code, 400)
        self.assertEqual(
            self.client.get("/api/places/", {"q": "Toronto, ON"}).data, {"results": []}
        )
        get.assert_not_called()
        self.assertEqual(
            self.client.get("/api/places/", {"q": "Miami Airport"}).status_code, 502
        )
        self.assertEqual(
            self.client.get(
                "/api/route/", {"start": "Miami Airport", "finish": "33142"}
            ).status_code,
            502,
        )

    @patch("planner.geocoding.requests.get")
    def test_throttle_ignores_rotating_x_forwarded_for_when_num_proxies_is_zero(
        self, get
    ):
        get.return_value.json.return_value = {
            "features": [feature("Dolphin Mall", "US", [-80.38, 25.79])]
        }
        for i in range(1, 61):
            res = self.client.get(
                "/api/places/",
                {"q": f"place-{i}"},
                HTTP_X_FORWARDED_FOR=f"198.51.100.{i}",
            )
            self.assertEqual(res.status_code, 200)
        throttled = self.client.get(
            "/api/places/",
            {"q": "place-61"},
            HTTP_X_FORWARDED_FOR="198.51.100.61",
        )
        self.assertEqual(throttled.status_code, 429)
        self.assertEqual(get.call_count, 60)

    @patch("planner.geocoding.requests.get")
    def test_throttle_uses_rightmost_proxy_entry_when_num_proxies_is_one(self, get):
        get.return_value.json.return_value = {
            "features": [feature("Dolphin Mall", "US", [-80.38, 25.79])]
        }
        with override_settings(
            REST_FRAMEWORK={**settings.REST_FRAMEWORK, "NUM_PROXIES": 1}
        ):
            for i in range(1, 61):
                res = self.client.get(
                    "/api/places/",
                    {"q": f"proxied-place-{i}"},
                    HTTP_X_FORWARDED_FOR=f"198.51.100.{i}, 203.0.113.10",
                )
                self.assertEqual(res.status_code, 200)
            throttled = self.client.get(
                "/api/places/",
                {"q": "proxied-place-61"},
                HTTP_X_FORWARDED_FOR="198.51.100.200, 203.0.113.10",
            )
            self.assertEqual(throttled.status_code, 429)
            other_client = self.client.get(
                "/api/places/",
                {"q": "proxied-place-62"},
                HTTP_X_FORWARDED_FOR="198.51.100.200, 203.0.113.11",
            )
            self.assertEqual(other_client.status_code, 200)
        self.assertEqual(get.call_count, 61)
