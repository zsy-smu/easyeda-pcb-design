"""Offline fixtures. All dimensions are synthetic mm."""

import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import plan_negotiated_routes as router
from check_copper_connectivity import Unsupported
from plan_route_group import plan_group, try_connection

try:
    router.geometry_dependency()
    HAS_GEOMETRY = True
except Unsupported:
    HAS_GEOMETRY = False


def fixture(space=0.4, crossing=False):
    # Staggering the two pairs of endpoints tempts either shortest route to hog the gate.
    pads = []
    jobs = []
    walls = []
    if not crossing:
        for low, high in [(0, 5 - space - 0.165), (5 + space + 0.165, 10)]:
            walls.append(
                dict(kind="polygon", clearance=0, points=[[5, low], [11, low], [11, high], [5, high]])
            )
    ends = (
        ([(1, 5), (15, 5)], [(8, 1), (8, 9)])
        if crossing
        else ([(1, 5.1), (13, 5.1)], [(3, 4.9), (15, 4.9)])
    )
    for net, xy in zip(["A", "B"], ends):
        for i, (x, y) in enumerate(xy):
            pads.append(
                dict(
                    id=net + str(i),
                    kind="pad",
                    shape="circle",
                    x=x,
                    y=y,
                    width=0.35,
                    height=0.35,
                    layers=[2 if crossing and net == "B" else 1],
                    net=net,
                )
            )
        jobs.append(dict(net=net, id=net, fromPadId=net + "0", toPadId=net + "1", width=0.3))
    board = dict(
        schema="easyeda-epro-geometry/v1",
        unit="mm",
        pcbUuid="gate",
        sourceRevision="g1",
        copperLayers=[1, 2],
        board=[[0, 0], [16, 0], [16, 10], [0, 10]],
        copper=pads,
        holes=[],
    )
    rules = dict(
        clearanceByNet=dict(A=0.24, B=0.24),
        edgeClearance=0.25,
        grid=0.1,
        viaDiameter=0.6,
        viaHole=0.3,
        viaCost=4,
        viaDrillToSmdClearance=0.2,
        viaHoleToHoleClearance=0.2,
        npthClearance=0.2,
        allowVias=False,
        maxExpanded=4000,
        keepouts=walls,
    )
    req = dict(
        schema=router.INPUT,
        pcbUuid="gate",
        sourceRevision="g1",
        connections=jobs,
        rules=rules,
        protectedNets=[],
        maxViasPerConnection=0,
        maxAttempts=24,
        maxExpandedTotal=30000,
    )
    return board, req


def via_case():
    b, r = fixture(crossing=True)
    routes = router.solve(b, r)["connections"]
    r.update(maxViasPerConnection=2, viaProbeCost=0.2)
    r["rules"]["allowVias"] = True
    b["copper"][2]["layers"] = [1]
    b["copper"][3]["layers"] = [1]
    c = routes[1]
    line = c["tracks"][0]
    c["tracks"] = [
        dict(line, layer=face, points=[[8, y1], [8, y2]])
        for face, y1, y2 in [(1, 1, 3), (2, 3, 7), (1, 7, 9)]
    ]
    c["vias"] = [dict(net="B", x=8, y=y, diameter=0.6, hole=0.3) for y in (3, 7)]
    return b, r, routes


