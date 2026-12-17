"""Remove a short dogleg by moving one proposed via, with mandatory group replay."""
from copy import deepcopy
import math

from plan_local_route import compact, result, simple_paths

EPS = 1e-8


def proposals(row, grid):
    """Extend the penultimate straight to the via's X or Y, or stop at the elbow."""
    from shapely.geometry import LineString

    def smooth(pts):
        if len(pts) < 2 or not LineString(pts).is_simple:
            return False
        vectors = [(q[0] - p[0], q[1] - p[1]) for p, q in zip(pts, pts[1:])]
        return (all(math.hypot(x, y) > EPS for x, y in vectors)
                and all(x*u + y*v > 0 for (x, y), (u, v) in zip(vectors, vectors[1:])))

    for idx, via in enumerate(row["vias"]):
        old = via["x"], via["y"]
        limit = min(2 * grid, via["diameter"] / 2)
        left, right = [t["points"] for t in row["tracks"][idx:idx+2]]
        for reverse in (False, True):
            head, tail = (right[::-1], left[::-1]) if reverse else (left, right)
            if len(head) < 3:
                continue
            a, b = head[-3:-1]
            dx, dy = b[0] - a[0], b[1] - a[1]
            if min(abs(dx), abs(dy), abs(abs(dx) - abs(dy))) > EPS:
                continue
            targets = []
            for axis, delta in enumerate((dx, dy)):
                if abs(delta) <= EPS:
                    continue
                factor = (old[axis] - a[axis]) / delta
                if factor > 0:
                    targets.append((a[0] + factor*dx, a[1] + factor*dy))
            targets.append(tuple(b))
            for dest in dict.fromkeys(targets):
                if not EPS < math.dist(dest, old) <= limit + EPS:
                    continue
                first = compact(head[:-2] + [list(dest)])
                if not smooth(first):
                    continue
                for path in simple_paths(dest, tail[min(len(tail)-1, 2)]):
                    second = compact([list(pt) for pt in path] + tail[3:])
                    if len(first) + len(second) >= len(head) + len(tail) or not smooth(second):
                        continue
                    new = deepcopy(row)
                    tracks = new["tracks"]
                    new["vias"][idx].update(x=dest[0], y=dest[1])
                    tracks[idx]["points"], tracks[idx + 1]["points"] = (
                        (second[::-1], first[::-1]) if reverse else (first, second)
                    )
                    metrics = result(dict(row, width=row["requestedWidth"]), "CANDIDATE",
                                     tracks, new["vias"], row["expanded"], None)["metrics"]
                    if (metrics["non45Segments"] or metrics["bends"] >= row["metrics"]["bends"]
                            or metrics["lengthMm"] > row["metrics"]["lengthMm"] + EPS):
                        continue
                    new.update(method="via-alignment", metrics=metrics)
                    yield new, dict(index=idx, fromXY=list(old), toXY=list(dest))


def align(done, grid, attempts, limit, improvements, check):
    """Every proposed replacement is private until full physical replay succeeds."""
    start = len(attempts)
    rows = [r for n in sorted(done) for r in done[n]]
    if not limit or not any(r["vias"] for r in rows):
        return
    before = check(rows)
    for i, old in enumerate(rows):
        if len(attempts) - start >= limit:
            break
        group = done[old["net"]]
        if not old["vias"] or any("junction" in r for r in group):
            continue
        for new, move in proposals(old, grid):
            if len(attempts) - start >= limit:
                break
            event = dict(id=old["id"], net=old["net"], method="via-alignment",
                         movedVia=move, expanded=0, polish=True, blockers=[], reason=None)
            attempts.append(event)
            try:
                after = check(rows[:i] + [new] + rows[i+1:])
            except ValueError as exc:
                event["reason"] = str(exc)
                continue
            if (after["vias"] != before["vias"] or after["bends"] >= before["bends"]
                    or after["lengthMm"] > before["lengthMm"] + EPS
                    or after["tightest"]["extraMm"] + EPS < before["tightest"]["extraMm"]):
                event["reason"] = "metric_guard"
                continue
            group[group.index(old)] = rows[i] = new
            improvements.append(dict(id=old["id"], net=old["net"], movedVia=move,
                                     before=before, after=after))
            before = after
            break
