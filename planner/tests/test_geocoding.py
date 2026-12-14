import csv
import json
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import requests
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase

from planner import catalog
from planner.osm import FuelIndex
from planner.osm_source import download_fuel


def point(number=1, name="Example's Fuel", **tags):
    return {
        "type": "node",
        "id": number,
        "lat": 32.78,
        "lon": -96.8,
        "tags": {
            "amenity": "fuel",
            "name": name,
            "addr:state": "TX",
            "addr:city": "Dallas",
            **tags,
        },
    }


def row(name="EXAMPLES FUEL #42"):
    return {"Truckstop Name": name, "City": "Dallas   ", "State": "TX"}


class MatchingTests(SimpleTestCase):
    def test_exact_reference_precedes_same_city(self):
        index = FuelIndex([point(1), point(2, ref="0042"), point(3, ref="5")])
        method, matches = index.match([row()])
        self.assertEqual(method, "osm_ref")
        self.assertEqual(matches[0].osm_id, "node/2")

    def test_alias_and_way_center(self):
        way = {
            "type": "way",
            "id": 8,
            "center": {"lon": -96.8, "lat": 32.78},
            "tags": point(name="Unrelated", brand="Examples Fuel")["tags"],
        }
        method, matches = FuelIndex([way]).match([row("other"), row()])
        self.assertEqual(method, "osm_city")
        self.assertEqual(matches[0].osm_id, "way/8")

    def test_alias_cannot_bypass_wrong_branch_number(self):
        index = FuelIndex([point(name="Examples Fuel #19", brand="Examples Fuel")])
        self.assertEqual(index.match([row(), row("Examples Fuel")]), ("unmatched", []))

    def test_unlabeled_city_uses_name_and_proximity(self):
        nearby = point(**{"addr:state": "", "addr:city": ""})
        index = FuelIndex([nearby])
        self.assertEqual(index.match([row()])[0], "osm_nearby")
        self.assertEqual(index.match([row("Another Brand")])[0], "unmatched")
        nearby["lat"] = 33.2
        self.assertEqual(FuelIndex([nearby]).match([row()])[0], "unmatched")

    def test_conflicts_and_non_fuel_are_never_guessed(self):
        index = FuelIndex(
            [
                point(1, ref="100"),
                point(2, **{"addr:state": "OK"}),
                point(3, **{"addr:city": "Houston"}),
                point(4, amenity="parking"),
                point(5, **{"addr:country": "CA"}),
            ]
        )
        self.assertEqual(index.match([row()]), ("unmatched", []))
        self.assertEqual(FuelIndex([point(), point(2)]).match([row()])[0], "ambiguous")


