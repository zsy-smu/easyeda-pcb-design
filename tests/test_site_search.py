"""Placement domain filtering, exact verification and guarded trial accounting."""
from copy import deepcopy
import unittest

from test_board_lab import HAS_GEOMETRY, placement, place, br
from placement_sites import assign, shortlist, screen, guard_failures


class SitesTest(unittest.TestCase):
    def test_shorter_route_cannot_buy_worse_placement_or_clearance(self):
        old = dict(lengthMm=40, vias=1, bends=5, nominalCost=43, tightest=dict(extraMm=0.08))
        new = dict(old, lengthMm=36, nominalCost=39)
        def compare(candidate, cost=1, pins=(1, 2)):
            return guard_failures(old, candidate, 1, cost, [1, 2], pins)
        self.assertEqual(compare(old), ["noStrictGain"])
        self.assertEqual(compare(new), [])
        self.assertEqual(compare(dict(new, tightest=dict(extraMm=0.079))), ["clearanceMargin"])
        self.assertEqual(compare(dict(new, tightest=None)), ["missingMargin"])
        self.assertEqual(compare(dict(new, vias=2, bends=6)), ["vias", "bends"])
        self.assertEqual(compare(new, cost=1.2), ["weightedPinDistance"])
        self.assertEqual(compare(new, pins=(0.5, 2.1)), ["sensitivePinDistance"])
        self.assertEqual(compare(new, pins=(1,)), ["sensitivePinDistance"])

    def test_domain_sample_includes_origin_and_respects_cap(self):
        poses = [(x, 0, 0) for x in range(23)]
        self.assertEqual(shortlist(poses, poses[12], 0), [])
        for count in (1, 2, 11, 22, 23, 50):
            sample = shortlist(poses, poses[12], count)
            self.assertIn(poses[12], sample)
            self.assertEqual(len(set(sample)), min(len(poses), count))
        small, large = poses[:2], poses
        viable, review = screen(["x", "y"], {"x": small, "y": large}, {"x": (0,0), "y": (12,0)},
                                9, lambda k,t: "edge" if t[0] == 0 else None)
        self.assertEqual(review["checks"], 9)
        self.assertEqual(viable["x"], ((1,0,0),))
        self.assertEqual(review["parts"]["y"]["examined"], 7)
        self.assertFalse(review["parts"]["y"]["complete"])

    def test_backtracking_and_assignment_cap(self):
        domains = dict(x=[1,2,3], y=[1,2])
        rank = lambda k, t: t
        def ok(k,t,others):
            return k == "y" or (others["y"] == 2 and t == 3)
        self.assertEqual(assign(["x","y"], domains, rank, ok, 7), (None,7))
        self.assertEqual(assign(["x","y"], domains, rank, ok, 8), ((3,2),8))


