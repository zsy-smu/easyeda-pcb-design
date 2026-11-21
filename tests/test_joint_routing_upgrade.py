import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from check_copper_connectivity import Unsupported, geometry_dependency
from check_route_channels import audit as channels
from check_route_readback import audit as readback
from export_epro_geometry import SCHEMA
from plan_group_placement import INPUT_SCHEMA, compare
from plan_joint_route import INPUT, solve
from plan_route_group import plan_group, reserve

try:
    geometry_dependency()
    HAS_GEOMETRY = True
except Unsupported:
    HAS_GEOMETRY = False


def pad(ident, net, x, y, **extra):
    return dict(id=ident, kind="pad", net=net, layers=[1], shape="rect",
                width=1.6, height=.8, x=x, y=y) | extra


def demand(ident, net, a, b):
    return dict(id=ident, net=net, fromPadId=a, toPadId=b, width=.5)


def fixture():
    board = dict(schema=SCHEMA, unit="mm", sourceRevision="test", pcbUuid="board", copperLayers=[1, 2],
                 board=[[0, 0], [12, 0], [12, 12], [0, 12]], holes=[],
                 copper=[pad("a1", "A", 1, 6), pad("a2", "A", 11, 6),
                         pad("b1", "B", 6, 2), pad("b2", "B", 6, 10)])
    rules = dict(grid=.5, edgeClearance=.3, viaDiameter=30, viaHole=.3, viaCost=3,
                 viaDrillToSmdClearance=.2, viaHoleToHoleClearance=.2, npthClearance=.3,
                 maxExpanded=2500, maxGridNodes=10000, clearanceByNet={"A": .25, "B": .25, "NC": .25}, keepouts=[])
    request = dict(schema=INPUT, sourceRevision="test", rules=rules,
                   connections=[demand("first", "A", "a1", "a2"), demand("second", "B", "b1", "b2")],
                   maxAttempts=30, maxAttemptsPerPose=18, maxExpandedTotal=6500)
    return board, request


def movement_fixture():
    board, request = fixture()
    board["board"] = [[0, 0], [12, 0], [12, 6], [0, 6]]
    block = pad("mov:p1", None, 6, 3, width=.7, height=.7, componentId="mov")
    top = dict(id="top", kind="polygon", net=None, layers=[1],
               points=[[5.6, 3.85], [6.4, 3.85], [6.4, 6], [5.6, 6]])
    bottom = dict(id="bottom", kind="polygon", net=None, layers=[1],
                  points=[[5.6, 0], [6.4, 0], [6.4, 2.15], [5.6, 2.15]])
    a, b = pad("a1", "A", 1, 3), pad("a2", "A", 11, 3)
    board["copper"] = [a, b, block, top, bottom]
    request["connections"] = request["connections"][:1]
    placement = dict(schema=INPUT_SCHEMA, unit="mm", board=board["board"], sourceRevision="test",
                     bodyGapMm=.1, edgeGapMm=.1, bodyToPadGapMm=.1, padGapMm=.1,
                     group=["mov"], pivot=[6, 3], criticalPairs=[], keepouts=[],
                     components=[
                         dict(id="mov", origin=[6,3], angleDeg=0, locked=False, bodySurfaces=["TOP"],
                              body=[[5.5,2.5],[6.5,2.5],[6.5,3.5],[5.5,3.5]],
                              pads=[dict(block, surfaces=["TOP"])]),
                         dict(id="fixed", origin=[11,3], angleDeg=0, locked=True, bodySurfaces=["TOP"],
                              body=[[10.5,2.5],[11.5,2.5],[11.5,3.5],[10.5,3.5]],
                              pads=[dict(b, surfaces=["TOP"])]),
                     ])
    motion = dict(placement=placement, axes=["x"], stepMm=2, steps=1, rotationsDeg=[0], maxPoses=2)
    return board, request, motion


