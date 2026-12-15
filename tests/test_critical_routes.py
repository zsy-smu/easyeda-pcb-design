"""Synthetic CLI receipts for route and static copper checks. Never contacts an editor."""
import contextlib
import hashlib
from io import StringIO
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import check_critical_routes as cr
import inspect_pcb_snapshot as snap

try:
    import shapely
except ImportError:
    shapely = None

DEMO = ROOT / "assets" / "examples"


def row(kind, ident, **obj):
    return json.dumps(dict(type=kind, id=ident)) + "||" + json.dumps(obj)


def source(*extra, omit=()):
    obj = json.loads((DEMO / "critical-source.json").read_bytes())
    records = obj["data"]["source"].rstrip("|").split("|\n")
    kept = [r for r in records if json.loads(r.split("||")[0])["id"] not in omit]
    text = "|\n".join(kept + list(extra)) + "|"
    digest = hashlib.sha256(text.partition("\n")[2].encode()).hexdigest()
    obj["data"].update(source=text, recordsSha256=digest)
    return json.dumps(obj).encode()


def track(ident, layer, x, y, u, v, net="RST"):
    return row("LINE", ident, netName=net, layerId=layer, width=.2,
               startX=x, startY=y, endX=u, endY=v)


def via(k, x, y, net="RST"):
    return row("VIA", k, netName=net, centerX=x, centerY=y, viaType="NORMAL",
               viaDiameter=.6, holeDiameter=.3)


class FixedCopperTests(unittest.TestCase):
    fill = row("FILL", "p", layerId=15, netName="GND")

    def test_new_hole_with_static_plane_requests_review(self):
        result = snap.inspect(source(self.fill, via("v", 3, 3)), "mm", source(self.fill))
        summary = snap.brief(result)
        self.assertEqual(summary["status"], "REVIEW")
        self.assertEqual(summary["fixedFillReview"]["triggers"], [["VIA", "v"]])
        self.assertFalse(summary["fixedFillReview"]["fillRecordsChanged"])

    def test_updated_plane_and_moved_footprint_still_need_review(self):
        updated = row("FILL", "p", layerId=15, netName="GND", width=.1)
        moved = row("COMPONENT", "U1", layerId=1, x=3, y=2, angle=0)
        r = snap.inspect(source(updated, moved, omit=("U1",)), "mm", source(self.fill))
        self.assertTrue(r["fixedFillReview"]["fillRecordsChanged"])
        self.assertEqual(r["fixedFillReview"]["layerIds"], [15])

    def test_silk_and_text_edits_do_not_trigger(self):
        silk = row("FILL", "silk", layerId=3, netName="")
        for old, new in [(source(silk), source(silk, via("v", 3, 3))),
                         (source(self.fill), source(self.fill, row("STRING", "s", value="new")))]:
            self.assertNotIn("fixedFillReview", snap.inspect(new, "mm", old))

    def test_bad_via_has_priority(self):
        result = snap.inspect(source(self.fill, via("v", 3, 3)), "mm", source(self.fill), .4)
        self.assertEqual(snap.brief(result)["status"], "BELOW_MINIMUM")


