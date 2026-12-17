"""Locate the first obstruction along eight straight pad exits on the input geometry."""
import math
import sys

from plan_board_routes import execute, geometry_dependency, inventory, number, polygon, require
from plan_local_route import core
from plan_negotiated_routes import EPS

INPUT = "easyeda-pad-escape-input/v1"


def nearby(board, rules, net, layer, start, radius, length):
    """Exclude only objects beyond reach even at full extension."""
    gaps = rules["clearanceByNet"]
    for bucket, items in (("copper", board["copper"]), ("hole", board["holes"]),
                          ("keepout", rules["keepouts"])):
        for idx, o in enumerate(items):
            other = o.get("net")
            if bucket == "keepout":
                gap = o["clearance"]
            elif bucket == "hole" and not o["plated"]:
                gap = rules["npthClearance"]
            else:
                if net == other or (bucket == "copper" and layer not in o["layers"]):
                    continue
                gap = max(gaps[net], gaps[other or "NC"])
            center, r = core(o)
            tol = o.get("geometryTolerance", 0) if bucket == "copper" else 0
            clearance = gap + radius + r + tol + EPS
            if start.distance(center) <= length + clearance + EPS:
                info = dict(kind=bucket, id=o.get("id", idx), net=other, requiredMm=gap)
                if o["kind"] == "pad":
                    info.update(ref=o.get("ref"), pin=o.get("pin"))
                yield center, clearance, info


def probe(start, angle, reach, blocking):
    from shapely.geometry import LineString

    ux, uy = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    ux, uy = (0 if abs(x) < 1e-12 else x for x in (ux, uy))

    def xy(distance):
        return [start.x + distance * ux, start.y + distance * uy]

    def hit(distance):
        return blocking(LineString([xy(0), xy(distance)]) if distance else start)

    stop = hit(0)
    low, high = 0., reach
    if stop:
        high = 0.
    else:
        stop = hit(reach)
        if stop is None:
            return dict(deg=angle, clearMm=reach, endMm=xy(reach), firstBlock=None)
        # Each prefix includes all earlier segments. Test the entire prefix,
        # so thin copper between two samples cannot be skipped.
        while high - low > 1e-5:
            mid = (low + high) / 2
            conflict = hit(mid)
            if conflict:
                high, stop = mid, conflict
            else:
                low = mid
    return dict(deg=angle, clearMm=low, endMm=xy(low), firstBlock=dict(stop, atMm=high, xyMm=xy(high)))


def solve(board, spec):
    geometry_dependency()
    from shapely.geometry import Point

    require(set(spec) == {"schema", "routing", "padIds", "reachMm"} and spec["schema"] == INPUT,
            "Expected a pad escape review request")
    ids = spec["padIds"]
    require(isinstance(ids, list) and 1 <= len(ids) <= 32 and all(isinstance(i, str) for i in ids)
            and len(set(ids)) == len(ids), "Name one to 32 distinct pad IDs")
    reach = number(spec["reachMm"], True)
    require(reach <= 50, "Probe length exceeds 50 mm")
    req = spec["routing"]
    outer, jobs, rules, masks = inventory(board, req)
    area = polygon(board["board"])
    boundary = area.boundary
    endpoints = {row[k] for group in jobs.values() for row in group for k in ("fromPadId", "toPadId")}
    pads = {o["id"]: o for o in board["copper"] if o["kind"] == "pad"}
    require(set(ids) <= endpoints, "Only requested routing endpoints can be probed")
    results = []
    for key in ids:
        pad = pads[key]
        net = pad["net"]
        width = jobs[net][0]["width"]
        start = Point(pad["x"], pad["y"])
        regions = masks.get(width)
        if masks.transitions:
            regions, _ = masks.transitions.window(outer, net, width, regions)
        for face in pad["layers"]:
            obstacles = list(nearby(board, rules, net, face, start, width / 2, reach))

            def blocking(line):
                if not area.covers(line) or boundary.distance(line) < rules["edgeClearance"] + width / 2:
                    return dict(kind="board", requiredMm=rules["edgeClearance"])
                if regions is not None and not regions[face].covers(line):
                    plane = board["innerPlanes"][face - 1]
                    return dict(kind="reference", layer=plane["layer"], net=plane["net"],
                                marginMm=req["reference"]["marginMm"])
                for center, minimum, info in obstacles:
                    if line.distance(center) <= minimum:
                        return info
                return None

            rays = [probe(start, deg, reach, blocking) for deg in range(0, 360, 45)]
            results.append(dict(id=key, ref=pad.get("ref"), pin=pad.get("pin"), net=net,
                                originMm=[start.x, start.y], layer=face, widthMm=width, rays=rays))
    return dict(schema="easyeda-pad-escape-review/v1", status="REVIEW", planningOnly=True,
                sourceRevision=board["sourceRevision"], pcbUuid=board["pcbUuid"],
                reachMm=reach, pads=results, intervalMm=1e-5,
                scope="Straight starts only, CCW from +X. One first blocker per ray within the numerical "
                      "interval. No proposed traces, drills, turns or electrical sign-off. A blocked ray "
                      "does not rule out a connection.")


if __name__ == "__main__":
    sys.exit(execute(solve, __doc__))
