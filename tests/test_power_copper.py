"""Small two-face Gerbers. Bad topology must fail even if the netlist is unchanged."""
from io import BytesIO
import json
from pathlib import Path
import sys
import unittest
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import check_copper_connectivity as cc
import check_power_copper as power
import check_return_branch as branch
from run_copper_benchmarks import drill, flash, gerber, pad, track

try:
    cc.geometry_dependency()
    GEO = True
except cc.Unsupported:
    GEO = False


def archive(top, bottom, plated=(), unplated=(), inner=False):
    output = BytesIO()
    with ZipFile(output, "w") as z:
        z.writestr("top.gtl", gerber(top))
        z.writestr("bottom.gbl", gerber(bottom))
        z.writestr("a.drl", drill(plated, True))
        z.writestr("b.drl", drill(unplated, False))
        if inner:
            z.writestr("plane.g2", gerber())
    return output.getvalue()


def expected(*pads):
    return dict(schema="easyeda-copper-expected/v1", frame="gerber", unit="mm",
                expectedPadCount=len(pads), pads=list(pads),
                files=dict(top="top.gtl", bottom="bottom.gbl", pth=["a.drl"], npth=["b.drl"]))


def example(name):
    return json.loads((ROOT/"assets"/"examples"/("buck-"+name+".json")).read_text(encoding="utf8"))


@unittest.skipUnless(GEO, "Shapely 2.x unavailable")
class ReturnTests(unittest.TestCase):
    def setUp(self):
        self.pads = expected(pad("A", "GND", 2, 5), pad("B", "GND", 8, 5), pad("C", "GND", 9, 5))
        self.top = flash(2, 5)+track([(2, 5), (3, 5)])+flash(3, 5)+flash(7, 5)+track([(7, 5), (9, 5)])+flash(8, 5)+flash(9, 5)
        self.bottom = flash(3, 5)+track([(3, 5), (7, 5)])+flash(7, 5)
        self.pth = [(3, 5), (7, 5)]
        self.job = example("return")
        self.job["tests"] = [dict(id="neck", localPads=["A"], probe=dict(layer=2, cutMm=[4.9, 4.5, 5.1, 5.5])),
                             dict(id="via", localPads=["A"], probe=dict(viaMm=[3, 5]))]

    def evaluate(self, extra="", bottom="", holes=None):
        raw = archive(self.top+extra, self.bottom+bottom, self.pth if holes is None else holes)
        return branch.solve(raw, self.pads, self.job)

    def test_both_independent_cuts_and_tolerance(self):
        result = self.evaluate()
        self.assertEqual(result["status"], "PASS")
        self.assertEqual([r["offsetMm"] for r in result["variants"]], [0, -0.005, 0.005])

    def test_bypass_on_other_face(self):
        bypass = track([(3, 5), (7, 5)])
        raw = archive(self.top+bypass, self.bottom, self.pth)
        self.assertTrue(cc.audit(BytesIO(raw), self.pads)["passed"])
        result = self.evaluate(bypass)
        self.assertEqual(result["status"], "FAIL")
        self.assertEqual([i["code"] for i in result["variants"][0]["issues"]], ["bypassOrWrongPartition"]*2)

    def test_oversize_cut_across_two_strips(self):
        self.job["tests"][0]["probe"]["cutMm"] = [4.9, 4, 5.1, 7]
        result = self.evaluate(bottom=track([(3, 5), (3, 6), (7, 6), (7, 5)]))
        self.assertEqual(result["variants"][0]["issues"][0]["code"], "notOneNeck")

    def test_connected_wrong_members_and_preexisting_open(self):
        self.job["tests"][0]["localPads"].append("B")
        self.assertEqual(self.evaluate()["status"], "FAIL")
        row = self.evaluate(holes=[(3, 5)])["variants"][0]
        self.assertEqual(row["issues"][0]["code"], "invalidBaseline")

    def test_missing_drill_and_illegal_cuts(self):
        for bad in [dict(viaMm=[2, 5]), dict(layer=1, cutMm=[1, 4, 2, 6]),
                    dict(layer=2, cutMm=[2.9, 4, 3.1, 6]), dict(layer=3, cutMm=[4, 4, 5, 5])]:
            self.job["tests"][0]["probe"] = bad
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.evaluate()

    def test_tolerance_reveals_tiny_bypass_gap(self):
        result = self.evaluate(track([(3, 5), (4.795, 5)]) + track([(5.2, 5), (7, 5)]))
        self.assertEqual(result["status"], "HOLD")
        self.assertFalse(result["variants"][0]["issues"])
        self.assertTrue(result["variants"][-1]["issues"])

    def test_never_silently_fall_back_from_strict_renderer(self):
        arc = "D11*G75*X3000000Y5000000D02*G02X3000000Y6000000I0J500000D01*G01*"
        self.job["screenToleranceMm"] = 0
        with self.assertRaises(cc.Unsupported):
            self.evaluate(arc)
        self.job["screenToleranceMm"] = 0.005
        self.assertEqual(self.evaluate(arc)["topologyScreen"]["arcStrokes"], 1)
        with self.assertRaises(cc.Unsupported):
            self.evaluate("%LPC*%" + flash(3, 5))

    def test_area_preserving_ring_opt_in_and_ambiguous_ring_rejected(self):
        def ring(points):
            return gerber("G36*" + track(points) + "G37*")

        seam = ring([(0, 0), (3, 0), (3, 3), (2, 3), (2, 1), (2, 3), (0, 3), (0, 0)])
        with self.assertRaises(cc.Unsupported):
            cc.render_gerber(seam)
        screen = {"reentrantRings": 0}
        metal, _ = cc.render_gerber(seam, screen=screen)
        self.assertEqual(screen["reentrantRings"], 1)
        self.assertAlmostEqual(metal.area, 9)
        crossing = ring([(0, 0), (3, 3), (0, 3), (2, 0), (0, 0)])
        with self.assertRaises(cc.Unsupported):
            cc.render_gerber(crossing, screen=screen)

    def test_refuse_malformed_or_unbound_inputs(self):
        for raw in [b"bad", archive(self.top, self.bottom, self.pth, inner=True)]:
            with self.assertRaises(ValueError):
                branch.solve(raw, self.pads, self.job)
        del self.pads["expectedPadCount"]
        with self.assertRaises(ValueError):
            self.evaluate()


