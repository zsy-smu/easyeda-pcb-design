"""Offline two-layer local placement. Probe escape corridors, then route shortlisted poses."""

import argparse
from itertools import product
import math
from pathlib import Path
import sys

from build_ground_plane import polygon
from check_copper_connectivity import geometry_dependency, number
from check_layout import load_document, write_report
from check_project_handoff import InputError
from plan_local_route import core, distance_index, simple_paths
from plan_route_group import validate_group, plan_group
from plan_slot_assignment import METRICS, named_set, pad_problem

INPUT = "easyeda-routable-placement-input/v1"
OUTPUT = "easyeda-routable-placement-report/v1"


def bound(n, lower, upper):
    if type(n) is not int or not lower <= n <= upper:
        raise InputError(f"Expected integer from {lower} through {upper}")
    return n


def validate(board, req):
    if (
        req.get("schema") != INPUT
        or not board.get("pcbUuid")
        or req["pcbUuid"] != board["pcbUuid"]
        or not board.get("sourceRevision")
        or board["unit"] != "mm"
    ):
        raise InputError("Bind a specific PCB, revision and millimetre geometry")
    group = dict(req, schema="easyeda-route-group-input/v1")
    jobs, rules = validate_group(board, group)
    bound(len(jobs), 1, 4)
    bound(rules["maxExpanded"], 1, 50000)
    bound(req["radiusSteps"], 1, 4)
    bound(req["shortlist"], 1, 8)
    number(req["stepMm"], True)
    if type(req.get("preferClearBodies", True)) is not bool:
        raise InputError("preferClearBodies must be boolean")
    if type(rules["allowVias"]) is not bool or not isinstance(rules["keepouts"], list):
        raise InputError("Supply explicit via policy and keepouts")
    if min(number(rules["npthClearance"]), number(rules["edgeClearance"]), number(req["bodyGapMm"])) < 0:
        raise InputError("Negative clearance")
    for k in rules["keepouts"]:
        if number(k["clearance"]) < 0:
            raise InputError("Negative keepout clearance")
    turns = req["turnsDeg"]
    if (
        not isinstance(turns, list)
        or 0 not in turns
        or any(type(t) is not int or t not in (0, 90, 180, 270) for t in turns)
        or len(set(turns)) != len(turns)
    ):
        raise InputError("Supply unique relative quarter turns including zero")
    cid = req["componentId"]
    poses = board["placements"]
    moving = poses[cid]
    if (
        not cid
        or req["movable"] is not True
        or moving["locked"] is not False
        or not moving["footprint"]
        or type(moving["layer"]) is not int
        or moving["layer"] not in (1, 2)
    ):
        raise InputError("Only explicitly movable unlocked SMD components")
    if (
        not req.get("bodyBasis")
        or not isinstance(req["bodyBasis"], str)
        or not req["bodyBasis"].strip()
        or set(poses) != set(req["bodiesMm"])
        or board.get("componentCount", len(poses)) != len(poses)
    ):
        raise InputError("Every component needs a body envelope and a stated basis")
    named_set([pose["ref"] for pose in poses.values()])
    named_set([o["id"] for o in board["copper"] + board["holes"]])
    guard = named_set(req["protectedNets"])
    for key, p in poses.items():
        x, y = map(number, p["origin"])
        x0, y0, x1, y1 = map(number, req["bodiesMm"][key])
        if not (x0 < x1 and y0 < y1 and x0 <= x <= x1 and y0 <= y <= y1):
            raise InputError("Require ordered nonempty XY envelopes containing the component origin")
    number(moving["angleDeg"])
    for obj in board["copper"] + board["holes"]:
        owner = obj.get("componentId")
        if owner is not None and owner not in poses:
            raise InputError("Unknown component ID")
        if obj.get("ref") and (not owner or poses[owner]["ref"] != obj["ref"]):
            raise InputError("Reference and pad owner disagree")
        if number(obj.get("geometryTolerance", 0)) < 0:
            raise InputError("Negative geometry tolerance")
        if "layers" in obj and any(type(v) is not int or v not in (1, 2) for v in obj["layers"]):
            raise InputError("Invalid copper layer number")
    if any(h.get("componentId") == cid or h["id"].startswith(cid + ":") for h in board["holes"]):
        raise InputError("Cannot move drilled components")
    if any(type(h["plated"]) is not bool for h in board["holes"]):
        raise InputError("Hole plating required")
    pads = [o for o in board["copper"] if o.get("componentId") == cid]
    if not pads or any(
        p["kind"] != "pad"
        or p["layers"] != [moving["layer"]]
        or not p.get("pin")
        or not p["net"]
        or p.get("ref") != moving["ref"]
        or p.get("hole")
        or p.get("locked", False) is not False
        or p.get("geometryTolerance", 0)
        or p.get("footprint", moving["footprint"]) != moving["footprint"]
        for p in pads
    ):
        raise InputError("Every moving item must be an identified same-face SMD pad")
    named_set([str(p["pin"]) for p in pads])
    declared = req["expectedPads"]
    if (
        not isinstance(req["expectedPadBasis"], str)
        or not req["expectedPadBasis"].strip()
        or not isinstance(declared, list)
        or len(declared) != len(pads)
        or any(set(p) != {"id", "pin", "net"} for p in declared)
        or {(p["id"], str(p["pin"]), p["net"]) for p in declared}
        != {(p["id"], str(p["pin"]), p["net"]) for p in pads}
    ):
        raise InputError("Moving pad inventory must match an independent ID, pin and net list")
    nets = named_set([p["net"] for p in pads])
    if nets & guard or nets != named_set([j["net"] for j in jobs]):
        raise InputError("Cover every affected ordinary net once. No protected nets")
    caps = req["maxLengthMmByNet"]
    if not isinstance(caps, dict) or set(caps) - nets:
        raise InputError("Length limits must name affected nets only")
    for cap in caps.values():
        number(cap, True)
    for j in jobs:
        number(j["width"], True)
        objects = [p for p in board["copper"] + board["holes"] if p["net"] == j["net"]]
        if (
            len(objects) != 2
            or any(o["kind"] != "pad" or o["layers"] != [moving["layer"]] for o in objects)
            or {o["id"] for o in objects} != {j["fromPadId"], j["toPadId"]}
        ):
            raise InputError("Only complete unrouted two-pad nets on the same face are supported")
    return group, pads


