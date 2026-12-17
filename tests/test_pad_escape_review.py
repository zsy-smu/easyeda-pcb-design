"""Resolve narrow obstructions using whole straight prefixes, never just their tips."""
import copy
import unittest
from test_board_lab import HAS_GEOMETRY, example, four, pad
import review_pad_escape as rev


def request(r):
    return dict(schema=rev.INPUT, routing=r, padIds=["a"], reachMm=5)


@unittest.skipUnless(HAS_GEOMETRY, "shapely unavailable")
class EscapeReview(unittest.TestCase):
    def test_wire_between_samples_and_layer(self):
        b, r = example()
        wall = dict(id="wall", net="GND", layers=[2], kind="track",
                    points=[[4, 4.3], [4, 5.7]], width=0.04)
        b["copper"].append(wall)
        self.assertIsNone(rev.solve(b, request(r))["pads"][0]["rays"][0]["firstBlock"])
        wall.update(layers=[1], geometryTolerance=0.01)
        r.update(reserveMarginMm=0.02)
        before = copy.deepcopy((b, r))
        z = rev.solve(b, request(r))
        self.assertEqual((b, r), before)
        self.assertTrue(z["planningOnly"])
        self.assertEqual(z["status"], "REVIEW")
        east, west = z["pads"][0]["rays"][::4]
        self.assertEqual(east["firstBlock"]["id"], "wall")
        self.assertAlmostEqual(east["firstBlock"]["requiredMm"], 0.20)
        limit = 2 - 0.1 - 0.02 - 0.01 - 0.20
        self.assertLessEqual(east["clearMm"], limit)
        self.assertAlmostEqual(east["firstBlock"]["atMm"], limit, delta=1e-5)
        self.assertEqual(west["firstBlock"]["kind"], "board")
        self.assertAlmostEqual(west["clearMm"], 1.58, delta=1e-5)

    def test_layer_projection_is_not_an_outer_obstacle(self):
        b, r = four()
        b["innerPlanes"][0]["polygons"][0]["voids"] = [[[4, 4], [5, 4], [5, 6], [4, 6]]]
        q = rev.solve(b, request(r))["pads"][0]["rays"][0]
        self.assertEqual(q["firstBlock"]["kind"], "reference")
        self.assertEqual(q["firstBlock"]["layer"], 15)
        self.assertAlmostEqual(q["clearMm"], 1.75, delta=0.001)
        b["innerPlanes"][0]["polygons"][0]["voids"] = [[[1, 4], [3, 4], [3, 6], [1, 6]]]
        for v in rev.solve(b, request(r))["pads"][0]["rays"]:
            self.assertEqual(v["firstBlock"]["atMm"], 0)

    def test_mechanical_and_named_pad(self):
        b, r = example()
        b["holes"] = [dict(kind="circle", id="m", x=4, y=5, diameter=0.6, plated=False, net=None)]
        east = rev.solve(b, request(r))["pads"][0]["rays"][0]
        self.assertEqual(east["firstBlock"]["kind"], "hole")
        self.assertAlmostEqual(east["clearMm"], 1.30, delta=1e-5)
        r["rules"]["keepouts"] = [dict(kind="circle", x=3, y=5, diameter=0.4, clearance=0.23)]
        east = rev.solve(b, request(r))["pads"][0]["rays"][0]
        self.assertEqual(east["firstBlock"]["kind"], "keepout")
        self.assertAlmostEqual(east["clearMm"], 0.47, delta=1e-5)
        b["copper"].append(dict(pad("ob", 2.8, 5, "GND"), ref="U1", pin="5"))
        east = rev.solve(b, request(r))["pads"][0]["rays"][0]
        self.assertEqual(east["firstBlock"]["ref"], "U1")
        self.assertAlmostEqual(east["clearMm"], 0.22, delta=1e-5)

    def test_bad_inputs(self):
        b, r = example()
        for bad in (dict(reachMm=0), dict(reachMm=51), dict(padIds=["a", "a"]),
                    dict(padIds=["missing"]), dict(padIds=[]), dict(move=True),
                    dict(routing=dict(r, sourceRevision="stale"))):
            with self.assertRaises(ValueError):
                rev.solve(b, dict(request(r), **bad))
