"""Independent small regression fixtures for optional design studies."""
import copy
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
import audit_ipc356 as ipc
import check_ipc_constraints as constraints
import plan_pair_channel as router
import refine_bypass as bypass
import review_pair_paths as review
import study_power_dc as dc
from pcb_study import run
from check_copper_connectivity import geometry_dependency
try:
    geometry_dependency()
    GEOM = True
except ValueError:
    GEOM = False


def data():
    spec = dict(nets={"P": ["R1.1", "U1.1"], "M": ["R2.1", "U1.2"]}, noConnect=["U1.3"])

    def pad(net, ref, pin, x, y):
        return (f"327{net:<17}{ref:<6}-{pin:<4}      PA01X {x:06}Y {y:06}"
                "X0100Y0100R000 S2\n")
    text = ("P  VER   IPC-D-356A\nP  UNITS  CUST 0\n"
            + pad("$1", "R1", 1, 100, 100)+pad("$1", "U1", 1, 1100, 100)
            + pad("M", "R2", 1, 100, 300)+pad("M", "U1", 2, 1100, 300)
            + pad("N/C", "U1", 3, 2000, 500)
            + "378$1 L01 X100 X100Y100 X500\n078 X1100\n378M L01 X100 X100Y300 X1100\n999\n")
    target = [["L1", .035], ["core", 1.5], ["L2", .035]]
    stack = dict(target=target, editor=copy.deepcopy(target), toleranceMm=.001, layers=[1, 2],
                 editorLayers=[1, 2])
    job = dict(stack=stack, pairs=[dict(name="USB", nets=["P", "M"], widthMm=.254, ipcLayer=1,
               widthToleranceMm=.001, minEdgeGapMm=.25, maxSkewMm=.1, measure="center",
               variants={"one": list(spec["nets"].values())})])
    return spec, text, job


