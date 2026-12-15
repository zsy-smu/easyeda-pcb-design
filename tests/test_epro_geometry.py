import json
from io import BytesIO
from pathlib import Path
import sys
import unittest
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import export_epro_geometry as adapter
import plan_local_route as router

try:
    adapter.geometry_dependency()
    HAS_GEOMETRY = True
except router.Unsupported:
    HAS_GEOMETRY = False


def make_archive(board_extra=(), footprint_extra=(), multiple=False, side=1, external_pour=False):
    board = [
        ["DOCTYPE", "PCB", "1.8"],
        ["LAYER", 1, "TOP", "", 1], ["LAYER", 2, "BOTTOM", "", 1],
        ["LAYER_PHYS", 1], ["LAYER_PHYS", 2],
        ["POLY", "outline", 0, "", 11, 1, [0, 0, "L", 500, 0, 500, 400, 0, 400, 0, 0]],
        ["COMPONENT", "c1", 0, side, 150, 100, 90],
        ["ATTR", "ref", 0, "c1", 3, 0, 0, "Designator", "J1"],
        ["ATTR", "fp", 0, "c1", 3, 0, 0, "Footprint", "lib"],
        ["PAD_NET", "c1", "1", "SIGNAL", "p1", 0],
        ["PAD_NET", "c1", "2", "SIGNAL", "p2", 0],
        ["PAD_NET", "c1", "3", "", "p3", 0],
        ["PAD_NET", "c1", "", "", "silk", 0],
        ["PAD", "mount", 0, "", 12, "", 430, 320, 0,
         ["ROUND", 100, 100], ["ELLIPSE", 100, 100], [], 0, 0, 0, 0],
        *board_extra,
    ]
    footprint = [
        ["DOCTYPE", "FOOTPRINT", "1.8"],
        ["PAD", "p1", 0, "", 1, "1", 20, 10, 0,
         None, ["RECT", 40, 25, 0], [], 0, 0, 0, 0],
        ["PAD", "p2", 0, "", 12, "2", 120, 10, 0,
         ["ROUND", 25, 25], ["OVAL", 40, 40], [], 2, -1, 0, 1],
        ["PAD", "p3", 0, "", 1, "3", 20, -60, 0,
         None, ["ELLIPSE", 25, 25], [], 0, 0, 0, 0],
        ["STRING", "silk", 0, 3, -20, 30, "+"],
        *footprint_extra,
    ]
    pcbs = {"main": {"name": "MAIN"}}
    if multiple:
        pcbs["other"] = {"name": "OTHER"}
    to_lines = lambda rows: "\n".join(map(json.dumps, rows))
    data = BytesIO()
    with ZipFile(data, "w") as archive:
        archive.writestr("project.json", json.dumps({"pcbs": pcbs}))
        archive.writestr("PCB/main.epcb", to_lines(board))
        archive.writestr("FOOTPRINT/lib.efoo", to_lines(footprint))
        if external_pour:
            archive.writestr("POUR/main.ecop", "unverified")
    return data.getvalue()


