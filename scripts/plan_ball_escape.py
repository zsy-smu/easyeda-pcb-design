"""Assign diagonal dogbones to a selected ball group with bounded conflict search."""
import math
from collections import Counter
from build_ground_plane import polygon, shape
from pcb_study import check, key, num, run
from check_copper_connectivity import geometry_dependency
from plan_board_routes import GEOMETRY, FOUR


def solve(board, job):
    geometry_dependency()
    from shapely import Point, LineString, union_all, STRtree
    stack = board["copperLayers"]
    check(job["schema"] == "easyeda-ball-escape/v1" and board["unit"] == "mm" and
          (board["schema"], stack) in [(GEOMETRY, [1, 2]), (FOUR, [1, 15, 16, 2])], "Unsupported board")
    face = job["layer"]
    check(type(face) is int and face in (1, 2), "SMD face")
    dx, width, via, drill, gap, edge, hole, ring = (num(job[k], positive=True) for k in
        ("halfPitchMm", "widthMm", "viaMm", "drillMm", "clearanceMm", "edgeMm", "holeGapMm", "minRingMm"))
    check(width <= via and via >= drill+2*ring-1e-9, "Insufficient annular ring")
    ids, budget = job["padIds"], job["maxTrials"]
    check(1 <= len(ids) <= 128 and len(set(ids)) == len(ids) and type(budget) is int
          and 1 <= budget <= 100000, "Pad or search limit")
    lookup = {key(o["id"]): o for o in board["copper"]}
    check(len(lookup) == len(board["copper"]) and all(o["layers"] and set(o["layers"]) <= {1, 2}
          for o in lookup.values()), "Invalid copper inventory")
    items = list(lookup.values())+board["holes"]
    geoms = [shape(c) for c in items]
    tree = STRtree(geoms)
    area = polygon(board["board"])
    avoid = union_all([polygon(k) for k in job["keepouts"]])
    reasons, pools = Counter(), {}
    for ident in ids:
        pad = lookup[ident]
        check(pad["kind"] == "pad" and pad["layers"] == [face] and key(pad["net"]) not in ("NC", "N/C"),
              "Selected ball must have a signal and one face")
        pools[ident] = []
        x, y = pad["x"], pad["y"]
        for i, j in ((1, 1), (-1, 1), (-1, -1), (1, -1)):
            pt = (x+dx*i, y+dx*j)
            land = Point(pt).buffer(via/2, quad_segs=64)
            lead = LineString([(x, y), pt]).buffer(width/2, quad_segs=64)
            copper = land.union(lead)
            if (not area.covers(copper) or area.boundary.distance(copper) < edge or
                    (not avoid.is_empty and copper.distance(avoid) < gap)):
                reasons["edgeOrKeepout"] += 1
                continue
            for m in tree.query(copper.buffer(max(gap, hole)).envelope):
                obj = items[m]
                if m >= len(lookup):
                    if geoms[m].distance(copper) < max(hole, gap)-1e-9:
                        reasons["drill"] += 1
                        break
                elif geoms[m].distance(land) < gap-1e-9:
                    reasons["landOrViaInPad"] += 1
                    break
                elif obj["id"] != ident and face in obj["layers"] and geoms[m].distance(lead) < gap-1e-9:
                    reasons["trace"] += 1
                    break
            else:
                pools[ident].append((pt, copper))
    trials = 0

    def visit(todo, done):
        nonlocal trials
        if not todo:
            return done
        k = min(todo, key=lambda i: (len(todo[i]), i))
        for pt, geom in todo[k]:
            if trials >= budget:
                break
            trials += 1
            remaining = {t: [(p, g) for p, g in pool if g.distance(geom) >= gap-1e-9 and
                             math.dist(p, pt) >= drill+hole-1e-9] for t, pool in todo.items() if t != k}
            if all(remaining.values()):
                solution = visit(remaining, {**done, k: pt})
                if solution:
                    return solution
        return None

    chosen = visit(pools, {})
    candidate = None
    if chosen:
        candidate = []
        for k in ids:
            pad, (x, y) = lookup[k], chosen[k]
            candidate.append(dict(padId=k, net=pad["net"], viaXY=[x, y], viaMm=via, drillMm=drill,
                                  layer=face, widthMm=width, points=[[pad["x"], pad["y"]], [x, y]]))
    return dict(status="CANDIDATE" if chosen else "BLOCKED", tested=trials, rejected=dict(reasons),
                choices={i: len(p) for i, p in pools.items()}, budgetHit=not chosen and trials >= budget,
                candidate=candidate, requiresPlaneRebuild=len(stack) == 4,
                scope="Outer copper only. Verify annuli, plane antipads, reference cuts and native DRC after refill.")


if __name__ == "__main__":
    raise SystemExit(run(__doc__, ("board", "job"), solve))