class Readback(unittest.TestCase):
    def test_renamed_intact_groups(self):
        spec, text, _ = data()
        result = ipc.solve(spec, text)
        self.assertEqual((result["status"], result["renames"], result["ncPins"]), ("PASS", {"P": "$1"}, 1))

    def test_via_and_layer_intent_survives_rename(self):
        spec, text, _ = data()
        rules = dict(schema="easyeda-ipc-constraints/v1", copperLayers=4,
                     nets={"P":dict(basis="fixture", allowedLayers=[1], maxVias=0,
                                    nominalWidthMm=.3)})
        self.assertEqual(constraints.solve(spec, text, rules)["status"], "HOLD")
        via = "317$1               VIA   -     D0118PA00X 020484Y 011024X0236Y         S3"
        bad = text.replace("999", via+"\n999").replace("378$1 L01", "378$1 L04")
        r = constraints.solve(spec, bad, rules)
        self.assertEqual(r["status"], "FAIL")
        self.assertEqual(r["results"][0]["violations"], ["layer", "viaCount"])
        rules["nets"]["P"].update(minWidthMm=.27)
        self.assertIn("width", constraints.solve(spec, text, rules)["results"][0]["violations"])

    def test_no_empty_route_pass(self):
        spec, text, _ = data()
        rules = dict(schema="easyeda-ipc-constraints/v1", copperLayers=2,
                     nets={"M":dict(basis="fixture", allowedLayers=[1])})
        self.assertEqual(constraints.solve(spec,text,rules)["status"],"PASS")
        self.assertEqual(constraints.solve(spec,text.split("378M")[0]+"999",rules)["status"],"FAIL")

    def test_split_merge_nc(self):
        spec, text, _ = data()
        r = ipc.solve(spec, text.replace("327$1", "327M ", 1))
        self.assertTrue(r["errors"]["splits"] and r["errors"]["merges"])
        r = ipc.solve(spec, text.replace("327N/C", "327M  "))
        self.assertEqual(r["errors"]["ncChanged"], ["U1.3"])

    def test_multiplicity_and_substitution(self):
        spec, text, _ = data()
        pad = text.splitlines()[2]
        text = "C  T1 replaces 1\n"+text.replace("-1   ", "-T1  ")
        pad = pad.replace("-1   ", "-T1  ").replace("X 000100", "X 000400")
        result = ipc.solve(spec, text.replace("999", pad+"\n999"))
        self.assertEqual(result["repeatedPhysicalPads"], {"R1.1": 2})
        self.assertEqual(result["status"], "PASS")
        bad = text.replace("999", pad.replace("327$1", "327M ")+"\n999")
        self.assertEqual(ipc.solve(spec, bad)["status"], "FAIL")

    def test_missing_duplicate_physical_pad_when_declared(self):
        spec, text, _ = data()
        spec["physicalCounts"] = {"U1.1": 2}
        result = ipc.solve(spec, text)
        self.assertEqual(result["status"], "FAIL")
        self.assertEqual(result["errors"]["physicalCounts"], {"U1.1":[2,1]})

    def test_bad_format_missing_and_extra(self):
        spec, text, _ = data()
        for sample in [text[:-4], text.replace("CUST 0", "CUST 1"), text.replace("327", "900"),
                       text.replace("078 X1100", "078 bad")]:
            with self.assertRaises(ValueError):
                ipc.solve(spec, sample)
        self.assertEqual(ipc.solve(spec, text.replace("R1 ", "R4 "))["errors"]["missing"], ["R1.1"])

    @unittest.skipUnless(GEOM, "Shapely required")
    def test_geometry_and_stack_independent(self):
        spec, text, job = data()
        r = review.solve(spec, text, job)
        self.assertEqual(r["status"], "PASS")
        self.assertAlmostEqual(r["paths"][0]["lengthsMm"][0], 2.54)
        job["pairs"][0]["measure"] = "outsidePads"
        job["stack"]["editor"][1][1] = 1.0
        r = review.solve(spec, text, job)
        self.assertAlmostEqual(r["paths"][0]["lengthsMm"][0], 2.286)
        self.assertEqual(r["status"], "HOLD")
        job["stack"]["editorLayers"].reverse()
        job["pairs"][0]["minEdgeGapMm"] = .27
        r = review.solve(spec, text.replace("X100 X100Y300", "X111 X100Y300"), job)
        self.assertEqual(r["status"], "FAIL")
        self.assertEqual(len(r["stackDifferences"]), 2)
        self.assertEqual(set(r["paths"][0]["violations"]), {"width", "edgeGap"})

    @unittest.skipUnless(GEOM, "Shapely required")
    def test_broken_path_wrong_order_and_skew(self):
        spec, text, job = data()
        for bad in [text.replace("078 X1100", "078 X1099"), text.replace("L01", "L02"),
                    text.replace("999", "378M L01 X100 X1100Y300 X1200Y300\n999")]:
            with self.assertRaises(ValueError):
                review.solve(spec, bad, job)
        skew = text.replace("X100Y300 X1100", "X100Y300 X400Y600 X800 X1100Y300")
        self.assertIn("skew", review.solve(spec, skew, job)["paths"][0]["violations"])


def power(kind="direct"):
    stage = dict(kind=kind, minInV=3, maxInV=5.5)
    if kind != "direct":
        stage.update(setV=3.3, iqA=.005)
        stage.update({"linear": dict(dropoutV=.2), "regulated": dict(efficiency=.89)}[kind])
    case = dict(name="nominal", basis="synthetic unit test", sourceV=5, maxInputA=2,
                series=[dict(name="go", ohm=.15), dict(name="return", ohm=.05)], stage=stage,
                loads=[dict(name="A", amp=.5, ohm=.1, minV=3.1, maxV=5, maxA=1),
                       dict(name="B", amp=.5, ohm=.2, minV=3.1, maxV=5, maxA=1)])
    return dict(schema="easyeda-dc-study/v1", cases=[case])


