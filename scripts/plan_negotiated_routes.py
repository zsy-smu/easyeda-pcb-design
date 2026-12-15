"""Resolve conflicts among explicit two-layer point-to-point signal routes offline."""

import argparse
from collections import Counter
from itertools import combinations
import math
from pathlib import Path
import sys

from build_ground_plane import polygon
from check_copper_connectivity import geometry_dependency, number
from check_layout import load_document, write_report
from check_project_handoff import InputError
from plan_local_route import core
from plan_route_group import reserve, try_connection, validate_group

INPUT = "easyeda-negotiated-routing-input/v1"
# Same candidate contract as the joint router, including selectedPose and groupMove.
SCHEMA = "easyeda-joint-route-report/v1"
EPS = 1e-8


def require(ok, reason):
    if not ok:
        raise InputError(reason)


def bound(n, lo, hi):
    require(type(n) is int and lo <= n <= hi, f"Expected integer in [{lo}, {hi}]")
    return n


def validate(board, req, *, batch=False):
    fields = set(
        "schema pcbUuid sourceRevision protectedNets connections rules maxAttempts maxExpandedTotal maxViasPerConnection".split()
    )
    require(
        fields <= req.keys() <= fields | {"viaProbeCost", "reserveMarginMm"} and req["schema"] == INPUT,
        f"Expected {INPUT} fields",
    )
    for k in ("sourceRevision", "pcbUuid"):
        require(
            isinstance(req[k], str) and req[k].strip() and req[k] == board[k], "Stale or missing " + k
        )
    require(
        board["unit"] == "mm" and all(type(v) is int for v in board["copperLayers"]),
        "Expected mm and integer layer IDs",
    )
    require(
        not board.get("keepouts"), "Supply all keepouts explicitly in rules, not a second board field"
    )
    jobs, rules = validate_group(board, dict(req, schema="easyeda-route-group-input/v1"), **({"limit":128} if batch else {}))
    required = set(
        "grid edgeClearance viaDiameter viaHole viaCost maxExpanded allowVias keepouts npthClearance viaDrillToSmdClearance viaHoleToHoleClearance clearanceByNet".split()
    )
    require(
        required <= rules.keys() <= required | {"maxGridNodes", "preferSimple45", "gridHeuristic"},
        "Missing or unsupported rule",
    )
    bound(len(jobs), 1 if batch else 2, 128 if batch else 12)
    bound(req["maxAttempts"], 1, 1024 if batch else 256)
    bound(req["maxExpandedTotal"], 1, 2_000_000)
    bound(rules["maxExpanded"], 1, 200_000)
    bound(rules.get("maxGridNodes", 2_000_000), 1, 5_000_000)
    cap = bound(req["maxViasPerConnection"], 0, 32)
    require(
        type(rules["allowVias"]) is bool and rules["allowVias"] == bool(cap),
        "Via cap and allowVias disagree",
    )
    if "viaProbeCost" in req:
        require(
            cap and number(req["viaProbeCost"], True) < number(rules["viaCost"], True),
            "Probe needs permission and a lower positive search cost",
        )
    guarded = req["protectedNets"]
    require(
        isinstance(guarded, list) and all(isinstance(n, str) and n.strip() for n in guarded),
        "Explicit protectedNets required",
    )
    nets = {j["net"] for j in jobs}
    require(
        len(nets) == len(jobs) and not nets.intersection(guarded) and "NC" not in nets,
        "Distinct named, unprotected signals only",
    )
    ids = [o["id"] for o in board["copper"] + board["holes"]]
    require(
        len(ids) == len(set(ids)) and all(isinstance(i, str) and i.strip() for i in ids),
        "Duplicate or missing object ID",
    )
    for o in board["copper"]:
        require(len(o["layers"]) == len(set(o["layers"])), "Duplicate layer")
        require(o["net"] is None or (isinstance(o["net"], str) and o["net"].strip()), "Bad net identity")
    for h in board["holes"]:
        require(type(h["plated"]) is bool, "Hole plating must be explicit")
    for k in ("edgeClearance", "npthClearance", "viaDrillToSmdClearance", "viaHoleToHoleClearance"):
        require(number(rules[k]) >= 0, "Negative gap")
    require(number(rules["viaDiameter"], True) > number(rules["viaHole"], True), "Via has no annulus")
    for keep in rules["keepouts"]:
        require(number(keep["clearance"]) >= 0, "Negative keepout gap")
    pads = {o["id"]: o for o in board["copper"] if o["kind"] == "pad"}
    for job in jobs:
        number(job["width"], True)
        require(job["net"].strip() and job["id"].strip(), "Empty id or net")
        for key in ("fromPadId", "toPadId"):
            require(
                job[key] in pads and pads[job[key]]["net"] == job["net"],
                "Endpoint must be a physical pad on the specified net",
            )
    # Additive only. Never mutate the caller's rule set or shrink a physical feature.
    margin = number(req.get("reserveMarginMm", 0))
    require(margin >= 0, "Negative reserve")
    if margin:
        rules = dict(
            rules,
            clearanceByNet={k: v + margin for k, v in rules["clearanceByNet"].items()},
            keepouts=[dict(o, clearance=o["clearance"] + margin) for o in rules["keepouts"]],
        )
        for k in ("edgeClearance", "npthClearance", "viaDrillToSmdClearance", "viaHoleToHoleClearance"):
            rules[k] += margin
    return jobs, rules


