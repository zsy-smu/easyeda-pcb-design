"""Exercise complete solves on a narrow corridor and a layer change."""
import copy
import unittest
from unittest.mock import patch

from test_board_lab import HAS_GEOMETRY, br, example, four, pad
from test_pin_escape import barrier
from recover_board_routes import solve


def channel():
    b, r = example()
    b["copper"][1]["y"] = 5.25
    # Legal trace centers inside the channel lie strictly in (5.10, 5.15).
    b["copper"].extend([
        dict(pad("lo", 6, 2.41, "GND"), width=3, height=4.82, shape="rect"),
        dict(pad("hi", 6, 7.715, "GND"), width=3, height=4.57, shape="rect"),
    ])
    return b, r


def retry(r, *options):
    return dict(r, recovery=dict(maxAttempts=96, maxExpandedTotal=24000, variants=list(options)))


@unittest.skipUnless(HAS_GEOMETRY, "shapely unavailable")
class RouteRecovery(unittest.TestCase):
    def test_phase_opens_channel_without_moving_copper(self):
        b, r = channel()
        request = retry(r, dict(gridPhase=[0.5, 0]), dict(gridPhase=[0, 0.5]))
        original = copy.deepcopy((b, request))
        z = solve(b, request)
        self.assertEqual(z["selected"], 2)
        self.assertTrue(z["replayedAgainstOriginal"])
        self.assertEqual(z["expansions"], sum(t["expansions"] for t in z["trials"]))
        self.assertEqual(z["attempts"], sum(t["attempts"] for t in z["trials"]))
        self.assertEqual(z["plan"]["metrics"], br.replay(b, r, z["plan"]["connections"]))
        points = z["plan"]["connections"][0]["tracks"][0]["points"]
        self.assertIn(5.125, [y for x, y in points])
        self.assertEqual(original, (b, request))

    def test_no_clearance_relaxation(self):
        b, r = channel()
        r.update(reserveMarginMm=0.04)
        z = solve(b, retry(r, dict(gridPhase=[0, 0.5])))
        self.assertIsNone(z["plan"])
        self.assertIsNone(z["selected"])
        self.assertFalse(z["replayedAgainstOriginal"])

    def test_sampling_pitch_is_explicit_and_does_not_change_the_request(self):
        b, r = channel()
        original = copy.deepcopy((b, r))
        z = solve(b, retry(r, dict(searchGridMm=0.125)))
        self.assertEqual(z["selected"], 1)
        self.assertEqual([t["gridMm"] for t in z["trials"]], [0.25, 0.125])
        self.assertEqual(z["plan"]["metrics"], br.replay(b, r, z["plan"]["connections"]))
        self.assertEqual((b, r), original)
        for spacing in (False, -0.1, 0, None, float("inf"), 0.25):
            with self.assertRaises(ValueError):
                solve(b, retry(r, dict(searchGridMm=spacing)))

    def test_winner_stops_search(self):
        b, r = example()
        t = br.solve(b, r)
        z = solve(b, retry(r, dict(gridPhase=[0.5, 0])))
        self.assertEqual(z["selected"], 0)
        self.assertEqual(z["plan"], t)
        self.assertEqual(len(z["trials"]), 1)

    def test_soft_preference_never_overrides_declared_priority(self):
        b, r = example()
        b["copper"].extend([pad("l", 1, 8, "B"), pad("r", 11, 8, "B")])
        r["widths"]["B"] = 0.2
        r["rules"]["clearanceByNet"]["B"] = 0.18
        self.assertEqual(br.solve(b, r)["attempts"][0]["net"], "A")
        self.assertEqual(br.solve(b, r, prefer=["B"])["attempts"][0]["net"], "B")
        before = copy.deepcopy(r)
        locked = br.solve(b, dict(r, firstNets=["A"]), prefer=["B"])
        self.assertEqual(locked["attempts"][0]["net"], "A")
        self.assertEqual(r, before)
        with self.assertRaises(ValueError):
            br.solve(b, r, prefer=["GND"])

    def test_recovery_hint_uses_only_original_unsolved_nets(self):
        b, r = channel()
        q = dict(gridPhase=[0, 0.5], retryUnresolvedFirst=True)
        z = solve(b, retry(r, q))
        self.assertEqual(z["trials"][0]["preferred"], [])
        self.assertEqual(z["trials"][1]["preferred"], ["A"])
        self.assertTrue(z["replayedAgainstOriginal"])
        for request in (retry(r, dict(retryUnresolvedFirst=1)),
                        retry(dict(r, retryUnresolvedFirst=True), q)):
            with self.assertRaises(ValueError):
                solve(b, request)

    def test_combined_limits(self):
        b, r = barrier()
        del r["twoLayerStrategy"]
        r.update(maxExpandedTotal=210, maxAttempts=3)
        req = retry(r, dict(twoLayerStrategy="pin-pair"), dict(gridPhase=[0.5, 0.5]))
        for limits in [dict(maxExpandedTotal=215), dict(maxAttempts=3)]:
            req["recovery"].update(maxAttempts=9, maxExpandedTotal=630)
            req["recovery"].update(limits)
            z = solve(b, req)
            self.assertEqual(z["status"], "INCOMPLETE")
            self.assertIsNone(z["plan"])
            self.assertLessEqual(z["expansions"], z["maxExpandedTotal"])
            self.assertLessEqual(z["attempts"], z["maxAttempts"])
            self.assertEqual(len(z["trials"]), 2)

    def test_reject_bad_options_before_running(self):
        b, r = example()
        invalid = [dict(gridPhase=v) for v in ([1, 0], [0, -1], [0], [0, True],
                                                 [0, float("nan")], [0, 0], None, "0,0")]
        invalid += [dict(recovery={}), dict(maxAttempts=1000), dict(localGrid=True),
                    dict(rules={}), dict(widths={}), dict(reference={}), dict(fixedPadContacts=[])]
        with patch.object(br, "solve") as runner:
            for option in invalid:
                with self.assertRaises(ValueError):
                    solve(b, retry(r, option))
            with self.assertRaises(ValueError):
                solve(b, retry(r, dict(gridPhase=[0.5, 0]), dict(gridPhase=[0.5, 0])))
            b, r = four()
            with self.assertRaises(ValueError):
                solve(b, retry(r, dict(twoLayerStrategy="pin-first")))
            runner.assert_not_called()

    def test_local_window_preserves_phase(self):
        b, r = channel()
        r.update(localGrid=True, gridPhase=[0, 0.5])
        r["rules"]["maxGridNodes"] = 1100
        z = br.solve(b, r)
        self.assertEqual(z["status"], "CANDIDATE")
        self.assertLessEqual(z["attempts"][0]["localGrid"]["nodes"], 1100)
        self.assertEqual(z["metrics"], br.replay(b, r, z["connections"]))

    def test_original_rule_recheck_is_mandatory(self):
        b, r = example()
        actual = br.solve(b, r)
        actual["connections"][0]["tracks"][0]["width"] -= 0.01
        with patch.object(br, "solve", return_value=actual):
            with self.assertRaises(ValueError):
                solve(b, retry(r, dict(gridPhase=[0.5, 0])))
