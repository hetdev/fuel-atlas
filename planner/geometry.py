"""Project branches onto the road, keeping OSRM's total road mileage."""

from dataclasses import dataclass
from functools import cache

import numpy as np
import shapely

from .catalog import Station, stations
from .routing import Route

EARTH_MILES = 3958.76
CORRIDOR_MILES = 3.0


@dataclass(frozen=True)
class Candidate:
    station: Station
    mile: float
    offset: float  # one-way distance from the route


@cache
def station_points():
    return np.array([s.point for s in stations()])


def nearest_station(point):
    delta = np.radians(station_points() - point)
    lat = np.radians(point[1])
    hav = np.sin(delta[:, 1] / 2) ** 2 + (
        np.cos(lat) * np.cos(lat + delta[:, 1]) * np.sin(delta[:, 0] / 2) ** 2
    )
    index = np.argmin(hav)
    return stations()[index], float(2 * EARTH_MILES * np.arcsin(np.sqrt(hav[index])))


def candidates(route: Route):
    # Use a local miles-per-degree scale for each segment, including on long trips.
    coords = np.asarray(route.coordinates)
    start, end = coords[:-1], coords[1:]
    scale = np.column_stack((np.cos(np.radians(start[:, 1])), np.ones(len(start))))
    scale *= np.pi * EARTH_MILES / 180
    vectors = (end - start) * scale
    lengths = np.linalg.norm(vectors, axis=1)
    cumulative = np.cumsum(lengths)
    if not cumulative[-1]:
        return []

    # The index only generates nearby pairs. Test actual point-to-segment
    # distances below instead of relying on vertex density or degree distances.
    tree = shapely.STRtree(shapely.linestrings(np.stack((start, end), axis=1)))
    points = station_points()
    station_ids, segments = tree.query(
        shapely.points(points), predicate="dwithin", distance=0.1
    )
    offsets = (points[station_ids] - start[segments]) * scale[segments]
    edges = vectors[segments]
    fractions = np.clip(
        (offsets * edges).sum(axis=1) / np.maximum(lengths[segments] ** 2, 1e-16), 0, 1
    )
    distances = np.linalg.norm(offsets - fractions[:, None] * edges, axis=1)
    nearest = {}
    for i in np.flatnonzero(distances <= CORRIDOR_MILES):
        key, segment, distance = station_ids[i], segments[i], float(distances[i])
        if key in nearest and nearest[key].offset <= distance:
            continue
        along = cumulative[segment] - (1 - fractions[i]) * lengths[segment]
        mile = float(along / cumulative[-1] * route.miles)
        if 0 < mile < route.miles:
            nearest[key] = Candidate(stations()[key], mile, distance)
    return sorted(nearest.values(), key=lambda c: c.mile)
