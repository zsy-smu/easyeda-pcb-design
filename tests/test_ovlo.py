"""Static engineering examples and faults, no hardware data."""
import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from check_ovlo import solve


class Thresholds(unittest.TestCase):
    def setUp(self):
        self.source = ROOT / "assets/examples/buck-ovlo.json"
        self.job = json.loads(self.source.read_text(encoding="utf-8"))

    def test_independent_reference(self):
        result = solve(self.job)
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["combinationsPerThreshold"], 64)
        self.assertAlmostEqual(result["nominal"]["tripV"], 9.571642, places=6)
        self.assertAlmostEqual(result["nominal"]["releaseV"], 8.565672, places=6)
        for name, expected in [("tripV", [9.353340, 9.901371]), ("releaseV", [8.278675, 8.813181]),
                               ("pinV", [0.513283, 1.253359]), ("shuntMA", [0.204790, 0.393335])]:
            for real, value in zip(result[name], expected):
                self.assertAlmostEqual(real, value, places=6)

    def test_rail_bias_can_trip_correctly_but_fail_to_recover(self):
        j = self.job
        j["upper"]["ohm"], j["lower"]["ohm"] = 100000, 11300
        j["bias"].update(net="AUX_EN", voltageV=[10, 12, 14], shunt=None)
        j["bias"]["resistor"]["ohm"] = 402000
        self.assertEqual(solve(j)["violations"], ["releaseAboveRecoveryV"])
        j["bias"]["voltageV"] = [14, 14, 14]
        self.assertAlmostEqual(solve(j)["nominal"]["releaseV"], 7.63, places=2)

    def test_leakage_both_signs_and_no_bias(self):
        j = self.job
        j.update(bias=None, leakageAbsUA=1)
        for part in ("upper", "lower"):
            j[part].update(ohm=10000, tolerancePct=0)
        self.assertEqual(solve(j)["tripV"], [2*1.183-0.01, 2*1.228+0.01])
        self.assertIn("pinBelowUpperLimitV", solve(j)["violations"])
        self.assertIn("tripAboveOperatingV", solve(j)["violations"])

    def test_limits_and_source_starvation(self):
        for cause, value, name in [("latestTripV", 9.8, "tripBelowCeilingV"),
                                   ("allowedPinV", [0.52, 1.5], "pinAboveLowerLimitV")]:
            self.assertIn(name, solve(dict(self.job, **{cause: value}))["violations"])
        shunt = self.job["bias"]["shunt"]
        for resistance, violation in [(100000, "shuntAboveMinMA"), (5000, "shuntBelowMaxMA")]:
            shunt["feedResistor"]["ohm"] = resistance
            self.assertIn(violation, solve(self.job)["violations"])

    def test_equality_has_no_margin_and_tolerance_stress(self):
        j = self.job
        for part in (j["upper"], j["lower"], j["bias"]["resistor"]):
            part["tolerancePct"] = 0.25
        self.assertAlmostEqual(solve(j)["releaseV"][0], 8.252754, places=6)
        j["latestTripV"] = solve(j)["tripV"][1]
        self.assertIn("tripBelowCeilingV", solve(j)["violations"])

    def test_refuse_unsupported_or_invalid(self):
        for patch in [dict(extra=1), dict(fallV=[1, 1.2, 1.21]), dict(operatingSenseV=[8, 2]),
                      dict(recoverAtV=True), dict(leakageAbsUA=float("nan")), dict(modelSenseV=[1, 9])]:
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                solve(dict(self.job, **patch))
        for field, value in [("ref", "R10"), ("tolerancePct", 100), ("ohm", 0)]:
            j = copy.deepcopy(self.job)
            j["lower"][field] = value
            with self.assertRaises(ValueError):
                solve(j)

    def test_cli_reports_hashes_and_never_overwrites(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / "report.json"
            cmd = [sys.executable, str(ROOT/"scripts/check_ovlo.py"), str(self.source), "--out", str(report)]
            self.assertEqual(subprocess.run(cmd, capture_output=True).returncode, 0)
            old = report.read_bytes()
            self.assertEqual(json.loads(old)["sha256"]["job"], hashlib.sha256(self.source.read_bytes()).hexdigest())
            self.assertEqual(subprocess.run(cmd, capture_output=True).returncode, 2)
            self.assertEqual(old, report.read_bytes())


if __name__ == "__main__":
    unittest.main()
