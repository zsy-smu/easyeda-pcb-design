"""Compare fixed-footprint SMD placement permutations by routing the actual nets offline."""
import argparse
from itertools import permutations
import math
from pathlib import Path
import sys

from build_ground_plane import polygon
from check_copper_connectivity import number, geometry_dependency
from check_layout import load_document, write_report
from check_project_handoff import InputError
from plan_local_route import core
from plan_route_group import plan_group, validate_group

INPUT = "easyeda-slot-assignment-input/v1"
OUTPUT = "easyeda-slot-assignment-report/v1"
METRICS = ("vias", "non45Segments", "lengthMm", "bends")
EPS = 1e-8


def named_set(values):
    if not isinstance(values, list) or any(not isinstance(v, str) or not v.strip() for v in values):
        raise InputError("Expected explicit nonempty names")
    if len(values) != len(set(values)):
        raise InputError("Duplicate name")
    return set(values)


def check_group(board, request):
    if (request.get("schema") != INPUT or board.get("unit") != "mm"
            or not board.get("pcbUuid") or request["pcbUuid"] != board["pcbUuid"]
            or not board.get("sourceRevision")):
        raise InputError("Bind the exact PCB UUID and millimetre snapshot")
    group = dict(request, schema="easyeda-route-group-input/v1")
    jobs, rules = validate_group(board, group)
    if len(jobs) > 8 or type(rules["maxExpanded"]) is not int or not 1 <= rules["maxExpanded"] <= 50000:
        raise InputError("Use 1–8 connections and 1–50000 expansions per search")
    if type(rules["allowVias"]) is not bool:
        raise InputError("Choose allowVias explicitly")
    parts = request["components"]
    if not isinstance(parts, list) or not 2 <= len(parts) <= 4:
        raise InputError("Supply 2–4 explicitly movable components")
    ids = [part["id"] for part in parts]
    selected = named_set(ids)
    invariant = named_set(request["invariantNets"])
    protected = named_set(request["protectedNets"])
    objects = board["copper"] + board["holes"]
    named_set([obj["id"] for obj in objects])
    if any(h.get("componentId") in selected or any(h["id"].startswith(k+":") for k in ids)
           for h in board["holes"]):
        raise InputError("Through holes or other component drills cannot move")
    placements = board["placements"]
    slots, template, refs = {}, None, []
    for part in parts:
        ident = part["id"]
        pose = placements[ident]
        refs.append(pose["ref"])
        if pose["locked"] is not False or part["movable"] is not True:
            raise InputError("Placement is locked, unknown or not explicitly movable")
        layer = pose["layer"]
        if type(layer) is not int or layer not in (1, 2) or not pose["footprint"]:
            raise InputError("Unknown placement layer or footprint")
        x, y = map(number, pose["origin"])
        x0, y0, x1, y1 = map(number, part["bodyMm"])
        if not (x0 <= x <= x1 and y0 <= y <= y1 and x0 < x1 and y0 < y1):
            raise InputError("Expected positive, absolute XY body bounds around each origin")
        pins, geom = {}, {}
        for obj in board["copper"]:
            if obj.get("componentId") != ident:
                continue
            if (obj["kind"] != "pad" or obj["layers"] != [layer] or not obj["net"]
                    or obj.get("ref") != pose["ref"] or obj.get("locked", False) is not False
                    or obj.get("footprint", pose["footprint"]) != pose["footprint"]
                    or obj.get("hole") or obj.get("geometryTolerance", 0)):
                raise InputError("Require identified, unlocked, same-side SMD pads only")
            pin = str(obj["pin"])
            if not pin or obj["pin"] is None or pin in pins or obj["net"] in protected:
                raise InputError("Unnamed/duplicate pin or protected net")
            pins[pin] = obj
            geom[pin] = (obj["shape"], obj["width"], obj["height"], number(obj["rotation"]) % 360,
                         round(number(obj["x"])-x, 8), round(number(obj["y"])-y, 8))
        if len(pins) < 2:
            raise InputError("At least two identified pads per component required")
        body = tuple(round(v, 8) for v in (x0-x, y0-y, x1-x, y1-y))
        signature = (pose["footprint"], layer, number(pose["angleDeg"]) % 360, body, geom)
        if template is not None and signature != template:
            raise InputError("Footprint, orientation, per-pin geometry or body differs")
        template = signature
        slots[ident] = pins
    named_set(refs)
    owner = dict(zip(refs, ids))
    if any(p.get("ref") in owner and owner[p["ref"]] != k for k, p in placements.items()):
        raise InputError("A selected designator has multiple placement IDs")
    for obj in objects:
        if obj.get("ref") in owner and obj.get("componentId") != owner[obj["ref"]]:
            raise InputError("A selected designator has missing or inconsistent componentId")
    same = set()
    for pin in slots[ids[0]]:
        nets = {s[pin]["net"] for s in slots.values()}
        if len(nets) == 1:
            same.update(nets)
        elif nets & invariant:
            raise InputError("Invariant net would change physical pad positions")
    if same != invariant:
        raise InputError("Explicitly enumerate every invariant net, and only those")
    changed = {p["net"] for slot in slots.values() for p in slot.values()} - invariant
    if len(jobs) != len(changed) or {j["net"] for j in jobs} != changed:
        raise InputError("Cover all changing nets exactly once")
    for job in jobs:
        number(job["width"], True)
        terminals = [o for o in objects if o["net"] == job["net"]]
        if (len(terminals) != 2 or any(o["kind"] != "pad" for o in terminals)
                or {o["id"] for o in terminals} != {job["fromPadId"], job["toPadId"]}):
            raise InputError("Only unrouted two-pad nets with exact endpoints are supported")
    return ids, slots, group