class CommandTests(SimpleTestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.data = self.root / "data"
        self.data.mkdir()
        self.target = self.data / "osm-stores.csv"
        self.report = self.root / "reports/station-coverage.csv"
        self.source = self.root / "extract.json"
        self.prices = self.root / "fuel-prices-for-be-assessment.csv"
        self.prices.write_text(
            "OPIS Truckstop ID,Truckstop Name,Address,City,State,Rack ID,Retail Price\n"
            "1,Known,I-20,Dallas,TX,1,3.5\n"
            "2,EXAMPLES FUEL #42,I-35,Dallas,TX,2,3.2\n"
            "2,EXAMPLES FUEL #42,I-35,Dallas,TX,2,3.1\n"
            "3,Unknown,I-30,Dallas,TX,3,3\n"
            "4,Outside,HWY,Toronto,ON,4,2\n"
        )
        (self.data / "stores.csv").write_text(
            "opis_id,longitude,latitude,match\n1,-96.9,32.7,store_number\n"
        )
        self.source.write_text(json.dumps({"elements": [point(ref="42")]}))
        self.enterContext(self.settings(BASE_DIR=self.root))
        self.addCleanup(catalog.stations.cache_clear)

    def run_command(self, **kwargs):
        call_command("geocode_stations", stdout=StringIO(), **kwargs)

    def test_import_and_repeat_use_cache_and_catalog_gets_original_csv_price(self):
        with patch(
            "planner.management.commands.geocode_stations.download_fuel"
        ) as download:
            download.return_value = json.loads(self.source.read_text())
            self.run_command()
            previous = self.target.read_bytes()
            self.run_command()
            download.assert_called_once()
        self.assertEqual(previous, self.target.read_bytes())
        with self.report.open() as file:
            audit = list(csv.DictReader(file))
        self.assertEqual(
            [r["match"] for r in audit],
            ["store_number", "osm_ref", "unmatched", "outside_us"],
        )
        self.assertEqual(audit[1]["price_rows"], "2")
        with patch.object(catalog, "DATA", self.data):
            catalog.stations.cache_clear()
            stations = catalog.stations()
            self.assertEqual(len(stations), 2)
            self.assertEqual(str(stations[1].price), "3.1")
            self.assertEqual(stations[1].point, (-96.8, 32.78))

    def test_preview_and_conflicting_ids(self):
        self.run_command(input=self.source, dry_run=True)
        self.assertIn("osm_ref", self.report.read_text())
        self.assertFalse(self.target.exists())
        with self.prices.open("a") as file:
            file.write("5,EXAMPLES FUEL #42,I-45,Dallas,TX,5,3.99\n")
        self.run_command(input=self.source)
        self.assertEqual(self.report.read_text().count("conflict"), 2)
        self.assertNotIn("node/1", self.target.read_text())

    def test_failed_refresh_preserves_previous_data(self):
        self.run_command(input=self.source)
        previous = self.target.read_bytes()
        with patch(
            "planner.management.commands.geocode_stations.download_fuel"
        ) as download:
            for bad in (
                None,
                {"elements": []},
                {"remark": "timeout", "elements": [{}]},
            ):
                download.return_value = bad
                with self.assertRaises(CommandError):
                    self.run_command(refresh=True)
            download.side_effect = requests.Timeout()
            with self.assertRaises(CommandError):
                self.run_command(refresh=True)
        self.assertEqual(self.target.read_bytes(), previous)
        self.assertFalse((self.data / ".cache/osm-fuel.json").exists())


class SourceTests(SimpleTestCase):
    @patch("planner.osm_source.requests.Session")
    def test_pagination_centroids_and_tags(self, session):
        from unittest.mock import Mock

        def page(**data):
            response = Mock()
            response.json.return_value = data
            return response

        def feature(i, geo="geometry"):
            return {
                "attributes": {
                    "OBJECTID": i,
                    "osm_id2": str(i + 10),
                    "name": "Fuel",
                    "addr_city": "Dallas",
                    "ref": "3",
                },
                geo: {"x": -96.8, "y": 32.78},
            }

        request = session.return_value.__enter__.return_value.request
        request.side_effect = [
            page(features=[feature(1)], exceededTransferLimit=True),
            page(features=[feature(2)]),
            page(objectIds=[3]),
            page(features=[feature(3, "centroid")]),
        ]
        items = download_fuel()["elements"]
        self.assertEqual([item["type"] for item in items], ["node", "node", "way"])
        self.assertEqual(items[-1]["tags"]["addr:city"], "Dallas")
        self.assertIn("OBJECTID>1", request.call_args_list[1].kwargs["params"]["where"])
        self.assertEqual(request.call_args_list[-1].kwargs["data"]["objectIds"], "3")

    @patch("planner.osm_source.query")
    def test_partial_building_data_is_rejected(self, query):
        query.side_effect = [
            {
                "features": [
                    {
                        "attributes": {"osm_id2": "123"},
                        "geometry": {"x": -96.8, "y": 32.78},
                    }
                ]
            },
            {"objectIds": [1, 2]},
            {"features": []},
        ]
        with self.assertRaisesRegex(ValueError, "Incomplete OSM building"):
            download_fuel()