def occupied(route):
    """Each primitive carries face(s), exact center geometry, copper radius and drill radius."""
    from shapely.geometry import Point, LineString

    items = []
    for t in route["tracks"]:
        for a, b in zip(t["points"], t["points"][1:]):
            items.append(((t["layer"],), LineString([a, b]), t["width"] / 2, 0))
    for v in route["vias"]:
        items.append(((1, 2), Point(v["x"], v["y"]), v["diameter"] / 2, v["hole"] / 2))
    return items


def collisions(routes, rules):
    """One conflict edge per pair. Prefer the longest parallel overlap as the split witness."""
    gaps = rules["clearanceByNet"]
    groups = [occupied(r) for r in routes]
    hits = {}
    for i, j in combinations(range(len(routes)), 2):
        gap = max(gaps[routes[i]["net"]], gaps[routes[j]["net"]])
        for a in groups[i]:
            for b in groups[j]:
                if not set(a[0]).intersection(b[0]):
                    continue
                d = a[1].distance(b[1])
                need = a[2] + b[2] + gap
                if a[3] and b[3]:
                    need = max(need, a[3] + b[3] + rules["viaHoleToHoleClearance"])
                if d > need + EPS:
                    continue
                hit = dict(distance=d, required=need, overlap=0)
                if not a[3] and not b[3]:
                    hit.update(shared_span(a[1], b[1]))
                    hit["layer"] = a[0][0]
                if (i, j) not in hits or hit["overlap"] > hits[i, j]["overlap"]:
                    hits[i, j] = hit
    return hits


def shared_span(a, b):
    """Project two parallel segments onto their common direction, clipping to the overlap."""
    if min(a.length, b.length) <= EPS:
        return {}
    p, q = a.coords
    u, v = b.coords
    dx, dy = (q[0] - p[0]) / a.length, (q[1] - p[1]) / a.length
    if abs((v[0] - u[0]) * dy - (v[1] - u[1]) * dx) > EPS:
        return {}
    t = sorted((x - p[0]) * dx + (y - p[1]) * dy for x, y in (u, v))
    start, end = max(0, t[0]), min(t[1], a.length)
    if end - start <= EPS:
        return {}
    delta = (u[1] - p[1]) * dx - (u[0] - p[0]) * dy
    return dict(overlap=end - start, axis=(dx, dy), normal=(-dy, dx), delta=delta, origin=p, start=start)


def shadow(hit, side, job, layer, sign):
    """Move a temporary obstacle away by half the missing spacing. Never move physical copper."""
    dx, dy = hit["axis"]
    nx, ny = hit["normal"]
    x, y = hit["origin"]
    offset = (hit["delta"] if side == 0 else 0) + sign * (1 - 2 * side) * (
        hit["required"] - hit["distance"]
    ) / 2
    # Trim the ends to leave room for the approach to the shared corridor.
    trim = min(hit["required"], hit["overlap"] / 4)
    points = [
        [x + dx * t + nx * offset, y + dy * t + ny * offset]
        for t in (hit["start"] + trim, hit["start"] + hit["overlap"] - trim)
    ]
    return dict(kind="track", net=job["net"], layers=[layer], width=job["width"], points=points)


