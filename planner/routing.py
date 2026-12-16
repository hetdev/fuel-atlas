"""One OSRM request per itinerary, including all waypoints."""

import math
import threading
import time
from dataclasses import dataclass

import requests
from django.conf import settings

from .catalog import Point

METERS_PER_MILE = 1609.344
_lock = threading.Lock()
_next_request = 0.0


class RoutingError(Exception):
    pass


class NoRoute(Exception):
    pass


@dataclass(frozen=True)
class Route:
    coordinates: list
    legs: tuple[float, ...]  # miles

    @property
    def miles(self):
        return sum(self.legs)


def throttle():
    global _next_request
    interval = settings.OSRM_INTERVAL
    if interval <= 0:
        return
    max_wait = getattr(settings, "OSRM_MAX_WAIT", 5.0)
    with _lock:
        now = time.monotonic()
        scheduled = max(now, _next_request)
        delay = scheduled - now
        if delay > max_wait:
            raise RoutingError("Routing rate limit queue full")
        _next_request = scheduled + interval
    if delay > 0:
        time.sleep(delay)


def drive(points: list[Point]) -> Route:
    coords = ";".join(f"{lon:.6f},{lat:.6f}" for lon, lat in points)
    throttle()
    try:
        response = requests.get(
            f"{settings.OSRM_URL}/route/v1/driving/{coords}",
            params={"overview": "full", "geometries": "geojson", "steps": "false"},
            headers={"User-Agent": "FuelRouteAssessment/1.0 (Django demo)"},
            timeout=(3, 12),
        )
        body = response.json()
        if body["code"] in ("NoRoute", "NoSegment"):
            raise NoRoute
        response.raise_for_status()
        if body["code"] != "Ok":
            raise RoutingError
        route = body["routes"][0]
        line = route["geometry"]["coordinates"]
        legs = tuple(leg["distance"] / METERS_PER_MILE for leg in route["legs"])
        if len(legs) != len(points) - 1 or any(
            d < 0 or not math.isfinite(d) for d in legs
        ):
            raise RoutingError
        if len(line) < 2 or not all(
            math.isfinite(x) and math.isfinite(y) for x, y in line
        ):
            raise RoutingError
        if sum(legs) == 0:
            raise NoRoute
        return Route(line, legs)
    except (
        requests.RequestException,
        KeyError,
        IndexError,
        TypeError,
        ValueError,
    ) as exc:
        raise RoutingError from exc
