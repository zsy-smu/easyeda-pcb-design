"""Two-layer routing strategies and fixed-contact diagnostics."""
import copy
import unittest

from test_board_lab import HAS_GEOMETRY, br, example, four, pad
from test_adaptive import bonded
from adaptive_search import contact_review


def barrier():
    b, r = example()
    r.update(adaptive=True, twoLayerStrategy="pin-pair", maxViasPerConnection=2,
             viaProbeCost=0.7, maxPasses=1)
    r["rules"].update(allowVias=True, maxExpanded=100)
    b["copper"].append(dict(pad("wall", 6, 5, "GND"), width=1, height=10, shape="rect"))
    return b, r


@unittest.skipUnless(HAS_GEOMETRY, "shapely unavailable")
class PinEscape(unittest.TestCase):
    def test_smd_precedes_flexible_barrel(self):
        b, r = example()
        r.update(adaptive=True, twoLayerStrategy="pin-first")
        b["copper"][0].update(layers=[1, 2], width=1.5, height=1.5)
        b["holes"].append(dict(id="a:drill", x=2, y=5, diameter=0.6,
                               kind="circle", plated=True, net="A"))
        t = br.solve(b, r)
        self.assertTrue(t["attempts"][0]["reverse"])
        c = t["connections"][0]
        self.assertEqual((c["fromPadId"], c["toPadId"]), ("a", "z"))
        self.assertEqual(br.replay(b, r, [c]), t["metrics"])
        self.assertEqual(t["metrics"]["vias"], 0)

    def test_retry_no_free_expansions(self):
        b, r = barrier()
        old = copy.deepcopy((b, r))
        t = br.solve(b, r)
        self.assertEqual([a["method"] for a in t["attempts"]], ["nominal", "two-layer-probe"])
        self.assertEqual(t["connections"][0]["method"], "paired-grid")
        self.assertEqual(br.replay(b, r, t["connections"]), t["metrics"])
        self.assertEqual(t["metrics"]["vias"], 2)
        self.assertEqual(t["expansions"], sum(a["expanded"] for a in t["attempts"]))
        self.assertLessEqual(t["expansions"], 2 * r["rules"]["maxExpanded"])
        self.assertEqual((b, r), old)
        self.assertEqual(t, br.solve(b, r))
        for options in [dict(maxExpandedTotal=110), dict(maxAttempts=1)]:
            capped = dict(r, **options)
            x = br.solve(b, capped)
            self.assertEqual(x["status"], "INCOMPLETE")
            self.assertFalse(x["connections"])
            self.assertLessEqual(x["expansions"], capped["maxExpandedTotal"])
            self.assertLessEqual(len(x["attempts"]), capped["maxAttempts"])

    def test_no_permission_inferred(self):
        for change in (dict(adaptive=False), dict(maxViasPerConnection=1),
                       dict(twoLayerStrategy="silent"), dict(twoLayerStrategy=None)):
            b, r = barrier()
            with self.assertRaises(ValueError):
                br.solve(b, dict(r, **change))
        del r["viaProbeCost"]
        with self.assertRaises(ValueError):
            br.solve(b, r)
        b, r = four()
        with self.assertRaises(ValueError):
            br.solve(b, dict(r, adaptive=True, twoLayerStrategy="pin-first"))

    def test_nominal_is_unchanged(self):
        b, r = barrier()
        del r["twoLayerStrategy"]
        result = br.solve(b, r)
        self.assertFalse(any(a.get("method") == "two-layer-probe" for a in result["attempts"]))
        self.assertNotIn("twoLayerStrategy", result)

    def test_hint_does_not_contract_or_edit(self):
        b, r = bonded()
        del r["fixedPadContacts"]
        r.update(maxExpandedTotal=1, maxAttempts=1)
        old = copy.deepcopy((b, r))
        plan = br.solve(b, r)
        self.assertEqual(plan["requestedEdges"], 3)
        self.assertEqual(plan["possiblePadContacts"][0]["padIds"], ["p", "q"])
        self.assertNotIn("fixedPadContacts", plan)
        self.assertEqual((b, r), old)
        self.assertFalse(plan["connections"])
        self.assertFalse(contact_review(b, r, []))

    def test_contact_hints_require_actual_copper(self):
        for kind in ("drill", "plating", "offset", "declared", "component", "small",
                     "tolerance", "other", "keepout"):
            b, r = bonded()
            if kind != "declared":
                del r["fixedPadContacts"]
            p, h = b["copper"][-1], b["holes"][-1]
            if kind == "drill":
                b["holes"].pop()
            elif kind == "plating":
                h["plated"] = False
            elif kind == "offset":
                h["x"] += 0.05
            elif kind == "component":
                p["componentId"] = "J2"
            elif kind == "small":
                p["height"] = 1.01
            elif kind == "tolerance":
                p["geometryTolerance"] = 0.02
            elif kind == "other":
                p["net"] = "NC"
            elif kind == "keepout":
                r["rules"]["keepouts"].append(dict(kind="circle", x=0.63, y=2, diameter=2))
            self.assertFalse(contact_review(b, r, ["A"]), kind)