def verify_bundle(board, req, routes):
    """Rebuild the physical obstacles without any search-only shadows. Validate the emitted polylines."""
    jobs, rules = validate(board, req)
    return verify_paths(board, jobs, rules, routes, req["maxViasPerConnection"], req.get("reserveMarginMm", 0))


def verify_paths(board, jobs, rules, routes, cap, reserve_mm=0, *, starts=None):
    """Replay prevalidated jobs, including several edges on one ordinary net."""
    require(len(jobs) == len(routes), "Only a full set can be verified")
    area = polygon(board["board"])
    gaps = rules["clearanceByNet"]
    pads = {o["id"]: o for o in board["copper"] if o["kind"] == "pad"}
    copper = [(o, *core(o)) for o in board["copper"]]
    holes = [(o, *core(o)) for o in board["holes"]]
    keep = [(o, *core(o)) for o in rules["keepouts"]]
    drills = [(o["id"], g, r) for o, g, r in holes]
    vias = segments = 0
    lengths = []
    closest = None

    def measure(actual, minimum, kind, target):
        nonlocal closest
        slack = actual - minimum
        require(slack >= 0 if kind == "Board edge" else slack > EPS, kind + " conflict")
        if closest is None or slack < closest["extraMm"]:
            closest = dict(
                net=net,
                layers=list(layers),
                primitive=idx,
                against=target,
                kind=kind,
                gapMm=actual,
                requiredMm=minimum,
                extraMm=slack,
            )

    def point(p):
        x, y = p
        return number(x), number(y)

    for j, r in zip(jobs, routes):
        net = j["net"]
        require(
            r["status"] == "CANDIDATE"
            and r["unit"] == "mm"
            and r["sourceRevision"] == board["sourceRevision"]
            and not r["widthFallbackUsed"]
            and r["requestedWidth"] == j["width"]
            and all(r[k] == j[k] for k in ("id", "net", "fromPadId", "toPadId")),
            "Connection identity or requested width mismatch",
        )
        a, b = [pads[j[k]] for k in ("fromPadId", "toPadId")]
        if starts and j["id"] in starts:
            a = starts[j["id"]]
        last = (a["x"], a["y"])
        tracks = r["tracks"]
        require(
            tracks
            and len(tracks) == len(r["vias"]) + 1
            and len(r["vias"]) <= cap,
            "Via count or continuity mismatch",
        )
        for i, t in enumerate(tracks):
            face = t["layer"]
            pts = t["points"]
            require(
                type(face) is int
                and face in (1, 2)
                and t["net"] == net
                and number(t["width"], True) == j["width"]
                and len(pts) >= 2
                and point(pts[0]) == last,
                "Bad track, width or endpoint",
            )
            if i == 0:
                require(face in a["layers"], "Invalid starting layer")
            else:
                v = r["vias"][i - 1]
                require(
                    face != tracks[i - 1]["layer"]
                    and v["net"] == net
                    and point((v["x"], v["y"])) == last
                    and number(v["hole"], True) == rules["viaHole"]
                    and number(v["diameter"], True) == rules["viaDiameter"],
                    "Invalid layer change or via geometry",
                )
                vias += 1
            for p, q in zip(pts, pts[1:]):
                require(point(p) != point(q), "Zero length segment")
                lengths.append(math.dist(p, q))
                segments += 1
            last = point(pts[-1])
        require(last == (b["x"], b["y"]) and face in b["layers"], "Invalid ending pad or layer")

        def gap(o):
            return max(gaps[net], gaps[o["net"] or "NC"])

        for idx, (layers, c, rad, drill) in enumerate(occupied(r)):
            require(area.covers(c), "Outside board")
            measure(c.distance(area.boundary) - rad, rules["edgeClearance"], "Board edge", "outline")
            for o, g, radius in copper:
                tol = o.get("geometryTolerance", 0)
                if drill and o["kind"] == "pad" and len(o["layers"]) == 1:
                    measure(
                        c.distance(g) - drill - radius - tol,
                        rules["viaDrillToSmdClearance"],
                        "Via drill to SMD",
                        o["id"],
                    )
                if o["net"] != net and set(layers).intersection(o["layers"]):
                    measure(c.distance(g) - rad - radius - tol, gap(o), "Copper", o["id"])
            for o, g, radius in holes:
                if not o["plated"] or o["net"] != net:
                    clearance = gap(o) if o["plated"] else rules["npthClearance"]
                    measure(c.distance(g) - rad - radius, clearance, "Hole", o["id"])
            for k, (o, g, radius) in enumerate(keep):
                measure(c.distance(g) - rad - radius, o["clearance"], "Keepout", o.get("id", k))
            if drill:
                for ident, g, radius in drills:
                    measure(
                        c.distance(g) - drill - radius,
                        rules["viaHoleToHoleClearance"],
                        "Drill pair",
                        ident,
                    )
                drills.append((f"{net}:primitive:{idx}", c, drill))
        # Deliberately do not reuse the conflict graph. Replay complete centerlines
        # and annuli into this separate inventory for all later nets.
        owned = reserve(dict(copper=[], holes=[]), r)
        copper.extend((obj, *core(obj)) for obj in owned["copper"])
    length = math.fsum(lengths)
    return dict(
        lengthMm=length,
        vias=vias,
        segments=segments,
        bends=segments - len(routes) - vias,
        nominalCost=length + vias * rules["viaCost"],
        tightest=closest,
        reserveMarginMm=reserve_mm,
    )