def transform(x, y, origin, dx, dy, turn):
    u, v = x - origin[0], y - origin[1]
    for _ in range(turn // 90):
        u, v = -v, u
    return [origin[0] + u + dx, origin[1] + v + dy]


def moved_geometry(board, cid, offsets, body):
    from shapely.geometry import box

    old = board["placements"][cid]
    dx, dy, turn = offsets

    def apply(x, y):
        return transform(x, y, old["origin"], dx, dy, turn)

    poses = dict(board["placements"])
    poses[cid] = dict(old, origin=apply(*old["origin"]), angleDeg=(old["angleDeg"] + turn) % 360)
    copper = []
    for p in board["copper"]:
        if p.get("componentId") == cid:
            x, y = apply(p["x"], p["y"])
            p = dict(p, x=x, y=y, rotation=(p.get("rotation", 0) + turn) % 360)
        copper.append(p)
    x0, y0 = apply(*body[:2])
    x1, y1 = apply(*body[2:])
    return dict(board, placements=poses, copper=copper), box(
        min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)
    )


def obstacles(board, req, fixed):
    """Index exact pad/track cores. Body envelopes and keepouts conservatively cover both sides."""
    from shapely.geometry import box

    cid = req["componentId"]
    rules = req["rules"]
    face = board["placements"][cid]["layer"]
    gap = rules["clearanceByNet"]
    bodies = [(box(*b), 0) for key, b in req["bodiesMm"].items() if key != cid]
    physical = [*bodies]
    probes = {j["net"]: [] for j in req["connections"]}
    for p in board["copper"] + board["holes"]:
        if p.get("componentId") == cid or face not in p.get("layers", [1, 2]):
            continue
        c, r = fixed[p["id"]]
        r += p.get("geometryTolerance", 0)
        if p["kind"] == "pad" or "plated" in p:
            physical.append((c, r))
        for net, items in probes.items():
            if net != p["net"]:
                gap_req = (
                    rules["npthClearance"]
                    if p.get("plated") is False
                    else max(gap[net], gap[p["net"] or "NC"])
                )
                items.append((c, r + gap_req))
    for k in rules["keepouts"]:
        c, r = core(k)
        obstacle = (c, r + k["clearance"])
        physical.append(obstacle)
        for items in probes.values():
            items.append(obstacle)
    return (
        distance_index(physical),
        distance_index(bodies),
        {net: distance_index(v) for net, v in probes.items()},
    )


