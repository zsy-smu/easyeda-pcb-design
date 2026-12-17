"""Controlled layer transitions, priority and independent replay on synthetic boards."""

from copy import deepcopy
import math
import unittest

from test_board_lab import HAS_GEOMETRY, four, pad, br


def bridge():
    board, task = four()
    task["protectedNets"].append("VCC")
    task["rules"].update(allowVias=True)
    task["rules"]["clearanceByNet"]["VCC"] = .18
    task["maxViasPerConnection"] = 2
    task["reference"]["transitions"] = dict(nets=["A"], bottomNet="VCC",
                                             clearanceMm=.22, webMm=.23, basis="test only")
    board["copper"].append(dict(id="wall", kind="track", layers=[1], width=.4,
                                points=[[6, 0], [6, 10]], net="GND"))
    return board, task


@unittest.skipUnless(HAS_GEOMETRY, "Shapely unavailable")
class TransitionTests(unittest.TestCase):
    def test_two_cuts_and_no_input_mutation(self):
        b, r = bridge()
        source = deepcopy((b, r))
        result = br.solve(b, r)
        self.assertEqual(source, (b, r))
        self.assertEqual(result["status"], "CANDIDATE")
        linked = br.replay(b, r, result["connections"])
        self.assertEqual(linked, result["metrics"])
        self.assertEqual(linked["physicallyLinkedPads"], {"A": 2})
        report = linked["planeReview"]
        self.assertTrue(report["returnReviewRequired"])
        self.assertEqual(report["referenceNets"], ["GND", "VCC"])
        cuts = report["proposedAntipads"]
        self.assertEqual(len(cuts), 2)
        for cut in cuts:
            self.assertEqual(cut["layers"], [15, 16])
            self.assertAlmostEqual(cut["cutRadiusMm"], .545)
            self.assertTrue(cut["referenceChange"])
        self.assertGreater(math.dist(*[c["xyMm"] for c in cuts]), 1.32)

    def test_old_mode_is_still_single_face(self):
        b, r = bridge()
        del r["reference"]["transitions"]
        with self.assertRaises(ValueError):
            br.solve(b, r)
        r["maxViasPerConnection"] = 0
        r["rules"]["allowVias"] = False
        self.assertEqual(br.solve(b, r)["status"], "BLOCKED")

    def test_wrong_plane_unknowns_and_relaxed_gap_rejected(self):
        for key, value in [("bottomNet", "GND"), ("clearanceMm", .12), ("webMm", 0),
                           ("basis", ""), ("nets", []), ("nets", ["A", "A"]),
                           ("nets", ["GND"]), ("nets", ["other"]), ("other", 0)]:
            b, r = bridge()
            r["reference"]["transitions"][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                br.solve(b, r)
        b, r = bridge()
        r["protectedNets"].remove("VCC")
        with self.assertRaises(ValueError):
            br.solve(b, r)
        b, r = bridge()
        b["copper"].append(pad("x", 1, 2))
        with self.assertRaises(ValueError):
            br.solve(b, r)

    def test_plane_cutout_forces_new_path(self):
        b, r = bridge()
        old = br.solve(b, r)["connections"]
        x, y = old[0]["vias"][0]["x"], old[0]["vias"][0]["y"]
        # Offset void misses both trace envelopes but would sever the new web.
        b["innerPlanes"][1]["polygons"][0]["voids"] = [
            [[x-.1, y+.55], [x+.1, y+.55], [x+.1, y+.7], [x-.1, y+.7]]]
        with self.assertRaisesRegex(ValueError, "Antipad"):
            br.replay(b, r, old)
        new = br.solve(b, r)
        self.assertEqual(new["status"], "CANDIDATE")
        self.assertNotEqual(new["connections"][0]["vias"], old[0]["vias"])

    def test_reverse_one_via_and_same_reference(self):
        b, r = bridge()
        b["copper"][1]["layers"] = [2]
        b["innerPlanes"][1]["net"] = "GND"
        r["reference"]["transitions"]["bottomNet"] = "GND"
        r["maxViasPerConnection"] = 1
        result = br.solve(b, r)
        self.assertEqual(result["metrics"]["vias"], 1)
        review = result["metrics"]["planeReview"]
        self.assertFalse(review["proposedAntipads"][0]["referenceChange"])
        self.assertTrue(review["returnReviewRequired"])
        b["copper"][1]["layers"] = [1]
        result = br.solve(b, r)
        self.assertNotEqual(result["status"], "CANDIDATE")
        self.assertEqual(result["connections"], [])

    def test_fixed_trace_projection_blocks_even_if_copper_rules_pass(self):
        b, r = bridge()
        rows = br.solve(b, r)["connections"]
        v = rows[0]["vias"][0]
        x, y = v["x"], v["y"]
        # 0.72 - 0.325 - 0.1 exceeds copper spacing; 0.545 + 0.15 + 0.1 exceeds 0.72.
        b["copper"].append(dict(kind="track", id="clock", net="GND", width=.2, layers=[1],
                                points=[[x-.2, y+.72], [x+.2, y+.72]]))
        with self.assertRaisesRegex(ValueError, "Antipad"):
            br.replay(b, r, rows)
        r["reference"]["transitions"]["webMm"] = 5.
        failed = br.solve(b, r)
        self.assertNotEqual(failed["status"], "CANDIDATE")
        checks = failed["attempts"][0]["viaSiteChecks"]
        self.assertGreater(checks["planeOrWeb"]["count"], 0)
        self.assertEqual(len(checks["planeOrWeb"]["firstXYmm"]), 2)
        self.assertNotIn("passed", checks)

    def test_priority_and_reserved_layer_apply_in_both_orders(self):
        for n in ("K", "A"):
            b, r = bridge()
            r["widths"]["K"] = .2
            r["rules"]["clearanceByNet"]["K"] = .18
            b["copper"].extend([pad("c", 4, 2, "K"), pad("d", 4, 8, "K")])
            r.update(firstNets=[n], adaptive=True)
            res = br.solve(b, r)
            self.assertEqual(res["attempts"][0]["net"], n)
            self.assertEqual(res["status"], "CANDIDATE")
            k = next(v for v in res["connections"] if v["net"] == "K")
            self.assertFalse(k["vias"])
            self.assertEqual([t["layer"] for t in k["tracks"]], [1])
            self.assertEqual(res["metrics"], br.replay(b, r, list(reversed(res["connections"]))))
            r["reference"]["transitions"]["nets"] = ["K"]
            with self.assertRaises(ValueError):
                br.replay(b, r, res["connections"])

    def test_first_nets_are_not_inferred(self):
        for first in (["missing"], ["A", "A"], "A"):
            with self.assertRaises(ValueError):
                b, r = four()
                br.solve(b, dict(r, firstNets=first))

    def test_retry_fits_existing_budget_and_keeps_original_score(self):
        b, r = bridge()
        r.update(adaptive=True, maxExpandedTotal=960, maxPasses=1)
        r["rules"]["viaCost"] = 12
        before = deepcopy(r)
        res = br.solve(b, r)
        self.assertEqual(before, r)
        self.assertEqual(res["status"], "CANDIDATE")
        self.assertEqual([a["method"] for a in res["attempts"]], ["nominal", "transition-retry"])
        self.assertLessEqual(res["expansions"], 960)
        stats = res["metrics"]
        self.assertEqual(stats["vias"], 2)
        self.assertAlmostEqual(stats["nominalCost"], stats["lengthMm"] + 24)
        for opts in ({"maxAttempts": 1}, {"viaProbeCost": 1}, {"adaptive": False}):
            other = br.solve(b, dict(r, **opts))
            self.assertFalse(any(a.get("method") == "transition-retry" for a in other["attempts"]))
            self.assertLessEqual(other["expansions"], 960)

    def test_reentering_own_cut_is_rejected(self):
        b, r = bridge()
        rows = br.solve(b, r)["connections"]
        via = rows[0]["vias"][0]
        pts = rows[0]["tracks"][0]["points"]
        pts[-1:-1] = [[via["x"]-.4, via["y"]], [via["x"]-1, via["y"]]]
        with self.assertRaisesRegex(ValueError, "own reference void"):
            br.replay(b, r, rows)

    def test_closed_target_pocket_is_found_from_the_correct_side(self):
        b, r = bridge()
        b["copper"][0].update(ref="R25", pin="1")
        b["copper"][1].update(ref="U2", pin="40")
        r.update(adaptive=True, maxPasses=1, maxExpandedTotal=3000)
        b["copper"].append(dict(id="ring", kind="track", layers=[1], width=.2, net="GND",
                                points=[[9.1,4.1],[10.9,4.1],[10.9,5.9],[9.1,5.9],[9.1,4.1]]))
        stuck = br.solve(b, r)
        self.assertEqual(stuck["status"], "BLOCKED")
        self.assertEqual(len(stuck["attempts"]), 1)
        self.assertEqual(stuck["attempts"][0]["method"], "reverse-exit")
        self.assertEqual(stuck["attempts"][0]["exitPadId"], "z")
        self.assertEqual(stuck["attempts"][0]["exitPad"],
                         dict(ref="U2", pin="40", xyMm=[10,5], layers=[1]))
        self.assertLess(stuck["expansions"], 64)
        self.assertFalse(stuck["connections"])
        b["copper"][-1]["points"] = [[x-8,y] for x,y in b["copper"][-1]["points"]]
        forward = br.solve(b, r)["attempts"][-1]
        self.assertFalse(forward["reverse"])
        self.assertEqual(forward["exitPadId"], "a")
        self.assertEqual(forward["exitPad"], dict(ref="R25", pin="1", xyMm=[2,5], layers=[1]))

    def test_reverse_timeout_is_not_a_routing_failure(self):
        b, r = bridge()
        r.update(adaptive=True, maxPasses=1, maxExpandedTotal=3000)
        routed = br.solve(b, r)
        first, second = routed["attempts"]
        self.assertEqual(first["reason"], "budget_exhausted")
        self.assertNotIn("exitPadId", first)
        self.assertEqual(second["method"], "nominal")
        self.assertEqual(first["expanded"] + second["quota"], 1000)
        self.assertEqual(routed["status"], "CANDIDATE")
        self.assertLessEqual(routed["expansions"], 3000)

    def test_meeting_paths_replay_and_share_one_budget(self):
        b, r = bridge()
        r.update(adaptive=True, maxPasses=1, maxAttempts=3, maxExpandedTotal=1536)
        saved = deepcopy((b, r))
        out = br.solve(b, r)
        self.assertEqual((b, r), saved)
        self.assertEqual(out["status"], "CANDIDATE")
        a, k, m = out["attempts"]
        self.assertEqual(m["method"], "paired-retry")
        self.assertEqual(a["expanded"] + k["expanded"] + m["quota"], 1536)
        self.assertEqual(out["expansions"], sum(t["expanded"] for t in (a,k,m)))
        self.assertLessEqual(out["expansions"], 1536)
        self.assertEqual(out["connections"][0]["method"], "paired-grid")
        self.assertEqual(out["metrics"]["vias"], 2)
        self.assertEqual(br.replay(b, r, out["connections"]), out["metrics"])
        self.assertEqual(out["metrics"]["nominalCost"],
                         out["metrics"]["lengthMm"] + 2*r["rules"]["viaCost"])

    def test_different_faces_and_caps_keep_single_front(self):
        b, r = bridge()
        r.update(adaptive=True, maxPasses=1, maxAttempts=3, maxExpandedTotal=1536)
        for cap, side in ((1, 1), (2, 2), (3, 1)):
            r["maxViasPerConnection"] = cap
            b["copper"][1]["layers"] = [side]
            res = br.solve(b, r)
            self.assertFalse(any(t.get("method") == "paired-retry" for t in res["attempts"]))
            self.assertLessEqual(res["expansions"], 1536)
            if res["connections"]:
                self.assertLessEqual(res["metrics"]["vias"], cap)

    def test_local_grid_is_opt_in_and_keeps_global_phase(self):
        b, r = bridge()
        r.update(adaptive=True, maxPasses=1, maxExpandedTotal=3000)
        r["rules"]["maxGridNodes"] = 880
        with self.assertRaisesRegex(ValueError, "node cap"):
            br.solve(b, r)
        r["localGrid"] = True
        res = br.solve(b, r)
        self.assertEqual(res["status"], "CANDIDATE")
        for t in res["attempts"]:
            area = t["localGrid"]
            self.assertLessEqual(area["nodes"], 880)
            self.assertGreater(area["yIndices"][0], 0)
        for via in res["connections"][0]["vias"]:
            self.assertEqual(via["x"] % .25, 0)
            self.assertEqual(via["y"] % .25, 0)
        r["rules"]["maxGridNodes"] = 30
        with self.assertRaisesRegex(ValueError, "terminal exits"):
            br.solve(b, r)
        for bad in (None, 1, "true"):
            with self.assertRaises(ValueError):
                br.solve(b, dict(r, localGrid=bad))

    def test_local_search_cannot_claim_board_wide_blockage(self):
        b, r = bridge()
        r.update(adaptive=True, localGrid=True, maxPasses=1, maxViasPerConnection=1)
        r["rules"]["maxGridNodes"] = 880
        result = br.solve(b, r)
        self.assertEqual(result["status"], "INCOMPLETE")
        self.assertTrue(all("exitPadId" not in a for a in result["attempts"]))
        self.assertFalse(result["connections"])


if __name__ == "__main__":
    unittest.main()