@unittest.skipUnless(HAS_GEOMETRY, "Shapely 2.x unavailable")
class JointRouting(unittest.TestCase):
    def test_backtracks_order_and_passes_saved_geometry_audit(self):
        board, request = fixture()
        baseline = copy.deepcopy(board)
        self.assertEqual(plan_group(board, dict(request, schema="easyeda-route-group-input/v1"))["status"], "PARTIAL")
        report = solve(board, request)
        self.assertEqual(report["status"], "CANDIDATE")
        self.assertEqual([job["id"] for job in report["connections"]], ["second", "first"])
        self.assertEqual(board, baseline)
        after = board
        for route in report["connections"]:
            after = reserve(after, route)
        self.assertTrue(readback(board, report, after, .001)["passed"])
        damaged = copy.deepcopy(after)
        next(o for o in damaged["copper"] if o["kind"] == "track")["width"] = .2
        fail = readback(board, report, damaged, .001)
        self.assertFalse(fail["passed"])
        self.assertIn("unexpected_track_net_layer_or_width", {v["code"] for v in fail["violations"]})

    def test_no_partial_copper_on_budget_or_protected_route(self):
        board, request = fixture()
        result = solve(board, dict(request, maxExpandedTotal=1))
        self.assertEqual(result["status"], "INCOMPLETE")
        self.assertEqual(result["connections"], [])
        with self.assertRaisesRegex(ValueError, "Protected"):
            solve(board, dict(request, protectedNets=["A"]))

    def test_authorized_smd_motion_opens_corridor(self):
        board, request, motion = movement_fixture()
        self.assertEqual(solve(board, request)["status"], "BLOCKED")
        complete = solve(board, dict(request, groupMotion=motion))
        self.assertEqual(complete["status"], "CANDIDATE")
        self.assertEqual(complete["groupMove"]["movedPadGeometry"]["mov:p1"]["x"], 8)
        self.assertEqual(board["copper"][2]["x"], 6)
        board["holes"] = [dict(id="mov:m:drill", kind="circle", x=6, y=3, diameter=.2, plated=False, net=None)]
        with self.assertRaisesRegex(ValueError, "without footprint holes"):
            solve(board, dict(request, groupMotion=motion))

    def test_motion_rejects_incomplete_named_net_demand(self):
        board, request, motion = movement_fixture()
        board["copper"][2]["net"] = "B"
        motion["placement"]["components"][0]["pads"][0]["net"] = "B"
        board["copper"].append(pad("extra-b", "B", 9, 5))
        with self.assertRaisesRegex(ValueError, "complete explicit connectivity"):
            solve(board, dict(request, groupMotion=motion))

    def test_numeric_rules_and_channel_layers(self):
        board, _, motion = movement_fixture()
        placement = motion["placement"]
        placement["candidates"] = [dict(id="original", translation=[0, 0], rotationDeg=0)]
        placement["distanceRules"] = [dict(
            id="keep-apart", a=dict(id="mov", kind="body"), b=dict(id="fixed", kind="body"),
            minimumMm=5, metric="edge", basis="test requirement")]
        row = compare(placement)["candidates"][0]
        self.assertEqual(row["status"], "REJECTED")
        self.assertEqual(row["distanceRules"][0]["distanceMm"], 4)
        section = dict(id="across", layer=1, **{"from": [6,0]}, to=[6,6],
                       widthMm=.5, betweenMm=.25, obstacleGapMm=.25, edgeGapMm=.25, requiredLanes=3)
        spec = dict(schema="easyeda-channel-input/v1", unit="mm", sourceRevision="test",
                    board=board["board"], copperLayers=[1,2],
                    obstacles=board["copper"][3:],
                    sections=[section, dict(section, id="bottom-face", layer=2)])
        first, second = channels(spec)["sections"]
        self.assertEqual(first["lanes"], 1)
        self.assertFalse(first["passed"])
        self.assertGreaterEqual(second["lanes"], 3)

    def test_readback_requires_actual_plated_drill(self):
        board, request = fixture()
        board["copper"] = [board["copper"][0], dict(board["copper"][1], layers=[2])]
        request["connections"] = request["connections"][:1]
        request["rules"]["viaDiameter"] = .65
        report = solve(board, request)
        self.assertEqual(report["status"], "CANDIDATE")
        route = report["connections"][0]
        self.assertEqual(len(route["vias"]), 1)
        after = reserve(board, route)
        after["holes"][0]["id"] = "candidate:first:via:0:drill"
        self.assertTrue(readback(board, report, after, .003)["passed"])
        after["holes"][0]["plated"] = False
        result = readback(board, report, after, .003)
        self.assertIn("declared_connection_open", {v["code"] for v in result["violations"]})
        self.assertIn("new_via_or_drill_mismatch", {v["code"] for v in result["violations"]})


if __name__ == "__main__":
    unittest.main()
