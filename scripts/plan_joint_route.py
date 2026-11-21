"""Search bounded two-layer route orders and optionally try one authorized SMD group move."""
import argparse
from pathlib import Path
import sys

from build_ground_plane import polygon, shape
from check_copper_connectivity import geometry_dependency, number
from check_layout import load_document, write_report
from check_project_handoff import InputError
from plan_group_placement import compare, indexed
from plan_route_group import reserve, try_connection, validate_group

INPUT = "easyeda-joint-route-input/v1"
SCHEMA = "easyeda-joint-route-report/v1"


def bounded_integer(value, minimum, maximum, label):
    if type(value) is not int or not minimum <= value <= maximum:
        raise InputError(f"{label} must be an integer in [{minimum}, {maximum}]")
    return value


def prove_move_coverage(board, placement, jobs, protected):
    if polygon(placement["board"]).symmetric_difference(polygon(board["board"])).area > 1e-9:
        raise InputError("The placement outline must match the route snapshot")
    components = indexed(placement["components"])
    moving = set(placement["group"])
    if not moving or moving - components.keys():
        raise InputError("Group must identify existing movable components")
    native_components = {item["componentId"] for item in board["copper"] if "componentId" in item}
    if native_components - components.keys() or ("componentCount" in board and len(components) != board["componentCount"]):
        raise InputError("Motion requires every component's mechanical representation")
    actual = {o["id"]: o for o in board["copper"] if o.get("componentId") in moving}
    expected = {p["id"]: p for cid in moving for p in components[cid]["pads"]}
    if not actual or actual.keys() != expected.keys():
        raise InputError("Moving components need a complete pad inventory")
    if protected & {o["net"] for o in actual.values()}:
        raise InputError("Group motion cannot move a protected-net pad")
    if any(h["id"].split(":", 1)[0] in moving or h.get("componentId") in moving for h in board["holes"]):
        raise InputError("Group motion is restricted to SMD members without footprint holes")
    obstacle_copper = [o for o in board["copper"] if o["id"] not in actual]
    for pid, pad in actual.items():
        declared = expected[pid]
        surface = {1: "TOP", 2: "BOTTOM"}
        if (pad["kind"] != "pad" or len(pad["layers"]) != 1 or pad["net"] != declared["net"]
                or {surface[layer] for layer in pad["layers"]} != set(declared["surfaces"])
                or abs(pad["x"] - declared["x"]) > 1e-8 or abs(pad["y"] - declared["y"]) > 1e-8
                or abs((pad.get("rotation", 0) - declared.get("rotation", 0) + 180) % 360 - 180) > 1e-8
                or shape(pad).symmetric_difference(shape(declared)).area > 1e-9):
            raise InputError(f"{pid}: placement pad and route snapshot disagree")
        body = shape(pad)
        if any(set(o["layers"]) & set(pad["layers"]) and body.intersects(shape(o)) for o in obstacle_copper):
            raise InputError(f"{pid}: moving pad already touches stationary copper")
    for net in sorted({o["net"] for o in actual.values() if o["net"] is not None}):
        on_net = {o["id"] for o in board["copper"] if o["kind"] == "pad" and o["net"] == net}
        if len(on_net) < 2:
            continue
        adjacency = {pid: set() for pid in on_net}
        for job in jobs:
            if job["net"] == net:
                a, b = job["fromPadId"], job["toPadId"]
                adjacency[a].add(b)
                adjacency[b].add(a)
        seen = set()
        stack = [min(adjacency)]
        while stack:
            pid = stack.pop()
            if pid not in seen:
                seen.add(pid)
                stack.extend(adjacency[pid] - seen)
        if seen != on_net:
            raise InputError(f"{net}: motion needs complete explicit connectivity demands for every pad")


