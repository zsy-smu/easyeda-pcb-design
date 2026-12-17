"""The offline drawing is derived from a physical replay, never a status alone."""
import copy
import json
from pathlib import Path
import re
import contextlib
import io
import math
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from test_board_lab import HAS_GEOMETRY, br, example, pad
from test_route_recovery import channel, retry, solve
import render_board_routes as viewer


@unittest.skipUnless(HAS_GEOMETRY, "shapely unavailable")
class ReviewView(unittest.TestCase):
    def test_renders_only_escaped_ids_and_authoritative_lengths(self):
        board, req = example()
        board["pcbUuid"] = req["pcbUuid"] = '<script>alert("X")</script>'
        board["copper"][0]["ref"] = "</title><img src=x>"
        doc = br.solve(board, req)
        page = viewer.render(board, req, doc)
        self.assertEqual(page.count("<script>"), 1)
        self.assertNotIn("<img", page)
        self.assertIn("8.00", page)
        svg = ET.fromstring(re.search(r"<svg .*?</svg>", page, re.S).group())
        self.assertIn("track1", [x.get("id") for x in svg.iter()])
        self.assertEqual(page.count('data-key="n0"'), 2)
        self.assertIn("板边间距 1.90000 mm", page)
        self.assertNotIn("额外预留", page)
        self.assertNotIn('data-toggle="plane', page)

    def test_named_net_pair_and_separate_reserve(self):
        b, r = example()
        b["copper"] += [pad("b", 2, 7, "B"), pad("y", 10, 7, "B")]
        r["widths"]["B"] = 0.2
        r["rules"]["clearanceByNet"]["B"] = 0.18
        r["reserveMarginMm"] = 0.03
        doc = br.solve(b, r)
        # Make the two trace interiors the closest pair, away from terminal copper.
        route = next(t for t in doc["connections"] if t["net"] == "B")
        pts = [[2, 7], [3, 6], [9, 6], [10, 7]]
        route["tracks"][0]["points"] = pts if route["fromPadId"] == "b" else pts[::-1]
        doc["metrics"] = br.replay(b, r, doc["connections"])
        page = viewer.render(b, r, doc)
        self.assertIn("B → A (candidate:T0-0:track:0)", page)
        self.assertIn('id="focusGap" data-key="n1" data-peer="n0"', page)
        self.assertIn("原规则余量 0.62000 mm", page)
        self.assertIn("额外预留 0.03000 mm 后，剩余 0.59000 mm", page)

    def test_edges_of_hole_and_keepout_and_no_spoofed_marker(self):
        for kind, expected in (("Hole", 0.45), ("Keepout", 0.40)):
            with self.subTest(kind=kind):
                b, r = example()
                obj = dict(kind="circle", id="x<&>", x=4, y=6)
                if kind == "Hole":
                    b["holes"] = [dict(obj, diameter=0.9, net=None, plated=False)]
                else:
                    r["rules"]["keepouts"] = [dict(obj, diameter=1, clearance=0.12)]
                doc = br.solve(b, r)
                limit = doc["metrics"]["tightest"]
                self.assertEqual(limit["kind"], kind)
                args = (b, doc["connections"], r["rules"])
                _, _, segment = viewer.closest_edges(*args, limit)
                self.assertAlmostEqual(math.dist(*segment), expected)
                self.assertIsNone(viewer.closest_edges(*args, dict(limit, gapMm=0.88)))
                page = viewer.render(b, r, doc)
                self.assertIn("x&lt;&amp;&gt;", page)
                self.assertIn('id="witness"', page)
                self.assertEqual('data-toggle="keepouts"' in page, kind == "Keepout")

    def test_drill_radii_and_ambiguous_id(self):
        b, r = example()
        b["copper"] = [dict(pad("p", 6, 5, "GND"), geometryTolerance=0.01)]
        via = dict(x=5, y=5, diameter=0.8, hole=0.3)
        row = dict(id="a", net="A", tracks=[], vias=[via])
        limit = dict(net="A", layers=[1, 2], primitive=0, against="p",
                     kind="Via drill to SMD", gapMm=0.54)
        _, _, seg = viewer.closest_edges(b, [row], r["rules"], limit)
        self.assertAlmostEqual(math.dist(*seg), 0.54)
        second = dict(row, id="b", net="B", vias=[dict(via, x=6)])
        pair = dict(limit, kind="Drill pair", against="B:primitive:0", gapMm=0.70)
        _, _, seg = viewer.closest_edges(b, [row, second], r["rules"], pair)
        self.assertAlmostEqual(math.dist(*seg), 0.70)
        self.assertIsNone(viewer.closest_edges(b, [row, second, dict(second, id="c")],
                                               r["rules"], pair))

    def test_recovery_replay_and_spoofed_report(self):
        board, req = channel()
        req = retry(req, dict(gridPhase=[0, 0.5]))
        doc = solve(board, req)
        self.assertIn("5.125000", viewer.render(board, req, doc))
        page = viewer.render(board, req, doc, title="A&B")
        self.assertIn("A&amp;B", page)
        self.assertIn('id="focusGap"', page)
        self.assertIn('id="witness"', page)
        for field in ("winner", "width", "metric", "version", "partial"):
            x = copy.deepcopy(doc)
            if field == "winner":
                x["selected"] = 0
                x["trials"][0]["options"] = dict(gridPhase=[0.5, 0.5])
            if field == "width":
                x["plan"]["connections"][0]["tracks"][0]["width"] = 0.1
            if field == "metric":
                x["plan"]["metrics"]["lengthMm"] = 0
            if field == "version":
                x["sourceRevision"] = "other"
            if field == "partial":
                x["status"] = "INCOMPLETE"
            with self.assertRaises(ValueError):
                viewer.render(board, req, x)

    def test_cli_cannot_overwrite_or_accept_stale_inputs(self):
        b, r = example()
        d = br.solve(b, r)
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stderr(io.StringIO()):
            root = Path(tmp)
            files = []
            for i, doc in enumerate((b, r, d)):
                p = root / f"input{i}.json"
                p.write_text(json.dumps(doc), encoding="utf8")
                files.append(str(p))
            report = root / "review.html"
            with patch("sys.argv", ["view", *files, "--out", str(report)]):
                self.assertEqual(viewer.main(), 0)
                report.write_text("preserve", encoding="utf8")
                self.assertEqual(viewer.main(), 2)
                self.assertEqual(report.read_text("utf8"), "preserve")
                report.unlink()
                d["inputHashes"] = ["not-original"] * 2
                Path(files[2]).write_text(json.dumps(d), encoding="utf8")
                self.assertEqual(viewer.main(), 2)
                self.assertFalse(report.exists())
