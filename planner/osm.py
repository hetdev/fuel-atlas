"""Match OPIS rows to OSM fuel stations without a list of supported chains."""

import json
import math
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass

import shapely

from .catalog import DATA, places

# Keep names specific. Only remove common facility descriptors at the end.
SUFFIX = re.compile(
    r"\s+(TRAVEL (?:CENTER|PLAZA|STOP)|TRUCK ?STOP|CONVENIENCE STORE|GAS STATION)S?$"
)
NUMBER = re.compile(r"(?:\s*#\s*|\s+(?=\d{3,}$))(\d+)\s*$")


def key(text):
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub("[^A-Z0-9]", "", ascii_text.upper().replace("&", "AND"))


def identity(name):
    name = name.upper().strip()
    number = NUMBER.search(name)
    if number:
        name = name[: number.start()]
    return key(SUFFIX.sub("", name)), int(number[1]) if number else None


def city_key(city):
    return key(re.sub(r"\bSAINT\b", "ST", city.upper()))


def distance_miles(a, b):
    """Local equirectangular distance for a city-scale search."""
    lon, lat = a
    x = (b[0] - lon) * math.cos(math.radians(lat))
    return math.hypot(x, b[1] - lat) * 69.1


@dataclass(frozen=True)
class FuelPoint:
    osm_id: str
    point: tuple[float, float]
    city: str
    ref: int | None


class FuelIndex:
    def __init__(self, elements):
        self.by_name = defaultdict(set)
        self.centers = {}
        for place in places().values():
            city, state = place.label.rsplit(", ", 1)
            if len(state) == 2:
                self.centers[state, city_key(city)] = place.point

        features = json.loads((DATA / "us-states.geojson").read_text())["features"]
        self.states = [f["properties"]["postal"] for f in features]
        # Only approximate missing addr:state tags, never override a supplied state.
        boundaries = shapely.STRtree(
            [shapely.geometry.shape(f["geometry"]) for f in features]
        )
        for element in elements:
            tags = element.get("tags", {})
            if tags.get("amenity") != "fuel" or tags.get("addr:country", "US") != "US":
                continue
            center = element.get("center", element)
            point = float(center["lon"]), float(center["lat"])
            if not (-180 <= point[0] <= 180 and -90 <= point[1] <= 90):
                raise ValueError("Invalid station coordinates")
            state = tags.get("addr:state", "").strip().upper()
            if not state:
                inside = boundaries.query(shapely.Point(point), predicate="within")
                if len(inside) != 1:
                    continue
                state = self.states[inside[0]]
            ref = tags.get("ref", "").strip().lstrip("#")
            # A brand alias must not lose a conflicting number in the store name.
            branch = int(ref) if ref.isdigit() else identity(tags.get("name", ""))[1]
            city = city_key(tags.get("addr:city", ""))
            osm_id = f"{element['type']}/{element['id']}"
            for tag in ("name", "brand", "operator", "alt_name"):
                name, number = identity(tags.get(tag, ""))
                if not name:
                    continue
                station = FuelPoint(
                    osm_id, point, city, branch if branch is not None else number
                )
                self.by_name[state, name].add(station)

    def match(self, rows):
        """Aggregate all aliases for one ID. Never select by distance alone."""
        state = rows[0]["State"]
        city = city_key(rows[0]["City"])
        center = self.centers.get((state, city))
        matches = defaultdict(dict)
        identities = [identity(row["Truckstop Name"]) for row in rows]
        numbers = {number for _, number in identities if number is not None}
        if len(numbers) > 1:
            return "conflict", []
        number = next(iter(numbers), None)
        for name, _ in identities:
            for station in self.by_name[state, name]:
                if station.city and station.city != city:
                    continue
                miles = distance_miles(center, station.point) if center else math.inf
                if number is not None and station.ref is not None:
                    if number == station.ref and (
                        miles <= 20 or (not center and station.city)
                    ):
                        matches["osm_ref"][station.osm_id] = station
                    continue
                if station.city and (not center or miles <= 20):
                    matches["osm_city"][station.osm_id] = station
                elif not station.city and miles <= 5:
                    matches["osm_nearby"][station.osm_id] = station

        # A matching store reference disambiguates multiple branches in a city.
        if matches["osm_ref"]:
            candidates = matches["osm_ref"]
            method = "osm_ref"
        else:
            candidates = matches["osm_city"] | matches["osm_nearby"]
            method = "osm_city" if matches["osm_city"] else "osm_nearby"
        if len(candidates) > 1:
            return "ambiguous", sorted(candidates.values(), key=lambda s: s.osm_id)
        if not candidates:
            return "unmatched", []
        return method, list(candidates.values())
