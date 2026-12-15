import copy
from pathlib import Path
import math
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import plan_local_route as router
import plan_routable_placement as solver

try:
    solver.geometry_dependency()
    HAS_GEOMETRY = True
except router.Unsupported:
    HAS_GEOMETRY = False


def sample():
    poses = {}
    bodies = {}
    copper = []
    for name, x, y, w in (("U", 3, 8, 1), ("V", 3, 4, 1), ("R", 9, 6, 2)):
        poses[name] = dict(
            ref=name, origin=[x, y], layer=1, angleDeg=0, locked=(name != "R"), footprint=name
        )
        bodies[name] = [x - w / 2, y - 0.45, x + w / 2, y + 0.45]
    for ref, pin, x, y, net in (
        ("U", "1", 3, 8, "A"),
        ("V", "1", 3, 4, "B"),
        ("R", "1", 8, 6, "A"),
        ("R", "2", 10, 6, "B"),
    ):
        copper.append(
            dict(
                kind="pad",
                id=ref + pin,
                ref=ref,
                pin=pin,
                componentId=ref,
                x=x,
                y=y,
                layers=[1],
                width=0.7,
                height=0.8,
                rotation=0,
                shape="rect",
                net=net,
            )
        )
    g = dict(
        schema="easyeda-epro-geometry/v1",
        unit="mm",
        pcbUuid="PCB",
        sourceRevision="fixture1",
        placements=poses,
        board=[[0, 0], [13, 0], [13, 12], [0, 12], [0, 0]],
        copperLayers=[1, 2],
        componentCount=3,
        copper=copper,
        holes=[],
    )
    s = dict(
        schema=solver.INPUT,
        pcbUuid="PCB",
        sourceRevision="fixture1",
        componentId="R",
        movable=True,
        expectedPads=[dict(id="R1", pin="1", net="A"), dict(id="R2", pin="2", net="B")],
        expectedPadBasis="Synthetic two-pin reference netlist",
        bodiesMm=bodies,
        bodyBasis="Synthetic assembly",
        stepMm=1,
        radiusSteps=1,
        turnsDeg=[0, 90, 180, 270],
        bodyGapMm=0.15,
        protectedNets=["GND"],
        shortlist=3,
        maxLengthMmByNet={},
        connections=[
            dict(id="a", net="A", fromPadId="U1", toPadId="R1", width=0.2),
            dict(id="b", net="B", fromPadId="V1", toPadId="R2", width=0.2),
        ],
        rules=dict(
            grid=0.5,
            edgeClearance=0.25,
            viaHole=0.3,
            viaDiameter=0.6,
            viaCost=5,
            maxExpanded=500,
            viaDrillToSmdClearance=0.2,
            viaHoleToHoleClearance=0.2,
            npthClearance=0.2,
            keepouts=[],
            clearanceByNet=dict(A=0.19, B=0.17),
            allowVias=False,
        ),
    )
    return g, s


class Octile(unittest.TestCase):
    def test_lower_bound_is_consistent(self):
        exits = [(4, 7, 1, 0.081), (3, 8, 2, 0.23), (5, 7, 1, 0.116)]

        def h(x, y, f):
            return router.exit_estimate((x, y, f), exits, 0.2, 1.5)

        for x in range(10):
            for y in range(10):
                for face in (1, 2):
                    cost = h(x, y, face)
                    self.assertLessEqual(cost, h(x, y, 3 - face) + 1.5 + 1e-9)
                    for u, v in [(0, 1), (0, -1), (1, 0), (-1, 0), (1, 1), (-1, 1), (1, -1), (-1, -1)]:
                        self.assertLessEqual(cost, h(x + u, y + v, face) + 0.2 * math.hypot(u, v) + 1e-9)
        self.assertAlmostEqual(h(4, 7, 1), 0.081)

    def test_exact_cost_to_exit_includes_layer_and_stub(self):
        self.assertAlmostEqual(
            router.exit_estimate((2, 3, 1), [(6, 5, 2, 0.12)], 0.5, 4), 1 + math.sqrt(2) + 4 + 0.12
        )


