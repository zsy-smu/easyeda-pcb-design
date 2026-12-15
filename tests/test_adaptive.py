"""Offline regression of branch proof, placement and corpus guardrails."""

from pathlib import Path
import sys, unittest, copy, math

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_board_lab import br, place, example, pad, placement, four, HAS_GEOMETRY
from adaptive_search import shoves, History
import benchmark_board_corpus as bench


class Corpus(unittest.TestCase):
    def test_pinned(self):
        c = bench.CASES
        self.assertEqual(len(c), 24)
        self.assertEqual(len(set(x["repo"] for x in c.values())), 24)
        self.assertEqual(sum(len(x["nets"]) for x in c.values()), 109)
        self.assertEqual(sum(x["split"] == "blind" for x in c.values()), 8)
        for d in c.values():
            self.assertEqual(len(d["sha256"]), 64)
            self.assertEqual(len(d["blob"]), 40)

    def test_mirror_order(self):
        el = bench.ET.fromstring('<element rot="MR90" x="10" y="20"/>')
        x, y = bench.transform(el, (2, 3))
        self.assertAlmostEqual(x, 13)
        self.assertAlmostEqual(y, 22)

    def test_history_other_only(self):
        b, r = example()
        h = History({o["id"]: o for o in b["copper"]}, 0.25)
        h.miss(dict(net="A", fromPadId="a", toPadId="z"))
        args = ((6, 5), 1, None, (1, 1, 1), (2, 1, 1), 0.25)
        self.assertEqual(h.guide("A", 1).penalty(*args), 0)
        self.assertGreater(h.guide("B", 1).penalty(*args), 0)
        self.assertEqual(h.guide("B", 0).penalty(*args), 0)


def branch():
    b, r = example()
    b["copper"] = [pad("a", 2, 4), pad("b", 6, 4), pad("c", 4, 8)]
    r.update(adaptive=True)
    return b, r


def fitted():
    b, r = placement()
    r.update(
        portAccess=[dict(componentId="z", side="left", marginMm=0.15)],
        functionalGroups=[dict(role="filter", anchor="z", members=["a"], weight=2, maxMm=3.6)],
    )
    return b, r


def bonded():
    b, r = example()
    r.update(adaptive=True, fixedPadContacts=[dict(anchor="p", member="q", innerDiscMm=1.7)])
    for name, x in (("p", 1.27), ("q", 0)):
        p = dict(pad(name, x, 2), componentId="J1", layers=[1, 2], width=1.7, height=1.7)
        b["copper"].append(p)
        b["holes"].append(
            dict(id=name + ":drill", x=x, y=2, diameter=1, kind="circle", plated=True, net="A")
        )
    return b, r