def solve(board, req):
    geometry_dependency()
    requested, rules = validate(board, req)
    # Canonical indexing keeps the initial probes, pair orientation and obstacle
    # insertion order independent of the caller's JSON array order.
    jobs = sorted(requested, key=lambda job: job["net"])
    pad_layers = {o["id"]: len(o["layers"]) for o in board["copper"] if o["kind"] == "pad"}
    fixed_ends = [sum(pad_layers[j[key]] == 1 for key in ("fromPadId", "toPadId")) for j in jobs]
    attempts = []
    history = []
    expanded = 0
    limited = False
    routes = []

    def finish(reason=None):
        if reason is None:
            ordered = {r["id"]: r for r in routes}
            result = [ordered[j["id"]] for j in requested]
            metrics = verify_bundle(board, req, result)
            status = "CANDIDATE"
        else:
            result = []
            metrics = None
            status = "INCOMPLETE" if limited else "BLOCKED"
        return dict(
            schema=SCHEMA,
            algorithm="negotiated/v1",
            status=status,
            reason=reason,
            pcbUuid=board["pcbUuid"],
            sourceRevision=board["sourceRevision"],
            planningOnly=True,
            sourceHashMatches=board.get("sourceHashMatches"),
            selectedPose="original" if metrics else None,
            groupMove=None,
            requested=len(jobs),
            connections=result,
            metrics=metrics,
            attempts=attempts,
            expansions=expanded,
            conflicts=history,
            scope="Offline signal candidates only. Verify against current native board, reference paths, pours, drills and DRC. No optimality or feasibility proof.",
        )

    def trial(idx, snapshot, stage, cost=None):
        nonlocal expanded, limited
        if len(attempts) >= req["maxAttempts"] or expanded >= req["maxExpandedTotal"]:
            limited = True
            return None
        budget = min(rules["maxExpanded"], req["maxExpandedTotal"] - expanded)
        actual = rules["viaCost"] if cost is None else cost
        row = try_connection(snapshot, dict(rules, maxExpanded=budget, viaCost=actual), jobs[idx])
        expanded += row["expanded"]
        reason = row["reason"]
        if len(row["vias"]) > req["maxViasPerConnection"]:
            reason = "via_cap"
        limited |= reason == "budget_exhausted"
        attempts.append(
            dict(
                connection=row["id"],
                stage=stage,
                viaSearchCost=actual,
                expanded=row["expanded"],
                reason=reason,
                viaCount=len(row["vias"]),
            )
        )
        return row if row["status"] == "CANDIDATE" and not reason else None

    def route(idx, snapshot, stage):
        candidate = trial(idx, snapshot, stage)
        if candidate is None and "viaProbeCost" in req:
            candidate = trial(idx, snapshot, stage + "-via-probe", req["viaProbeCost"])
        return candidate

    for i in range(len(jobs)):
        r = route(i, board, "independent")
        if not r:
            return finish("individual_search_failed")
        routes.append(r)

    # Validate all generated identifiers, even for a conflict-free seed.
    def without(skip):
        snapshot = board
        for k, r in enumerate(routes):
            if k not in skip:
                snapshot = reserve(snapshot, r)
        return snapshot

    without(set())

    def repair(pair, hit, degree):
        # Preserve tightly constrained short runs; a longer run may have more room to shift.
        order = sorted(
            pair,
            key=lambda n: (degree[n], -fixed_ends[n], routes[n]["metrics"]["lengthMm"], n),
            reverse=True,
        )
        # Do not buy two layer changes if swapping the yielding party avoids both.
        costs = [None] + ([req["viaProbeCost"]] if "viaProbeCost" in req else [])
        for cost in costs:
            for i in order:
                key = i, cost
                if key in failed:
                    continue
                r = trial(i, without({i}), "yield" if cost is None else "yield-via-probe", cost)
                if r:
                    return {i: r}
                failed.add(key)
        if hit["overlap"] < rules["grid"]:
            return None
        fixed = without(set(pair))
        ident = "negotiation:temporary"
        ids = {o["id"] for o in fixed["copper"] + fixed["holes"]}
        while ident in ids:
            ident += "_"
        signs = (1, -1) if abs(hit["delta"]) < EPS else (math.copysign(1, hit["delta"]),)
        for sign in signs:
            for i in order:
                other = pair[1 - pair.index(i)]
                obj = shadow(hit, pair.index(i), jobs[other], hit["layer"], sign)
                tentative = dict(fixed, copper=fixed["copper"] + [dict(obj, id=ident)])
                r = trial(i, tentative, "split")
                if r:
                    partner = route(other, reserve(fixed, r), "follow")
                    if partner:
                        return {i: r, other: partner}
        return None

    hits = collisions(routes, rules)
    while hits:
        failed = set()  # Same unchanged reservations until a repair is accepted.
        degree = Counter(i for pair in hits for i in pair)

        def priority(pair):
            # Serve contested and single-face endpoints before more flexible pairs.
            return (
                -sum(degree[i] for i in pair),
                -sum(fixed_ends[i] for i in pair),
                -max(routes[i]["metrics"]["lengthMm"] for i in pair),
                pair,
            )

        for pair in sorted(hits, key=priority):
            hit = hits[pair]
            updates = repair(pair, hit, degree)
            history.append(
                dict(
                    pair=[jobs[i]["id"] for i in pair],
                    distanceMm=hit["distance"],
                    requiredMm=hit["required"],
                    parallelMm=hit["overlap"],
                    before=len(hits),
                    changed=[jobs[i]["id"] for i in updates or {}],
                )
            )
            if updates:
                for i, r in updates.items():
                    routes[i] = r
                new = collisions(routes, rules)
                require(len(new) < len(hits), "Repair did not reduce conflicts")
                hits = new
                break
        else:
            return finish("unresolved_conflicts")
    return finish()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("geometry", type=Path)
    parser.add_argument("request", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        paths = [args.geometry, args.request]
        if args.out.exists() or args.out.is_symlink():
            raise InputError("Use a new report path")
        (board, a), (req, b) = map(load_document, paths)
        report = solve(board, req)
        if [load_document(p)[1] for p in paths] != [a, b]:
            raise InputError("Planning inputs changed")
        report["inputHashes"] = [a["sha256"], b["sha256"]]
        write_report(args.out, report, paths)
        print(report["status"], len(report["connections"]), "/", report["requested"])
        return 0 if report["status"] == "CANDIDATE" else 1
    except (ValueError, KeyError, TypeError, OSError, AttributeError, OverflowError, IndexError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
