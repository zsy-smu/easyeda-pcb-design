"""Route ordered ordinary connections against one progressively updated snapshot."""
import argparse
from pathlib import Path
import sys

from build_ground_plane import shape
from check_copper_connectivity import number
from check_layout import load_document, write_report
from check_project_handoff import InputError
from export_epro_geometry import SCHEMA as GEOMETRY_SCHEMA, route_input
from plan_local_route import plan

SCHEMA = "easyeda-route-group-report/v1"
ROUTE_FIELDS = {"net", "fromPadId", "toPadId", "width"}


def corridor_obstacles(spec):
    """Rank actual copper encroaching on the straight trial corridor, not all possible detours."""
    from shapely.geometry import LineString

    by_id = {item["id"]: item for item in spec["copper"]}
    pads = [by_id[spec[key]] for key in ("fromPadId", "toPadId")]
    corridor = LineString([(p["x"], p["y"]) for p in pads]).buffer(spec["width"] / 2)
    gaps = spec["clearanceByNet"]
    objects = [(o, gaps[o["net"] or "NC"] + o.get("geometryTolerance", 0))
               for o in spec["copper"] if o["net"] != spec["net"]]
    objects += [(o, gaps[o["net"] or "NC"] if o["plated"] else o["clearance"])
                for o in spec["holes"] if not o["plated"] or o["net"] != spec["net"]]
    objects += [(o, o["clearance"]) for o in spec["keepouts"]]
    hits = []
    for item, gap in objects:
        distance = corridor.distance(shape(item))
        if distance <= gap:
            hits.append(dict(id=item.get("id", "unnamed-keepout"), kind=item["kind"], net=item.get("net"), ref=item.get("ref"),
                             pin=item.get("pin"), layers=item.get("layers", [1, 2]), gapMm=distance,
                             requiredGapMm=gap))
    return sorted(hits, key=lambda o: (o["gapMm"] - o["requiredGapMm"], o["id"]))[:12]


def validate_group(board, request, *, limit=32):
    if board.get("schema") != GEOMETRY_SCHEMA or board.get("copperLayers") != [1, 2]:
        raise InputError("Expected a supported two-layer EPRO geometry snapshot")
    if request.get("schema") != "easyeda-route-group-input/v1" or request.get("sourceRevision") != board["sourceRevision"]:
        raise InputError("Group input must bind the exact sourceRevision")
    jobs = request["connections"]
    if not isinstance(jobs, list) or not 1 <= len(jobs) <= limit:
        raise InputError(f"Supply 1–{limit} explicitly ordered connections")
    rules = request["rules"]
    if ROUTE_FIELDS & rules.keys() or "schema" in rules:
        raise InputError("Supply each net, endpoints and width in its connection")
    clearances = rules["clearanceByNet"]
    known_nets = {o["net"] or "NC" for o in board["copper"] + board["holes"]}
    if known_nets - clearances.keys():
        raise InputError("Group rules must specify every net minimum clearance, including NC where present")
    for gap in clearances.values():
        number(gap, True)

    keys, terminal_pairs = set(), set()
    for job in jobs:
        if set(job) != ROUTE_FIELDS | {"id"} or not isinstance(job["id"], str) or not job["id"] or job["id"] in keys:
            raise InputError("Each connection needs a unique id, net, endpoints and width")
        keys.add(job["id"])
        net = job["net"]
        pair = frozenset((job["fromPadId"], job["toPadId"]))
        if not isinstance(net, str) or not net or net not in clearances:
            raise InputError("Each connection must use a named net with explicit clearance")
        if len(pair) != 2 or (net, pair) in terminal_pairs:
            raise InputError("Repeated or coincident connection endpoints")
        terminal_pairs.add((net, pair))
    return jobs, rules


def try_connection(board, rules, job, reverse=False, *, trace_regions=None, guidance=None,
                   via_window=None, local_grid=None, grid_phase=None):
    clearances = rules["clearanceByNet"]
    net = job["net"]
    ends = {key: job[key] for key in ROUTE_FIELDS}
    if reverse:
        ends["fromPadId"], ends["toPadId"] = ends["toPadId"], ends["fromPadId"]
    spec = route_input(board, dict(rules, **ends, schema="easyeda-local-route-input/v1",
                                  clearanceByNet={k: max(v, clearances[net]) for k, v in clearances.items()}))
    if grid_phase is not None:
        spec["gridPhase"] = grid_phase
    if local_grid is not None:
        candidate = plan(spec, trace_regions=trace_regions, guidance=guidance, via_window=via_window,
                         local_grid=local_grid)
    elif via_window is not None:
        candidate = plan(spec, trace_regions=trace_regions, guidance=guidance, via_window=via_window)
    elif guidance is not None:
        candidate = plan(spec, trace_regions=trace_regions, guidance=guidance)
    else:
        candidate = plan(spec) if trace_regions is None else plan(spec, trace_regions=trace_regions)
    if reverse:
        candidate.update(fromPadId=job["fromPadId"], toPadId=job["toPadId"])
        candidate["tracks"].reverse()
        for track in candidate["tracks"]:
            track["points"].reverse()
        candidate["vias"].reverse()
    candidate["id"] = job["id"]
    if candidate["status"] != "CANDIDATE":
        candidate["directCorridorObstacles"] = corridor_obstacles(spec)
    return candidate


def reserve(board, candidate):
    prefix = "candidate:" + candidate["id"]
    net = candidate["net"]
    new_copper = [dict(id=f"{prefix}:track:{i}", kind="track", net=net, layers=[t["layer"]],
                       points=t["points"], width=t["width"]) for i, t in enumerate(candidate["tracks"])]
    new_holes = []
    for i, via in enumerate(candidate["vias"]):
        shared = dict(kind="circle", net=net, x=via["x"], y=via["y"])
        new_copper.append(dict(shared, id=f"{prefix}:via:{i}", layers=[1, 2], diameter=via["diameter"]))
        new_holes.append(dict(shared, id=f"{prefix}:drill:{i}", diameter=via["hole"], plated=True))
    reserved = {obj["id"] for obj in board["copper"] + board["holes"]}
    for obj in new_copper + new_holes:
        if obj["id"] in reserved:
            raise InputError(f"Candidate id conflicts with existing object: {obj['id']}")
    return dict(board, copper=board["copper"] + new_copper, holes=board["holes"] + new_holes)


def plan_group(board, request):
    jobs, rules = validate_group(board, request)
    results = []
    current = board
    for job in jobs:
        candidate = try_connection(current, rules, job)
        if candidate["status"] == "CANDIDATE":
            current = reserve(current, candidate)
        results.append(candidate)
    count = sum(row["status"] == "CANDIDATE" for row in results)
    return dict(schema=SCHEMA, status="CANDIDATE" if count == len(results) else "PARTIAL" if count else "BLOCKED",
                sourceRevision=board["sourceRevision"], pcbUuid=board["pcbUuid"], accepted=count,
                requested=len(results), connections=results,
                scope="Offline additive candidates. Corridor hits describe the direct corridor only. Original geometry retained.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("geometry", type=Path)
    parser.add_argument("group", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        board, a = load_document(args.geometry)
        group, b = load_document(args.group)
        result = plan_group(board, group)
        if load_document(args.geometry)[1] != a or load_document(args.group)[1] != b:
            raise InputError("Group inputs changed during planning")
        write_report(args.out, result, [args.geometry, args.group])
        print(f"{result['status']}: {result['accepted']}/{result['requested']}")
        return 0 if result["status"] == "CANDIDATE" else 1
    except (ValueError, KeyError, TypeError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