def reassign(board, slots, assignment):
    poses = dict(board["placements"])
    moved = {}
    for ident, target in assignment.items():
        poses[ident] = dict(poses[ident], origin=list(board["placements"][target]["origin"]))
        for pin, p in slots[ident].items():
            t = slots[target][pin]
            moved[p["id"]] = dict(p, x=t["x"], y=t["y"])
    return dict(board, placements=poses, copper=[moved.get(o["id"], o) for o in board["copper"]])


def pad_problem(board, slots, rules, *, fixed_cores=None):
    """A new net at the same location may need more clearance. Reject any attached copper."""
    region = polygon(board["board"])
    gaps = rules["clearanceByNet"]
    edge = number(rules["edgeClearance"])
    npth = number(rules["npthClearance"])
    if min(edge, npth) < 0:
        raise InputError("Negative edge or NPTH clearance")
    objects = board["copper"] + board["holes"]
    # Only the placement search supplies a cache. Always rebuild the moving pads.
    fixed_cores = fixed_cores or {}
    shapes = {o["id"]: (fixed_cores[o["id"]] if o.get("componentId") not in slots and o["id"] in fixed_cores
                        else core(o)) for o in objects}
    for p in board["copper"]:
        if p.get("componentId") not in slots:
            continue
        geom, radius = shapes[p["id"]]
        if not region.covers(geom) or region.boundary.distance(geom) < radius + edge + EPS:
            return [p["id"], "edge"]
        for o in objects:
            if p["id"] == o["id"] or not set(p["layers"]).intersection(o.get("layers", [1, 2])):
                continue
            other, r = shapes[o["id"]]
            gap = 0 if p["net"] == o["net"] else max(gaps[p["net"]], gaps[o["net"] or "NC"])
            if o.get("plated") is False:
                gap = max(gap, npth)
            tol = number(o.get("geometryTolerance", 0))
            if tol < 0:
                raise InputError("Negative geometry tolerance")
            if geom.distance(other) <= radius + r + gap + tol + EPS:
                return [p["id"], o["id"]]
        for keepout in rules["keepouts"]:
            other, r = core(keepout)
            if geom.distance(other) <= radius + r + number(keepout["clearance"]) + EPS:
                return [p["id"], "keepout"]
    return None


