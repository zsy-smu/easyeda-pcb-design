"""Deterministic, closed-loop cases for local routing and electrical calculations."""
import copy
from pathlib import Path
import sys
import unittest

sys.path[:0] = [str(Path(__file__).resolve().parents[1]/"scripts"), str(Path(__file__).resolve().parent)]
from test_design_studies import GEOM, blank, pad, pair, decap
import plan_pair_chain as chains
import plan_bus_bundle as bundle
import plan_ball_escape as ball
import refine_bypass as bypass
import grade_saved_routes as grade
import solve_copper_dc as dc


def group():
    b = blank()
    j = dict(schema="easyeda-bus-bundle/v1", layer=1, axis="x", clearanceMm=.15, gapMm=.25,
             edgeMm=.25, widthMm=.2, reference=None, keepouts=[], plateauMm=.6,
             maxAmplitudeMm=2, maxSkewMm=.001, offsetsMm=[0, 2, -2], paths=[])
    for i, y in enumerate([4, 7, 10]):
        a, z, n = "S"+str(i), "D"+str(i), "N"+str(i)
        b["copper"] += [pad(a, n, 2+i*.4, y), pad(z, n, 18, y)]
        j["paths"].append([a, z])
    return b, j


def bga(n=6):
    b = blank()
    b["copper"] = [dict(pad(f"B{i}.{k}", f"N{i}.{k}", 3+i, 3+k),
                        width=.4, height=.4, shape="circle") for i in range(n) for k in range(n)]
    j = dict(schema="easyeda-ball-escape/v1", layer=1, halfPitchMm=.5, widthMm=.12, viaMm=.45,
             drillMm=.25, minRingMm=.1, clearanceMm=.13, edgeMm=.3, holeGapMm=.15, keepouts=[],
             maxTrials=3000, padIds=[p["id"] for p in b["copper"]])
    return b, j


def electrical(twin=False):
    b = blank()
    b["copper"] = [dict(pad(i, "P", x, 2), width=.2, height=2) for i, x in [("a", 1.1), ("b", 10.9)]]
    b["copper"].append(dict(kind="polygon", points=[[1,1],[11,1],[11,3],[1,3]], id="strip", net="P", layers=[1]))
    j = dict(schema="easyeda-copper-dc/v1", net="P", stepMm=.1, rhoOhmM=1.75e-8, copperUm={"1":35,"2":35},
             sourcePad="a", loadsA={"b":2}, basis="numerical test only", viaSegments={})
    if twin:
        b["copper"][1]["layers"] = [2]
        b["copper"][2]["points"] = [[1,1],[6.6,1],[6.6,3],[1,3]]
        b["copper"].append(dict(b["copper"][2], layers=[2], id="bottom", points=[[5.4,1],[11,1],[11,3],[5.4,3]]))
        for ident, y in [("v1",1.5), ("v2",2.5)]:
            b["copper"].append(dict(kind="circle", net="P", layers=[1,2], diameter=.8, x=6, y=y, id=ident))
            b["holes"].append(dict(kind="circle", net="P", plated=True, diameter=.4, x=6, y=y, id=ident+":drill"))
            j["viaSegments"][ident+":drill"] = dict(layers=[1,2], land=ident, mOhm=[1.2])
    return b, j


class Grading(unittest.TestCase):
    def test_native_missing_or_stale(self):
        b = blank()
        b["copper"] = [dict(kind="track", id="t", layers=[1], net="V", points=[[1,2],[3,2],[4,3]])]
        j = dict(schema="easyeda-route-grade/v1", pcbUuid="b", sourceRevision="r", native=None,
                 limits={"V":{"lengthMm":4,"bends":1}}, basis="test")
        self.assertEqual(grade.solve(b,j)["status"], "HOLD")
        j["native"] = dict(pcbUuid="b", sourceRevision="r", evidence="synthetic", errors=0, warnings=0, unrouted=0)
        self.assertEqual(grade.solve(b,j)["status"], "PASS")
        j["native"]["errors"] = 1
        self.assertEqual(grade.solve(b,j)["status"], "FAIL")
        j["native"]["sourceRevision"] = "stale"
        with self.assertRaises(ValueError):
            grade.solve(b,j)


