import contextlib
from io import StringIO
import copy
import hashlib
import json
import math
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import inspect_pcb_snapshot as snap
import plan_local_route as route

try:
    route.geometry_dependency()
    from shapely.geometry import LineString, Point
    GEOMETRY = True
except route.Unsupported:
    GEOMETRY = False


def pair(end=(10.16, 5.36)):
    def pad(label, x, y):
        return dict(id=label, kind="pad", layers=[1], net="A", shape="circle",
                    width=.6, height=.6, x=x, y=y)
    return dict(schema="easyeda-local-route-input/v1", unit="mm", sourceRevision="fixture",
                board=[[0, 0], [14, 0], [14, 10], [0, 10]],
                copper=[pad("p", 2.13, 2.21), pad("q", *end)], holes=[], keepouts=[],
                net="A", fromPadId="p", toPadId="q", clearanceByNet={"A": .4, "B": .15},
                grid=.5, width=.4, edgeClearance=.25, viaDiameter=.7, viaHole=.3, viaCost=3,
                viaDrillToSmdClearance=.2, viaHoleToHoleClearance=.2, maxExpanded=3000)


@unittest.skipUnless(GEOMETRY, "Shapely 2.x unavailable")
class FixedWidthPaths(unittest.TestCase):
    def test_off_grid_both_axes_all_quadrants(self):
        for dx, dy in [(8.03, 3.15), (3.15, 6.03), (3, 3), (0, 5), (5, 0)]:
            for sx in (1,-1):
                for sy in (1,-1):
                    a = [2.13 if sx==1 else 11.87, 2.21 if sy==1 else 7.79]
                    b = [a[0]+sx*dx, a[1]+sy*dy]
                    spec = pair(b)
                    spec["copper"][0].update(x=a[0], y=a[1])
                    before = copy.deepcopy(spec)
                    out = route.plan(spec)
                    self.assertEqual(spec, before)
                    self.assertEqual(out["method"], "simple45")
                    self.assertEqual(out["vias"], [])
                    t, = out["tracks"]
                    self.assertEqual((t["width"], t["layer"], t["net"]), (.4, 1, "A"))
                    self.assertEqual((t["points"][0], t["points"][-1]), (a,b))
                    self.assertLessEqual(len(t["points"]), 3)
                    self.assertAlmostEqual(LineString(t["points"]).length,
                                           max(dx,dy)+min(dx,dy)*(math.sqrt(2)-1))
                    self.assertEqual(out["metrics"]["non45Segments"], 0)

    def test_second_elbow_avoids_obstacle(self):
        spec = pair()
        spec["copper"].append(dict(id="round", kind="circle", layers=[1], net="B",
                                   diameter=1, x=5.28, y=5.36))
        route1 = route.plan(spec)
        points = route1["tracks"][0]["points"]
        self.assertEqual(len(points),3)
        self.assertGreater(LineString(points).distance(Point(5.28,5.36)), .5+.4+.2)
        self.assertEqual(route1["metrics"]["bends"], 1)

    def test_routed_net_larger_gap_for_copper_and_hole(self):
        for kind in ("copper", "plated"):
            spec = pair((10, 2.21))
            o = dict(id="block", net="B", kind="circle", diameter=.6, x=6, y=2.96)
            if kind == "copper":
                spec["copper"].append(dict(o, layers=[1,2]))
            else:
                spec["holes"].append(dict(o, plated=True))
            out = route.plan(spec)
            self.assertEqual(out["status"],"CANDIDATE")
            for track in out["tracks"]:
                self.assertGreater(LineString(track["points"]).distance(Point(6,2.96)), .3+.4+.2)
            self.assertFalse(out["widthFallbackUsed"])

    def test_concave_edge_fast_path_is_rejected(self):
        spec = pair((10, 2.21))
        spec["board"] = [[0,0],[5,0],[5,3],[7,3],[7,0],[14,0],[14,10],[0,10]]
        out = route.plan(spec)
        self.assertEqual(out["method"], "grid")
        self.assertEqual(out["status"], "CANDIDATE")
        for t in out["tracks"]:
            self.assertGreaterEqual(LineString(t["points"]).distance(LineString([(5,3),(7,3)])),.45-1e-8)

    def test_keepout_can_block_both_layers(self):
        spec = pair()
        spec["keepouts"].append(dict(kind="track", points=[[6,0],[6,10]], width=.5, clearance=.35))
        out = route.plan(spec)
        self.assertEqual(out["status"],"BLOCKED")
        self.assertEqual((out["tracks"],out["vias"],out["metrics"]), ([],[],None))

    def test_clearance_at_rotated_corner_not_rounded_down(self):
        from shapely.geometry import Polygon
        for angle, deficit, is_pad in [(1.40625,.00005,True), (2.8125,.0004,False)]:
            spec = pair((10.87,4.13))
            spec["copper"][0].update(x=1.13, y=4.13)
            spec.update(width=.2,clearanceByNet={"A":.5,"B":.12})
            c,s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
            cy = 4.13+.1+.5+(s+c)/2-deficit
            pts = [[6+c*x-s*y,cy+s*x+c*y] for x,y in
                   [(-.5,-.5),(.5,-.5),(.5,.5),(-.5,.5)]]
            if is_pad:
                spec["copper"].append(dict(id="F",kind="pad",net="B",shape="rect",width=1,
                                           height=1,x=6,y=cy,layers=[1],rotation=angle))
            else:
                spec["keepouts"].append(dict(kind="polygon",points=pts,clearance=.5))
            out=route.plan(spec)
            self.assertEqual(out["status"], "CANDIDATE")
            for t in out["tracks"]:
                self.assertGreater(LineString(t["points"]).distance(Polygon(pts))-.1,.5)

    def test_hole_and_keepout_in_same_detour(self):
        spec = pair((10.87,4.13))
        spec["board"]=[[0,0],[12,0],[12,8],[0,8]]
        spec["copper"][0].update(x=1.13, y=4.13)
        spec.update(width=.2,edgeClearance=.3,clearanceByNet={"A":.5,"B":.12})
        spec["copper"].append(dict(id="block",kind="circle",net="B",layers=[1,2],x=6,y=4.13,diameter=2))
        spec["holes"].append(dict(kind="circle",net=None,plated=False,x=4,y=3.1,diameter=1,clearance=.4))
        spec["keepouts"].append(dict(kind="circle",x=8,y=5.2,diameter=1.4,clearance=.35))
        out=route.plan(spec)
        t,=out["tracks"]
        self.assertEqual(out["vias"],[])
        self.assertEqual(out["metrics"]["non45Segments"],0)
        self.assertLessEqual(out["metrics"]["bends"],3)
        line=LineString(t["points"])
        for x,y,r,gap in [(6,4.13,1,.5),(4,3.1,.5,.4),(8,5.2,.7,.35)]:
            self.assertGreater(line.distance(Point(x,y))-r-.1,gap)

    def test_grid_fallback_preserves_turns_and_budget(self):
        self.assertEqual(route.compact([[1,0],[2,0],[3,0],[2,0],[2,1]]),
                         [[1,0],[3,0],[2,0],[2,1]])
        self.assertEqual(route.plan(dict(pair(), preferSimple45=False, maxExpanded=1))["reason"], "budget_exhausted")
        with self.assertRaises(ValueError):
            route.plan(dict(pair(), preferSimple45="false"))


