from decimal import Decimal
from itertools import pairwise
from random import Random

from django.test import SimpleTestCase

from planner.catalog import Station
from planner.geometry import Candidate
from planner.optimizer import InsufficientCoverage, purchases, select_stops


def option(mile, price, offset=0):
    station = Station(
        mile,
        "Test",
        "I-10",
        "Austin",
        "TX",
        Decimal(str(price)),
        (-97, 30),
        "store_number",
    )
    return Candidate(station, mile, offset)


def brute_force(options, miles, start_fuel=50):
    """Independent reference: try skipping each stop and buying every whole gallon."""

    # Test inputs use multiples of ten miles, so fractional gallons cannot help.
    def visit(start, position, offset, fuel):
        if (miles - position + offset) <= fuel * 10:
            return 0
        best = float("inf")
        for i in range(start, len(options)):
            c = options[i]
            left = fuel - (c.mile - position + offset + c.offset) // 10
            if left < 0:
                continue
            for gallons in range(1, 51 - left):
                remaining = visit(i + 1, c.mile, c.offset, left + gallons)
                best = min(best, gallons * float(c.station.price) + remaining)
        return best

    return visit(0, 0, 0, start_fuel)


class OptimizationTests(SimpleTestCase):
    def test_full_tank_and_exact_limit(self):
        self.assertEqual(select_stops([], 500), ())
        with self.assertRaises(InsufficientCoverage):
            select_stops([], 500.001)
        stop = option(500, 3)
        self.assertEqual(select_stops([stop], 1000), (stop,))
        self.assertEqual(purchases([stop], [500, 500])[1], Decimal("150.00"))

    def test_buy_just_enough_to_reach_cheaper_station(self):
        stops = [option(400, 4), option(600, 3)]
        rows, paid = purchases(stops, [400, 200, 300])
        self.assertEqual([r["gallons"] for r in rows], [10, 30])
        self.assertEqual(paid, Decimal("130.00"))

    def test_cheap_station_before_range_limit_can_fill_tank(self):
        stops = [option(300, 2), option(700, 5)]
        rows, total = purchases(stops, [300, 400, 300])
        self.assertEqual([r["gallons"] for r in rows], [30, 20])
        self.assertEqual(total, Decimal("160.00"))

    def test_partial_tank_at_the_start(self):
        stop = option(150, 3)
        with self.assertRaises(InsufficientCoverage):
            select_stops([], 400, initial=200)
        self.assertEqual(select_stops([stop], 400, initial=200), (stop,))
        self.assertEqual(
            purchases([stop], [150, 250], initial=200)[1], Decimal("60.00")
        )
        # The first stop has to be reachable on the starting fuel.
        with self.assertRaises(InsufficientCoverage):
            select_stops([option(250, 3)], 400, initial=200)
        self.assertEqual(select_stops([stop], 200, initial=200), ())

    def test_detour_can_outweigh_price_advantage(self):
        stops = [option(250, 2.99, 2), option(300, 3)]
        self.assertEqual(select_stops(stops, 700), (stops[1],))

    def test_cent_rounding(self):
        self.assertEqual(
            purchases([option(500, "3.005")], [500, 10])[1], Decimal("3.01")
        )

    def test_matches_exhaustive_search(self):
        rng = Random(42)
        for _ in range(80):
            miles = rng.randrange(60, 140) * 10
            options = [
                option(m * 10, rng.randint(2, 6), rng.randint(0, 2) * 10)
                for m in sorted(rng.sample(range(1, miles // 10), 3))
            ]
            # Start with a full tank, then with one that reaches the first station.
            reach = options[0].mile + options[0].offset
            less = [] if reach >= 500 else [rng.randrange(-(-reach // 10), 51) * 10]
            for initial in [500, *less]:
                expected = brute_force(options, miles, initial // 10)
                with self.subTest(options=options, miles=miles, initial=initial):
                    if expected == float("inf"):
                        with self.assertRaises(InsufficientCoverage):
                            select_stops(options, miles, initial=initial)
                        continue
                    selected = select_stops(options, miles, initial=initial)
                    points = [
                        (0, 0),
                        *((s.mile, s.offset) for s in selected),
                        (miles, 0),
                    ]
                    legs = [b - a + x + y for (a, x), (b, y) in pairwise(points)]
                    self.assertLessEqual(legs[0], initial)
                    self.assertLessEqual(max(legs), 500)
                    self.assertEqual(
                        purchases(selected, legs, initial=initial)[1], expected
                    )
