from io import BytesIO
import json
from pathlib import Path
import sys
import unittest
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from check_reference_projection import audit, geometry_dependency, InputError
from check_copper_connectivity import Unsupported
from run_copper_benchmarks import drill, gerber, track

try:
    geometry_dependency()
    HAS_GEOMETRY = True
except Unsupported:
    HAS_GEOMETRY = False


def zipped(files):
    buffer = BytesIO()
    with ZipFile(buffer, "w") as z:
        for name, value in files.items():
            z.writestr(name, value)
    return buffer.getvalue()


@unittest.skipUnless(HAS_GEOMETRY, "Shapely 2.x unavailable")
class ReferenceProjection(unittest.TestCase):
    def test_unlisted_drill_cannot_hide_reference_gap(self):
        project = zipped({"PCB/b.epcb":"\n".join(map(json.dumps,[
            ["DOCTYPE","PCB","1.8"], *[["LAYER_PHYS",layer] for layer in [1,15,16,2]]]))})
        s=dict(schema="easyeda-reference-projection-input/v1",pcbUuid="b",signals=["CLK"],
               preferredReferenceNet="GND", projectionMarginMm=0, drills=["PTH.DRL"],
               references={"1":dict(net="GND",layer=15,gerber="g1"),"2":dict(net="GND",layer=16,gerber="g2")})
        for name in ["NPTH.DRL","nested/extra.XLN","slot.exc","holes.txt"]:
            cam=zipped({"PTH.DRL":drill([(8,8)],True),name:drill([(3,5.08)],False)})
            with self.assertRaisesRegex(InputError,"Unlisted CAM drill"):
                audit(project,cam,s)

    def test_detects_void_and_power_reference_transition(self):
        outline = [0, 0, "L", 400, 0, 400, 400, 0, 400, 0, 0]
        rows = [["DOCTYPE", "PCB", "1.8"],
                *[["LAYER_PHYS", layer] for layer in (1, 15, 16, 2)],
                ["FILL", "g", 0, "GND", 15, .2, 0, [outline]],
                ["FILL", "p", 0, "3V3", 16, .2, 0, [outline]],
                ["LINE", "top", 0, "SPI", 1, 40, 200, 200, 200, 8],
                ["LINE", "bottom", 0, "SPI", 2, 200, 200, 350, 200, 8],
                ["VIA", "switch", 0, "SPI", "", 200, 200, 12, 24]]
        project = zipped({"PCB/board.epcb": "\n".join(map(json.dumps, rows))})
        region = track([(0, 0), (10.16, 0), (10.16, 10.16), (0, 10.16), (0, 0)])
        hole = track([(2, 4), (3, 4), (3, 6), (2, 6), (2, 4)])
        cam = zipped({"L2.G1": gerber("G36*" + region + hole + "G37*"),
                      "L3.G2": gerber("G36*" + region + "G37*"),
                      "PTH.DRL": drill([(5.08, 5.08)], True)})
        settings = dict(schema="easyeda-reference-projection-input/v1", pcbUuid="board",
                        preferredReferenceNet="GND", signals=["SPI"], projectionMarginMm=.1,
                        drills=["PTH.DRL"], references={"1": dict(layer=15, net="GND", gerber="L2.G1"),
                                                        "2": dict(layer=16, net="3V3", gerber="L3.G2")})
        result = audit(project, cam, settings)
        self.assertEqual(result["status"], "REVIEW")
        self.assertGreaterEqual(result["segments"][0]["gapAlongCenterMm"], 1)
        self.assertEqual(result["segments"][1]["referenceNet"], "3V3")
        self.assertTrue(result["signalVias"][0]["differentReferences"])
        summary=result["netSummary"]["SPI"]
        self.assertEqual(summary["referenceChangeViaIds"],["switch"])
        self.assertAlmostEqual(summary["nonPreferredMm"],150*.0254)
        self.assertTrue(result["segments"][0]["gapPathsMm"])
        self.assertGreaterEqual(summary["gapAlongCenterMm"], summary["gapOutsideMatchedDrillsMm"])
        # The synthetic drill may differ from the saved via. Force an exact match.
        from check_manufacturing import parse_excellon
        dia=parse_excellon(drill([(5.08,5.08)],True))["features"][0]["diameterMm"]
        rows[-1][7]=dia/.0254
        matched=audit(zipped({"PCB/board.epcb": "\n".join(map(json.dumps,rows))}),cam,settings)
        clean=matched["netSummary"]["SPI"]
        self.assertAlmostEqual(clean["gapAlongCenterMm"]-clean["gapOutsideMatchedDrillsMm"],dia,places=5)
        self.assertAlmostEqual(clean["gapOutsideMatchedDrillsMm"],1,places=5)
        with self.assertRaises(InputError):
            audit(project,cam,dict(settings,signals=["SPI","SPI"]))
        with self.assertRaises(InputError):
            audit(project,cam,dict(settings,drills=["PTH.DRL","PTH.DRL"]))
        with self.assertRaises(InputError):
            audit(project,cam,dict(settings,references={"1":settings["references"]["1"],
                                                     "2":dict(layer=16,net="3V3",gerber="L2.G1")}))
        settings["references"]["2"]["layer"] = 15
        with self.assertRaisesRegex(InputError, "not adjacent"):
            audit(project, cam, settings)