class DC(unittest.TestCase):
    def test_resistance_and_budget(self):
        j = power()
        r = dc.solve(j)["cases"][0]
        self.assertAlmostEqual(r["loads"][0]["voltageV"], 4.75)
        self.assertAlmostEqual(r["series"][0]["lossW"], .15)
        j["cases"][0]["maxInputA"] = .9
        self.assertEqual(dc.solve(j)["status"], "FAIL")

    def test_regulated_dc_conservation_and_collapse(self):
        j = power("regulated")
        r = dc.solve(j)["cases"][0]
        self.assertAlmostEqual((r["inputA"]-.005)*r["stageInV"]*.89, 3.3)
        j["cases"][0]["series"][0]["ohm"] = 6
        result = dc.solve(j)
        self.assertEqual(result["status"], "FAIL")
        self.assertNotIn("stageOutV", result["cases"][0])

    def test_linear_limits_and_inert_spice(self):
        j = power("linear")
        j["cases"][0].update(sourceV=3.4, name="corner\n.shell")
        r = dc.solve(j)["cases"][0]
        self.assertIn("Dropout", r["issues"])
        self.assertNotIn(".shell", r["spiceDeck"])

    def test_no_invented_values(self):
        for bad in [None, True, -1, float("nan")]:
            j = power()
            j["cases"][0]["loads"][0]["amp"] = bad
            with self.assertRaises(ValueError):
                dc.solve(j)

    def test_cli_exclusive_and_duplicate_keys(self):
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            p = Path(tmp)/"job.json"
            q = Path(tmp)/"out.json"
            p.write_text(json.dumps(power()), encoding="utf8")
            with patch.object(sys, "argv", ["s", str(p), "--out", str(q)]):
                self.assertEqual(run("dc", ["job"], dc.solve), 0)
                before = q.read_bytes()
                self.assertEqual(run("dc", ["job"], dc.solve), 2)
                self.assertEqual(before, q.read_bytes())
                self.assertEqual(len(json.loads(before)["sha256"]["job"]), 64)
            with patch.object(sys, "argv", ["s", str(p), "--out", str(p)]):
                self.assertEqual(run("dc", ["job"], dc.solve), 2)
                self.assertEqual(json.loads(p.read_bytes()), power())
            p.write_text('{"a":1,"a":1}', encoding="utf8")
            with patch.object(sys, "argv", ["s", str(p), "--out", str(q)+"2"]):
                self.assertEqual(run("dc", ["job"], dc.solve), 2)


def blank():
    return dict(schema=bypass.GEOMETRY, unit="mm", copperLayers=[1, 2], holes=[], copper=[],
                sourceRevision="r", pcbUuid="b", board=[[0, 0], [20, 0], [20, 16], [0, 16]])


def pad(i, net, x, y, owner=None):
    return dict(id=i, kind="pad", net=net, shape="rect", layers=[1], x=x, y=y,
                width=.5, height=.5, ref=owner, componentId=owner)


def pair():
    b = blank()
    b["copper"] = [pad("a", "P", 2, 2), pad("b", "P", 18, 7),
                   pad("c", "M", 2, 4), pad("d", "M", 18, 10)]
    j = dict(schema="easyeda-pair-channel/v1", axis="x", layer=1, widthMm=.2, gapMm=.3,
             clearanceMm=.15, edgeMm=.5, paths=[["a", "b"], ["c", "d"]], maxSkewMm=.005,
             minCoupledStraightMm=3, exitLengthsMm=[.5], samples=8, reference=None, keepouts=[])
    return b, j