@unittest.skipUnless(GEO, "Shapely 2.x unavailable")
class PowerTests(unittest.TestCase):
    def setUp(self):
        self.pads = expected(pad("S", "SW", 2, 5), pad("G", "GND", 2, 5, [2]),
                             pad("F", "FB", 5, 5), pad("T", "VREG", 8, 5))
        self.top = flash(2, 5)+flash(5, 5)+flash(8, 5)+track([(8, 5), (9, 5)])+flash(9, 5)
        self.bottom = flash(2, 5)+flash(9, 5)
        self.job = example("power")
        self.job["switch"].update(maxAreaMm2=1, minXYGapMm=1.5)
        self.job["thermal"] = [dict(net="VREG", windowMm=[7, 4, 10, 6], minThroughVias=1,
                                    minAreaMm2=[1, 0.5])]

    def evaluate(self, vias=((9, 5),), extra=""):
        return power.solve(archive(self.top+extra, self.bottom, vias), self.pads, self.job)

    def test_post_drill_area_and_reference(self):
        result = self.evaluate()
        self.assertEqual(result["status"], "PASS")
        row = result["variants"][0]
        self.assertAlmostEqual(row["switch"]["xyGapMm"]["FB"], 2)
        self.assertAlmostEqual(row["thermal"]["VREG"]["areaMm2"][1], 0.7147, places=3)

    def test_switch_and_fb_limits(self):
        self.job["switch"].update(maxAreaMm2=0.5, minXYGapMm=2.5)
        row = self.evaluate(extra=track([(2, 5), (3, 5)]))["variants"][0]
        self.assertEqual(set(row["issues"]), {"switchArea", "sensitiveGap:FB", "referenceGap"})

    def test_unanchored_bottom_flash_is_not_heat_spreading_copper(self):
        row = self.evaluate(vias=())["variants"][0]
        self.assertEqual(row["thermal"]["VREG"]["areaMm2"][1], 0)
        self.assertEqual(set(row["issues"]), {"throughVias:VREG", "spreadArea:VREG"})

    def test_dont_count_component_hole_as_via(self):
        self.pads["pads"].append(pad("J", "VREG", 9, 5, [1, 2]))
        self.pads["expectedPadCount"] += 1
        self.assertIn("throughVias:VREG", self.evaluate()["variants"][0]["issues"])

    def test_switch_layer_change(self):
        self.bottom += flash(3.5, 5)
        result = self.evaluate([(3.5, 5), (9, 5)], track([(2, 5), (3.5, 5)])+flash(3.5, 5))
        self.assertIn("switchBarrels", result["variants"][0]["issues"])

    def test_bad_rule(self):
        for patch in [dict(face=True), dict(reference="SW"), dict(sensitive=["unknown"])]:
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                power.solve(archive(self.top, self.bottom), self.pads,
                            dict(self.job, switch=dict(self.job["switch"], **patch)))


if __name__ == "__main__":
    unittest.main()
