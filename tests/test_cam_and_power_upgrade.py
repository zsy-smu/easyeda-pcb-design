from io import BytesIO
from pathlib import Path
import sys
import unittest
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from audit_power_path import audit as power, INPUT as POWER
from check_copper_connectivity import Unsupported, geometry_dependency
from compare_cam_revisions import audit as cam, INPUT as CAM
from run_copper_benchmarks import gerber, track

try:
    geometry_dependency()
    HAS_GEOMETRY = True
except Unsupported:
    HAS_GEOMETRY = False


def package(net):
    result = BytesIO()
    with ZipFile(result, "w") as archive:
        archive.writestr("top.gbr", gerber("D10*" + track(net)))
        archive.writestr("drill.drl", b"identical drill payload")
    return result.getvalue()


@unittest.skipUnless(HAS_GEOMETRY, "Shapely 2.x unavailable")
class CamDelta(unittest.TestCase):
    def test_detects_copper_outside_authorized_box(self):
        a = package([(1, 1), (3, 1)])
        b = package([(1, 1), (4, 1)])
        member = dict(id="top", before="top.gbr", after="top.gbr", mode="linearGerber", maxOutsideAreaMm2=0,
                      allowedRegions=[[[2.5, .5], [4.5, .5], [4.5, 1.5], [2.5, 1.5]]])
        drill = dict(id="drill", before="drill.drl", after="drill.drl", mode="bytes")
        contract = dict(schema=CAM, frame="gerber", unit="mm", members=[member, drill])
        checked = cam(a, b, contract)
        self.assertTrue(checked["passed"])
        self.assertGreater(checked["members"][0]["addedAreaMm2"], 0)
        member["allowedRegions"] = []
        self.assertFalse(cam(a, b, contract)["passed"])


class PowerPath(unittest.TestCase):
    def test_neck_resistance_vias_and_weakest_part(self):
        items = [
            dict(id="copper-neck", kind="trace", ratingA=10, ratingBasis="test",
                 lengthMm=10, minimumWidthMm=2, minCopperUm=35),
            dict(id="bank", kind="viaBank", ratingA=8, ratingBasis="test", barrelLengthMm=1.6,
                 finishedHoleMm=.3, minPlatingUm=20, viaCount=3, effectiveViaCount=2),
            dict(id="F1", kind="part", ratingA=4, ratingBasis="test", resistanceMilliOhm=3),
        ]
        path = dict(id="VBAT", currentA=5, stages=items, copperTempC=20, maxDropMv=50)
        contract = dict(schema=POWER, sourceRevision="test", paths=[path])
        row = power(contract)["paths"][0]
        self.assertEqual(row["status"], "FAIL")
        self.assertEqual(row["weakestKnownRatedStage"], "F1")
        self.assertAlmostEqual(row["stages"][0]["resistanceMilliOhm"], 2.462857, places=5)
        self.assertGreater(row["totalDropMv"], 15)
        path["currentA"] = 3
        self.assertEqual(power(contract)["status"], "PASS")
        del items[2]["resistanceMilliOhm"]
        self.assertEqual(power(contract)["status"], "INCOMPLETE")
        self.assertIsNone(power(contract)["paths"][0]["totalDropMv"])