@unittest.skipUnless(HAS_GEOMETRY, "Shapely 2.x unavailable")
class Placement(unittest.TestCase):
    def test_move_rotation_rechecks_identity_and_keeps_original_immutable(self):
        g, s = sample()
        old = copy.deepcopy((g, s))
        result = solver.solve(g, s)
        self.assertEqual(old, (g, s))
        self.assertEqual(result["comparison"], "IMPROVED")
        self.assertEqual(len(result["poses"]), 36)
        self.assertEqual(len(result["trials"]), 8)
        after = result["move"]["after"]
        # The symmetric up/down placements have the same octile length as
        # the centered placement but require only one bend instead of two.
        self.assertIn(after["origin"], [[8, 5], [8, 7]])
        best = result["trials"][result["selectedTrial"]]["metrics"]
        self.assertEqual(best["bends"], 1)
        self.assertAlmostEqual(best["lengthMm"], 8 + 2 * math.sqrt(2))
        self.assertEqual(after["angleDeg"], 270)
        self.assertEqual([p["id"] for p in result["move"]["pads"]], ["R1", "R2"])
        y = after["origin"][1]
        ends = {c["net"]: c["tracks"][-1]["points"][-1] for c in result["connections"]}
        self.assertEqual(ends, {"A": [8, y + 1], "B": [8, y - 1]})
        self.assertTrue(all(t["gridHeuristic"] == "octile-exits" for t in result["connections"]))

    def test_explicit_pose_limits_and_keepout(self):
        g, s = sample()
        s["turnsDeg"] = [0]
        s["rules"]["keepouts"] = [dict(kind="circle", x=6.8, y=6, diameter=0.65, clearance=0.15)]
        r = solver.solve(g, s)
        self.assertEqual(len(r["poses"]), 9)
        self.assertLess(r["legalPoses"], 9)
        if r["move"]:
            self.assertEqual(r["move"]["after"]["angleDeg"], 0)
        self.assertTrue(any(p["status"] == "REJECTED" for p in r["poses"]))

    def test_no_proposal_on_unmet_length(self):
        g, s = sample()
        s["maxLengthMmByNet"] = {"B": 1.5}
        r = solver.solve(g, s)
        self.assertEqual(r["status"], "NO_CANDIDATE")
        self.assertIsNone(r["selectedTrial"])
        self.assertIsNone(r["move"])
        self.assertFalse(r["connections"])

    def test_omitted_pad_and_omitted_demand_together(self):
        g, s = sample()
        g["copper"].pop()
        s["connections"].pop()
        with self.assertRaisesRegex(solver.InputError, "inventory"):
            solver.solve(g, s)

    def test_no_trial_can_relax_protection(self):
        for mut in [
            lambda b, s: b["placements"]["R"].update(locked=True),
            lambda b, s: b["placements"]["R"].update(layer=True),
            lambda b, s: b["copper"][-1].update(locked=True),
            lambda b, s: b["copper"][-1].update(layers=[True]),
            lambda b, s: b["copper"][-1].update(ref="Z"),
            lambda b, s: s.update(movable=False),
            lambda b, s: s.update(protectedNets=["A"]),
            lambda b, s: s.update(pcbUuid="other"),
            lambda b, s: s.update(sourceRevision="changed"),
            lambda b, s: s.update(bodyBasis=""),
            lambda b, s: s.update(shortlist=999),
            lambda b, s: s.update(turnsDeg=[0, 45]),
            lambda b, s: s["bodiesMm"].pop("V"),
            lambda b, s: s["expectedPads"][0].update(net="B"),
            lambda b, s: s["connections"].pop(),
            lambda b, s: b["copper"].append(
                dict(kind="track", id="tr", net="A", layers=[1], points=[[8, 6], [8, 7]], width=0.25)
            ),
        ]:
            b, s = sample()
            mut(b, s)
            with self.subTest(change=mut), self.assertRaises(solver.InputError):
                solver.solve(b, s)

    def test_foreign_body_is_separate_from_pad_clearance(self):
        g, s = sample()
        result = solver.solve(g, s)
        c = result["connections"][0]
        self.assertFalse(solver.body_review(g, s, [c]))
        s["bodiesMm"]["V"] = [4, 2, 7, 10]
        review = solver.body_review(g, s, [c])
        self.assertEqual(review[0]["ref"], "V")
        self.assertGreater(review[0]["centerlineMm"], 1)

    def test_budget_exhaustion_not_reported_as_no_path(self):
        g, s = sample()
        s["rules"].update(maxExpanded=1, preferSimple45=False)
        r = solver.solve(g, s)
        self.assertEqual(r["status"], "INCOMPLETE")
        self.assertTrue(r["budgetExhausted"])
        self.assertIsNone(r["move"])
        self.assertFalse(r["connections"])

    def test_invalid_heuristic_refused(self):
        g, s = sample()
        s["rules"].update(gridHeuristic="unknown")
        with self.assertRaisesRegex(router.Unsupported, "gridHeuristic"):
            solver.solve(g, s)


if __name__ == "__main__":
    unittest.main()
