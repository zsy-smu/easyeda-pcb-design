"""Check the fast broad phase against a separate all-pairs loop."""
import math
import random
import unittest
from test_board_lab import HAS_GEOMETRY
from plan_local_route import distance_index


@unittest.skipUnless(HAS_GEOMETRY, "shapely unavailable")
class Margins(unittest.TestCase):
    def test_extreme_radii_and_near_tangent_queries(self):
        from shapely.geometry import Point
        obstacles = [(Point(100, 0), 99.0), (Point(2, 1), 0.125)]
        index = distance_index(obstacles)
        for eps in (-1e-7, -1e-9, 0, 1e-9, 1e-7):
            pt = Point(0.9 + eps, 0)
            self.assertEqual(index(pt, 0.1) < 0, index(pt, 0.1, True) < 0)
        self.assertTrue(math.isinf(distance_index([])(Point(0, 0), 0.1)))

    def test_mixed_shapes_and_offsets(self):
        from shapely.geometry import Point, LineString, box
        rng = random.Random(39)
        coord = lambda: rng.uniform(-4, 4)
        fixtures = []
        for i in range(48):
            x, y = coord(), coord()
            shape = (Point(x, y), LineString([(x, y), (coord(), coord())]),
                     box(x, y, x + 0.5, y + 1.1))[i % 3]
            fixtures.append((shape, rng.choice((0.0, 0.125, 0.3, 0.5, 0.9))))
        query = distance_index(fixtures)
        for i in range(220):
            a, b = (coord(), coord()), (coord(), coord())
            subject = Point(a) if i % 2 else LineString((a, b))
            radius = rng.uniform(0.01, 0.4)
            exact = min(subject.distance(s) - off - radius - 1e-8 for s, off in fixtures)
            self.assertAlmostEqual(query(subject, radius, True), exact, places=12)
            self.assertEqual(query(subject, radius) < 0, exact < 0)
            if exact < 0:
                self.assertAlmostEqual(query(subject, radius), exact, places=12)
