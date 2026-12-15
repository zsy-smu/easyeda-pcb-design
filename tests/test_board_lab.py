"""Small deterministic boards, no proprietary geometry or network access."""

import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import plan_board_routes as br
import anneal_board_placement as place
import review_power_geometry as power
from benchmark_sensor_boards import parse
from check_reference_projection import transitions
from check_copper_connectivity import Unsupported
from export_epro_geometry import footprint_pads

try:
    br.geometry_dependency()
    HAS_GEOMETRY = True
except Unsupported:
    HAS_GEOMETRY = False


def pad(key, x, y, n="A", f=1):
    return dict(
        id=key,
        componentId=key,
        kind="pad",
        layers=[f],
        x=x,
        y=y,
        width=0.6,
        height=0.6,
        shape="circle",
        rotation=0,
        net=n,
    )


def example():
    board = dict(
        schema=br.GEOMETRY,
        pcbUuid="board",
        sourceRevision="demo",
        unit="mm",
        board=[[0, 0], [12, 0], [12, 10], [0, 10]],
        copperLayers=[1, 2],
        holes=[],
        copper=[pad("a", 2, 5), pad("z", 10, 5)],
    )
    job = dict(
        schema=br.REQUEST,
        pcbUuid="board",
        sourceRevision="demo",
        widths={"A": 0.2},
        protectedNets=["GND"],
        maxPasses=2,
        maxAttempts=32,
        maxExpandedTotal=8000,
        maxViasPerConnection=0,
        rules=dict(
            allowVias=False,
            grid=0.25,
            edgeClearance=0.3,
            viaDiameter=0.65,
            viaHole=0.3,
            viaCost=3,
            viaDrillToSmdClearance=0.2,
            viaHoleToHoleClearance=0.25,
            npthClearance=0.3,
            keepouts=[],
            clearanceByNet=dict(A=0.18, GND=0.18, NC=0.18),
            maxExpanded=3000,
        ),
    )
    return board, job


def four():
    b, r = example()
    b.update(
        schema=br.FOUR,
        copperLayers=[1, 15, 16, 2],
        innerPlanes=[
            dict(layer=f, net=n, polygons=[dict(kind="polygon", points=b["board"], voids=[])])
            for f, n in [(15, "GND"), (16, "VCC")]
        ],
    )
    r["reference"] = dict(net="GND", marginMm=0.15)
    return b, r


def placement():
    b, r = example()
    req = dict(
        schema=place.INPUT,
        routing=r,
        components={
            "a": dict(origin=[2, 5], body=[1.6, 4.6, 2.4, 5.4], locked=False, layers=[1]),
            "z": dict(origin=[10, 5], body=[9.6, 4.6, 10.4, 5.4], locked=True, layers=[1]),
        },
        movable={"a": dict(bounds=[1, 3, 8, 7], pitch=1, angles=[0, 90])},
        deferredNets=[],
        seed=123,
        iterations=100,
        shortlist=4,
        cellMm=1,
        congestionWeight=0.1,
        bodyGapMm=0.2,
        keepouts=[],
        limits=[dict(a="a", b="z", maxMm=8)],
    )
    return b, req


def pc():
    b, r = example()
    b["copper"] += [pad("u", 10, 7, "GND"), pad("c", 2, 7, "GND")]
    for y, n in [(5, "A"), (7, "GND")]:
        b["copper"].append(
            dict(id=n, kind="track", net=n, layers=[1], width=0.25, points=[[2, y], [10, y]])
        )
    return b, dict(
        schema=power.INPUT,
        pcbUuid="board",
        sourceRevision="demo",
        loops=[
            {
                "id": "input",
                "supply": ["a", "z"],
                "return": ["u", "c"],
                "maxSpanMm": 9,
                "maxHullMm2": 17,
                "maxLayerChanges": 0,
                "minTrackMm": 0.2,
            }
        ],
        separations=[dict(aggressor="A", sensitive="GND", minMm=1, includeOpposite=True)],
    )