def decap():
    b = blank()
    b["placements"] = {"C":dict(ref="C", origin=[8, 5], layer=1, locked=False)}
    b["copper"] = [pad("p", "V", 8, 4, "C"), pad("g", "G", 8, 6, "C"), pad("ic", "V", 4, 4)]
    j = dict(schema="easyeda-bypass-refine/v1", sourceRevision="r", pcbUuid="b",
             ref="C", move="C", railNet="V", returnNet="G", stepMm=.2, radiusMm=.6,
             edgeMm=.2, clearanceMm=.15, bodyGapMm=.2, bodySizeMm=[1, 2], holeToPadMm=.1,
             keepouts=[], maxReturnMm=3.1, maxExtraBends=2)
    for name, net, y, via, pin in [("feed","V",4,"v1","p"),("return","G",6,"v2","g")]:
        a = dict(id=via, kind="circle", layers=[1, 2], diameter=.6, net=net, x=6, y=y+1)
        b["copper"].append(a)
        b["holes"].append(dict(a, id=via+":drill", plated=True, diameter=.3))
        j[name] = dict(pad=pin, anchor=via, replace=[name])
        b["copper"].append(dict(id=name, kind="track", net=net, layers=[1], width=.2,
                                points=[[8,y],[7,y+1],[6,y+1]]))
    # Avoid touching the feed line with the IC trace except at the C pad.
    j["pin"] = dict(pad="p", anchor="ic", replace=["t"])
    b["copper"].append(dict(id="t", kind="track", net="V", layers=[1], width=.2, points=[[8,4],[4,4]]))
    return b, j


@unittest.skipUnless(GEOM, "Shapely required")
class Geometry(unittest.TestCase):
    def test_pair_swap_endpoints_and_keepout(self):
        b, j = pair()
        baseline = copy.deepcopy((b,j))
        r = router.solve(b,j)
        self.assertEqual((b,j), baseline)
        self.assertEqual(r["status"], "CANDIDATE")
        self.assertAlmostEqual(r["candidate"]["minGapMm"], .3)
        self.assertAlmostEqual(r["candidate"]["skewMm"], 0)
        j["paths"] = [p[::-1] for p in j["paths"]]
        self.assertEqual(router.solve(b,j)["status"], "CANDIDATE")
        j["keepouts"] = [[[8,0],[9,0],[9,16],[8,16]]]
        self.assertIsNone(router.solve(b,j)["candidate"])

    def test_four_layer_reference_cut(self):
        b,j = pair()
        b.update(schema=bypass.FOUR, copperLayers=[1,15,16,2],
                 innerPlanes=[dict(layer=i, net=n, polygons=[dict(kind="polygon",points=b["board"])])
                              for i,n in [(15,"GND"),(16,"V")]])
        j["reference"] = dict(net="GND", marginMm=.05)
        self.assertTrue(router.solve(b,j)["referenceChecked"])
        b["innerPlanes"][0]["polygons"][0]["voids"] = [[[9,1],[10,1],[10,15],[9,15]]]
        self.assertIsNone(router.solve(b,j)["candidate"])

    def test_same_net_hole_refused_even_without_copper(self):
        b,j = pair()
        b["holes"] = [dict(net="P", kind="circle", diameter=.2, x=5, y=5)]
        with self.assertRaises(ValueError):
            router.solve(b,j)

    def test_crossing_branch_or_wrong_pad_refused(self):
        b,j = pair()
        b["copper"][-1]["y"]=5
        with self.assertRaises(ValueError):
            router.solve(b,j)
        b,j = pair()
        b["copper"].append(pad("extra","M",6,7))
        with self.assertRaises(ValueError):
            router.solve(b,j)

    def test_bypass_strict_gain_or_retain(self):
        b,j = decap()
        original = copy.deepcopy((b,j))
        r = bypass.solve(b,j)
        self.assertEqual((b,j),original)
        self.assertEqual(r["status"], "CANDIDATE")
        for field in ("pinMm","feedMm","returnMm","totalMm"):
            self.assertLessEqual(r["candidate"]["metrics"][field],r["baseline"][field])
        self.assertLess(r["candidate"]["metrics"]["totalMm"], r["baseline"]["totalMm"])
        j["radiusMm"] = 0
        self.assertEqual(bypass.solve(b,j)["status"],"RETAINED")

    def test_branch_lock_and_target_refused(self):
        b,j = decap()
        b["placements"]["C"]["locked"] = True
        with self.assertRaises(ValueError):
            bypass.solve(b,j)
        b,j = decap()
        b["copper"].append(pad("branch","V",6,4))
        with self.assertRaises(ValueError):
            bypass.solve(b,j)
        b,j = decap()
        j["pcbUuid"] = "wrong"
        with self.assertRaises(ValueError):
            bypass.solve(b,j)