@unittest.skipUnless(HAS_GEOMETRY, "Requires Shapely 2")
class Negotiation(unittest.TestCase):
    def test_both_orders_fail_but_split_fits_at_original_width(self):
        b, r = fixture()
        before = copy.deepcopy((b, r))
        for jobs in (r["connections"], r["connections"][::-1]):
            result = plan_group(b, dict(r, schema="easyeda-route-group-input/v1", connections=jobs))
            self.assertEqual(result["accepted"], 1)
        ans = router.solve(b, r)
        self.assertEqual(ans["status"], "CANDIDATE")
        self.assertEqual(ans["metrics"]["vias"], 0)
        self.assertEqual(len(ans["conflicts"][0]["changed"]), 2)
        self.assertIn("split", [a["stage"] for a in ans["attempts"]])
        self.assertEqual(ans["expansions"], sum(a["expanded"] for a in ans["attempts"]))
        self.assertEqual((b, r), before)
        self.assertNotIn("negotiation:temporary", json.dumps(ans))
        for c in ans["connections"]:
            self.assertTrue(all(t["width"] == 0.3 for t in c["tracks"]))

    def test_too_narrow_never_emits_half_a_plan(self):
        b, r = fixture(0.2)
        ans = router.solve(b, r)
        self.assertEqual(ans["status"], "BLOCKED")
        self.assertEqual(ans["connections"], [])
        self.assertIsNone(ans["metrics"])

    def test_shared_budgets_and_determinism(self):
        b, r = fixture(crossing=True)
        for k in ("maxAttempts", "maxExpandedTotal"):
            limited = dict(r, **{k: 1})
            result = router.solve(b, limited)
            self.assertEqual(result["status"], "INCOMPLETE")
            self.assertEqual(result["expansions"], 1)
            self.assertFalse(result["connections"])
        self.assertEqual(router.solve(b, r), router.solve(b, r))

    def test_caller_order_does_not_change_the_repair_or_budget(self):
        b, r = fixture()
        a = router.solve(b, r)
        z = router.solve(b, dict(r, connections=r["connections"][::-1]))
        self.assertEqual(z["status"], "CANDIDATE")
        self.assertEqual(a["connections"], z["connections"][::-1])
        for k in ("expansions", "attempts", "conflicts"):
            self.assertEqual(a[k], z[k])

    def test_reject_stale_protected_or_unsupported(self):
        b, r = fixture(crossing=True)
        for changes in (
            dict(pcbUuid="wrong"),
            dict(sourceRevision="old"),
            dict(protectedNets=["A"]),
            dict(maxExpandedTotal=True),
            dict(maxViasPerConnection=1),
            dict(viaProbeCost=0.1),
            dict(groupMotion={}),
            dict(rules=dict(r["rules"], differentialPairs=["A", "B"])),
            dict(connections=[r["connections"][0], dict(r["connections"][1], net="A")]),
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                router.solve(b, dict(r, **changes))
        for changed in (
            dict(copperLayers=[1, 15, 16, 2]),
            dict(unit="mil"),
            dict(copper=b["copper"] + [b["copper"][0]]),
        ):
            with self.assertRaises(ValueError):
                router.solve(dict(b, **changed), r)

    def test_different_layer_crossing_and_replayed_copper(self):
        b, r = fixture(crossing=True)
        routes = router.solve(b, r)["connections"]
        self.assertFalse(router.collisions(routes, r["rules"]))
        for p in b["copper"]:
            p["layers"] = [1]
        routes[1]["tracks"][0]["layer"] = 1
        self.assertTrue(router.collisions(routes, r["rules"]))
        with self.assertRaises(ValueError):
            router.verify_bundle(b, r, routes)

    def test_final_replay_rejects_tampering(self):
        b, r = fixture(crossing=True)
        rows = router.solve(b, r)["connections"]
        bad = copy.deepcopy(rows)
        bad[0]["tracks"][0]["points"] = [[1, 5], [6, 0.26], [15, 5]]
        for trial in [
            rows[:1],
            bad,
            [dict(rows[0], net="B"), rows[1]],
            [dict(rows[0], tracks=[dict(rows[0]["tracks"][0], width=0.1)]), rows[1]],
        ]:
            with self.assertRaises(ValueError):
                router.verify_bundle(b, r, trial)
        r["rules"]["keepouts"] = [dict(kind="circle", diameter=0.4, x=9, y=5, clearance=0.01)]
        with self.assertRaises(ValueError):
            router.verify_bundle(b, r, rows)

    def test_annuli_drills_and_layers(self):
        b, r, rows = via_case()
        self.assertEqual(router.verify_bundle(b, r, rows)["vias"], 2)
        b["holes"] = [dict(id="H", kind="circle", x=8, y=3.4, net="B", plated=True, diameter=0.3)]
        with self.assertRaisesRegex(ValueError, "Drill pair"):
            router.verify_bundle(b, r, rows)
        b["holes"] = []
        rows[1]["vias"][0]["x"] = 8.1
        with self.assertRaisesRegex(ValueError, "layer change"):
            router.verify_bundle(b, r, rows)
        rows[1]["vias"][0]["x"] = 8
        r["maxViasPerConnection"] = 1
        with self.assertRaises(ValueError):
            router.verify_bundle(b, r, rows)

    def test_via_on_foreign_layer_and_asymmetric_gaps(self):
        b, r, rows = via_case()
        v = rows[1]["vias"][0]
        v["y"] = 4.4
        r["rules"]["clearanceByNet"].update(A=0.16, B=0.12)
        self.assertTrue(router.collisions(rows, r["rules"]))
        r["rules"]["clearanceByNet"]["A"] = 0.12
        self.assertFalse(router.collisions(rows, r["rules"]))
        rows[0]["vias"] = [dict(v, net="A", y=3.4)]
        r["rules"]["viaHoleToHoleClearance"] = 0.8
        self.assertTrue(router.collisions(rows, r["rules"]))

    def test_cost_probe_is_opt_in_and_bounded(self):
        b, r = fixture(crossing=True)
        r["rules"].update(allowVias=True)
        r.update(maxViasPerConnection=1, viaProbeCost=0.1)

        def attempt(board, rules, job):
            c = try_connection(board, rules, job)
            if rules["viaCost"] == 4 and job["net"] == "B":
                c.update(status="BLOCKED", reason="budget_exhausted", tracks=[])
            return c

        with patch.object(router, "try_connection", side_effect=attempt):
            result = router.solve(b, r)
            self.assertEqual(result["status"], "CANDIDATE")
            self.assertEqual([a["viaSearchCost"] for a in result["attempts"]], [4, 4, 0.1])
            self.assertEqual(router.solve(b, dict(r, maxAttempts=2))["connections"], [])
            del r["viaProbeCost"]
            self.assertEqual(router.solve(b, r)["status"], "INCOMPLETE")

    def test_extra_margin_is_additive_and_disclosed(self):
        b, r = fixture(crossing=True)
        orig = copy.deepcopy(r)
        p = router.solve(b, r)["metrics"]["tightest"]
        q = router.solve(b, dict(r, reserveMarginMm=0.02))["metrics"]["tightest"]
        self.assertAlmostEqual(p["extraMm"] - q["extraMm"], 0.02)
        self.assertEqual(r, orig)
        with self.assertRaises(ValueError):
            router.solve(b, dict(r, reserveMarginMm=-0.01))

    def test_cli_hashes_alias_and_input_drift(self):
        b, r = fixture(crossing=True)
        with tempfile.TemporaryDirectory() as tmp:
            x, y, z = [Path(tmp) / (name + ".json") for name in "xyz"]
            for p, data in [(x, b), (y, r)]:
                p.write_text(json.dumps(data), encoding="utf8")

            def invoke(path):
                with patch.object(sys, "argv", ["plan", str(x), str(y), "--out", str(path)]), patch(
                    "sys.stderr"
                ), patch("sys.stdout"):
                    return router.main()

            self.assertEqual(invoke(x), 2)
            self.assertEqual(json.loads(x.read_bytes()), b)

            def race(*args):
                y.write_text("{}", encoding="utf8")
                return {}

            with patch.object(router, "solve", side_effect=race):
                self.assertEqual(invoke(z), 2)
            self.assertFalse(z.exists())
            y.write_text(json.dumps(r), encoding="utf8")
            self.assertEqual(invoke(z), 0)
            self.assertEqual(len(json.loads(z.read_bytes())["inputHashes"]), 2)
            self.assertEqual(invoke(z), 2)


if __name__ == "__main__":
    unittest.main()