def movement_candidates(board, request, jobs, rules, protected):
    if request is None:
        return []
    placement = request["placement"]
    if placement["sourceRevision"] != board["sourceRevision"]:
        raise InputError("Group motion must use the exact route sourceRevision")
    prove_move_coverage(board, placement, jobs, protected)
    step = number(request["stepMm"], True)
    max_steps = bounded_integer(request["steps"], 1, 3, "steps")
    limit = bounded_integer(request["maxPoses"], 1, 12, "maxPoses")
    axes = request["axes"]
    turns = request["rotationsDeg"]
    if (not isinstance(axes, list) or not axes or set(axes) - {"x", "y"}
            or not isinstance(turns, list) or not turns or set(turns) - {0, 90, 180, 270}):
        raise InputError("Declare allowed axes and quarter-turns")
    offsets = [(0, 0)]
    for radius in range(1, max_steps + 1):
        d = step * radius
        offsets.extend(([d, 0], [-d, 0]) if "x" in axes else [])
        offsets.extend(([0, d], [0, -d]) if "y" in axes else [])
    poses = [dict(translation=list(offset), rotationDeg=turn)
             for offset in offsets for turn in sorted(set(turns)) if offset != (0, 0) or turn != 0]
    poses.sort(key=lambda pose: (sum(abs(delta) for delta in pose["translation"]),
                                 min(pose["rotationDeg"], 360-pose["rotationDeg"])))
    poses = [dict(pose, id=f"pose-{index}") for index, pose in enumerate(poses[:limit], 1)]
    assessments = compare(dict(placement, candidates=poses))["candidates"]
    candidates = []
    for pose in assessments:
        if pose["status"] != "GEOMETRIC_CANDIDATE":
            candidates.append((pose, None))
            continue
        positions = pose["movedPadGeometry"]
        moved = [dict(o, **positions[o["id"]]) for o in board["copper"] if o["id"] in positions]
        moved_ids = set(positions)
        fixed = [o for o in board["copper"] if o["id"] not in moved_ids]
        for obj in moved:
            geometry = shape(obj)
            for old in fixed:
                if not set(obj["layers"]) & set(old["layers"]):
                    continue
                g = shape(old)
                clear = rules["clearanceByNet"]
                gap = (0 if obj["net"] is not None and obj["net"] == old["net"]
                       else max(clear[obj["net"] or "NC"], clear[old["net"] or "NC"]))
                gap += old.get("geometryTolerance", 0)
                if geometry.distance(g) <= gap + 1e-8:
                    pose["violations"].append(dict(kind="moved_pad_to_fixed_copper", objects=[obj["id"], old["id"]]))
            for hole in board["holes"]:
                gap = (rules["npthClearance"] if not hole["plated"]
                       else max(rules["clearanceByNet"][hole["net"] or "NC"], rules["clearanceByNet"][obj["net"] or "NC"]))
                if geometry.distance(shape(hole)) <= gap + 1e-8:
                    pose["violations"].append(dict(kind="moved_pad_to_hole", objects=[obj["id"], hole["id"]]))
            for keepout in rules["keepouts"]:
                if geometry.distance(shape(keepout)) <= keepout["clearance"] + 1e-8:
                    pose["violations"].append(dict(kind="moved_pad_to_route_keepout", objects=[obj["id"], keepout.get("id")]))
        if pose["violations"]:
            pose["status"] = "REJECTED"
            candidates.append((pose, None))
        else:
            candidates.append((pose, dict(board, copper=fixed + moved)))
    return candidates


