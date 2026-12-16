from django.core.cache import cache
from shapely import LineString

from . import routing
from .geometry import candidates, nearest_station
from .optimizer import MPG, RANGE, InsufficientCoverage, money, purchases, select_stops


def itinerary(start, finish, initial):
    direct = routing.drive([start, finish])
    if direct.miles <= initial:
        return direct, ()
    options = candidates(direct)
    # The geometric offset understates some highway exits. Verify every leg.
    # If a leg is too long, leave more margin when selecting a second plan.
    previous = None
    for margin in (0, 25):
        stops = select_stops(options, direct.miles, RANGE - margin, initial - margin)
        if stops == previous:
            break
        previous = stops
        route = routing.drive([start, *(s.station.point for s in stops), finish])
        # The first leg runs on the fuel the vehicle starts with.
        if route.legs[0] <= initial and max(route.legs) <= RANGE:
            return route, stops
    raise InsufficientCoverage


def plan(start, finish, initial_range=RANGE):
    initial_range = round(float(initial_range), 1)
    if not (0 < initial_range <= RANGE):
        raise ValueError(f"initial_range must be in (0, {RANGE}]")
    key = (
        "route:"
        + ":".join(map(str, (*start.point, *finish.point)))
        + f":{initial_range:.1f}"
    )
    result = cache.get(key)
    if result is not None:
        return result, True

    route, stops = itinerary(start.point, finish.point, initial_range)
    payments, spent = purchases(stops, route.legs, initial_range)
    origin, distance = nearest_station(start.point)
    used = route.miles / MPG
    initial_cost = money(min(initial_range / MPG, used), origin.price)
    # Keep full geometry for matching. Simplify only the line sent to the viewer.
    line = LineString(route.coordinates).simplify(0.0003, preserve_topology=False)
    result = {
        "distance_miles": round(route.miles, 3),
        "vehicle": {
            "range_miles": RANGE,
            "mpg": MPG,
            "initial_gallons": initial_range / MPG,
        },
        "fuel_used_gallons": round(used, 5),
        "total_fuel_cost_usd": float(initial_cost + spent),
        "spent_at_stops_usd": float(spent),
        "initial_fuel_estimate": {
            "cost_usd": float(initial_cost),
            "price_per_gallon_usd": float(origin.price),
            "reference_opis_id": origin.opis_id,
            "distance_miles": round(distance, 2),
        },
        "stops": payments,
        "attribution": "© OpenStreetMap contributors · OSRM / FOSSGIS · GeoNames · All The Places",
        "geometry": {"type": "LineString", "coordinates": list(line.coords)},
    }
    cache.set(key, result, timeout=3600)
    return result, False
