"""Only newly proposed vias may move, subject to a fresh all-net replay."""
import copy
import unittest
from unittest.mock import patch
from test_board_lab import HAS_GEOMETRY, br, example
from plan_local_route import result
from align_candidate_vias import align, proposals


def example_kink():
    b, r = example()
    r.update(maxViasPerConnection=1, alignAttempts=3)
    r["rules"]["allowVias"] = True
    b["copper"][1].update(layers=[2], y=3)
    via = dict(x=4.25, y=3, net="A", hole=0.3, diameter=0.65)
    coords = [[[2,5],[4,3],[4.25,3]], [[4.25,3],[10,3]]]
    tracks = [dict(points=p, width=0.2, net="A", layer=f) for f,p in enumerate(coords, 1)]
    spec = dict(net="A", width=0.2, sourceRevision="demo", fromPadId="a", toPadId="z")
    row = result(spec, "CANDIDATE", tracks, [via], 5, None)
    row["id"] = "T0-0"
    return b, r, row


@unittest.skipUnless(HAS_GEOMETRY, "shapely unavailable")
class Alignment(unittest.TestCase):
    def test_real_replay_and_attempt_charging(self):
        b,r,row = example_kink()
        original = copy.deepcopy((b,r,row))
        previous = br.replay(b,r,[row])
        with patch.object(br, "try_connection", return_value=copy.deepcopy(row)):
            z = br.solve(b,r)
        self.assertEqual(z["metrics"]["bends"], 0)
        self.assertAlmostEqual(previous["lengthMm"], z["metrics"]["lengthMm"])
        self.assertEqual(z["improvements"][0]["movedVia"]["toXY"], [4,3])
        self.assertEqual(z["expansions"], 5)
        self.assertEqual(z["attempts"][-1]["method"], "via-alignment")
        self.assertEqual(z["metrics"], br.replay(b,r,z["connections"][::-1]))
        self.assertEqual(original, (b,r,row))
        with patch.object(br, "try_connection", return_value=copy.deepcopy(row)):
            capped = br.solve(b,dict(r,maxAttempts=1))
        self.assertEqual(capped["connections"], [row])
        self.assertEqual(capped["improvements"], [])

    def test_new_hole_conflict_restores_original(self):
        b,r,row = example_kink()
        b["holes"].append(dict(id="fix", net=None, kind="circle", x=3.25, y=2.9,
                               diameter=0.35, plated=False, clearance=0.3))
        done = {"A":[copy.deepcopy(row)]}
        attempts, wins = [], []
        align(done, 0.25, attempts, 4, wins, lambda rows: br.replay(b,r,rows))
        self.assertTrue(attempts[0]["reason"])
        self.assertFalse(wins)
        self.assertEqual(done["A"], [row])

    def test_margin_guard_and_junction(self):
        b,r,row = example_kink()
        done = {"A":[copy.deepcopy(row)]}
        attempts, wins = [], []
        def check(rows):
            m = br.replay(b,r,rows)
            if m["bends"] == 0:
                m["tightest"]["extraMm"] = 0.0001
            return m
        align(done, 0.25, attempts, 4, wins, check)
        self.assertEqual(attempts[0]["reason"], "metric_guard")
        self.assertEqual(done["A"], [row])
        self.assertFalse(wins)
        self.assertFalse(list(proposals(row,0.10)))
        done["A"].append(dict(net="A", junction=True, vias=[]))
        align(done, 0.25, [], 4, wins, lambda rows: {})
        self.assertFalse(wins)
        self.assertEqual(done["A"][0],row)

    def test_reject_unpermitted_or_unbounded_alignment(self):
        b,r=example()
        with self.assertRaises(ValueError):
            br.solve(b,dict(r,alignAttempts=1))
        b,r,_=example_kink()
        for limit in (True, -1, 17, 1.5):
            with self.assertRaises(ValueError):
                br.solve(b,dict(r,alignAttempts=limit))
