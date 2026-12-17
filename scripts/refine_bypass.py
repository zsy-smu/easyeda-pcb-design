"""Move one unlocked two-pad bypass locally and reconnect three fixed anchors."""
import itertools
import math
from collections import Counter
from build_ground_plane import polygon, shape
from check_copper_connectivity import geometry_dependency, number
from pcb_study import check, key, num, run
from plan_board_routes import GEOMETRY, FOUR

EPS = 1e-5


def xy(p):
    return number(p["x"]), number(p["y"])


def choices(a, b):
    """All shortest monotone 45-degree elbows, including the straight case."""
    dx, dy = (y-x for x, y in zip(a, b))
    step = min(abs(dx), abs(dy))
    if step < EPS or abs(abs(dx)-abs(dy)) < EPS:
        yield [a, b]
        return
    vx, vy = math.copysign(step, dx), math.copysign(step, dy)
    yield [a, (a[0]+vx, a[1]+vy), b]
    yield [a, (b[0]-vx, b[1]-vy), b]


def chain(copper, path, face):
    pad, anchor = copper[path["pad"]], copper[path["anchor"]]
    check(pad["net"] == anchor["net"] and face in anchor["layers"], "Anchor net or face mismatch")
    pts, width = [xy(pad)], None
    for i in path["replace"]:
        tr = copper[i]
        check(tr["kind"] == "track" and tr["layers"] == [face] and tr["net"] == pad["net"],
              "Unrelated track " + i)
        w = num(tr["width"], positive=True)
        check(width is None or width == w, "Taper or changing gauge requires manual review")
        width = w
        seg = tr["points"]
        if math.dist(seg[0], pts[-1]) > EPS:
            seg = seg[::-1]
        check(math.dist(seg[0], pts[-1]) <= EPS, "Broken or misordered chain")
        pts.extend(seg[1:])
    check(width and math.dist(pts[-1], xy(anchor)) <= 0.00025, "Chain misses anchor")
    return dict(kind="track", net=pad["net"], layers=[face], width=width, points=pts)


def metrics(tracks):
    lengths = [sum(map(math.dist, t["points"], t["points"][1:])) for t in tracks]
    return dict(totalMm=sum(lengths), pinMm=lengths[0], feedMm=lengths[1],
                returnMm=lengths[2], bends=sum(len(t["points"])-2 for t in tracks))


