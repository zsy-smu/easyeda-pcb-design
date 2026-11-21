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
        settings["references"]["2"]["layer"] = 15
        with self.assertRaisesRegex(InputError, "not adjacent"):
            audit(project, cam, settings)