@unittest.skipUnless(HAS_GEOMETRY, "Shapely 2.x unavailable")
class EproGeometry(unittest.TestCase):
    def test_embedded_footprint_requires_unique_uuid(self):
        with ZipFile(BytesIO(make_archive())) as src:
            files = {k:src.read(k) for k in src.namelist()}
        data = files.pop("FOOTPRINT/lib.efoo")
        head, rest = data.split(b"\n", 1)
        local = head + b'\n["HEAD",{"uuid":"lib"}]\n' + rest + b"\n"
        def build(prefix, duplicate=False):
            buf = BytesIO()
            with ZipFile(buf,"w") as z:
                for k,v in files.items():
                    z.writestr(k,prefix+v if k.endswith(".epcb") else v)
                if duplicate:
                    z.writestr("FOOTPRINT/lib.efoo",data)
            return buf.getvalue()
        b = adapter.extract(build(local))
        self.assertEqual(b["embeddedFootprints"],["lib"])
        self.assertEqual(b["copper"],adapter.extract(make_archive())["copper"])
        for bad in (build(local,True),build(local*2),build(local.replace(b'"lib"',b'""')),
                    build(local.replace(b'"FOOTPRINT"',b'"PCB"'))):
            with self.assertRaises(adapter.InputError):
                adapter.extract(bad)

    def test_inscribed_outlines_and_teardrop_units(self):
        for path in (["R", -100,100,200,200,0,20], ["CIRCLE",0,0,100]):
            area=adapter.polygon(adapter.outline_points(path))
            self.assertEqual(area.bounds,(-2.54,-2.54,2.54,2.54))
            self.assertLess(area.area,5.08**2)
        with self.assertRaises(adapter.InputError):
            adapter.outline_points(["R",0,0,100,90,30,0])
        line=["LINE","trace",0,"SIGNAL",1,25,25,40,25,5,0]
        drop=["TEARDROP","fillet","SIGNAL",1,[25,25,"L",40,25,"ARC",45,40,30,"L",25,25]]
        b=adapter.extract(make_archive([line,drop,["CONNECT","fillet",["trace"]]]))
        p=next(o for o in b["copper"] if o["id"]=="fillet")
        self.assertGreater(len(p["points"]),4)
        self.assertAlmostEqual(p["points"][0][0],.635)
        self.assertEqual(p["geometryTolerance"],.001)
        with self.assertRaises(adapter.InputError):
            adapter.extract(make_archive([line,drop,["CONNECT","fillet",["other"]]]))

    def test_rotation_plated_drill_offset_and_unconnected_copper(self):
        result = adapter.extract(make_archive())
        copper = {o["id"]: o for o in result["copper"]}
        holes = {o["id"]: o for o in result["holes"]}
        self.assertEqual(set(copper), {"c1:p1", "c1:p2", "c1:p3"})
        self.assertEqual(copper["c1:p1"]["rotation"], 90)
        self.assertAlmostEqual(copper["c1:p1"]["x"], 140 * .0254)
        self.assertAlmostEqual(copper["c1:p1"]["y"], 120 * .0254)
        self.assertEqual(copper["c1:p2"]["layers"], [1, 2])
        self.assertAlmostEqual(holes["c1:p2:drill"]["x"], 141 * .0254)
        self.assertAlmostEqual(holes["c1:p2:drill"]["y"], 222 * .0254)
        self.assertTrue(holes["c1:p2:drill"]["plated"])
        self.assertFalse(holes["mount:drill"]["plated"])
        self.assertIsNone(copper["c1:p3"]["net"])

    def test_unknown_board_or_geometry_fails_closed(self):
        with self.assertRaisesRegex(adapter.InputError, "Multiple PCBs"):
            adapter.extract(make_archive(multiple=True))
        self.assertEqual(adapter.extract(make_archive(multiple=True), "main")["pcbUuid"], "main")
        for raw, reason in [
            (make_archive(side=15), "placement side"),
            (make_archive(board_extra=[["POURED", "a"]]), "POURED"),
            (make_archive(board_extra=[["LAYER", 15, "SIGNAL", "", 1]]), "two-copper-layer"),
            (make_archive(board_extra=[["ARC", "a", 0, "SIGNAL", 1]]), "ARC"),
            (make_archive(footprint_extra=[["FILL", "a", 0, "", 12]]), "footprint record"),
            (make_archive(footprint_extra=[["STRING", "a", 0, 1]]), "footprint record"),
            (make_archive(external_pour=True), "external pour"),
        ]:
            with self.subTest(reason=reason), self.assertRaisesRegex(adapter.InputError, reason):
                adapter.extract(raw)

    def test_physical_pad_without_net_assignment_refuses_conversion(self):
        extra = [["PAD", "p4", 0, "", 1, "4", 0, 0, 0, None, ["ELLIPSE", 25, 25], [], 0, 0, 0, 0]]
        with self.assertRaisesRegex(adapter.InputError, "coverage disagree"):
            adapter.extract(make_archive(footprint_extra=extra))

    def test_bottom_flip_and_plated_slot(self):
        board = adapter.extract(make_archive(side=2))
        p = next(x for x in board["copper"] if x["id"] == "c1:p1")
        self.assertEqual(p["layers"], [2])
        self.assertAlmostEqual(p["x"], 160 * .0254)
        self.assertAlmostEqual(p["y"], 120 * .0254)
        row = ["PAD", "a", 0, "", 12, "1", 0, 0, 90,
               ["SLOT", 75, 32], ["OVAL", 56, 95], [], 0, 4, 90, 1]
        _, slot = adapter.pad_geometry(row, "slot", None)
        a, b = slot["points"]
        self.assertEqual(slot["kind"], "slot")
        self.assertAlmostEqual(slot["x"], -.1016)
        self.assertAlmostEqual(a[1], b[1])
        self.assertAlmostEqual(abs(b[0] - a[0]), 43 * .0254)

    def test_poured_face_void_and_spoke_units(self):
        outer = [1, 1, "L", 19, 1, 19, 19, 1, 19, 1, 1]
        hole = [3, 3, "L", 5, 3, 5, 5, 3, 5, 3, 3]
        owner = ["POUR", "parent", 0, "GND", 2, .2, "plane", 0, [outer], ["SOLID", 0], 0, 0]
        with self.assertRaisesRegex(adapter.InputError, "missing its realized"):
            adapter.extract(make_archive(board_extra=[owner]))
        board = adapter.extract(make_archive(board_extra=[
            owner,
            ["POURED", "face", "parent", 0, True, [outer, hole]],
            ["POURED", "spoke", "parent", 1, False, [[3, 4, "L", 5, 4]]],
        ]))
        face, spoke = board["copper"][:2]
        self.assertAlmostEqual(adapter.shape(face).area, (18 ** 2 - 2 ** 2) * .254 ** 2)
        self.assertAlmostEqual(spoke["width"], .254)
        self.assertEqual(spoke["layers"], [2])
        owner[9][1] = 8
        optimized = adapter.extract(make_archive(board_extra=[
            owner, ["POURED", "face", "parent", 0, True, [outer, hole]],
        ]))["copper"][0]
        self.assertAlmostEqual(adapter.shape(optimized).bounds[0], .254 - .1016)

    def test_converted_input_runs_existing_router_and_owns_geometry(self):
        board = adapter.extract(make_archive())
        settings = dict(schema="easyeda-local-route-input/v1", net="SIGNAL",
                        fromPadId="c1:p1", toPadId="c1:p2", width=.25, grid=.25,
                        edgeClearance=.3, viaDiameter=.6, viaHole=.3, viaCost=3,
                        viaDrillToSmdClearance=.2, viaHoleToHoleClearance=.2,
                        maxExpanded=5000, maxGridNodes=100000,
                        clearanceByNet={"NC": .2}, keepouts=[], npthClearance=.3)
        spec = adapter.route_input(board, settings)
        self.assertEqual(spec["sourceRevision"], board["sourceRevision"])
        self.assertEqual(spec["holes"][-1]["clearance"], 0)
        self.assertEqual(spec["holes"][0]["clearance"], .3)
        self.assertEqual(router.plan(spec)["status"], "CANDIDATE")
        with self.assertRaisesRegex(adapter.InputError, "cannot override"):
            adapter.route_input(board, dict(settings, copper=[]))


if __name__ == "__main__":
    unittest.main()