@unittest.skipUnless(GEOM, "Shapely required")
class Routing(unittest.TestCase):
    def test_pair_chain(self):
        b,j = pair()
        b["copper"] += [pad("e","P",10,4),pad("f","M",10,6)]
        j.update(schema="easyeda-pair-chain/v1", paths=[["a","e","b"],["c","f","d"]], minCoupledStraightMm=.3)
        old = copy.deepcopy((b,j))
        r = chains.solve(b,j)
        self.assertEqual(r["status"], "CANDIDATE")
        self.assertIn((10,4), r["candidate"]["tracks"][0]["points"])
        self.assertEqual((b,j), old)
        j["keepouts"] = [[[14,0],[15,0],[15,16],[14,16]]]
        r = chains.solve(b,j)
        self.assertIsNone(r["candidate"])
        self.assertTrue(r["legs"][0]["found"])
        b["copper"].append(pad("fork","P",9,9))
        with self.assertRaises(ValueError):
            chains.solve(b,j)

    def test_tuned_bundle(self):
        b,j = group()
        r = bundle.solve(b,j)
        self.assertEqual(r["status"], "CANDIDATE")
        self.assertLess(r["candidate"]["skewMm"], .001)
        self.assertGreater(len(r["candidate"]["tracks"][-1]["points"]), 2)
        self.assertIsNone(bundle.solve(b,dict(j,maxAmplitudeMm=0))["candidate"])

    def test_reserved_space_between_lanes_and_detour(self):
        b,j = group()
        b["copper"].append(pad("stub","X",10,4.9))
        self.assertIsNone(bundle.solve(b,dict(j,offsetsMm=[0]))["candidate"])
        self.assertEqual(bundle.solve(b,j)["candidate"]["offsetMm"], 2)

    def test_bundle_reference_cut(self):
        b,j = group()
        b.update(schema=bypass.FOUR, copperLayers=[1,15,16,2],
                 innerPlanes=[dict(layer=l, net=n, polygons=[dict(kind="polygon", points=b["board"])])
                              for l,n in [(15,"GND"),(16,"3V3")]])
        j["reference"] = dict(net="GND", marginMm=.1)
        self.assertEqual(bundle.solve(b,j)["status"], "CANDIDATE")
        b["innerPlanes"][0]["polygons"][0]["voids"] = [[[9,1],[9,15],[10,15],[10,1]]]
        self.assertIsNone(bundle.solve(b,j)["candidate"])

    def test_dense_assignment(self):
        b,j = bga()
        r = ball.solve(b,j)
        self.assertEqual(len({tuple(row["viaXY"]) for row in r["candidate"]}), 36)
        self.assertIsNone(ball.solve(b,dict(j,maxTrials=2))["candidate"])
        self.assertIsNone(ball.solve(b,dict(j,halfPitchMm=.2))["candidate"])
        with self.assertRaises(ValueError):
            ball.solve(b,dict(j,drillMm=.4))

    def test_underside_pad(self):
        b,j = bga(1)
        b["copper"].append(dict(pad("z","X",3,3), width=2, height=2, layers=[2]))
        self.assertEqual(ball.solve(b,j)["status"], "BLOCKED")

    def test_access(self):
        b,j = decap()
        b["copper"].append(pad("pin","D",7,7.5))
        j["access"] = dict(padIds=["pin"], widthMm=.12, reachMm=1.3, radiusMm=2,
                           congestionPenaltyMm=3, maxOccupancyIncrease=.1)
        r = bypass.solve(b,j)
        base = set(r["baseline"]["access"]["exitsDeg"]["pin"])
        self.assertTrue(base)
        self.assertGreater(r["rejected"]["lostEscape"],0)
        self.assertTrue(base <= set(r["candidate"]["metrics"]["access"]["exitsDeg"]["pin"]))
        j["access"]["padIds"] = ["p"]
        with self.assertRaises(ValueError):
            bypass.solve(b,j)


@unittest.skipUnless(GEOM, "Shapely required")
class Sheet(unittest.TestCase):
    def test_no_tie_across_broken_pad(self):
        b,j = electrical()
        b["holes"].append(dict(id="gap",kind="slot",plated=False,points=[[1.1,0],[1.1,4]],diameter=.01))
        with self.assertRaises(ValueError):
            dc.solve(b,j)

    def test_strip(self):
        b,j = electrical()
        coarse = dc.solve(b,j)
        fine = dc.solve(b,dict(j,stepMm=.05))
        self.assertAlmostEqual(coarse["dropMv"]["b"],4.85)
        self.assertLess(abs(fine["dropMv"]["b"]-4.8),.026)
        self.assertAlmostEqual(fine["lossW"],fine["dropMv"]["b"]*.002)
        self.assertAlmostEqual(fine["sourceA"],2)

    def test_two_vias(self):
        b,j = electrical(True)
        result = dc.solve(b,j)
        for v in result["viaCurrents"]:
            self.assertAlmostEqual(v["amps"],1)
        j["viaSegments"]["v1:drill"]["mOhm"] = [5]
        self.assertLess(dc.solve(b,j)["viaCurrents"][0]["amps"],1)
        j["viaSegments"].clear()
        with self.assertRaises(ValueError):
            dc.solve(b,j)

    def test_subgrid_void(self):
        b,j = electrical()
        b["holes"].append(dict(id="gap",kind="slot",plated=False,points=[[3,0],[3,4]],diameter=.01))
        self.assertEqual(dc.solve(b,j)["status"], "BLOCKED")

    def test_inner_planes(self):
        b,j = electrical(True)
        b.update(schema=bypass.FOUR,copperLayers=[1,15,16,2],
                 innerPlanes=[dict(layer=15,net="P",polygons=[dict(kind="polygon",points=b["board"])]),
                              dict(layer=16,net="G",polygons=[])])
        j["copperUm"].update({"15":18,"16":18})
        for row in j["viaSegments"].values():
            row.update(layers=[1,15,2], mOhm=[.6,.6])
        self.assertEqual(len(dc.solve(b,j)["viaCurrents"]),4)

@unittest.skipUnless(GEOM, "Shapely required")
class FixedSuite(unittest.TestCase):
    def test_hash_and_regression(self):
        import hashlib
        import json
        from tempfile import TemporaryDirectory
        from benchmark_specialists import run_suite
        b,j = decap()
        j["access"] = dict(padIds=["ic"],widthMm=.15,reachMm=1,radiusMm=2,
                           congestionPenaltyMm=1,maxOccupancyIncrease=.1)
        row = dict(kind="bypass",board="b.json",job="j.json",max=dict(totalMm=30,lostExits=0,occupancy=1))
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            pins = {}
            for name, value in [("b.json",b),("j.json",j)]:
                raw = json.dumps(value).encode()
                (folder/name).write_bytes(raw)
                pins[name] = hashlib.sha256(raw).hexdigest()
            suite = dict(schema="easyeda-specialist-suite/v1",cases={"C":row},sha256=pins)
            self.assertEqual(run_suite(folder,suite)["status"],"PASS")
            row["max"]["totalMm"] = 1
            self.assertEqual(run_suite(folder,suite)["status"],"HOLD")
            (folder/"j.json").write_bytes(b"{}")
            with self.assertRaises(ValueError):
                run_suite(folder,suite)