@unittest.skipUnless(HAS_GEOMETRY, "Requires Shapely")
class BoardLab(unittest.TestCase):
    def test_branch_tree_and_replay(self):
        b, r = example()
        b["copper"] += [pad("m", 5, 3), pad("t", 8, 6), pad("e", 2, 9, "B"), pad("f", 9, 9, "B")]
        r["widths"]["B"] = 0.2
        r["rules"]["clearanceByNet"]["B"] = 0.18
        saved = copy.deepcopy((b, r))
        res = br.solve(b, r)
        self.assertEqual((b, r), saved)
        self.assertEqual(res["metrics"]["physicallyLinkedPads"], dict(A=4, B=2))
        self.assertEqual(len(res["connections"]), 4)
        self.assertEqual(br.replay(b, r, res["connections"][::-1]), res["metrics"])
        with self.assertRaises(ValueError):
            br.replay(b, r, res["connections"][:-1])
        res["connections"][0]["toPadId"] = "f"
        with self.assertRaises(ValueError):
            br.replay(b, r, res["connections"])

    def test_incomplete_no_partial_routes(self):
        b, r = example()
        b["copper"].append(pad("m", 5, 5))
        res = br.solve(b, dict(r, maxAttempts=1))
        self.assertEqual(res["status"], "INCOMPLETE")
        self.assertEqual(res["connections"], [])
        self.assertEqual(res["unresolved"], ["A"])

    def test_fixed_and_undeclared_nets(self):
        b, r = example()
        for req in [dict(r, sourceRevision="y"), dict(r, protectedNets=["A"]), dict(r, force=True)]:
            with self.assertRaises(ValueError):
                br.solve(b, req)
        b["copper"].append(pad("unknown", 4, 7, "B"))
        with self.assertRaises(ValueError):
            br.solve(b, r)
        with self.assertRaises(ValueError):
            br.solve(pc()[0], r)

    def test_through_pad_needs_barrel(self):
        b, r = example()
        b["copper"][0]["layers"] = [1, 2]
        with self.assertRaises(ValueError):
            br.solve(b, r)

    def test_alternative_reconnects_cut(self):
        b, r = example()
        b["copper"] += [pad("s", 3, 6), pad("m", 7, 4)]
        group = br.inventory(b, r)[1]["A"]
        items = {p["id"]: p for p in b["copper"]}
        alt = br.alternatives(group, group[0], items)
        self.assertTrue(alt)
        self.assertTrue(all(j["id"] == group[0]["id"] and j != group[0] for j in alt))

    def test_reference_hole_forces_detour_and_replay(self):
        b, r = four()
        direct = br.solve(b, r)
        b["innerPlanes"][0]["polygons"][0]["voids"] = [[[5, 4], [7, 4], [7, 6], [5, 6]]]
        with self.assertRaises(ValueError):
            br.replay(b, r, direct["connections"])
        result = br.solve(b, r)
        self.assertEqual(result["status"], "CANDIDATE")
        self.assertGreater(result["metrics"]["lengthMm"], 8)
        self.assertEqual(result["metrics"]["vias"], 0)

    def test_plane_gap_not_just_centerline(self):
        b, r = four()
        b["innerPlanes"][0]["polygons"][0]["voids"] = [[[5, 5.18], [7, 5.18], [7, 7], [5, 7]]]
        self.assertGreater(br.solve(b, r)["metrics"]["lengthMm"], 8)

    def test_wrong_reference_and_stack(self):
        b, r = four()
        b["copper"][1]["layers"] = [2]
        self.assertFalse(br.solve(b, r)["connections"])
        r["rules"]["allowVias"] = True
        with self.assertRaises(ValueError):
            br.solve(b, dict(r, maxViasPerConnection=1))
        b["copperLayers"] = [1, 16, 15, 2]
        with self.assertRaises(ValueError):
            br.solve(b, r)

    def test_reference_stitch_requires_drill_and_both_annuli(self):
        from shapely.geometry import box

        refs = {1: (15, "GND", box(-1, -1, 1, 1)), 2: (16, "GND", box(-1, -1, 1, 1))}
        raw = [["VIA", "g", 0, "GND", 0, 0, 0, 10, 20, 0, 0, 0, 0]]
        vias = [dict(id="s", net="A", xyMm=[0.8, 0], observedSignalCopperLayers=[1, 2])]
        holes = [dict(a=[0, 0], b=None, diameterMm=0.254)]

        def result(h=holes, d=1):
            return transitions(raw, refs, h, vias, d)["signals"][0]["reason"]

        self.assertEqual(result(), "nearby_geometry_only")
        self.assertEqual(result(d=0.5), "outside_declared_distance")
        self.assertEqual(result([]), "no_matched_return_via")
        self.assertEqual(result(holes * 2), "no_matched_return_via")
        refs[2] = (16, "GND", box(1, 1, 2, 2))
        self.assertEqual(result(), "no_matched_return_via")
        refs[2] = (16, "VCC", box(-1, -1, 1, 1))
        self.assertEqual(result(), "different_reference_nets")

    def test_all_layer_obstacle_opt_in(self):
        rows = [["PAD", "p"], ["FILL", "block", 0, "", 12, 0.1, 0, [["CIRCLE", 1, 2, 12]], 1]]
        with self.assertRaises(ValueError):
            footprint_pads(rows, "instance")
        blockers = []
        footprint_pads(rows, "instance", blockers)
        self.assertGreater(blockers[0][-1], 24 * 0.0254)
        rows[1][3] = "GND"
        with self.assertRaises(ValueError):
            footprint_pads(rows, "instance", [])

    def test_anneal_reproducible_routed_choice(self):
        b, r = placement()
        original = copy.deepcopy((b, r))
        t = place.solve(b, r)
        self.assertEqual(t, place.solve(b, r))
        self.assertEqual((b, r), original)
        self.assertEqual(t["status"], "CANDIDATE")
        self.assertLess(t["plan"]["metrics"]["lengthMm"], 8)
        self.assertEqual({p["id"] for p in t["movedPads"]}, {"a"})

    def test_anneal_lock_and_service_area(self):
        b, r = placement()
        for locked in (True, None):
            with self.assertRaises(ValueError):
                place.solve(
                    dict(
                        b,
                        placements={
                            "a": dict(origin=[2, 5], locked=locked, layer=1),
                            "z": dict(origin=[10, 5], locked=True, layer=1),
                        },
                    ),
                    r,
                )
        with self.assertRaises(ValueError):
            place.solve(b, dict(r, keepouts=[[0, 0, 12, 10]]))
        with self.assertRaises(ValueError):
            place.solve(b, dict(r, limits=[dict(a="a", b="z", maxMm=0.5)]))

    def test_repack_bad_seed(self):
        b, r = placement()
        t = place.solve(b, dict(r, keepouts=[[1, 4, 3, 6]]))
        self.assertTrue(t["seedRepacked"])
        self.assertIsNone(t["baseline"])
        self.assertTrue(t["movedPads"])

    def test_open_return_and_unknown_limits(self):
        b, r = pc()
        self.assertEqual(power.audit(b, r)["status"], "WITHIN_DECLARED_LIMITS")
        r["loops"][0]["maxSpanMm"] = None
        self.assertEqual(power.audit(b, r)["status"], "REVIEW")
        b["copper"][-1]["layers"] = [2]
        row = power.audit(b, r)["loops"][0]
        self.assertIsNone(row["return"]["witness"])
        self.assertTrue(row["supply"]["witness"])

    def test_narrow_supply_and_projected_gap(self):
        b, r = pc()
        b["copper"][-2]["width"] = 0.1
        b["copper"].append(pad("opposite", 2, 5, "GND", 2))
        result = power.audit(b, r)
        self.assertIn(["input", "supply", "explicit_track_too_narrow"], result["concerns"])
        self.assertEqual(result["separations"][-1]["projectedGapMm"], 0)

    def test_hole_cuts_path(self):
        b, r = pc()
        b["holes"] = [dict(kind="circle", id="cut", x=6, y=5, diameter=0.8, plated=False, net=None)]
        self.assertIsNone(power.audit(b, r)["loops"][0]["supply"]["witness"])
        with self.assertRaises(ValueError):
            br.material_check(b, [], {"A"})

    def test_roll_disk_rejects_polygon_neck(self):
        b, r = pc()
        b["copper"][-2] = dict(
            kind="polygon",
            net="A",
            layers=[1],
            id="neck",
            points=[
                [2, 4],
                [5, 4],
                [5, 4.95],
                [7, 4.95],
                [7, 4],
                [10, 4],
                [10, 6],
                [7, 6],
                [7, 5.05],
                [5, 5.05],
                [5, 6],
                [2, 6],
            ],
        )
        r["loops"][0]["minCorridorMm"] = 0.2
        t = power.audit(b, r)
        self.assertIn(["input", "supply", "no_single_face_corridor_witness"], t["concerns"])
        self.assertTrue(t["loops"][0]["supply"]["witness"])
        self.assertEqual(t["loops"][0]["return"]["corridor"]["certifiedFaces"], [1])

    def test_package_restrict_is_not_optional(self):
        from xml.etree import ElementTree as ET
        from benchmark_sensor_boards import restriction

        pkg = ET.fromstring(
            '<package><wire layer="41" x1="-.75" y1="0" x2="0" y2=".75" curve="-90" width=".5"/></package>'
        )
        b, r = example()
        r["rules"]["keepouts"] = restriction(pkg, "fid", [6, 5])
        self.assertEqual(r["rules"]["keepouts"][0]["diameter"], 2)
        self.assertGreater(br.solve(b, r)["metrics"]["lengthMm"], 8)
        pkg[0].set("curve", "-180")
        with self.assertRaises(ValueError):
            restriction(pkg, "fid", [6, 5])

    def test_extension_needs_physical_parent(self):
        b, r = example()
        b["copper"].append(
            dict(
                kind="polygon",
                fixedExtensionOf="a",
                id="ext",
                net="A",
                layers=[1],
                points=[[2, 5], [2, 6], [3, 6], [3, 5]],
            )
        )
        self.assertEqual(br.solve(b, r)["metrics"]["physicallyLinkedPads"], {"A": 2})
        b["copper"][-1]["fixedExtensionOf"] = "z"
        with self.assertRaises(ValueError):
            br.solve(b, r)

    def test_via_reduction_uses_original_cost_and_budget(self):
        b, r = example()
        b["copper"].append(
            dict(
                id="bar",
                kind="pad",
                shape="rect",
                width=1,
                height=4,
                x=6,
                y=5,
                net=None,
                rotation=0,
                layers=[1],
            )
        )
        r["rules"].update(allowVias=True, viaCost=0.01)
        r.update(maxViasPerConnection=2, polishAttempts=1)
        initial = br.solve(b, r)
        self.assertEqual(initial["metrics"]["vias"], 2)
        self.assertFalse(initial["improvements"])
        original = br.try_connection

        def cheap_first(board, rules, *args, **kwargs):
            return original(board, dict(rules, viaCost=0.01), *args, **kwargs)

        r["rules"]["viaCost"] = 3
        with patch.object(br, "try_connection", cheap_first):
            one = br.solve(b, dict(r, maxAttempts=1))
            better = br.solve(b, r)
        self.assertEqual(one["metrics"]["vias"], 2)
        self.assertEqual(better["metrics"]["vias"], 0)
        self.assertEqual(len(better["improvements"]), 1)
        self.assertLess(better["metrics"]["nominalCost"], one["metrics"]["nominalCost"])
        self.assertEqual(br.replay(b, r, better["connections"]), better["metrics"])

    def test_untrusted_file_and_no_clobber(self):
        with self.assertRaises(ValueError):
            parse(b"<xml/>")
        with tempfile.TemporaryDirectory() as folder:
            a, b = [Path(folder) / n for n in ["a.json", "b.json"]]
            x, y = example()
            a.write_text(json.dumps(x))
            b.write_text(json.dumps(y))
            with patch.object(sys, "argv", ["test", str(a), str(b), "--out", str(a)]):
                self.assertEqual(br.execute(br.solve, "test"), 2)
            self.assertEqual(json.loads(a.read_text()), x)


if __name__ == "__main__":
    unittest.main()