@unittest.skipUnless(HAS_GEOMETRY, "Shapely unavailable")
class ScreenedPlacementTest(unittest.TestCase):
    def test_explicit_subdivision_finds_only_missing_location(self):
        b, r = placement()
        r["movable"]["a"].update(pitch=2, angles=[0])
        r.update(keepouts=[[0, 0, 12, 4.1], [0, 5.9, 12, 10],
                           [0, 4.1, 5.25, 5.9], [6.75, 4.1, 8.3, 5.9]],
                 siteBudget=150, preserveBaseline=True)
        coarse = place.solve(b, r)
        self.assertEqual(coarse["reason"], "no_legal_site_in_domain")
        r["refineEmptySites"] = {"a": 2}
        before = deepcopy((b, r))
        candidate = place.solve(b, r)
        self.assertEqual(before, (b, r))
        self.assertEqual(candidate["status"], "CANDIDATE")
        self.assertEqual([(p["x"], p["y"]) for p in candidate["movedPads"]], [(6, 5)])
        part = candidate["siteReview"]["parts"]["a"]
        self.assertEqual(part["subdivision"]["legal"], 1)
        self.assertEqual(part["subdivision"]["pitchMm"], 1)
        self.assertEqual(part["examined"] + part["excludedByPinLimit"], 40)
        self.assertEqual(part["examined"], part["legal"] + sum(part["rejected"].values()))
        budget = coarse["siteReview"]["checks"]
        for checks in (budget-1, budget):
            q = place.solve(b, dict(r, siteBudget=checks))
            self.assertEqual(q["reason"], "site_budget_exhausted")
            self.assertIsNone(q["plan"])
            self.assertEqual(q["siteReview"]["checks"], checks)
            record = q["siteReview"]["parts"]["a"]
            self.assertEqual("subdivision" in record, checks == budget)
            self.assertFalse(record["complete"])
        # Subdivision does not relax the pin distance limit.
        q = place.solve(b, dict(r, limits=[dict(a="a", b="z", maxMm=3.9)]))
        self.assertEqual(q["reason"], "no_legal_site_in_domain")

    def test_refinement_never_changes_existing_legal_sites_or_mobility(self):
        b, r = placement()
        regular = dict(r, siteBudget=180, preserveBaseline=True)
        self.assertEqual(place.solve(b, regular), place.solve(b, dict(regular, refineEmptySites={"a": 2})))
        with self.assertRaises(ValueError):
            place.solve(b, dict(r, refineEmptySites={"a": 2}))
        for invalid in (None, True, [], {}, {"z": 2}, {"a": 1}, {"a": 5}, {"a": True}, {"a": 2.0}):
            with self.assertRaises(ValueError):
                place.solve(b, dict(regular, refineEmptySites=invalid))
        r["movable"]["a"]["pitch"] = 0.1
        with self.assertRaisesRegex(ValueError, "Too many refined"):
            place.solve(b, dict(r, siteBudget=150, refineEmptySites={"a": 4}))

    def test_screen_accounts_for_pin_limits_and_replays_real_placement(self):
        b,r = placement()
        r.update(siteBudget=150,keepouts=[[1,4,3,6]])
        old = deepcopy((b,r))
        a = place.solve(b,r)
        self.assertEqual(a, place.solve(b,r))
        self.assertEqual(old,(b,r))
        self.assertEqual(a["status"], "CANDIDATE")
        self.assertTrue(a["seedRepacked"])
        part = a["siteReview"]["parts"]["a"]
        self.assertGreater(part["excludedByPinLimit"],0)
        self.assertGreater(part["rejected"]["body_keepout_or_hole"],0)
        self.assertEqual(part["examined"],part["legal"]+sum(part["rejected"].values()))
        self.assertTrue(all(p["componentId"] == "a" for p in a["movedPads"]))
        moved = {p["id"]:p for p in a["movedPads"]}
        trial = dict(b,copper=[moved.get(p["id"],p) for p in b["copper"]])
        self.assertEqual(a["plan"]["metrics"],br.replay(trial,r["routing"],a["plan"]["connections"]))

    def test_sample_exhaustion_and_full_domain_failure_are_distinct(self):
        b,r = placement()
        for cost, message in [(1,"site_budget_exhausted"),(150,"no_legal_site_in_domain")]:
            q = place.solve(b,dict(r,keepouts=[[0,0,12,10]],siteBudget=cost))
            self.assertEqual(q["status"],"INCOMPLETE")
            self.assertEqual(q["reason"],message)
            self.assertIsNone(q["plan"])
            self.assertEqual(q["movedPads"],[])
            self.assertLessEqual(q["siteReview"]["checks"],cost)

    def test_preserve_valid_baseline_when_screening_misses(self):
        b,r = placement()
        r.update(keepouts=[[1,4,3,6]])
        saved=place.solve(b,r)
        new=place.solve(b,dict(r,preserveBaseline=True,siteBudget=1))
        self.assertEqual(new["plan"],saved["plan"])
        self.assertEqual(new["movedPads"],saved["movedPads"])
        self.assertEqual(new["refinement"]["screenedReason"],"site_budget_exhausted")
        self.assertEqual(new["refinement"]["selectedPool"],"original")
        self.assertEqual(new["refinement"]["totalExpansions"],sum(t["expansions"] for t in saved["trials"]))

    def test_lock_and_bad_inputs_never_become_search_failures(self):
        b,r=placement()
        for config in (dict(siteBudget=0),dict(siteBudget=True),dict(preserveBaseline=1),
                       dict(preserveBaseline=True),dict(siteBudget=50001),dict(siteBudget=3.25)):
            with self.assertRaises(ValueError):
                place.solve(b,dict(r,**config))
        r["components"]["a"]["locked"]=True
        with self.assertRaises(ValueError):
            place.solve(b,dict(r,preserveBaseline=True,siteBudget=10))


if __name__ == "__main__":
    unittest.main()
