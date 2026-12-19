"""Measure a switch node, reference coverage and heat-spreading copper in an actual two-layer CAM."""
import math

from check_copper_connectivity import evaluate_copper, number, pad_shape
from check_return_branch import load_screen, variants
from pcb_study import check, key, num, run


def solve(export, expected, job):
    check(set(job) == {"schema", "basis", "switch", "thermal", "screenToleranceMm"}
          and job["schema"] == "easyeda-power-copper/v1", "Expected easyeda-power-copper/v1")
    basis = key(job["basis"])
    sw, thermal = job["switch"], job["thermal"]
    check(isinstance(thermal, list) and (thermal or sw is not None), "Declare power checks")
    tol = num(job["screenToleranceMm"])
    raw, args, screen = load_screen(export, expected, tol)
    from shapely import box, union_all

    pth, npth, pads, coverage, *rest = args
    nets = {p["net"] for p in pads if p["net"]}
    footprint = union_all([pad_shape(p) for p in pads])
    if sw is not None:
        check(set(sw) == {"net", "face", "reference", "sensitive", "maxAreaMm2",
                          "maxBarrels", "minXYGapMm", "maxUncoveredMm2"}, "Incomplete switch rule")
        node, ref, face = key(sw["net"]), key(sw["reference"]), sw["face"]
        check(type(face) is int and face in (1, 2), "Invalid switch face")
        check(isinstance(sw["sensitive"], list) and sw["sensitive"], "Supply sensitive nets")
        critical = [node, ref] + list(map(key, sw["sensitive"]))
        check(set(critical) <= nets and len(set(critical)) == len(critical), "Missing or repeated net")
        num(sw["maxAreaMm2"], positive=True)
        num(sw["maxUncoveredMm2"])
        num(sw["minXYGapMm"], positive=True)
        check(type(sw["maxBarrels"]) is int and sw["maxBarrels"] >= 0, "Invalid barrel limit")
    windows = {}
    for t in thermal:
        check(set(t) == {"net", "windowMm", "minThroughVias", "minAreaMm2"}, "Incomplete thermal rule")
        rail = key(t["net"])
        check(rail in nets and rail not in windows, "Unknown or repeated thermal net")
        check(isinstance(t["windowMm"], list), "Window must be a coordinate array")
        x1, y1, x2, y2 = map(number, t["windowMm"])
        check(x1 < x2 and y1 < y2, "Reversed or empty thermal window")
        check(type(t["minThroughVias"]) is int and t["minThroughVias"] >= 0, "Invalid minimum via count")
        areas = t["minAreaMm2"]
        check(isinstance(areas, list) and len(areas) == 2, "Require top and bottom area limits")
        windows[rail] = box(x1, y1, x2, y2), [num(a) for a in areas], t["minThroughVias"]

    results = []
    for delta, material in variants(raw, tol):
        copper = {}
        base = evaluate_copper(material, pth, npth, pads, coverage if delta == 0 else 1e-9,
                               *rest, connected=copper)
        issues, measured = [], {}
        row = dict(offsetMm=delta, issues=issues, thermal=measured)
        results.append(row)
        if not base["passed"]:
            issues.append("invalidBaseline")
            if not delta:
                break
            continue

        def face_copper(net, layer):
            return union_all(copper.get((net, layer), []))

        if sw is not None:
            main, other = (face_copper(node, f) for f in (face, 3-face))
            if main.is_empty:
                issues.append("missingSwitchFace")
            projection = main.union(other)
            area = main.area + other.area
            count = sum(projection.distance(h) <= 1e-7 for h in pth)
            uncovered = main.difference(face_copper(ref, 3-face)).area
            gaps = {n: projection.distance(face_copper(n, 1).union(face_copper(n, 2)))
                    for n in sw["sensitive"]}
            row["switch"] = dict(areaMm2=area, oppositeMm2=other.area, barrels=count,
                                 uncoveredMm2=uncovered, xyGapMm=gaps)
            if area > sw["maxAreaMm2"]:
                issues.append("switchArea")
            if count > sw["maxBarrels"]:
                issues.append("switchBarrels")
            if uncovered > sw["maxUncoveredMm2"]:
                issues.append("referenceGap")
            issues.extend("sensitiveGap:" + n for n, gap in gaps.items() if gap < sw["minXYGapMm"])
        for n, (region, limits, minimum) in windows.items():
            faces = [face_copper(n, f) for f in (1, 2)]
            areas = [region.intersection(g).area for g in faces]
            vias = []
            for h in pth:
                if not region.contains(h) or footprint.intersects(h):
                    continue
                x1, y1, x2, y2 = h.bounds
                if abs((x2-x1)-(y2-y1)) > 1e-7 or h.length**2 > 4 * math.pi * h.area * 1.00002:
                    continue
                rim = h.buffer(1e-6).boundary
                if all(g.covers(rim) for g in faces):
                    vias.append(list(h.centroid.coords[0]))
            measured[n] = dict(areaMm2=areas, throughViasMm=vias)
            if len(vias) < minimum:
                issues.append("throughVias:" + n)
            if any(a < b for a, b in zip(areas, limits)):
                issues.append("spreadArea:" + n)
    status = "FAIL" if results[0]["issues"] else "HOLD" if any(r["issues"] for r in results) else "PASS"
    return dict(schema="easyeda-power-copper-report/v1", status=status, basis=basis, variants=results,
                topologyScreen=screen, scope="Two-layer connected metal after drilling. XY gap includes both "
                "faces. Reference projection covers the declared face only. Round plated holes outside pads "
                "with two full rims are via candidates. No EMI, thermal, ampacity, or loop-stability proof.")


if __name__ == "__main__":
    raise SystemExit(run(__doc__, ("export", "expected", "job"), solve, binary=("export",)))
