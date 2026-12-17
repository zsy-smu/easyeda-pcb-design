"""Reserve a common octilinear corridor and tune staggered lanes before ordinary routing."""
import math
from collections import Counter
from pcb_study import check, key, num, run
from build_ground_plane import polygon, shape
from check_copper_connectivity import geometry_dependency, number
from plan_board_routes import domains


def tune(points, extra, plateau, maximum, tolerance):
    """Try exact lengths using repeated 45 degree trapezoids on one axial run."""
    if extra <= tolerance:
        yield points
        return
    for i, ((x, y), (u, v)) in enumerate(zip(points, points[1:])):
        if abs(y-v) > 1e-8:
            continue
        for n in range(1, 9):
            a = extra / (2*n*(math.sqrt(2)-1))
            spare = u-x-n*(2*a+plateau)-(n-1)*plateau
            if a > maximum or spare < 2*plateau:
                continue
            for side in (-1, 1):
                bumps = []
                for k in range(n):
                    h = x+spare/2+k*(2*a+2*plateau)
                    bumps.extend([(h, y), (h+a, y+side*a), (h+a+plateau, y+side*a), (h+2*a+plateau, y)])
                yield points[:i+1]+bumps+points[i+1:]


def solve(board, job):
    geometry_dependency()
    from shapely import LineString, MultiPoint, union_all
    check(board["unit"] == "mm" and job["schema"] == "easyeda-bus-bundle/v1", "Schema/unit")
    layer, axis = job["layer"], job["axis"]
    check(type(layer) is int and layer in (1, 2) and axis in ("x", "y"), "Use increasing x or y")
    w, gap, clearance, plateau = (num(job[k], positive=True) for k in
                                 ("widthMm", "gapMm", "clearanceMm", "plateauMm"))
    tol, edge, height = (num(job[k]) for k in ("maxSkewMm", "edgeMm", "maxAmplitudeMm"))
    check(gap >= clearance and plateau >= w+clearance, "Spacing or meander pitch")
    region = polygon(board["board"])
    copper = {key(c["id"]): c for c in board["copper"]}
    check(len(copper) == len(board["copper"]) and all(c["layers"] and set(c["layers"]) <= {1, 2}
          for c in copper.values()), "Unmapped copper")
    lanes, nets, pads = [], [], []
    check(2 <= len(job["paths"]) <= 24, "2..24 lanes")
    for a, b in job["paths"]:
        p, q = copper[a], copper[b]
        net = key(p["net"])
        check(net not in nets and net != "N/C" and a != b and all(c["kind"] == "pad"
              and c["layers"] == [layer] for c in (p, q)) and
              {i for i, c in copper.items() if c["net"] == net} == {a, b}, "Use isolated SMD lanes")
        cross = "y" if axis == "x" else "x"
        x, y, u = number(p[axis]), number(p[cross]), number(q[axis])
        check(x < u and y == q[cross] and (not lanes or y-lanes[-1][1] >= w+gap-1e-9),
              "Supply increasing, parallel, ordered endpoints")
        lanes.append((x, y, u))
        nets.append(net)
        pads.append(shape(p).union(shape(q)))
    check(not any(h.get("net") in nets for h in board["holes"]), "Undeclared drilled endpoint")
    other = [shape(c) for c in copper.values() if c["net"] not in nets and layer in c["layers"]]
    fixed = union_all(other+[shape(h) for h in board["holes"]]+[polygon(p) for p in job["keepouts"]])
    ref = job["reference"]
    check((ref is None) == (board["copperLayers"] == [1, 2]), "Check reference and layer count")
    if ref is None:
        domains(board, {}, {"allowVias": False})
        mask = None
    else:
        check(ref["net"] not in nets, "Bus as its own reference")
        mask = domains(board, dict(reference=ref, protectedNets=[ref["net"]],
                                   widths=dict.fromkeys(nets, w)), {"allowVias": False})[w][layer]
    lo, hi = max(x for x, y, u in lanes), min(u for x, y, u in lanes)
    check(lo < hi and 1 <= len(job["offsetsMm"]) <= 25, "No common span or invalid offsets")
    mid = (lanes[0][1]+lanes[-1][1])/2
    best, failures = None, Counter()

    def world(p):
        return p if axis == "x" else p[::-1]

    def valid(strip):
        return (region.covers(strip) and region.boundary.distance(strip)+1e-8 >= edge and
                (fixed.is_empty or fixed.distance(strip)+1e-8 >= clearance))

    for shift in sorted(set(map(number, job["offsetsMm"])), key=lambda k: (abs(k), k)):
        # Miter-adjust individual lane vertices to preserve normal spacing.
        raw = []
        inset = (hi-lo-2*abs(shift))/4
        for x, y, u in lanes:
            pts = [(x, y)]
            if shift:
                off = (y-mid)*math.copysign(math.sqrt(2)-1, shift)
                left, right = lo+inset-off, hi-inset+off
                pts.extend([(left, y), (left+abs(shift), y+shift),
                            (right-abs(shift), y+shift), (right, y)])
            pts.append((u, y))
            raw.append(pts)
        if any(b[0] <= a[0] for p in raw for a, b in zip(p, p[1:])):
            failures["span"] += 1
            continue
        stations = list(zip(*raw))
        reserve = union_all([MultiPoint([world(p) for p in a+b]).convex_hull.buffer(w/2)
                             for a, b in zip(stations, stations[1:])])
        if not valid(reserve):
            failures["corridor"] += 1
            continue
        target = max(LineString(row).length for row in raw)
        variants = []
        for i, row in enumerate(raw):
            pool = []
            opp = union_all(pads[:i]+pads[i+1:])
            for pts in tune(row, target-LineString(row).length, plateau, height, tol):
                track = LineString([world(pt) for pt in pts])
                if (track.is_simple and valid(track.buffer(w/2)) and track.distance(opp)+1e-8 >= clearance+w/2
                        and (mask is None or mask.covers(track))):
                    pool.append(track)
            variants.append(pool)
        budget = 5000

        def assign(chosen):
            nonlocal budget
            if len(chosen) == len(variants):
                return chosen
            for tr in variants[len(chosen)]:
                if budget <= 0:
                    break
                budget -= 1
                if all(tr.distance(s)+1e-8 >= gap+w for s in chosen):
                    hit = assign(chosen+[tr])
                    if hit:
                        return hit

        found = assign([])
        if not found:
            failures["tuningOrReference" if budget else "searchBudget"] += 1
            continue
        lengths = [tr.length for tr in found]
        delta = max(lengths)-min(lengths)
        if delta > tol+1e-8:
            failures["skew"] += 1
            continue
        score = (sum(lengths), sum(len(tr.coords) for tr in found))
        if best is None or score < best[0]:
            zone = reserve.union(union_all([tr.buffer(w/2) for tr in found]))
            best = score, dict(lengthsMm=lengths, skewMm=delta, offsetMm=shift,
                               reservedPolygon=list(zone.exterior.coords),
                               tracks=[dict(net=n, kind="track", layers=[layer], width=w, points=list(tr.coords))
                                       for n, tr in zip(nets, found)])
    return dict(status="CANDIDATE" if best else "BLOCKED", candidate=best[1] if best else None,
                rejected=dict(failures), referenceChecked=ref is not None,
                scope="Pass reservedPolygon to later nets as a keepout with clearance. No delay or impedance model.")


if __name__ == "__main__":
    raise SystemExit(run(__doc__, ("board", "job"), solve))
