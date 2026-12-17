"""Bounded straight and 45-degree coupled SMD pair search on one outer layer."""
import math
from collections import Counter

from build_ground_plane import polygon, shape
from check_copper_connectivity import geometry_dependency
from pcb_study import check, key, num, run
from plan_board_routes import domains


def frame(pads, axis):
    # Project into the propagation direction. Polarity need not be left/right.
    i = ("x", "y").index(axis)
    j = 1-i
    (a, b), (c, d) = [[(p["x"], p["y"]) for p in path] for path in pads]
    check(abs(a[i]-c[i]) < 1e-8 and abs(b[i]-d[i]) < 1e-8 and b[i] != a[i],
          "Aligned start and end rows required")
    check((a[j]-c[j])*(b[j]-d[j]) > 0, "Crossed or coincident pad order")
    sign = 1 if b[i] > a[i] else -1

    def point(x, y):
        v = (a[i]+sign*x, y)
        return v if i == 0 else v[::-1]

    return abs(b[i]-a[i]), [a[j], c[j]], [b[j], d[j]], point


def generate(pads, job, pitch):
    length, begin, end, point = frame(pads, job["axis"])
    mid_a, mid_b = sum(begin)/2, sum(end)/2
    check(min(abs(begin[1]-begin[0]), abs(end[1]-end[0])) >= pitch-1e-9,
          "Pitch exceeds terminal spacing")
    da = (abs(begin[1]-begin[0])-pitch)/2
    db = (abs(end[1]-end[0])-pitch)/2
    lateral = mid_b-mid_a
    runout = abs(lateral)
    # Equal-distance offset of the angled centerline at the two miters.
    offset = (math.sqrt(2)-1)*pitch/2 if runout > 1e-9 else 0
    min_straight = num(job["minCoupledStraightMm"])
    samples = job["samples"]
    check(type(samples) is int and 2 <= samples <= 64, "Use 2..64 dogleg samples")
    stubs = job["exitLengthsMm"]
    check(isinstance(stubs, list) and 1 <= len(stubs) <= 12, "Provide 1..12 fanout distances")
    distances = sorted({num(s) for s in stubs})
    for first in distances:
        for last in distances:
            lo, hi = first+da, length-last-db
            straight = hi-lo-runout-2*offset
            if straight < min_straight-1e-9 or straight < 1e-7:
                continue
            for k in range(samples if offset else 1):
                bend = lo+offset+straight*(k+1)/(samples+1)
                paths = []
                for y1, y2 in zip(begin, end):
                    side = 1 if y1 > mid_a else -1
                    u, v = mid_a+side*pitch/2, mid_b+side*pitch/2
                    pts = [(0, y1), (first, y1), (lo, u)]
                    if offset:
                        x = bend-side*math.copysign(offset, lateral)
                        pts.extend([(x, u), (x+runout, v)])
                    pts.extend([(hi, v), (length-last, y2), (length, y2)])
                    out = []
                    for pt in pts:
                        q = point(*pt)
                        if not out or math.dist(q, out[-1]) > 1e-9:
                            out.append(q)
                    paths.append(out)
                yield paths, straight