def search(board, request):
    geometry_dependency()
    ids, slots, group = check_group(board, request)
    orders = [group["connections"]]
    if len(orders[0]) > 1:
        orders.append(list(reversed(orders[0])))
    trials, contenders = [], []
    for perm in permutations(ids):
        assignment = dict(zip(ids, perm))
        updated = reassign(board, slots, assignment)
        issue = pad_problem(updated, slots, group["rules"])
        if issue:
            if not trials:
                raise InputError(f"Source pad attached or clearance not verified: {issue}")
            trials.append(dict(assignment=assignment, status="PAD_CONFLICT", conflict=issue))
            continue
        for jobs in orders:
            result = plan_group(updated, dict(group, connections=jobs))
            routes = result["connections"]
            trial = dict(assignment=assignment, order=[j["id"] for j in jobs],
                         moves=sum(a != b for a, b in assignment.items()),
                         status=result["status"], accepted=result["accepted"],
                         expanded=sum(r["expanded"] for r in routes),
                         blocked={r["id"]: r["reason"] for r in routes if r["status"] != "CANDIDATE"})
            trials.append(trial)
            if result["status"] == "CANDIDATE":
                metrics = {k: round(sum(r["metrics"][k] for r in routes), 8) for k in METRICS}
                trial["metrics"] = metrics
                rank = tuple(metrics[k] for k in METRICS) + (trial["moves"],)
                contenders.append((rank, len(trials)-1, routes, updated))
    contenders.sort(key=lambda row: row[0])
    baseline = next((c for c in contenders if c[0][-1] == 0), None)
    exhausted = any("budget_exhausted" in t.get("blocked", {}).values() for t in trials)
    out = dict(schema=OUTPUT, planningOnly=True, unit="mm", pcbUuid=board["pcbUuid"],
               sourceRevision=board["sourceRevision"], trials=trials, budgetExhausted=exhausted,
               baselineTrial=baseline[1] if baseline else None, selectedTrial=None,
               connections=[], moves=[], baselineRoutes=baseline[2] if baseline else [],
               scope="Local alternatives on supplied pad geometry. No edits, global optimum, native DRC or assembly validation.")
    if not contenders:
        return dict(out, status="INCOMPLETE" if exhausted else "BLOCKED")
    # Never trade more vias, length, non-45 segments or bends for a move vs the best baseline.
    if baseline:
        contenders = [c for c in contenders if all(a <= b for a, b in zip(c[0][:-1], baseline[0][:-1]))]
    _, index, routes, updated = contenders[0]
    for ident, target in trials[index]["assignment"].items():
        if ident == target:
            continue
        old, new = board["placements"][ident], updated["placements"][ident]
        out["moves"].append(dict(id=ident, ref=old["ref"], fromMm=old["origin"], toMm=new["origin"],
                                 pads=[dict(id=p["id"], pin=p["pin"], net=p["net"],
                                            toMm=[slots[target][pin][k] for k in ("x", "y")])
                                       for pin, p in slots[ident].items()]))
    return dict(out, status="CANDIDATE", selectedTrial=index, connections=routes,
                comparison=("BASELINE_NOT_SOLVED" if baseline is None else
                            "KEEP_ORIGINAL" if not out["moves"] else "IMPROVED"))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("geometry", type=Path)
    p.add_argument("assignment", type=Path)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    try:
        board, a = load_document(args.geometry)
        spec, b = load_document(args.assignment)
        result = search(board, spec)
        if load_document(args.geometry)[1] != a or load_document(args.assignment)[1] != b:
            raise InputError("Input changed during assignment search")
        result["inputHashes"] = [a["sha256"], b["sha256"]]
        write_report(args.out, result, [args.geometry, args.assignment])
        print(result["status"], result.get("comparison", ""), len(result["trials"]), "trials")
        return 0 if result["status"] == "CANDIDATE" else 1
    except (ValueError, KeyError, TypeError, OSError, IndexError, AttributeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
