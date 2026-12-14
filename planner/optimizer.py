"""Minimize fuel purchases along an ordered corridor with optional detours."""

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from .geometry import Candidate

RANGE = 500
MPG = 10
EPSILON = 1e-8


class InsufficientCoverage(Exception):
    pass


@dataclass(frozen=True)
class Arrival:
    remaining: float  # expressed in miles of range
    cost: float
    stops: tuple[Candidate, ...]


def select_stops(
    options: list[Candidate], miles: float, capacity=RANGE, initial=RANGE
):
    """Shortest path over arrival fuel levels, starting with `initial` miles of range.

    For two consecutive purchases, either leave the first station full or
    arrive at the next one empty. Otherwise shift some fuel between them
    towards the lower price. Skipping a purchase also avoids its detour.
    """
    if miles <= initial:
        return ()
    arrivals = [[] for _ in options]
    best = None
    for i, current in enumerate(options):
        first_leg = current.mile + current.offset
        if first_leg <= initial:
            arrivals[i].append(Arrival(initial - first_leg, 0, ()))
        if not arrivals[i]:
            continue

        rate = float(current.station.price) / MPG

        # For a given departure level, minimize cost already paid minus the
        # local value of remaining fuel. Only positive purchases count.
        def balance(state, rate=rate):
            return state.cost - state.remaining * rate

        fill = min(arrivals[i], key=balance)
        for j in range(i + 1, len(options) + 1):
            target = options[j] if j < len(options) else None
            gap = (target.mile if target else miles) - current.mile + current.offset
            if gap > capacity:
                break
            distance = gap + (target.offset if target else 0)
            if distance > capacity:
                continue

            if target and fill.remaining < capacity:
                arrivals[j].append(
                    Arrival(
                        capacity - distance,
                        balance(fill) + capacity * rate,
                        fill.stops + (current,),
                    )
                )
            partial = min(
                (s for s in arrivals[i] if s.remaining < distance),
                key=balance,
                default=None,
            )
            if partial:
                empty = Arrival(
                    0, balance(partial) + distance * rate, partial.stops + (current,)
                )
                if target:
                    arrivals[j].append(empty)
                elif best is None or empty.cost < best.cost:
                    best = empty

    if best is None:
        raise InsufficientCoverage
    return best.stops


def money(gallons, price):
    return (Decimal(str(gallons)) * price).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )


def purchases(stops, legs, initial=RANGE):
    """Reprice the final itinerary using actual road legs, including detours."""
    remaining = initial
    mile = 0
    payments = []
    total = Decimal("0.00")
    for i, stop in enumerate(stops):
        mile += legs[i]
        remaining -= legs[i]
        station = stop.station
        # Buy enough to reach the first cheaper price, the end, or tank capacity.
        target = 0
        for j in range(i + 1, len(legs)):
            target += legs[j]
            if (
                target >= RANGE
                or j == len(stops)
                or stops[j].station.price < station.price
            ):
                break
        added = max(0, min(RANGE, target) - remaining)
        if added > EPSILON:
            cost = money(added / MPG, station.price)
            total += cost
            payments.append(
                {
                    "opis_id": station.opis_id,
                    "name": station.name,
                    "address": station.address,
                    "city": station.city,
                    "state": station.state,
                    "coordinates": station.point,
                    "match": station.match,
                    **({"osm_id": station.osm_id} if station.osm_id else {}),
                    "mile": round(mile, 3),
                    "price_per_gallon_usd": float(station.price),
                    "gallons": round(added / MPG, 5),
                    "cost_usd": float(cost),
                    "arrival_gallons": round(max(0, remaining) / MPG, 5),
                    "departure_gallons": round((remaining + added) / MPG, 5),
                }
            )
        remaining += added
    return payments, total