def solve(board, request):
    geometry_dependency()
    if request["schema"] != INPUT:
        raise InputError(f"Expected {INPUT}")
    jobs, rules = validate_group(board, dict(request, schema="easyeda-route-group-input/v1"))
    if len(jobs) > 12:
        raise InputError("Joint search is limited to 12 explicit connections")
    protected = request.get("protectedNets", [])
    if not isinstance(protected, list) or any(not isinstance(net, str) or not net for net in protected):
        raise InputError("protectedNets must be a list of named nets")
    if set(protected) & {job["net"] for job in jobs}:
        raise InputError("Protected nets cannot be joint routing demands")
    route_pads = {item["id"]: item["net"] for item in board["copper"] if item["kind"] == "pad"}
    if any(route_pads.get(job[key]) != job["net"] for job in jobs for key in ("fromPadId", "toPadId")):
        raise InputError("All demand endpoints must be actual pads on the declared net")
    max_attempts = bounded_integer(request["maxAttempts"], 1, 1024, "maxAttempts")
    max_expanded = bounded_integer(request["maxExpandedTotal"], 1, 2_000_000, "maxExpandedTotal")
    per_pose = bounded_integer(request["maxAttemptsPerPose"], 1, max_attempts, "maxAttemptsPerPose")
    per_call = bounded_integer(rules["maxExpanded"], 1, 2_000_000, "rules.maxExpanded")
    options = movement_candidates(board, request.get("groupMotion"), jobs, rules, set(protected))
    attempts, expanded, limited = [], 0, False
    best_partial = []
    winner, chosen = None, None
    pose_reports = []

    for pose, current in [(None, board), *options]:
        pose_id = pose["id"] if pose else "original"
        if pose:
            pose_reports.append({key: pose[key] for key in ("id", "status", "violations")})
        if current is None:
            continue
        pose_start = len(attempts)

        def search(snapshot, remaining, prefix):
            nonlocal expanded, limited, best_partial
            if not remaining:
                return prefix
            if len(prefix) > len(best_partial):
                best_partial = [route["id"] for route in prefix]
            for index, job in enumerate(remaining):
                previous = None
                for reverse in (False, True):
                    if (len(attempts) >= max_attempts or len(attempts) - pose_start >= per_pose
                            or expanded >= max_expanded):
                        limited = True
                        return None
                    trial = try_connection(snapshot, dict(rules, maxExpanded=min(per_call, max_expanded - expanded)),
                                           job, reverse)
                    expanded += trial["expanded"]
                    attempts.append(dict(pose=pose_id, prefix=[r["id"] for r in prefix], connection=job["id"],
                                         reverse=reverse, status=trial["status"], reason=trial["reason"],
                                         expanded=trial["expanded"], directCorridorObstacles=trial.get("directCorridorObstacles", [])))
                    if trial["status"] != "CANDIDATE":
                        limited |= trial["reason"] == "budget_exhausted"
                        continue
                    geometry = (trial["tracks"], trial["vias"])
                    if geometry == previous:
                        continue
                    previous = geometry
                    suffix = remaining[:index] + remaining[index + 1:]
                    result = search(reserve(snapshot, trial), suffix, [*prefix, trial])
                    if result is not None:
                        return result
            return None

        winner = search(current, jobs, [])
        if winner is not None:
            chosen = pose
            break
        if len(attempts) >= max_attempts or expanded >= max_expanded:
            break
    selected = chosen["id"] if chosen else "original" if winner is not None else None
    return dict(schema=SCHEMA, sourceRevision=board["sourceRevision"], pcbUuid=board["pcbUuid"],
                status="CANDIDATE" if winner is not None else "INCOMPLETE" if limited else "BLOCKED",
                selectedPose=selected, connections=winner or [], groupMove=chosen,
                bestPartial=best_partial if winner is None else [],
                requested=len(jobs), expansions=expanded, attempts=attempts, placementCandidates=pose_reports,
                scope="Bounded heuristic on declared ordinary two-layer connections. Offline additive routes; no write or optimality claim.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("geometry", type=Path)
    parser.add_argument("request", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    try:
        board, geometry = load_document(args.geometry)
        request, contract = load_document(args.request)
        result = solve(board, request)
        if [load_document(path)[1] for path in (args.geometry, args.request)] != [geometry, contract]:
            raise InputError("Inputs changed during joint planning")
        result.update(geometryInputSha256=geometry["sha256"], requestSha256=contract["sha256"])
        write_report(args.out, result, [args.geometry, args.request])
        print(f"{result['status']}: {len(result['connections'])}/{result['requested']}")
        return 0 if result["status"] == "CANDIDATE" else 1
    except (ValueError, KeyError, TypeError, OSError, AttributeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
