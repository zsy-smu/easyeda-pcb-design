"""Bounded footprint site filtering and constrained seed construction.

This module ranks allowed poses only. Geometry, port access and group limits
remain authoritative in the placement solver, including the finished seed.
"""
from collections import Counter
import math


def envelope(body, pads, extra=0):
    from shapely.geometry import box

    x, y, u, v = body.bounds
    for pad, geom, radius in pads:
        a, b, c, d = geom.bounds
        delta = radius + pad.get("geometryTolerance", 0)
        x, y = min(x, a - delta), min(y, b - delta)
        u, v = max(u, c + delta), max(v, d + delta)
    return box(x - extra, y - extra, u + extra, v + extra)


def nearby_fixed(fixed, anchors, pose, margin):
    """Broad phase only. Always call separated() on returned components."""
    from shapely.strtree import STRtree

    names = sorted(fixed)
    index = STRtree([envelope(*pose(k, (*anchors[k], 0))) for k in names])

    def nearby(body, pads):
        return (names[i] for i in sorted(index.query(envelope(body, pads, margin + 1e-7))))

    return nearby


def guard_failures(old, new, old_local, new_local, old_sensitive, new_sensitive):
    """Require a Pareto gain against the already routed placement, in mm."""
    failures = []
    eps = 1e-8
    gain = False
    for field in ("lengthMm", "vias", "bends", "nominalCost"):
        delta = new[field] - old[field]
        if delta > eps:
            failures.append(field)
        gain |= delta < -eps
    if old["tightest"] is not None:
        if new["tightest"] is None:
            failures.append("missingMargin")
        else:
            delta = new["tightest"]["extraMm"] - old["tightest"]["extraMm"]
            if delta < -eps:
                failures.append("clearanceMargin")
            gain |= delta > eps
    if new_local > old_local + eps:
        failures.append("weightedPinDistance")
    gain |= new_local < old_local - eps
    if (len(new_sensitive) != len(old_sensitive)
            or any(a > b + eps for a, b in zip(new_sensitive, old_sensitive))):
        failures.append("sensitivePinDistance")
    if not gain and not failures:
        failures.append("noStrictGain")
    return failures


def shortlist(sites, origin, count):
    """Stratify large lists in their stable site order, retaining the initial pose."""
    if count <= 0:
        return []
    if len(sites) <= count:
        return sites
    keep = [origin] if origin in sites else []
    n = count - len(keep)
    if n == 0:
        return keep
    other = [t for t in sites if t != origin]
    keep.extend(other[(2*i+1)*len(other)//(2*n)] for i in range(n))
    return keep


def screen(ids, sites, anchors, budget, viable):
    """Distribute unused checks from small domains to larger ones."""
    remaining = budget
    data = dict(budget=budget, checks=0, parts={})
    screened = {}
    for i, k in enumerate(sorted(ids, key=lambda item: (len(sites[item]), item))):
        options = shortlist(sites[k], (*anchors[k], 0), remaining // (len(ids) - i))
        blocked = Counter()
        legal = []
        for t in options:
            reason = viable(k, t)
            if reason is None:
                legal.append(t)
            else:
                blocked[reason] += 1
        data["parts"][k] = dict(
            allowed=len(sites[k]), examined=len(options), legal=len(legal),
            complete=len(sites[k]) == len(options), rejected=dict(sorted(blocked.items())),
        )
        screened[k] = tuple(legal)
        remaining -= len(options)
        data["checks"] += len(options)
    return screened, data


def subdivide_empty(screened, data, grids, anchors, reachable, viable):
    """Spend only unspent screening checks on explicitly allowed intermediate sites."""
    extra, excluded = {}, {}
    for k, (x, y, dx, nx, ny, angles, divisor) in grids.items():
        if screened[k] or not data["parts"][k]["complete"]:
            continue
        # Existing lattice points and the (possibly off-grid) origin are already tested.
        fresh = {(x + i * dx, y + j * dx, a)
                 for i in range(nx) for j in range(ny) if i % divisor or j % divisor
                 for a in angles}
        fresh.discard((*anchors[k], 0))
        extra[k] = tuple(t for t in sorted(fresh) if reachable(k, t))
        excluded[k] = len(fresh) - len(extra[k])
    if not extra:
        return
    remaining = data["budget"] - data["checks"]
    found, second = screen(sorted(extra), extra, anchors, remaining, viable)
    data["checks"] += second["checks"]
    for k, sites in found.items():
        screened[k] = sites
        part, added = data["parts"][k], second["parts"][k]
        part["subdivision"] = dict(added, pitchMm=grids[k][2], divisor=grids[k][-1],
                                   excludedByPinLimit=excluded[k])
        for key in ("allowed", "examined", "legal"):
            part[key] += added[key]
        part["excludedByPinLimit"] += excluded[k]
        part["complete"] = added["complete"]
        part["rejected"] = dict(sorted((Counter(part["rejected"]) + Counter(added["rejected"])).items()))


def assign(ids, sites, rank, compatible, limit):
    """Smallest domain first, with backtracking bounded in assignments."""
    order = sorted(ids, key=lambda k: (len(sites[k]), k))
    domains = {k: sorted(sites[k], key=lambda t: (rank(k, t), t)) for k in order}
    picked = {}
    tried = 0

    def visit(index):
        nonlocal tried
        if index == len(order):
            return tuple(picked[k] for k in ids)
        k = order[index]
        for t in domains[k]:
            if tried >= limit:
                break
            tried += 1
            if not compatible(k, t, picked):
                continue
            picked[k] = t
            state = visit(index + 1)
            if state is not None:
                return state
            del picked[k]
        return None

    answer = visit(0)
    return answer, tried
