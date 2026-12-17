"""Cache unobstructed escape rays and local occupancy windows before moving a bypass."""
import math
from pcb_study import check, num, key


def access_guard(job, copper, ignored, face, region, keepouts, fixed, objects, shapes, tree):
    from shapely import Point, LineString, union_all
    spec = job["access"]
    width, reach, radius = [num(spec[k], positive=True) for k in ("widthMm", "reachMm", "radiusMm")]
    ids = spec["padIds"]
    check(1 <= len(ids) <= 32 and len(set(ids)) == len(ids), "Select 1..32 nearby terminals")
    gap = num(job["clearanceMm"])+width/2
    edge = num(job["edgeMm"])+width/2
    rays, windows = {}, []
    for i in ids:
        p = copper[key(i)]
        check(p["kind"] == "pad" and i not in ignored and face in p["layers"], "Fixed pad required")
        x, y = p["x"], p["y"]
        windows.append(Point(x, y).buffer(radius))
        rays[i] = {}
        for a in range(0, 360, 45):
            angle = math.radians(a)
            line = LineString([(x, y), (x+reach*math.cos(angle), y+reach*math.sin(angle))])
            if not region.covers(line) or line.distance(region.boundary) < edge or any(
                    line.distance(k) < gap for k in keepouts):
                continue
            if all((j < len(fixed) and objects[j]["net"] == p["net"]) or line.distance(shapes[j]) >= gap
                   for j in tree.query(line.buffer(gap).envelope)):
                rays[i][a] = line
    window = union_all(windows).intersection(region)
    base = union_all([shapes[j] for j in tree.query(window)] + keepouts).intersection(window)

    def measure(geometry):
        # Count surviving individual directions so an occupied exit cannot be
        # compensated by opening a different one on the opposite side.
        exits = {i: [a for a, line in tests.items() if all(net == copper[i]["net"] or
                 line.distance(g) >= gap for net, g in geometry)] for i, tests in rays.items()}
        occ = base.union(union_all([g for _, g in geometry]).intersection(window)).area/window.area
        return dict(exitsDeg=exits, blockedFraction=occ)

    return measure