def receipt(legacy=False, project="A", pcb="PCB", width=10, hole=11, ticket=0):
    def row(kind, ident, value):
        return json.dumps(dict(type=kind, id=ident, ticket=ticket))+"||"+json.dumps(value)
    lines=[row("DOCHEAD","doc",dict(docType="PCB",uuid=pcb))]
    for lid, typ in [(1, "TOP"),(2, "BOTTOM"),(15,"SIGNAL"),(16,"PLANE"),(3,"SILK")]:
        lines.append(row("LAYER",str(lid),dict(layerId=lid,layerType=typ,use=True)))
    for lid in (1,15,3):
        lines.append(row("LINE","l"+str(lid),dict(layerId=lid, netName="N", width=width,
                                                    startX=0,startY=0,endX=100,endY=0)))
    lines += [row("VIA","v1",dict(netName="A",viaType="NORMAL",holeDiameter=hole,viaDiameter=18,
                                  centerX=123,centerY=-20)),row("STRING","text",dict(value="a||b"))]
    source = "|\n".join(lines)
    if legacy:
        return dict(status="RESPONSE_RECEIVED",command="sys.getDocumentSource",
                    data=dict(documentUuid=pcb,documentType=3,source=source))
    return dict(status="COMPLETED",action="source",session="S",
                active=dict(uuid=pcb,documentType=3,tabId="T",parentProjectUuid=project),
                data=dict(source=source,recordsSha256=hashlib.sha256(source.partition("\n")[2].encode()).hexdigest()))