@unittest.skipUnless(shapely, "Shapely 2.x required")
class CriticalRoutesTests(unittest.TestCase):
    def setUp(self):
        self.rules = json.loads((DEMO / "critical-rules.json").read_bytes())

    def test_runnable_example_and_rotated_pad(self):
        r = cr.audit(source(), self.rules)
        self.assertEqual(r["status"], "PASS")
        self.assertEqual(r["checks"]["reset-cap"]["lengthMm"], 3)
        self.assertAlmostEqual(r["checks"]["clock-analog"]["gapMm"], .8)

    def test_spur_is_not_counted_and_pad_can_be_inside_a_line(self):
        r = cr.audit(source(track("stub", 1, 3, 2, 3, -2),
                            track("line", 1, 1, 2, 6, 2), omit=("reset",)), self.rules)
        self.assertEqual(r["checks"]["reset-cap"]["lengthMm"], 3)

    def test_meander_fails_even_when_parts_are_near(self):
        raw = source(track("p", 1, 2, 2, 2, 0), track("q", 1, 2, 0, 5, 0),
                     track("r", 1, 5, 0, 5, 2), omit=("reset",))
        r = cr.audit(raw, self.rules)
        self.assertEqual(r["failed"], ["reset-cap"])
        self.assertEqual(r["checks"]["reset-cap"]["lengthMm"], 7)

    def test_crossover_needs_matching_vias(self):
        lines = [track("a", 1, 2, 2, 3, 2), track("b", 2, 3, 2, 4, 2),
                 track("c", 1, 4, 2, 5, 2), via("a1", 3, 2)]
        for other in [[], [via("a2", 4, 2, "GND")]]:
            raw = source(*lines, *other, omit=("reset",))
            self.assertIsNone(cr.audit(raw, self.rules)["checks"]["reset-cap"]["lengthMm"])
        raw = source(*lines, via("a2", 4, 2), omit=("reset",))
        r = cr.audit(raw, self.rules)
        self.assertEqual(r["checks"]["reset-cap"]["layerChanges"], 2)
        self.assertEqual(r["failed"], ["reset-cap"])
        self.rules["rules"][0]["maxChanges"] = 2
        self.assertEqual(cr.audit(raw, self.rules)["status"], "PASS")

    def test_pin_on_wrong_net_blocks_geometrically_matching_path(self):
        key = json.dumps(["PAD_NET", "C1", "1", "pad1"])
        r = cr.audit(source(row("PAD_NET", key, padNet="OTHER"), omit=(key,)), self.rules)
        self.assertEqual(r["failed"], ["reset-cap", "reset-pins"])

    def test_unintended_branch_on_exclusive_net(self):
        other = row("PAD_NET", json.dumps(["PAD_NET", "U1", "9", "p9"]), padNet="RST")
        r = cr.audit(source(other), self.rules)
        self.assertEqual(r["checks"]["reset-pins"]["extra"], ["U1.9"])
        self.rules["rules"][-1]["exclusive"] = False
        self.assertEqual(cr.audit(source(other), self.rules)["status"], "PASS")

    def test_net_layer_rule_covers_extra_branch_and_via(self):
        for change in [via("x", 4, 4, "CLK"), track("q", 2, 4, 4, 4, 6, "CLK")]:
            self.assertEqual(cr.audit(source(change), self.rules)["failed"], ["clock-layer"])

    def test_missing_comparable_lines_never_pass(self):
        r = cr.audit(source(omit=("clock",)), self.rules)
        self.assertEqual(r["failed"], ["clock-layer", "clock-analog"])

    def test_spacing_uses_width_and_distinct_layers(self):
        raw = source(track("far", 2, 2, 4, 5, 4, "ADC"), track("close", 1, 2, 4.8, 4, 4.8, "ADC"))
        r = cr.audit(raw, self.rules)
        self.assertEqual(r["failed"], ["clock-analog"])
        self.assertAlmostEqual(r["checks"]["clock-analog"]["gapMm"], .6)
        self.assertEqual(r["checks"]["clock-analog"]["lineIds"], ["clock", "close"])

    def test_reject_wrong_identity_hash_footprint_and_bad_limits(self):
        raw = source()
        for cfg in [dict(self.rules, project="other"), dict(self.rules, rules=[]),
                    dict(self.rules, rules=self.rules["rules"] * 2)]:
            with self.assertRaises(ValueError):
                cr.audit(raw, cfg)
        with self.assertRaises(ValueError):
            cr.audit(raw.replace(b"demo-pcb", b"other-pcb"), self.rules)
        with self.assertRaises(ValueError):
            cr.audit(raw.replace(b"CLK", b"ABC"), self.rules)
        for change in [{"basis": " "}, {"maxMm": float("nan")}, {"maxChanges": True},
                       {"maxMM": 3}, {"start": dict(self.rules["rules"][0]["start"], footprint="new")}]:
            bad = dict(self.rules["rules"][0], **change)
            with self.assertRaises(ValueError):
                cr.audit(raw, dict(self.rules, rules=[bad]))

    def test_unsupported_copper_and_duplicate_physical_pads(self):
        for obj in [row("ARC", "arc", layerId=1, netName="RST"),
                    row("PAD_NET", json.dumps(["PAD_NET", "U1", "7", "p2"]), padNet="RST")]:
            with self.assertRaises(ValueError):
                cr.audit(source(obj), self.rules)

    def test_cli_refuses_overwriting_and_returns_fail_code(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(StringIO()), \
                contextlib.redirect_stderr(StringIO()):
            out = Path(tmp) / "report.json"
            raw = Path(tmp) / "input.json"
            raw.write_bytes(source(omit=("reset",)))
            args = [str(raw), str(DEMO / "critical-rules.json"), "--out", str(out)]
            self.assertEqual(cr.main(args), 1)
            self.assertEqual(json.loads(out.read_bytes())["status"], "FAIL")
            self.assertEqual(cr.main(args), 2)
            self.assertEqual(cr.main(args[:-1] + [str(raw)]), 2)
            self.assertEqual(raw.read_bytes(), source(omit=("reset",)))


if __name__ == "__main__":
    unittest.main()
