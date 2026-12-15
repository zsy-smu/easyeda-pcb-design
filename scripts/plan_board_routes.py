"""Bounded board-wide tree routing of declared ordinary nets, offline only."""

from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path
import argparse
import math
import sys

from build_ground_plane import polygon, shape
from check_copper_connectivity import geometry_dependency, number
from check_layout import load_document, write_report
from export_epro_geometry import SCHEMA as GEOMETRY
from plan_route_group import reserve, try_connection
from adaptive_search import History, junctions, physical_starts, shoves, bonded_pads
from plan_negotiated_routes import INPUT, bound, require, validate, verify_paths

REQUEST = "easyeda-board-routing-input/v1"
FOUR = "easyeda-four-layer-outer-geometry/v1"


def execute(run, description):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("geometry", type=Path)
    parser.add_argument("request", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    paths = [args.geometry, args.request]
    try:
        require(not (args.out.exists() or args.out.is_symlink()), "Choose a new output path")
        (board, a), (req, b) = map(load_document, paths)
        report = run(board, req)
        require([load_document(p)[1] for p in paths] == [a, b], "Inputs changed during run")
        require(not (args.out.exists() or args.out.is_symlink()), "Output path appeared during run")
        report["inputHashes"] = [a["sha256"], b["sha256"]]
        write_report(args.out, report, paths)
        print(report["status"])
        return 0 if report["status"] in ("CANDIDATE", "WITHIN_DECLARED_LIMITS") else 1
    except (ValueError, KeyError, TypeError, AttributeError, OSError, IndexError, OverflowError) as exc:
        print("ERROR", exc, file=sys.stderr)
        return 2


def domains(board, req, rules):
    """Only the adjacent named material may support each selected outer trace."""
    from shapely.geometry import Polygon
    from shapely.ops import unary_union
    from shapely import prepare

    if board["copperLayers"] == [1, 2]:
        require(
            "reference" not in req and "innerPlanes" not in board and board["schema"] == GEOMETRY,
            "Two-layer input cannot contain reference planes",
        )
        return {}
    require(
        board["schema"] == FOUR and board["copperLayers"] == [1, 15, 16, 2], "Unsupported physical stack"
    )
    require(not rules["allowVias"], "Four-layer mode cannot drill through existing planes")
    ref = req["reference"]
    require(
        set(ref) == {"net", "marginMm"} and ref["net"] in req["protectedNets"],
        "Protected reference required",
    )
    margin = number(ref["marginMm"])
    require(margin >= 0, "Negative projection margin")
    planes = board["innerPlanes"]
    require([p["layer"] for p in planes] == [15, 16], "Supply both actual adjacent layer masks")
    holes = unary_union([shape(h) for h in board["holes"]])
    masks = {}
    for face, p in zip((1, 2), planes):
        require(
            set(p) == {"layer", "net", "polygons"} and p["net"] and p["polygons"],
            "Missing reference material",
        )
        polys = []
        for region in p["polygons"]:
            require(region["kind"] == "polygon", "Expected effective plane polygons")
            polys.append(shape(region))
        masks[face] = unary_union(polys).difference(holes) if p["net"] == ref["net"] else Polygon()
    result = {}
    for width in set(req["widths"].values()):
        # Inward offset with conservative chord allowance around voids.
        distance = (width / 2 + margin) / math.cos(math.pi / 128) + 1e-7
        result[width] = {face: g.buffer(-distance, quad_segs=32) for face, g in masks.items()}
        for region in result[width].values():
            prepare(region)
    return result


def tree(items):
    """Prim tree over physical pad centers. Face changes break distance ties."""
    left = {p["id"]: p for p in items}
    first = left.pop(min(left))
    choices = {}
    edges = []
    while left:
        for k, p in left.items():
            v = (
                math.hypot(first["x"] - p["x"], first["y"] - p["y"]),
                int(not set(first["layers"]).intersection(p["layers"])),
                first["id"],
                k,
            )
            if k not in choices or v < choices[k]:
                choices[k] = v
        length, _, a, b = min(choices.values())
        require(length > 0, "Coincident terminals require explicit barrel analysis")
        edges.append((a, b, length))
        first = left.pop(b)
        del choices[b]
    return edges


def inventory(board, req):
    geometry_dependency()
    fields = set(
        "schema sourceRevision pcbUuid protectedNets widths rules maxAttempts maxExpandedTotal maxViasPerConnection maxPasses".split()
    )
    require(
        fields
        <= req.keys()
        <= fields
        | {
            "reserveMarginMm",
            "viaProbeCost",
            "reference",
            "polishAttempts",
            "adaptive",
            "fixedPadContacts",
        }
        and type(req.get("adaptive", False)) is bool
        and req["schema"] == REQUEST,
        "Missing or unsupported board-routing fields",
    )
    bound(req["maxPasses"], 1, 12)
    bound(req.get("polishAttempts", 0), 0, 96)
    layers = board["copperLayers"]
    require(
        layers in ([1, 2], [1, 15, 16, 2]) and all(type(l) is int for l in layers),
        "Explicit stack required",
    )
    require(not board.get("keepouts"), "Keepouts must be in rules")
    bynet = defaultdict(list)
    holes = {h["id"]: h for h in board["holes"]}
    widths = req["widths"]
    require(isinstance(widths, dict) and 1 <= len(widths) <= 128, "Declare 1 to 128 ordinary nets")
    owners = {o["id"]: o for o in board["copper"] if o["kind"] == "pad"}
    for o in board["copper"]:
        shape(o)
        parent = owners.get(o.get("fixedExtensionOf"))
        extension = (
            o["kind"] == "polygon"
            and parent
            and parent["net"] == o["net"]
            and parent["layers"] == o["layers"]
            and len(o["layers"]) == 1
            and shape(parent).intersection(shape(o)).area > 1e-8
        )
        require(
            o["net"] not in widths or o["kind"] == "pad" or extension,
            "Route only unrouted nets. Existing copper is fixed.",
        )
        require(
            o["layers"] and all(type(l) is int and l in (1, 2) for l in o["layers"]),
            "Outer copper objects only",
        )
        if o["kind"] != "pad" or o["net"] is None:
            continue
        bynet[o["net"]].append(o)
        if o["net"] in widths and len(o["layers"]) > 1:
            h = holes.get(o["id"] + ":drill")
            require(
                h and h["plated"] is True and h["net"] == o["net"] and shape(o).covers(shape(h)),
                "No matching plated barrel",
            )
    known = {o["net"] for o in board["copper"] + board["holes"] if o["net"] is not None}
    require(
        known <= set(widths) | set(req["protectedNets"]),
        "Classify every named net, including fixed nets",
    )
    jobs = {}
    bonded = bonded_pads(board, req, owners)
    for i, n in enumerate(sorted(widths)):
        require(2 <= len(bynet[n]) <= 128, "Each ordinary net needs 2 to 128 unique physical pads")
        selected = [p for p in bynet[n] if p["id"] not in bonded]
        if len(selected) == 1:
            continue
        jobs[n] = [
            dict(id=f"T{i}-{j}", net=n, fromPadId=a, toPadId=b, width=widths[n])
            for j, (a, b, _) in enumerate(tree(selected))
        ]
    require(jobs and not set(widths).intersection(req["protectedNets"]), "Need unprotected routing work")
    require(sum(map(len, jobs.values())) <= 512, "Tree exceeds 512 connections")
    r = {
        k: v
        for k, v in req.items()
        if k
        not in ("widths", "reference", "maxPasses", "polishAttempts", "adaptive", "fixedPadContacts")
    }
    if bonded:
        r["protectedNets"] = req["protectedNets"] + sorted(set(widths) - set(jobs))
    r.update(schema=INPUT, connections=[x[0] for x in jobs.values()])
    outer = dict(board, schema=GEOMETRY, copperLayers=[1, 2])
    _, rules = validate(outer, r, batch=True)
    masks = domains(board, req, rules)
    return outer, jobs, rules, masks


def rank_nets(board, jobs, rules):
    """Use coarse path demand to prioritize shared corridors. Does not set trace spacing."""
    pads = {o["id"]: o for o in board["copper"]}
    step = max(8 * rules["grid"], 4 * max(g[0]["width"] for g in jobs.values()))
    bins = defaultdict(set)
    lengths = Counter()
    for n, group in jobs.items():
        for j in group:
            a, b = [pads[j[k]] for k in ("fromPadId", "toPadId")]
            dx, dy = b["x"] - a["x"], b["y"] - a["y"]
            size = math.hypot(dx, dy)
            lengths[n] += size
            count = max(1, math.ceil(2 * size / step))
            require(count <= 50000, "Oversize demand grid")
            for t in range(count + 1):
                bins[
                    math.floor((a["x"] + t * dx / count) / step),
                    math.floor((a["y"] + t * dy / count) / step),
                ].add(n)
    crowd = Counter()
    for names in bins.values():
        for n in names:
            crowd[n] += len(names) - 1
    return sorted(jobs, key=lambda n: (-crowd[n], -len(jobs[n]), lengths[n], n)), dict(crowd)


def alternatives(group, job, pads):
    """Remove just this edge and reconnect the two resulting subtrees."""
    side = {job["fromPadId"]}
    all_pads = {edge[k] for edge in group for k in ("fromPadId", "toPadId")}
    for _ in range(len(group)):
        old = len(side)
        for edge in group:
            if edge["id"] == job["id"]:
                continue
            pair = {edge["fromPadId"], edge["toPadId"]}
            if pair & side:
                side.update(pair)
        if len(side) == old:
            break
    options = []
    for a in sorted(side):
        for b in sorted(all_pads - side):
            if (a, b) == (job["fromPadId"], job["toPadId"]):
                continue
            pa, pb = pads[a], pads[b]
            options.append((math.hypot(pa["x"] - pb["x"], pa["y"] - pb["y"]), a, b))
    return [dict(job, fromPadId=a, toPadId=b) for _, a, b in sorted(options)[:3]]


def material_check(board, routes, nets):
    """Reconstruct actual contact after drills. An abstract spanning tree is insufficient."""
    from review_power_geometry import copper_graph

    trial = dict(board, copper=[o for o in board["copper"] if o["net"] in nets])
    for row in routes:
        trial = reserve(trial, row)
    fixed = len(board["holes"])
    trial["holes"] = trial["holes"][:fixed] + [
        dict(h, id=h["id"].replace(":drill:", ":via:") + ":drill") for h in trial["holes"][fixed:]
    ]
    material, edges = copper_graph(trial)
    pads = defaultdict(set)
    for obj in trial["copper"]:
        if obj["kind"] == "pad":
            pads[obj["net"]].add(obj["id"])
    for net in nets:
        todo = [next(k for k in material if k[0] == min(pads[net]))]
        seen = set()
        while todo:
            key = todo.pop()
            if key in seen:
                continue
            seen.add(key)
            todo.extend(edges[key] - seen)
        require(pads[net] <= {k[0] for k in seen}, "Disconnected after subtracting drills: " + net)
    return {n: len(pads[n]) for n in sorted(nets)}


def replay(board, req, connections):
    from shapely.geometry import LineString

    _, groups, rules, masks = inventory(board, req)
    jobs = [j for group in groups.values() for j in group]
    index = {r["id"]: r for r in connections}
    require(
        len(index) == len(connections) and set(index) == {j["id"] for j in jobs},
        "Incomplete terminal coverage",
    )
    routes = [index[j["id"]] for j in jobs]
    for group in groups.values():
        for j in group:
            row = index[j["id"]]
            for key in ("fromPadId", "toPadId"):
                j[key] = row[key]
        terminals = {
            p["id"] for p in board["copper"] if p["kind"] == "pad" and p["net"] == group[0]["net"]
        } - {e["member"] for e in req.get("fixedPadContacts", [])}
        seen = {min(terminals)}
        for _ in group:
            for j in group:
                pair = {j["fromPadId"], j["toPadId"]}
                if pair & seen:
                    seen.update(pair)
        require(seen == terminals, "Disconnected tree or undeclared endpoint")
    metrics = verify_paths(
        board,
        jobs,
        rules,
        routes,
        req["maxViasPerConnection"],
        req.get("reserveMarginMm", 0),
        starts=physical_starts(index, req.get("adaptive", False)),
    )
    if masks:
        for n, group in groups.items():
            faces = set()
            for j in group:
                row = index[j["id"]]
                for tr in row["tracks"]:
                    f = tr["layer"]
                    faces.add(f)
                    require(masks[tr["width"]][f].covers(LineString(tr["points"])), "Reference void")
            require(len(faces) == 1, "Unverified reference transition at through pad")
    if req.get("fixedPadContacts"):
        trial = board
        for row in routes:
            trial = reserve(trial, row)
        bonded_pads(trial, req, {o["id"]: o for o in board["copper"] if o["kind"] == "pad"})
    metrics["physicallyLinkedPads"] = material_check(board, routes, req["widths"])
    return metrics


def solve(board, req):
    outer, jobs, rules, masks = inventory(board, req)
    order, pressure = rank_nets(board, jobs, rules)
    attempts = []
    passes = []
    expanded = 0
    limited = False
    best = []
    improvements = []
    repairs = Counter()
    frozen = {}
    pads = {o["id"]: o for o in board["copper"]}
    history = History(pads, rules["grid"]) if req.get("adaptive") else None
    displacements = []

    def report(done=None):
        flat = [r for n in sorted(done or {}) for r in done[n]]
        return dict(
            schema="easyeda-board-routing-report/v1",
            sourceRevision=board["sourceRevision"],
            pcbUuid=board["pcbUuid"],
            status="CANDIDATE" if flat else ("INCOMPLETE" if limited else "BLOCKED"),
            planningOnly=True,
            copperLayers=board["copperLayers"],
            requestedNets=len(req["widths"]),
            **(
                {
                    "fixedPadContacts": req["fixedPadContacts"],
                    "alreadyConnected": sorted(set(req["widths"]) - set(jobs)),
                }
                if req.get("fixedPadContacts")
                else {}
            ),
            requestedEdges=sum(map(len, jobs.values())),
            metrics=replay(board, req, flat) if flat else None,
            connections=flat,
            expansions=expanded,
            attempts=attempts,
            improvements=improvements,
            **({"displacements": displacements} if history else {}),
            protectedNets=req["protectedNets"],
            corridorDemand=pressure,
            passes=passes,
            bestCompletedNets=sorted(req["widths"]) if flat else best,
            unresolved=[] if flat else sorted(set(jobs) - set(best)),
            scope="Explicit ordinary trees only. No original copper removed. Reference masks do not prove plane connectivity. Offline, no DRC or PI approval.",
        )

    def attempt(current, j, rev, price, face, *, polish=False):
        nonlocal expanded, limited
        budget = min(rules["maxExpanded"], req["maxExpandedTotal"] - expanded)
        if budget <= 0 or len(attempts) >= req["maxAttempts"]:
            limited = True
            return None
        regions = masks.get(j["width"])
        if regions and face is not None:
            from shapely.geometry import Polygon

            regions = dict(regions)
            regions[3 - face] = Polygon()
        row = try_connection(
            current,
            dict(
                rules,
                maxExpanded=budget,
                viaCost=price,
                allowVias=rules["allowVias"]
                and (
                    not polish or any(len(pads[j[k]]["layers"]) == 2 for k in ("fromPadId", "toPadId"))
                ),
            ),
            j,
            rev,
            trace_regions=regions,
            **({"guidance": history.guide(j["net"], turn)} if history and not polish else {}),
        )
        expanded += row["expanded"]
        reason = "via_cap" if len(row["vias"]) > req["maxViasPerConnection"] else row["reason"]
        limited |= reason == "budget_exhausted"
        blockers = [h["id"] for h in row.get("directCorridorObstacles", [])]
        attempts.append(
            dict(
                id=j["id"],
                net=j["net"],
                start=j["fromPadId"],
                end=j["toPadId"],
                reverse=rev,
                expanded=row["expanded"],
                viaSearchCost=price,
                polish=polish,
                reason=reason,
                blockers=blockers,
            )
        )
        return row if not reason and row["status"] == "CANDIDATE" else None

    def reduce_vias(done):
        """Try fewer vias, allowing a plated terminal to provide a layer change."""
        stop = min(req["maxAttempts"], len(attempts) + req.get("polishAttempts", 0))
        if not rules["allowVias"] or len(attempts) >= stop:
            return

        def flat():
            return [row for n in sorted(done) for row in done[n]]

        def length(row):
            return sum(
                math.dist(a, b)
                for track in row["tracks"]
                for a, b in zip(track["points"], track["points"][1:])
            )

        def edge(row):
            return dict(
                id=row["id"],
                net=row["net"],
                fromPadId=row["fromPadId"],
                toPadId=row["toPadId"],
                width=req["widths"][row["net"]],
            )

        before = replay(board, req, flat())
        for old in sorted(flat(), key=lambda row: (-len(row["vias"]), -length(row), row["id"])):
            if not old["vias"] or len(attempts) >= stop or expanded >= req["maxExpandedTotal"]:
                break
            group = done[old["net"]]
            if any("junction" in r for r in group):
                continue
            i = group.index(old)
            current = outer
            for row in flat():
                if row is not old:
                    current = reserve(current, row)
            job = edge(old)
            best_cost = length(old) + rules["viaCost"] * len(old["vias"])
            replacement = None
            for opt in [job] + alternatives(list(map(edge, group)), job, pads):
                if len(attempts) >= stop or expanded >= req["maxExpandedTotal"]:
                    break
                if not set(pads[opt["fromPadId"]]["layers"]) & set(pads[opt["toPadId"]]["layers"]):
                    continue
                trial = attempt(
                    current, opt, False, req.get("viaProbeCost", rules["viaCost"]), None, polish=True
                )
                if (
                    trial is not None
                    and len(trial["vias"]) < len(old["vias"])
                    and length(trial) + rules["viaCost"] * len(trial["vias"]) < best_cost - 1e-7
                ):
                    replacement = trial
                    best_cost = length(trial) + rules["viaCost"] * len(trial["vias"])
            if replacement is None:
                continue
            group[i] = replacement
            try:
                after = replay(board, req, flat())
            except ValueError:
                group[i] = old
                continue
            if after["vias"] >= before["vias"] or after["nominalCost"] >= before["nominalCost"] - 1e-7:
                group[i] = old
                continue
            improvements.append(dict(id=old["id"], net=old["net"], before=before, after=after))
            before = after

    def displace(job, held, price, turn, conflicts):
        # Build both new paths privately. No changes unless both succeed.
        victims = Counter(
            s.split(":")[1] for a in conflicts for s in a["blockers"] if s.startswith("candidate:")
        )
        parents = {r["junction"]["parent"] for r in held if "junction" in r}
        candidates = [
            r
            for r in held
            if r["net"] != job["net"]
            and r["id"] in victims
            and r["id"] not in parents
            and "junction" not in r
        ]
        for old in sorted(candidates, key=lambda v: (-victims[v["id"]], v["id"]))[:2]:
            space = outer
            for other in held:
                if other is not old:
                    space = reserve(space, other)
            trial = attempt(space, job, bool(turn % 2), price, None)
            if trial is None:
                continue
            restore = {k: old[k] for k in ("id", "net", "fromPadId", "toPadId")}
            restore["width"] = req["widths"][old["net"]]
            occupied = reserve(space, trial)
            gaps = rules["clearanceByNet"]
            separation = (restore["width"] + job["width"]) / 2 + max(
                gaps[restore["net"]], gaps[job["net"]]
            )
            new = None
            for candidate in shoves(old, rules["grid"], separation):
                if len(attempts) >= req["maxAttempts"]:
                    break
                try:
                    verify_paths(occupied, [restore], rules, [candidate], 0)
                    new = candidate
                except ValueError:
                    pass
                attempts.append(
                    dict(
                        id=restore["id"],
                        net=restore["net"],
                        expanded=0,
                        blockers=[],
                        method="local-45-shove",
                        reason=None if new else "shove_collision",
                    )
                )
                if new:
                    break
            if new is None:
                new = attempt(occupied, restore, not bool(turn % 2), price, None)
            if new is not None:
                displacements.append(
                    dict(freedFor=job["id"], rerouted=old["id"], passIndex=turn, method=new["method"])
                )
                old.clear()
                old.update(new)
                return trial, reserve(space, new)
        return None, None

    for turn in range(req["maxPasses"]):
        done = dict(frozen)
        current = outer
        for group in done.values():
            for row in group:
                current = reserve(current, row)
        pending = defaultdict(list)
        active = {n: list(group) for n, group in jobs.items()}
        failed = set()
        schedule = [j for n in order if n not in frozen for j in jobs[n]]

        def priority(j):
            a, b = [pads[j[k]] for k in ("fromPadId", "toPadId")]
            length = math.hypot(a["x"] - b["x"], a["y"] - b["y"])
            return (len(a["layers"]) + len(b["layers"]), length, -pressure[j["net"]], j["id"])

        interleave = turn % 3 == 0
        if history and turn % 3 == 1:
            interleave = True
            schedule.sort(key=lambda j: (-len(jobs[j["net"]]), priority(j)[1], j["id"]))
        elif interleave:
            schedule.sort(key=priority)
        for job in schedule:
            net = job["net"]
            if net in failed:
                continue
            if len(attempts) >= req["maxAttempts"] or expanded >= req["maxExpandedTotal"]:
                limited = True
                break
            face = None
            if masks:
                common = set.intersection(
                    *(
                        set(p["layers"])
                        for p in pads.values()
                        if p.get("net") == net and p["kind"] == "pad"
                    )
                )
                if pending[net]:
                    face = pending[net][0]["tracks"][0]["layer"]
                elif len(common) == 1:
                    face = next(iter(common))
                if not common:
                    failed.add(net)
                    attempts.append(
                        dict(
                            id=job["id"],
                            net=net,
                            reason="no_single_reference_face",
                            expanded=0,
                            blockers=[],
                        )
                    )
                    continue
            checkpoint = len(attempts)
            prices = [rules["viaCost"]] + ([req["viaProbeCost"]] if "viaProbeCost" in req else [])
            row = None
            if history:
                for _, opt, t in junctions(job, pending[net], pads):
                    ident = "tap:" + job["id"]
                    if ident in pads:
                        continue
                    stub = dict(
                        kind="pad",
                        net=net,
                        id=ident,
                        layers=[t["layer"]],
                        x=t["point"][0],
                        y=t["point"][1],
                        rotation=0,
                        shape="circle",
                        width=job["width"],
                        height=job["width"],
                        componentId=ident,
                        ref=ident,
                        pin="1",
                    )
                    trial = dict(current, copper=current["copper"] + [stub])
                    row = attempt(trial, dict(opt, fromPadId=ident), False, prices[0], face)
                    if row:
                        row.update(fromPadId=opt["fromPadId"], junction=t)
                        break
            for price in [] if row else prices:
                row = attempt(current, job, bool(turn % 2), price, face)
                if row:
                    break
            if not row:
                for alt in alternatives(active[net], job, pads):
                    row = attempt(current, alt, bool(turn % 2), prices[-1], face)
                    if row:
                        active[net][active[net].index(job)] = alt
                        break
            if not row and history and not masks:
                held = [r for group in list(frozen.values()) + list(pending.values()) for r in group]
                row, revised = displace(job, held, prices[-1], turn, attempts[checkpoint:])
                if row:
                    current = revised
            if not row:
                if history:
                    history.miss(job)
                failed.add(net)
                pending.pop(net, None)
                # Withdraw the whole failed tree, including any early escapes.
                current = outer
                for group in list(frozen.values()) + list(pending.values()):
                    for old in group:
                        current = reserve(current, old)
            else:
                current = reserve(current, row)
                pending[net].append(row)
                if len(pending[net]) == len(jobs[net]):
                    done[net] = pending[net]
        if len(done) < len(jobs) and (
            len(attempts) >= req["maxAttempts"] or expanded >= req["maxExpandedTotal"]
        ):
            limited = True
        if len(done) > len(best):
            best = sorted(done)
        missing = sorted(set(jobs) - set(done))
        passes.append(
            dict(
                interleaved=interleave,
                edgeOrder=[j["id"] for j in schedule],
                order=[n for n in order if n not in frozen],
                kept=sorted(frozen),
                failed=missing,
                expandedTotal=expanded,
                **({"congestedCells": len(history.hits)} if history else {}),
            )
        )
        if not missing:
            reduce_vias(done)
            return report(done)
        if len(attempts) >= req["maxAttempts"] or expanded >= req["maxExpandedTotal"]:
            break
        repairs.update(missing)
        victim = {a["id"]: n for n in done for a in done[n]}
        blockers = {
            victim[x.split(":")[1]]
            for a in attempts
            if a["net"] in missing
            for x in a["blockers"]
            if x.startswith("candidate:") and x.split(":")[1] in victim
        }
        # Only discard search results, never any copper from the original file.
        if history or not blockers or turn % 2:
            blockers = set(done)
        frozen = {n: rows for n, rows in done.items() if n not in blockers}
        passes[-1]["withdrawn"] = sorted(blockers)
        order = sorted(order, key=lambda n: (n not in missing, -repairs[n], -pressure[n], n))
    return report()


if __name__ == "__main__":
    sys.exit(execute(solve, __doc__))