def encode(x):
    return json.dumps(x).encode()


class SnapshotTests(unittest.TestCase):
    def test_plated_pads_and_pour_only_net(self):
        raw = receipt(legacy=True)
        for kind, val in [("PAD",dict(netName="N",plated=True,hole={"width":36},layerId=12,centerX=2,centerY=4)),
                          ("POUR",dict(netName="GND",layerId=1))]:
            raw["data"]["source"]+="|\n"+json.dumps(dict(type=kind,id="id"))+"||"+json.dumps(val)
        r=snap.inspect(encode(raw),"mil")
        self.assertEqual(r["nets"]["N"]["standalonePlatedPadCount"],1)
        self.assertEqual(r["nets"]["N"]["viaCount"],0)
        net=snap.brief(r,["GND"])["nets"]["GND"]
        self.assertIsNone(net["lineLengthMm"])
        self.assertEqual(net["otherRecordCounts"]["POUR"],1)

    def test_four_layers_and_via_threshold_with_net_filter(self):
        report = snap.inspect(encode(receipt()), "mil", min_hole=.30)
        summary = snap.brief(report, ["N"], 1)
        self.assertEqual(summary["activeCopperLayerIds"], [1,2,15,16])
        self.assertEqual(summary["lineCount"],2)
        self.assertAlmostEqual(summary["nets"]["N"]["lineLengthMm"], 5.08)
        self.assertAlmostEqual(summary["nets"]["N"]["narrowestLine"]["widthMm"], .254)
        self.assertEqual(summary["belowMinimumCount"],1)
        self.assertEqual(summary["viaExamples"][0]["net"],"A")
        self.assertNotIn("A", summary["nets"])
        with self.assertRaises(ValueError):
            snap.brief(report, ["typo"])

    def test_tolerance_cannot_hide_borderline_as_pass(self):
        report = snap.inspect(encode(receipt(hole=11.811)),"mil",min_hole=.30,uncertainty=.00001)
        self.assertEqual(snap.brief(report)["status"],"REVIEW")

    def test_ticket_ignored_but_changes_to_other_nets_not_hidden(self):
        before=encode(receipt(ticket=99, hole=12))
        r=snap.inspect(encode(receipt()),"mil",before)
        self.assertEqual(snap.brief(r,["N"])["changesByKind"],{"VIA":1})
        self.assertEqual(r["changes"][0]["fields"],["holeDiameter"])

    def test_invalid_snapshots_and_mixed_projects_rejected(self):
        base=encode(receipt())
        for item in (receipt(project="B"), receipt(pcb="another"), receipt(legacy=True)):
            with self.assertRaises(ValueError):
                snap.inspect(base,"mil",encode(item))
        for field,value in (("uuid","different"), ("documentType",1)):
            r=receipt()
            r["active"][field]=value
            with self.assertRaises((ValueError, snap.CliError)):
                snap.inspect(encode(r),"mil")
        r=receipt()
        r["data"]["source"]+=" "
        with self.assertRaises(ValueError):
            snap.inspect(encode(r),"mil")

    def test_unsupported_via_and_duplicate_rejected(self):
        for mode in ("duplicate","via","truncated"):
            r=receipt(legacy=True)
            s=r["data"]["source"]
            r["data"]["source"]=(s+"|\n"+s.splitlines()[-1] if mode=="duplicate" else
                                  s.replace("NORMAL","BLIND") if mode=="via" else s[:-2])
            with self.assertRaises(ValueError):
                snap.inspect(encode(r),"mil")

    def test_archived_input_file_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as path:
            raw=encode(receipt(legacy=True))
            src=Path(path)/"in.json"
            src.write_bytes(raw)
            args=[str(src),"--source-unit","mil","--min-via-hole-mm",".3","--out"]
            with contextlib.redirect_stderr(StringIO()),contextlib.redirect_stdout(StringIO()):
                self.assertEqual(snap.main(args+[str(src)]),2)
                self.assertEqual(snap.main(args+[str(Path(path)/"out.json")]),1)
            self.assertEqual(src.read_bytes(),raw)


if __name__ == "__main__":
    unittest.main()
