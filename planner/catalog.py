"""Read the pinned geographic data and the assessment prices once per process."""

import csv
import re
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from functools import cache
from statistics import median
from zipfile import ZipFile

from django.conf import settings

Point = tuple[float, float]  # GeoJSON order: longitude, latitude
DATA = settings.BASE_DIR / "data"


@dataclass(frozen=True)
class Place:
    label: str
    point: Point


@dataclass(frozen=True)
class Station:
    opis_id: int
    name: str
    address: str
    city: str
    state: str
    price: Decimal
    point: Point
    match: str
    osm_id: str | None = None


def normalize(value):
    value = value.upper().replace(".", "").replace(",", " ")
    return re.sub(r"\bSAINT\b", "ST", " ".join(value.split()))


@cache
def places():
    result = {}
    cities = defaultdict(list)
    with ZipFile(DATA / "US.zip") as archive:
        for line in archive.read("US.txt").decode().splitlines():
            fields = line.split("\t")
            postal, city, state = fields[1], fields[2], fields[4]
            if state == "MH" or not state:  # Marshall Islands also have US postal codes
                continue
            point = float(fields[10]), float(fields[9])
            label = f"{city}, {state}"
            result[postal] = Place(f"{label} {postal}", point)
            cities[label].append(point)
    for label, points in cities.items():
        lon, lat = zip(*points)
        result[normalize(label)] = Place(label, (median(lon), median(lat)))
    return result


def resolve(value):
    return places().get(normalize(value))


@cache
def stations():
    locations = {}
    osm_file = DATA / "osm-stores.csv"
    if osm_file.exists():
        with osm_file.open() as file:
            locations.update((int(r["opis_id"]), r) for r in csv.DictReader(file))
    # Prefer the original branch matches if the two sources overlap.
    with (DATA / "stores.csv").open() as file:
        locations.update((int(r["opis_id"]), r) for r in csv.DictReader(file))

    cheapest = {}
    with (settings.BASE_DIR / "fuel-prices-for-be-assessment.csv").open() as file:
        for row in csv.DictReader(file):
            key = int(row["OPIS Truckstop ID"])
            if key not in locations:
                continue
            store = locations[key]
            point = float(store["longitude"]), float(store["latitude"])
            price = Decimal(row["Retail Price"])
            if point not in cheapest or price < cheapest[point].price:
                cheapest[point] = Station(
                    key,
                    row["Truckstop Name"].strip(),
                    row["Address"].strip(),
                    row["City"].strip(),
                    row["State"],
                    price,
                    point,
                    store["match"],
                    store.get("osm_id"),
                )
    return tuple(cheapest.values())
