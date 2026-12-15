import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import plan_slot_assignment as solver
import plan_local_route as router

try:
    solver.geometry_dependency()
    HAS_GEOMETRY = True
except router.Unsupported:
    HAS_GEOMETRY = False


def fixture(crossed=True):
    copper, placements, parts, jobs = [], {}, [], []
    for i, y in enumerate((3, 7)):
        name, net = "R"+str(i), "N"+str(i)
        placements[name] = dict(footprint="R0805", origin=[8, y], angleDeg=0, ref=name, layer=1, locked=False)
        parts.append(dict(id=name, movable=True, bodyMm=[7, y-.5, 9, y+.5]))
        for ref, pin, key, x, cy in [(name, "1", net, 7, y), (name, "2", "GND", 9, y),
                                    ("J", net, net, 2, 10-y if crossed else y)]:
            copper.append(dict(id=ref+pin, componentId=ref, ref=ref, pin=pin, kind="pad", x=x, y=cy,
                               shape="rect", width=1, height=1, rotation=0, layers=[1], net=key))
        jobs.append(dict(id=net, net=net, fromPadId="J"+net, toPadId=name+"1", width=.2))
    board = dict(schema="easyeda-epro-geometry/v1", unit="mm", sourceRevision="fixture", pcbUuid="pcb",
                 copperLayers=[1, 2], board=[[0, 0], [12, 0], [12, 10], [0, 10], [0, 0]],
                 placements=placements, copper=copper, holes=[])
    rules = dict(grid=.5, edgeClearance=.2, viaHole=.3, viaDiameter=.6, viaCost=4, maxExpanded=1200,
                 viaDrillToSmdClearance=.2, viaHoleToHoleClearance=.2, npthClearance=.2,
                 clearanceByNet={"N0": .2, "N1": .2, "GND": .2}, keepouts=[], allowVias=False)
    spec = dict(schema=solver.INPUT, sourceRevision="fixture", pcbUuid="pcb", components=parts, rules=rules,
                invariantNets=["GND"], protectedNets=[], connections=jobs)
    return board, spec


@unittest.skipUnless(HAS_GEOMETRY, "Shapely 2.x unavailable")
class SlotAssignment(unittest.TestCase):
    def test_swap_has_exact_endpoints_and_identity(self):
        b, s = fixture()
        before = copy.deepcopy((b, s))
        r = solver.search(b, s)
        self.assertEqual(before, (b, s))
        self.assertEqual(len(r["trials"]), 4)
        self.assertEqual(r["comparison"], "IMPROVED")
        self.assertEqual(r["trials"][r["selectedTrial"]]["metrics"]["lengthMm"], 10)
        self.assertEqual({m["id"]:m["toMm"] for m in r["moves"]}, {"R0":[8, 7], "R1":[8, 3]})
        for c in r["connections"]:
            self.assertEqual(c["toPadId"], "R"+c["net"][-1]+"1")
            self.assertEqual(c["tracks"][0]["points"][-1], [7, 7 if c["net"] == "N0" else 3])
            self.assertFalse(c["vias"])
        for m in r["moves"]:
            self.assertEqual([p["net"] for p in m["pads"]], ["N"+m["id"][-1], "GND"])

    def test_keep_original_if_best(self):
        report = solver.search(*fixture(False))
        self.assertEqual(report["comparison"], "KEEP_ORIGINAL")
        self.assertFalse(report["moves"])

    def test_same_net_existing_copper_blocks_a_move(self):
        b,s = fixture()
        b["copper"].append(dict(kind="track", points=[[9, 3], [11, 3]], width=.2, id="link", net="GND", layers=[1]))
        with self.assertRaisesRegex(solver.InputError, "attached"):
            solver.search(b, s)

    def test_change_of_clearance_checked_before_route(self):
        b,s = fixture()
        b["copper"].append(dict(kind="circle", x=7, y=8, diameter=.4, net="GND", id="edge", layers=[1]))
        s["rules"]["clearanceByNet"]["N0"] = .4
        r = solver.search(b,s)
        self.assertEqual(r["trials"][-1]["status"], "PAD_CONFLICT")
        self.assertFalse(r["moves"])

    def test_partial_designator_ownership_is_not_movable(self):
        b, s = fixture()
        extra = dict(b["copper"][1], id="extra", pin="3", x=10)
        del extra["componentId"]
        b["copper"].append(extra)
        with self.assertRaisesRegex(solver.InputError,"componentId"):
            solver.search(b,s)
        b["copper"].pop()
        b["placements"]["shadow"] = dict(b["placements"]["R0"])
        with self.assertRaisesRegex(solver.InputError,"multiple placement"):
            solver.search(b,s)

    def test_refuse_unbound_or_unsafe_input(self):
        for change in [
            lambda b,s: s.update(pcbUuid="other"),
            lambda b,s: s.update(sourceRevision="other"),
            lambda b,s: s["connections"].pop(),
            lambda b,s: s.update(invariantNets=[]),
            lambda b,s: s.update(invariantNets=["N0","GND"]),
            lambda b,s: s.update(protectedNets=["N0"]),
            lambda b,s: s["rules"].update(allowVias="false"),
            lambda b,s: s["components"][0].update(movable=False),
            lambda b,s: s["components"][0].update(bodyMm=[6,2,10,4]),
            lambda b,s: b["placements"]["R0"].update(locked=None),
            lambda b,s: b["placements"]["R0"].update(locked=True),
            lambda b,s: b["placements"]["R0"].update(layer=2),
            lambda b,s: b["placements"]["R0"].update(footprint="other"),
            lambda b,s: b["copper"][0].update(rotation=90),
            lambda b,s: b["copper"][0].update(layers=[1,2]),
            lambda b,s: b["holes"].append(dict(id="R0:h",componentId="R0",net="GND")),
            lambda b,s: b["copper"].append(dict(b["copper"][2],id="branch")),
        ]:
            with self.subTest(change=change):
                b,s = fixture()
                change(b,s)
                with self.assertRaises(solver.InputError):
                    solver.search(b,s)

    def test_no_partial_proposal_on_budget_exhaustion(self):
        b,s = fixture()
        s["rules"].update(maxExpanded=1, keepouts=[
            dict(kind="circle", x=4.5, y=y, diameter=1.8, clearance=.2) for y in [3,5,7]])
        r=solver.search(b,s)
        self.assertEqual(r["status"],"INCOMPLETE")
        self.assertIsNone(r["selectedTrial"])
        self.assertFalse(r["connections"] or r["moves"])

    def test_long_staircase_has_no_hidden_shortcuts(self):
        points = [[0,0]]
        for i in range(50):
            points.extend([[2*i+1,i],[2*i+2,i+1]])
        self.assertEqual(router.regularize(points,lambda a,b:False),points)
        smooth=router.regularize(points,lambda a,b:True)
        self.assertEqual(len(smooth),3)
        self.assertEqual((smooth[0],smooth[-1]),(points[0],points[-1]))

    def test_via_switch_disabled(self):
        b,s = fixture(False)
        b["copper"][2]["layers"]=[2]
        group=dict(s,schema="easyeda-route-group-input/v1")
        r=solver.plan_group(b,group)
        self.assertEqual(r["accepted"],1)
        self.assertEqual(r["connections"][0]["status"],"BLOCKED")
        s["rules"]["allowVias"]=True
        self.assertEqual(solver.plan_group(b,group)["accepted"],2)


if __name__ == "__main__":
    unittest.main()