def solve(board, job):
    geometry_dependency()
    from shapely.geometry import box, Point
    from shapely import STRtree

    check(job["schema"] == "easyeda-bypass-refine/v1" and board["unit"] == "mm" and
          (board["schema"], board["copperLayers"]) in [(GEOMETRY, [1, 2]), (FOUR, [1, 15, 16, 2])],
          "Require normalized two- or four-layer board")
    check((job["sourceRevision"], job["pcbUuid"]) == (key(board["sourceRevision"]), key(board["pcbUuid"])),
          "Wrong board or source revision")
    cid = key(job["move"])
    part = board["placements"][cid]
    check(len([p for p in board["placements"].values() if p["ref"] == job["ref"]]) == 1,
          "Ambiguous component identity")
    face = part["layer"]
    check(face in (1, 2) and part["locked"] is False and part["ref"] == key(job["ref"]),
          "Wrong or locked component")
    copper = {key(c["id"]): c for c in board["copper"]}
    check(len(copper) == len(board["copper"]), "Duplicate IDs")
    pads = [i for i, c in copper.items() if c.get("componentId") == cid]
    check(len(pads) == 2 and all(copper[i]["kind"] == "pad" and copper[i]["layers"] == [face]
          and copper[i]["ref"] == part["ref"] for i in pads), "Two same-side pads required")
    paths = [job[k] for k in ("pin", "feed", "return")]
    roles = [p["pad"] for p in paths]
    check(set(roles) == set(pads) and roles[0] == roles[1], "Specify rail and return pads")
    nets = [key(copper[i]["net"]) for i in roles[1:]]
    check(len(set(nets)) == 2 and nets == [job["railNet"], job["returnNet"]], "Polarity mismatch")
    ids = pads + [i for p in paths for i in p["replace"]]
    anchors = [copper[p["anchor"]] for p in paths]
    check(len(set(ids)) == len(ids) and not set(ids).intersection(p["anchor"] for p in paths),
          "Duplicate object or moving anchor")
    check([c["kind"] for c in anchors] == ["pad", "circle", "circle"], "Expected pin and two vias")
    drills = {h["id"]: h for h in board["holes"]}
    check(len(drills) == len(board["holes"]), "Duplicate holes")
    for via in anchors[1:]:
        drill = drills[via["id"]+":drill"]
        check(drill["plated"] is True and drill["net"] == via["net"] and
              math.dist(xy(drill), xy(via)) < EPS and drill["diameter"] < via["diameter"],
              "Cannot establish plated anchor")
    old = [chain(copper, p, face) for p in paths]
    check(all(shape(a).covers(Point(t["points"][-1])) for a, t in zip(anchors, old)),
          "Track endpoint outside terminal")
    baseline = metrics(old)
    edge, clearance, drill_gap, body_gap = (num(job[k]) for k in
                    ("edgeMm", "clearanceMm", "holeToPadMm", "bodyGapMm"))
    check(clearance > 0, "Nonzero clearance required")
    step, radius = num(job["stepMm"], positive=True), num(job["radiusMm"])
    check(radius/step <= 20, "Site budget exceeded")
    extra = num(job["maxExtraBends"])
    check(extra.is_integer(), "Whole bend count required")
    max_return = num(job["maxReturnMm"])
    region = polygon(board["board"])
    origin = [number(v) for v in part["origin"]]
    check(len(origin) == 2, "Missing origin")
    bw, bh = [num(v, positive=True) for v in job["bodySizeMm"]]
    keepouts = [polygon(k) for k in job["keepouts"]]
    fixed = [c for i, c in copper.items() if i not in ids and face in c["layers"]]
    objects = fixed+list(drills.values())
    shapes = [shape(c) for c in objects]
    tree = STRtree(shapes)
    targets = {a["id"] for a in anchors}
    target_holes = {a["id"]+":drill" for a in anchors[1:]}
    # Replacement must not strand a branch. Conservative for pours and teardrops.
    for item in ids:
        geom = shape(copper[item])
        for idx in tree.query(geom, predicate="intersects"):
            c = objects[idx]
            if c["net"] == copper[item]["net"] and c["id"] not in targets | target_holes:
                raise ValueError("Unlisted attached same-net copper " + c["id"])

    guard = None
    if "access" in job:
        from bypass_access import access_guard
        guard = access_guard(job, copper, ids, face, region, keepouts, fixed, objects, shapes, tree)
        weight = num(job["access"]["congestionPenaltyMm"])
        increase = num(job["access"]["maxOccupancyIncrease"])
        baseline["access"] = guard([(c["net"], shape(c)) for c in [copper[p] for p in pads]+old])

    def problem(part_pads, tracks, at, trial=None):
        x, y = at
        body = box(x-bw/2, y-bh/2, x+bw/2, y+bh/2)
        if not region.covers(body) or any(body.distance(k) <= body_gap for k in keepouts):
            return "body"
        for idx in tree.query(body.buffer(body_gap)):
            if objects[idx]["kind"] == "pad" and body.distance(shapes[idx]) <= body_gap:
                return "bodyPad"
        prior = []
        part_pads = list(part_pads)
        for c in [*part_pads, *tracks]:
            g = shape(c)
            if not region.covers(g) or g.distance(region.boundary)+1e-8 < edge:
                return "edge"
            if any(g.intersects(k) for k in keepouts):
                return "keepout"
            for net, prev in prior:
                if c["net"] != net and g.distance(prev)+1e-8 < clearance:
                    return "internal"
            prior.append((c["net"], g))
            for idx in tree.query(g.buffer(max(clearance, drill_gap)).envelope):
                f = objects[idx]
                d = g.distance(shapes[idx])
                if idx >= len(fixed) and c["kind"] == "pad" and (d <= 0 or d+1e-8 < drill_gap):
                    return "padHole"
                if f["net"] != c["net"]:
                    if d+1e-8 < clearance:
                        return "clearance"
                elif d <= 0 and (c["kind"] == "pad" or f["id"] not in targets | target_holes):
                    return "unplannedContact"
        rail_pad = next(g for n, g in prior[:2] if n == nets[0])
        if prior[2][1].intersection(prior[3][1]).difference(rail_pad).area > 1e-10:
            return "sharedOutsidePad"
        if guard and trial is not None:
            before = baseline["access"]
            after = guard(prior)
            trial["access"] = after
            if any(set(a)-set(after["exitsDeg"][i]) for i, a in before["exitsDeg"].items()):
                return "lostEscape"
            if after["blockedFraction"] > before["blockedFraction"]+increase+1e-10:
                return "congestion"
        return None

    check(problem([copper[p] for p in pads], old, origin) is None, "Baseline violates supplied local rules")
    size = int(radius/step+1e-9)
    best, rejected, sites, tested = None, Counter(), 0, 0
    for i, j in itertools.product(range(-size, size+1), repeat=2):
        dx, dy = i*step, j*step
        if not (0 < math.hypot(dx, dy) <= radius+1e-9):
            continue
        sites += 1
        at = [origin[0]+dx, origin[1]+dy]
        moved = {p: dict(copper[p], x=copper[p]["x"]+dx, y=copper[p]["y"]+dy) for p in pads}
        variants = [choices(xy(moved[p]), t["points"][-1]) for p, t in zip(roles, old)]
        for routes in itertools.product(*variants):
            tested += 1
            trials = [dict(t, points=r) for t, r in zip(old, routes)]
            m = metrics(trials)
            if (m["totalMm"] >= baseline["totalMm"]-EPS or m["pinMm"] > baseline["pinMm"]+EPS
                    or m["feedMm"] > baseline["feedMm"]+EPS
                    or m["returnMm"] > min(max_return, baseline["returnMm"])+EPS or m["bends"] > baseline["bends"]+extra):
                rejected["limitsOrNoGain"] += 1
                continue
            why = problem(moved.values(), trials, at, m)
            if why:
                rejected[why] += 1
                continue
            rank = m["totalMm"]
            if guard:
                rank += weight*(m["access"]["blockedFraction"]-baseline["access"]["blockedFraction"])
                if rank >= baseline["totalMm"]-EPS:
                    rejected["weightedCost"] += 1
                    continue
            grade = (round(rank, 6), m["bends"], m["returnMm"], math.hypot(dx, dy))
            if best is None or grade < best[0]:
                best = grade, dict(origin=at, tracks=trials, metrics=m, replace=ids[2:],
                                   component=cid, ref=part["ref"], deltaMm=[dx, dy])
    return dict(status="CANDIDATE" if best else "RETAINED", baseline=baseline,
                sites=sites, tested=tested, rejected=dict(rejected), candidate=best[1] if best else None,
                scope="Three centerline lengths, frozen pin and vias. Assembly limited to provided "
                      "centered body box and keepouts. No loop inductance, PI or native DRC result.")


if __name__ == "__main__":
    raise SystemExit(run(__doc__, ("board", "job"), solve))
