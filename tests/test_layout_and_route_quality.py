import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import simplify_local_route as route
import plan_group_placement as placement

try:
    route.geometry_dependency()
    HAS_GEOMETRY = True
except route.Unsupported:
    HAS_GEOMETRY = False


def track(ident, points, net="S", layers=None):
    return {"id": ident, "kind": "track", "layers": layers or [1], "net": net,
            "width": .4, "points": points}


def cleanup_spec(points, mode="shorten-ordinary"):
    return {"schema": route.INPUT_SCHEMA, "unit": "mm", "sourceRevision": "test", "mode": mode,
            "copperLayers": [1, 2, 15, 16], "start": points[0], "trackIds": ["target"],
            "board": [[0, 0], [15, 0], [15, 10], [0, 10]], "edgeClearance": .25,
            "copper": [track("target", points)], "clearanceByNet": {"OTHER": .3, "NC": .3},
            "holes": [], "keepouts": []}


@unittest.skipUnless(HAS_GEOMETRY, "Shapely 2.x unavailable")
class RouteCleanup(unittest.TestCase):
    def test_exact_copper_can_merge_native_split_even_at_pad(self):
        spec = cleanup_spec([[2, 3], [5, 3], [9, 3]], "equal-copper")
        spec["copper"] = [track("A", [[5, 3], [2, 3]]), track("B", [[9, 3], [5, 3]]),
                         track("branch", [[5, 3], [5, 6]])]
        spec["trackIds"] = ["A", "B"]
        spec["protectedPoints"] = [[5, 3]]
        result = route.cleanup(spec)
        self.assertEqual(result["replacement"]["points"], [[2, 3], [9, 3]])
        self.assertEqual(result["preservedCopperContacts"], ["branch"])
        self.assertEqual(result["before"]["centerlineMm"], result["after"]["centerlineMm"])

    def test_shortens_ordinary_detour_and_preserves_width_and_layer(self):
        spec = cleanup_spec([[2, 3], [3, 3], [4, 4], [7, 4], [8, 3], [9, 3]])
        spec["copper"][0]["layers"] = [15]
        spec["copper"].append(track("other-face", [[6, 2], [6, 3.5]], "OTHER"))
        baseline = copy.deepcopy(spec)
        result = route.cleanup(spec)
        self.assertEqual(result["status"], "CANDIDATE")
        self.assertLess(result["after"]["centerlineMm"], result["before"]["centerlineMm"])
        self.assertEqual(result["replacement"], {"net": "S", "width": .4, "layer": 15, "points": [[2, 3], [9, 3]]})
        self.assertEqual(spec, baseline)

    def test_refuses_to_remove_required_same_net_contact(self):
        spec = cleanup_spec([[2, 3], [3, 4], [7, 4], [8, 3]])
        spec["copper"].append(track("testpoint-tap", [[5, 4], [5, 7]]))
        result = route.cleanup(spec)
        self.assertEqual(result["status"], "UNCHANGED")
        self.assertIn("lost_contact:testpoint-tap", result["rejected"])

    def test_refuses_shortcut_across_non_plated_hole(self):
        spec = cleanup_spec([[2, 3], [3, 4], [7, 4], [8, 3]])
        spec["holes"] = [{"id": "mount", "kind": "circle", "x": 5, "y": 3, "diameter": .9,
                          "plated": False, "clearance": .2, "net": None}]
        result = route.cleanup(spec)
        self.assertEqual(result["status"], "UNCHANGED")
        self.assertIn("clearance:mount", result["rejected"])

    def test_equal_copper_mode_cannot_change_dogleg(self):
        result = route.cleanup(cleanup_spec([[2, 3], [3, 4], [7, 4], [8, 3]], "equal-copper"))
        self.assertEqual(result["status"], "UNCHANGED")
        self.assertIn("copper_changed", result["rejected"])

    def test_protected_or_invalid_baseline_cannot_be_replaced(self):
        spec = cleanup_spec([[2, 3], [3, 4], [7, 4], [8, 3]])
        spec["protectedPoints"] = [[5, 4]]
        self.assertEqual(route.cleanup(spec)["status"], "UNCHANGED")
        spec["copper"].append(track("existing-short", [[5, 4], [5, 7]], "OTHER"))
        self.assertEqual(route.cleanup(spec)["reason"], "baseline_clearance:existing-short")
        spec["copper"][0]["locked"] = True
        with self.assertRaises(route.Unsupported):
            route.cleanup(spec)


def component(ref, x, pad_dx=0, lock=False):
    return {"id": ref, "origin": [x, 4], "angleDeg": 0, "locked": lock, "bodySurfaces": ["TOP"],
            "body": [[x-1, 3], [x+1, 3], [x+1, 5], [x-1, 5]],
            "pads": [{"id": ref + ".1", "kind": "pad", "net": "S", "surfaces": ["TOP"],
                      "x": x+pad_dx, "y": 4, "shape": "rect", "width": .6, "height": .6}]}


@unittest.skipUnless(HAS_GEOMETRY, "Shapely 2.x unavailable")
class PlacementTrials(unittest.TestCase):
    def setUp(self):
        self.spec = {"schema": placement.INPUT_SCHEMA, "unit": "mm", "sourceRevision": "test",
                     "board": [[0, 0], [16, 0], [16, 12], [0, 12]],
                     "edgeGapMm": .25, "bodyGapMm": .25, "bodyToPadGapMm": .3, "padGapMm": .2,
                     "components": [component("A", 3), component("B", 6), component("J", 11, -2.2, True)],
                     "group": ["A", "B"], "pivot": [3, 4], "keepouts": [],
                     "criticalPairs": [{"id": "escape", "fromPadId": "B.1", "toPadId": "J.1"}],
                     "candidates": [{"id": "original", "translation": [0, 0], "rotationDeg": 0},
                                    {"id": "short-but-collides", "translation": [2, 0], "rotationDeg": 0},
                                    {"id": "turn", "translation": [0, 0], "rotationDeg": 90}]}

    def test_rigid_move_checks_neighbor_pads_and_preserves_geometry_between_group_members(self):
        results = {v["id"]: v for v in placement.compare(self.spec)["candidates"]}
        self.assertEqual(results["original"]["status"], "GEOMETRIC_CANDIDATE")
        self.assertEqual(results["short-but-collides"]["status"], "REJECTED")
        self.assertIn("body_to_pad", [v["kind"] for v in results["short-but-collides"]["violations"]])
        self.assertEqual(results["turn"]["groupPositions"]["B"], {"origin": [3, 7], "angleDeg": 90})

    def test_does_not_accept_moving_locked_connector(self):
        self.spec["group"].append("J")
        with self.assertRaises(placement.Unsupported):
            placement.compare(self.spec)