@unittest.skipUnless(HAS_GEOMETRY, "shapely unavailable")
class Adaptive(unittest.TestCase):
    def test_corrupt(self):
        with self.assertRaisesRegex(ValueError, "fixture"):
            bench.normalize("ft232", b"<not-a-board>")

    def test_graphic_envelope(self):
        x = bench.ET.fromstring(
            '<board><libraries><library name="L"><packages><package name="P"><rectangle layer="21" x1="0" y1="0" x2="4" y2="3"/><text layer="22"/></package></packages></library></libraries><elements><element name="LOGO" package="P" library="L" x="2" y="3"/></elements></board>'
        )
        self.assertEqual(bench.artwork(x)["LOGO"], [2, 3, 6, 6])

    def test_branch(self):
        b, r = branch()
        old = br.solve(b, dict(r, adaptive=False))
        new = br.solve(b, r)
        self.assertLess(new["metrics"]["lengthMm"], old["metrics"]["lengthMm"])
        self.assertEqual(new["metrics"]["lengthMm"], 8)
        self.assertEqual(new["metrics"]["physicallyLinkedPads"], {"A": 3})
        self.assertEqual(new["metrics"], br.replay(b, r, new["connections"]))
        self.assertEqual(new, br.solve(b, r))

    def test_invalid_parent(self):
        b, r = branch()
        rows = br.solve(b, r)["connections"]
        for override in (
            dict(parent=rows[1]["id"]),
            dict(point=[4, 4.001]),
            dict(layer=2),
            dict(layer=True),
            dict(point=[math.nan, 4]),
        ):
            bad = copy.deepcopy(rows)
            bad[1]["junction"].update(override)
            with self.assertRaises(ValueError):
                br.replay(b, r, bad)
        with self.assertRaises(ValueError):
            br.replay(b, dict(r, adaptive=False), rows)
        with self.assertRaises(ValueError):
            br.replay(b, r, rows[1:])

    def test_shove_verify_and_reject(self):
        b, r = example()
        b, jobs, rules, _ = br.inventory(b, r)
        old = br.solve(b, r)["connections"][0]
        choices = list(shoves(old, 0.25, 0.38))
        self.assertEqual(len(choices), 2)
        for c in choices:
            self.assertAlmostEqual(
                br.verify_paths(b, jobs["A"], rules, [c], 0)["lengthMm"], c["metrics"]["lengthMm"]
            )
        b["copper"].append(pad("block", 6, 4.5, "GND"))
        with self.assertRaises(ValueError):
            br.verify_paths(b, jobs["A"], rules, [choices[0]], 0)
        self.assertEqual(len(old["tracks"][0]["points"]), 2)

    def test_limits_and_immutability(self):
        b, r = branch()
        r.update(maxAttempts=1)
        before = copy.deepcopy((b, r))
        plan = br.solve(b, r)
        self.assertEqual((b, r), before)
        self.assertEqual(plan["connections"], [])
        self.assertEqual(plan["status"], "INCOMPLETE")
        with self.assertRaises(ValueError):
            br.solve(b, dict(r, adaptive=1))

    def test_4layer_reference_still_enforced(self):
        b, r = four()
        r["adaptive"] = True
        p = br.solve(b, r)
        self.assertEqual(p["status"], "CANDIDATE")
        self.assertEqual(p["displacements"], [])
        self.assertEqual(p["connections"][0]["tracks"][0]["layer"], 1)

    def test_contacts(self):
        b, r = bonded()
        p = br.solve(b, r)
        self.assertEqual(p["metrics"]["physicallyLinkedPads"]["A"], 4)
        self.assertEqual(p["requestedEdges"], 2)
        self.assertTrue(all("q" not in (x["fromPadId"], x["toPadId"]) for x in p["connections"]))

    def test_refuse_fake_overlap(self):
        b, r = bonded()
        for d in (1.2, 3, False):
            q = copy.deepcopy(r)
            q["fixedPadContacts"][0]["innerDiscMm"] = d
            with self.assertRaises(ValueError):
                br.solve(b, q)
        b["holes"][-1]["plated"] = False
        with self.assertRaises(ValueError):
            br.solve(b, r)

    def test_port_and_function(self):
        b, r = fitted()
        p = place.solve(b, r)
        self.assertEqual(p["status"], "CANDIDATE")
        q = p["movedPads"][0]
        self.assertGreater(abs(q["y"] - 5), 1)
        distance = math.hypot(q["x"] - 10, q["y"] - 5)
        self.assertLessEqual(distance, 3.6)
        self.assertAlmostEqual(p["trials"][p["selected"]]["weightedPinDistance"], 2 * distance)

    def test_port_locked(self):
        b, r = fitted()
        r["portAccess"][0]["componentId"] = "a"
        with self.assertRaises(ValueError):
            place.solve(b, r)

    def test_access_blocker(self):
        b, r = fitted()
        b["copper"].append(pad("other", 6, 5, "GND"))
        r["components"]["other"] = dict(
            origin=[6, 5], body=[5.6, 4.6, 6.4, 5.4], layers=[1], locked=True
        )
        with self.assertRaisesRegex(ValueError, "obstructed"):
            place.solve(b, r)

    def test_invalid_group(self):
        b, r = fitted()
        for fields in (
            dict(weight=-3),
            dict(maxMm=0.01),
            dict(members=["z"]),
            dict(members=["a", "a"]),
            dict(role="guess"),
        ):
            opt = copy.deepcopy(r)
            opt["functionalGroups"][0].update(fields)
            with self.assertRaises(ValueError):
                place.solve(b, opt)
