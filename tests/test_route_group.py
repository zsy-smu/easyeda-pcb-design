import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from export_epro_geometry import SCHEMA, geometry_dependency, InputError
from check_copper_connectivity import Unsupported
from plan_route_group import plan_group

try:
    geometry_dependency()
    HAS_GEOMETRY = True
except Unsupported:
    HAS_GEOMETRY = False


@unittest.skipUnless(HAS_GEOMETRY, "Shapely 2.x unavailable")
class RouteGroup(unittest.TestCase):
    def test_first_candidate_blocks_later_in_same_corridor(self):
        def pad(ident, net, x, y):
            return dict(id=ident, kind="pad", net=net, layers=[1], shape="rect",
                        width=1.6, height=.8, x=x, y=y)
        board = dict(schema=SCHEMA, unit="mm", sourceRevision="test", pcbUuid="board", copperLayers=[1, 2],
                     board=[[0, 0], [12, 0], [12, 12], [0, 12]], holes=[],
                     copper=[pad("a1", "A", 1, 6), pad("a2", "A", 11, 6),
                             pad("b1", "B", 6, 2), pad("b2", "B", 6, 10)])
        a = dict(id="first", net="A", fromPadId="a1", toPadId="a2", width=.5)
        b = dict(id="second", net="B", fromPadId="b1", toPadId="b2", width=.5)
        rules = dict(grid=.5, edgeClearance=.3, viaDiameter=30, viaHole=.3, viaCost=3,
                     viaDrillToSmdClearance=.2, viaHoleToHoleClearance=.2, npthClearance=.3,
                     maxExpanded=2500, maxGridNodes=10000, clearanceByNet={"A": .45, "B": .2}, keepouts=[])
        request = dict(schema="easyeda-route-group-input/v1", sourceRevision="test",
                       rules=rules, connections=[a, b])
        before = copy.deepcopy(board)
        self.assertEqual(plan_group(board, dict(request, connections=[b]))["status"], "CANDIDATE")
        result = plan_group(board, request)
        self.assertEqual(result["status"], "PARTIAL")
        self.assertEqual(board, before)
        hits = result["connections"][1]["directCorridorObstacles"]
        self.assertIn("candidate:first:track:0", {h["id"] for h in hits})
        self.assertEqual(hits[0]["requiredGapMm"], .45)
        with self.assertRaisesRegex(InputError, "sourceRevision"):
            plan_group(board, dict(request, sourceRevision="stale"))