def probe_score(board, jobs, region, rules, cid, probes):
    """Count blocked elbows and pair conflicts. This ranks poses, never validates a route."""
    from shapely.geometry import LineString

    pads = {o["id"]: o for o in board["copper"] if o["kind"] == "pad"}
    moving = [p for p in pads.values() if p.get("componentId") == cid]
    choices = []
    octile = hpwl = 0
    for j in jobs:
        a, b = [(pads[j[k]]["x"], pads[j[k]]["y"]) for k in ("fromPadId", "toPadId")]
        lo, hi = sorted((abs(a[0] - b[0]), abs(a[1] - b[1])))
        hpwl += lo + hi
        octile += hi + (math.sqrt(2) - 1) * lo
        net = j["net"]
        r = j["width"] / 2
        clear = rules["clearanceByNet"]
        options = []
        for pts in simple_paths(a, b):
            line = LineString(pts)
            if (
                not region.covers(line)
                or line.distance(region.boundary) < rules["edgeClearance"] + r
                or probes[net](line, r) < 0
            ):
                continue
            for p in moving:
                if p["net"] != net:
                    geom, rad = core(p)
                    if geom.distance(line) <= rad + r + max(clear[p["net"]], clear[net]) + 1e-8:
                        break
            else:
                options.append((line, r, clear[net]))
        choices.append(options)
    blocked = sum(not v for v in choices)
    conflicts = 0
    for i, left in enumerate(choices):
        for right in choices[:i]:
            if (
                left
                and right
                and all(
                    a.distance(b) <= r + s + max(g, h) + 1e-8 for a, r, g in left for b, s, h in right
                )
            ):
                conflicts += 1
    return dict(
        blockedEscapes=blocked,
        conflictingPairs=conflicts,
        hpwlMm=round(hpwl, 8),
        octileMm=round(octile, 8),
    )


def body_review(board, req, routes):
    """A soft placement preference. Project track envelopes through both faces."""
    from shapely.geometry import LineString, box

    owners = {o["id"]: o.get("componentId") for o in board["copper"]}
    hits = []
    for route in routes:
        ends = {owners[route[k]] for k in ("fromPadId", "toPadId")}
        for obj, bounds in req["bodiesMm"].items():
            if obj in ends:
                continue
            envelope = box(*bounds)
            for t in route["tracks"]:
                line = LineString(t["points"])
                if line.distance(envelope) <= t["width"] / 2 + 1e-8:
                    hits.append(
                        dict(
                            ref=board["placements"][obj]["ref"],
                            net=route["net"],
                            layer=t["layer"],
                            centerlineMm=round(line.intersection(envelope).length, 8),
                        )
                    )
    return hits


