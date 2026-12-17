"""Mutation tests for fabrication, mesh, circuit and assembly checks."""
import io
import sys
from pathlib import Path
import unittest
from zipfile import ZipFile

sys.path[:0] = [str(Path(__file__).resolve().parents[1]/"scripts"), str(Path(__file__).resolve().parent)]
from test_design_studies import blank, pad, GEOM
import audit_cpl_sourcing as cpl
import audit_mask_vias as mask
import audit_obj_clearance as mesh
import audit_pin_intent as lint


def schematic():
    nets = {"V":["U.1","R1.1","U.3"], "G":["U.4","R2.2"], "FB":["U.2","R1.2","R2.1"]}
    data = dict(nets={n: [dict(ref=p.split(".")[0],pin=p.split(".")[1]) for p in pins] for n,pins in nets.items()},
                unconnected=[dict(ref="U", pin="5", no_connect=True)])
    divider = dict(fb="U.2", en="U.3", outNet="V", gndNet="G", enableNet="V", enableSources=["U.1"],
                   upper=dict(pins=["R1.1","R1.2"],ohms=20000), lower=dict(pins=["R2.1","R2.2"],ohms=10000),
                   vrefV=1.1,targetV=3.3,allowedErrorV=.05)
    job = dict(schema="easyeda-pin-intent/v1",basis="synthetic topology",
               pins={"U.1":"V","U.4":"G","U.5":None}, rails=["V"],grounds=["G"],
               exclusiveOutputs={"rail":["U.1"]},isolatedPins=[["U.1","U.4","U.2"]],dividers=[divider])
    return data, job


def assembly():
    b = blank()
    b["placements"] = {"unit":dict(ref="U",layer=2)}
    b["copper"] = [dict(pad(f"U.{i}", n, 4, y, "unit"), layers=[2], pin=str(i))
                   for i, n, y in [(1,"G",6),(2,"V",4)]]
    job = dict(schema="easyeda-cpl/v1",pcbUuid="b",sourceRevision="r",coordinates="board-xy-ccw",
               bottomMirror="x", toleranceMm=.05,excluded={},
               parts={"U":dict(localPinsMm={"1":[-1,0],"2":[1,0]},pin1="1",
                               zeroCorrectionDeg=0,lockedMpn="EX",alternates={})})
    return b,job,b"Ref,Side,Xmm,Ymm,Rotation,MPN\nU,Bottom,4,5,90,EX\n"


def dfm():
    b = blank()
    p = dict(pad("P.1","A",2,3),width=1,height=.8)
    b["copper"] = [p]
    j = dict(schema="easyeda-mask-vias/v1",pcbUuid="b",sourceRevision="r",edgeMm=.2,minWebMm=.1,
             drillToPadMm=.12,minExpansionMm=.01,maxExpansionMm=.15,tentVias=True,filledCapped=[],
             openings={"1":[dict(p,width=1.1,height=.9)],"2":[]})
    return b,j


def cube(name, start, end, offset=0):
    vertices = [(start,start,start),(end,start,start),(end,end,start),(start,end,start),
                (start,start,end),(end,start,end),(end,end,end),(start,end,end)]
    faces = [(1,3,2),(1,4,3),(5,6,7),(5,7,8),(1,2,6),(1,6,5),(2,3,7),(2,7,6),
             (3,4,8),(3,8,7),(4,1,5),(4,5,8)]
    return ("o "+name+"\n"+"".join("v %s %s %s\n"%p for p in vertices)+
            "".join("f %d %d %d\n"%tuple(i+offset for i in f) for f in faces)).encode()


def mesh_job():
    return dict(schema="easyeda-obj-audit/v1",mmPerUnit=1,mode="o",clearanceMm=.1,
                expectedRefs=["R1","U1"],mapping={"A":"R1","B":"U1"})


class ThreeD(unittest.TestCase):
    def test_contained_and_separated(self):
        job = mesh_job()
        r = mesh.solve(cube("A",0,3)+cube("B",1,2,8),job)
        try:
            import manifold3d
            import numpy
        except ImportError:
            self.assertEqual(r["status"],"HOLD")
        else:
            self.assertEqual(r["status"],"FAIL")
            self.assertAlmostEqual(r["collisions"][0]["volumeMm3"],1)
            self.assertEqual(mesh.solve(cube("A",0,1)+cube("B",2,3,8),job)["status"],"PASS")

    def test_archive_missing_and_open(self):
        buf = io.BytesIO()
        with ZipFile(buf,"w") as z:
            z.writestr("mesh.obj", cube("A",0,1))
        self.assertEqual(mesh.solve(buf.getvalue(),mesh_job())["status"],"HOLD")
        raw = cube("A",0,1)+cube("B",2,3,8)
        self.assertEqual(mesh.solve(raw.rsplit(b"f ",1)[0],mesh_job())["status"],"HOLD")
        self.assertEqual(len(mesh.groups(raw,"islands",1)),2)
        with self.assertRaises(ValueError):
            mesh.groups(raw+b"f 0 1 2\n","o",1)

    def test_close_boxes(self):
        self.assertEqual(mesh.solve(cube("A",0,1)+cube("B",1.01,2,8),mesh_job())["status"],"HOLD")