def solve(board, job):
    geometry_dependency()
    from shapely.geometry import LineString
    from shapely.ops import unary_union

    check(job["schema"] == "easyeda-pair-channel/v1" and board["unit"] == "mm", "Wrong schema/unit")
    face = job["layer"]
    check(type(face) is int and face in (1, 2), "Outer copper only")
    area = polygon(board["board"])
    w, gap, clear = [num(job[k], positive=True) for k in ("widthMm", "gapMm", "clearanceMm")]
    check(isinstance(job["keepouts"], list), "Explicit keepout polygons required")
    edge, skew = num(job["edgeMm"]), num(job["maxSkewMm"])
    check(gap >= clear, "Target gap violates declared clearance")
    copper = {key(c["id"]): c for c in board["copper"]}
    check(len(copper) == len(board["copper"]), "Duplicate copper ID")
    ids = job["paths"]
    check(len(ids) == 2 and all(len(p) == 2 for p in ids)
          and len({i for pair in ids for i in pair}) == 4, "Two distinct terminals per line")
    pads = [[copper[i] for i in path] for path in ids]
    nets = [key(a["net"]) for a, b in pads]
    check(len(set(nets)) == 2 and "N/C" not in nets, "Distinct nets required")
    for (a, b), net in zip(pads, nets):
        check(a["net"] == b["net"] and all(c["kind"] == "pad" and c["layers"] == [face]
              for c in (a, b)), "Same-side SMD pair required")
        check({c["id"] for c in copper.values() if c["net"] == net} == {a["id"], b["id"]},
              "Use an isolated two-terminal job. No existing route, via or branches")
    mode = job["reference"]
    if board["copperLayers"] == [face]:
        check(mode is None and board["schema"] == "easyeda-pair-window/v1"
              and "innerPlanes" not in board and all(c["layers"] == [face] for c in copper.values()),
              "Unknown planar extract")
        mask = None
    elif board["copperLayers"] == [1, 2]:
        check(mode is None, "Supply separate evidence for two-layer return")
        domains(board, {}, {"allowVias": False})
        mask = None
    else:
        check(mode["net"] not in nets and key(mode["net"]), "Invalid reference")
        mask = domains(board, dict(reference=mode, protectedNets=[mode["net"]],
                                   widths=dict.fromkeys(nets, w)), {"allowVias": False})[w][face]
        check(not mask.is_empty, "No adjacent material for requested face")
    check(all(h.get("net") not in nets for h in board["holes"]), "Via on selected pair")
    holes = [shape(h) for h in board["holes"]]
    keep = [polygon(p) for p in job["keepouts"]]
    for c in copper.values():
        check(c["layers"] and set(c["layers"]) <= {1, 2}, "Unmapped copper layer")
    other = [shape(c) for c in copper.values() if face in c["layers"] and c["net"] not in nets]
    fixed = unary_union(other+holes+keep)
    opposite = [unary_union([shape(p) for p in row]) for row in reversed(pads)]
    failures, best, tries = Counter(), None, 0
    for paths, straight in generate(pads, job, w+gap):
        tries += 1
        traces = [LineString(path) for path in paths]
        lengths = [line.length for line in traces]
        delta = abs(lengths[0]-lengths[1])
        spacing = traces[0].distance(traces[1])-w
        if spacing < gap-1e-8 or delta > skew+1e-9:
            failures["spacingOrSkew"] += 1
            continue
        if any(not line.is_simple or not area.covers(line) or
               area.boundary.distance(line) < w/2+edge-1e-9 for line in traces):
            failures["edgeOrSelf"] += 1
            continue
        if mask is not None and any(not mask.covers(line) for line in traces):
            failures["reference"] += 1
            continue
        free = min(obj.distance(t)-w/2 for i, t in enumerate(traces)
                   for obj in (opposite[i], fixed) if not obj.is_empty)
        if free < clear-1e-9:
            failures["obstacle"] += 1
            continue
        grade = (-round(straight, 8), round(delta, 8), -round(free, 8), sum(lengths))
        if best is None or grade < best[0]:
            best = grade, dict(tracks=[dict(net=n, layers=[face], kind="track", width=w, points=p)
                                      for n, p in zip(nets, paths)], lengthsMm=lengths,
                               straightOverlapMm=straight, skewMm=delta,
                               minGapMm=spacing, minToObstacleMm=free)
    return dict(status="CANDIDATE" if best else "BLOCKED", tested=tries, blocked=dict(failures),
                candidate=best[1] if best else None, referenceChecked=mask is not None,
                scope="Straight overlap is common axial centerline outside fans and dogleg, "
                      "including any pad overlap. Fixed-pad DRC and impedance not evaluated.")


if __name__ == "__main__":
    raise SystemExit(run(__doc__, ("board", "job"), solve))