def solve(board, req):
    geometry_dependency()
    group, _ = validate(board, req)
    cid = req["componentId"]
    body = req["bodiesMm"][cid]
    region = polygon(board["board"])
    rules = group["rules"]
    jobs = group["connections"]
    fixed = {p["id"]: core(p) for p in board["copper"] + board["holes"] if p.get("componentId") != cid}
    physical, bodies, probes = obstacles(board, req, fixed)
    radius = req["radiusSteps"]
    step = req["stepMm"]
    poses = []
    legal = []
    points = range(-radius, radius + 1)
    for i, j, turn in product(points, points, sorted(req["turnsDeg"])):
        pose = (i * step, j * step, turn)
        current, bounds = moved_geometry(board, cid, pose, body)
        item = dict(dxMm=pose[0], dyMm=pose[1], turnDeg=turn)
        poses.append(item)
        if not region.covers(bounds) or region.boundary.distance(bounds) < rules["edgeClearance"]:
            issue = "body_edge"
        elif physical(bounds, req["bodyGapMm"]) < 0:
            issue = "body_to_obstacle"
        elif any(
            bodies(c, r + req["bodyGapMm"]) < 0
            for c, r in (core(p) for p in current["copper"] if p.get("componentId") == cid)
        ):
            issue = "pad_to_fixed_body"
        else:
            issue = pad_problem(current, {cid}, rules, fixed_cores=fixed)
        if issue:
            if not (i or j or turn):
                raise InputError(f"Original placement cannot be verified: {issue}")
            item.update(status="REJECTED", conflict=issue)
            continue
        score = probe_score(current, jobs, region, rules, cid, probes)
        item.update(status="SCREENED", **score)
        rank = (
            score["blockedEscapes"] + score["conflictingPairs"],
            score["octileMm"],
            math.hypot(i, j),
            min(turn, 360 - turn),
        )
        legal.append((rank, len(poses) - 1, pose))
    original = next(x for x in legal if x[2] == (0, 0, 0))
    alternatives = sorted(x for x in legal if x != original)
    # Preserve a short wirelength candidate even when both direct elbows were blocked.
    shortlist = alternatives[: req["shortlist"]]
    if len(shortlist) > 1:
        nearest = min(alternatives, key=lambda x: (poses[x[1]]["octileMm"], x[0]))
        if nearest not in shortlist:
            shortlist[-1] = nearest
    trials = []
    complete = []
    for _, index, pose in [original] + shortlist:
        current, bounds = moved_geometry(board, cid, pose, body)
        if pad_problem(current, {cid}, rules):
            raise InputError("Cached and full clearance checks disagree")
        poses[index]["status"] = "TRIED"
        for order in [jobs, jobs[::-1]] if len(jobs) > 1 else [jobs]:
            result = plan_group(current, dict(group, connections=order))
            routes = result["connections"]
            t = dict(
                pose=index,
                order=[j["id"] for j in order],
                status=result["status"],
                expanded=sum(c["expanded"] for c in routes),
                blocked={c["id"]: c["reason"] for c in routes if not c["metrics"]},
            )
            trials.append(t)
            if result["status"] != "CANDIDATE":
                continue
            t["lengthByNetMm"] = {c["net"]: c["metrics"]["lengthMm"] for c in routes}
            if any(
                t["lengthByNetMm"][net] > limit + 1e-9 for net, limit in req["maxLengthMmByNet"].items()
            ):
                t["status"] = "LENGTH_REJECTED"
                continue
            t["metrics"] = {k: round(sum(c["metrics"][k] for c in routes), 8) for k in METRICS}
            review = body_review(current, req, routes)
            t["foreignBodyProjections"] = review
            t["bodyPairs"] = len({(item["net"], item["ref"]) for item in review})
            metrics = tuple(t["metrics"][k] for k in METRICS)
            penalty = t["bodyPairs"] if req.get("preferClearBodies", True) else 0
            rank = (
                metrics[:2]
                + (penalty,)
                + metrics[2:]
                + (math.hypot(*pose[:2]), min(pose[2], 360 - pose[2]))
            )
            complete.append((rank, len(trials) - 1, index, routes))
    complete.sort(key=lambda x: (x[0], x[1]))
    baseline = next((x for x in complete if x[2] == original[1]), None)
    if baseline:
        complete = [
            x for x in complete if all(a <= b for a, b in zip(x[0][: len(METRICS) + 1], baseline[0]))
        ]
    exhausted = any("budget_exhausted" in t["blocked"].values() for t in trials)
    report = dict(
        schema=OUTPUT,
        planningOnly=True,
        unit="mm",
        sourceRevision=board["sourceRevision"],
        pcbUuid=board["pcbUuid"],
        componentId=cid,
        bodyBasis=req["bodyBasis"],
        preferClearBodies=req.get("preferClearBodies", True),
        expectedPadBasis=req["expectedPadBasis"],
        poses=poses,
        legalPoses=len(legal),
        shortlistSize=len(shortlist),
        trials=trials,
        baselineTrial=baseline[1] if baseline else None,
        baselineRoutes=baseline[3] if baseline else [],
        selectedTrial=None,
        budgetExhausted=exhausted,
        connections=[],
        move=None,
        scope="Local alternative only. Body projections, not native courtyards. No edits or global routing, DRC, SI or assembly signoff.",
    )
    if not complete:
        return dict(report, status="INCOMPLETE" if exhausted else "NO_CANDIDATE")
    _, idx, index, routes = complete[0]
    if index != original[1]:
        pose = poses[index]
        changed, bounds = moved_geometry(board, cid, (pose["dxMm"], pose["dyMm"], pose["turnDeg"]), body)
        report["move"] = dict(
            before=board["placements"][cid],
            after=changed["placements"][cid],
            boundsMm=list(bounds.bounds),
            pads=[p for p in changed["copper"] if p.get("componentId") == cid],
        )
    return dict(
        report,
        status="CANDIDATE",
        selectedTrial=idx,
        connections=routes,
        comparison=(
            "BASELINE_NOT_SOLVED" if not baseline else "IMPROVED" if report["move"] else "KEEP_ORIGINAL"
        ),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("geometry", type=Path)
    parser.add_argument("request", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        board, a = load_document(args.geometry)
        spec, b = load_document(args.request)
        report = solve(board, spec)
        if a != load_document(args.geometry)[1] or b != load_document(args.request)[1]:
            raise InputError("Placement input changed during search")
        report["inputHashes"] = [a["sha256"], b["sha256"]]
        write_report(args.out, report, [args.geometry, args.request])
        print(
            report["status"], report["legalPoses"], "legal poses", len(report["trials"]), "route trials"
        )
        return 0 if report["status"] == "CANDIDATE" else 1
    except (ValueError, KeyError, TypeError, OSError, IndexError, AttributeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