class Circuit(unittest.TestCase):
    def test_declared_pins(self):
        d,j = schematic()
        self.assertEqual(lint.solve(d,j)["status"],"PASS")
        j["dividers"][0]["vrefV"] = .85
        self.assertEqual(lint.solve(d,j)["errors"][0]["code"],"nominalDivider")
        d["unconnected"][0]["no_connect"] = False
        self.assertIn("expectedNC",[e["code"] for e in lint.solve(d,j)["errors"]])

    def test_enable_feedback_short(self):
        d,j = schematic()
        d["nets"]["EN"] = [d["nets"]["V"].pop()]
        d["nets"]["G"] += d["nets"].pop("FB")
        r = lint.solve(d,j)
        self.assertTrue({"feedbackOpenOrShort","dividerPath","shortedNodes","enableFloatingOrWrongNet"}
                        <= {e["code"] for e in r["errors"]})

    def test_driver(self):
        d,j = schematic()
        j["exclusiveOutputs"]["other"] = ["U.3"]
        self.assertIn("driverConflict",[e["code"] for e in lint.solve(d,j)["errors"]])


class Assembly(unittest.TestCase):
    def test_bottom_side_and_pin1(self):
        b,j,r = assembly()
        self.assertEqual(cpl.solve(b,j,r)["status"],"PASS")
        for before,after in ((b"Bottom",b"Top"),(b"90",b"270"),(b"4,5",b"4,6")):
            self.assertEqual(cpl.solve(b,j,r.replace(before,after))["status"],"FAIL")

    def test_alternate(self):
        b,j,r = assembly()
        r = r.replace(b"EX",b"ALT")
        self.assertEqual(cpl.solve(b,j,r)["status"],"HOLD")
        j["parts"]["U"]["alternates"]["ALT"] = dict.fromkeys(cpl.EVIDENCE,"simulated proof")
        self.assertEqual(cpl.solve(b,j,r)["status"],"PASS")
        with self.assertRaises(ValueError):
            cpl.solve(b,j,r+r.splitlines(True)[1])


@unittest.skipUnless(GEOM,"Shapely required")
class Mask(unittest.TestCase):
    def test_vip(self):
        b,j = dfm()
        self.assertEqual(mask.solve(b,j)["status"],"PASS")
        via = dict(kind="circle",diameter=.5,id="v",net="A",layers=[1,2],x=2,y=3)
        b["copper"].append(via)
        b["holes"].append(dict(via,diameter=.25,id="v:drill",plated=True))
        self.assertEqual(mask.solve(b,j)["status"],"FAIL")
        j["filledCapped"] = [dict(pad="P.1",drill="v:drill",net="A",process="filled-capped",
                                 evidence="process-17",approval="fab-1")]
        self.assertEqual(mask.solve(b,j)["status"],"PASS")
        b["holes"][0]["net"] = "other"
        with self.assertRaises(ValueError):
            mask.solve(b,j)

    def test_gerber_flash(self):
        b,j = dfm()
        j.pop("openings")
        h = b"%FSLAX24Y24*%%MOMM*%%ADD10R,1.1X0.9*%D10*"
        top = h+b"X20000Y30000D03*M02*"
        bot = h+b"M02*"
        self.assertEqual(mask.solve(b,j,top,bot)["status"],"PASS")
        self.assertEqual(mask.solve(b,j,bot,top)["status"],"FAIL")
        with self.assertRaises(ValueError):
            mask.gerber(top.replace(b"1.1X0.9",b"1.1X0.9X0.2"))

    def test_web_and_edge(self):
        b,j = dfm()
        j["openings"]["1"].append(dict(pad("s","A",2.85,3),width=.5))
        b["holes"].append(dict(kind="circle",id="h",net=None,x=.25,y=4,diameter=.4,plated=False))
        self.assertTrue({"web","drillEdge"} <= {e["code"] for e in mask.solve(b,j)["errors"]})

    def test_linear_region_and_side(self):
        h = b"%FSLAX24Y24*%%MOMM*%%TF.FileFunction,Soldermask,Top*%%ADD10C,0.1*%D10*"
        top = h+b"G36*X10000Y10000D02*X20000Y10000D01*X20000Y20000D01*X10000Y20000D01*X10000Y10000D01*G37*M02*"
        self.assertEqual(mask.gerber(top,"Top")[0]["kind"],"polygon")
        with self.assertRaises(ValueError):
            mask.gerber(top,"Bot")
