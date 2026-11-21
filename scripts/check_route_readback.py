"""Verify a saved additive joint-route candidate against recovered EPRO geometry."""
import argparse
import math
from pathlib import Path
import sys

from build_ground_plane import shape, polygon
from check_copper_connectivity import geometry_dependency, number
from check_layout import load_document, write_report
from check_project_handoff import InputError
from export_epro_geometry import SCHEMA as GEOMETRY
from plan_group_placement import indexed
from plan_joint_route import SCHEMA as PLAN

SCHEMA = "easyeda-route-readback-report/v1"


def connected(board, net, start, end):
    copper = {o["id"]: o for o in board["copper"] if o["net"] == net}
    holes = {o["id"]: o for o in board["holes"] if o["plated"] and o["net"] == net}
    if start not in copper or end not in copper:
        return False
    shapes = {pid: shape(obj) for pid, obj in copper.items()}
    vertices = {layer: [pid for pid, obj in copper.items() if layer in obj["layers"]]
                for layer in board["copperLayers"]}
    pending = [(start, layer) for layer in copper[start]["layers"]]
    visited = set()
    while pending:
        pid, layer = pending.pop()
        if (pid, layer) in visited:
            continue
        visited.add((pid, layer))
        if pid == end:
            return True
        pending.extend((other, layer) for other in vertices[layer]
                       if (other, layer) not in visited and shapes[pid].intersects(shapes[other]))
        drilled = holes.get(pid + ":drill")
        if drilled and shapes[pid].covers(shape(drilled)):
            pending.extend((pid, side) for side in copper[pid]["layers"] if side != layer)
    return False


def audit(before, plan, after, tolerance):
    geometry_dependency()
    from shapely.geometry import LineString
    from shapely.ops import unary_union

    if not 0 < number(tolerance) <= .025:
        raise InputError("Explicit readback tolerance must be in (0, 0.025] mm")
    if (any(b.get("schema") != GEOMETRY or b.get("unit") != "mm" or b.get("copperLayers") != [1, 2]
            for b in (before, after)) or plan.get("schema") != PLAN or plan.get("status") != "CANDIDATE"):
        raise InputError("Expected supported two-layer snapshots and a complete joint candidate")
    if before["sourceRevision"] != plan["sourceRevision"] or not (
            before["pcbUuid"] == after["pcbUuid"] == plan["pcbUuid"]):
        raise InputError("The baseline revision and native PCB UUID must match the candidate")
    planned = indexed(plan["connections"])
    if not planned or len(planned) != plan["requested"] or any(o["status"] != "CANDIDATE" for o in planned.values()):
        raise InputError("Candidate must contain every requested connection")
    before_copper, after_copper = [indexed(b["copper"]) for b in (before, after)]
    before_holes, after_holes = [indexed(b["holes"]) for b in (before, after)]
    moved = (plan["groupMove"] or {}).get("movedPadGeometry", {})
    violations = []

    def problem(code, item):
        violations.append({"code": code, "object": item})

    def close(a, b):
        return abs(a - b) <= tolerance + 1e-9

    def dimension_matches(a, b):
        return abs(a - b) <= min(tolerance, .0005) + 1e-9

    if not polygon(before["board"]).equals(polygon(after["board"])):
        problem("board_outline_changed", before["pcbUuid"])
    if before.get("componentCount") != after.get("componentCount"):
        problem("component_count_changed", before["pcbUuid"])
    if set(moved) - before_copper.keys():
        raise InputError("Moved pads must exist in baseline")
    for ident, original in before_copper.items():
        actual = after_copper.get(ident)
        if ident not in moved:
            if actual != original:
                problem("existing_copper_changed", ident)
            continue
        expected = dict(original, **moved[ident])
        position_fields = {"x", "y", "rotation"}
        if (original["kind"] != "pad" or not actual
                or {k: v for k, v in actual.items() if k not in position_fields}
                != {k: v for k, v in expected.items() if k not in position_fields}
                or not all(close(actual[k], expected[k]) for k in ("x", "y"))
                or abs((actual.get("rotation", 0) - expected.get("rotation", 0) + 180) % 360 - 180) > .02):
            problem("moved_pad_mismatch", ident)
    for ident, hole in before_holes.items():
        if after_holes.get(ident) != hole:
            problem("existing_drill_changed", ident)

    expected_lines, actual_lines = {}, {}
    expected_vias = []
    for route in planned.values():
        for line in route["tracks"]:
            key = (line["net"], line["layer"], line["width"])
            expected_lines.setdefault(key, []).append(LineString(line["points"]))
        expected_vias.extend(route["vias"])
    vias = []
    for ident in sorted(after_copper.keys() - before_copper.keys()):
        actual = after_copper[ident]
        if actual["kind"] == "track" and len(actual["layers"]) == 1:
            keys = [key for key in expected_lines if key[:2] == (actual["net"], actual["layers"][0])
                    and dimension_matches(key[2], actual["width"])]
            if len(keys) == 1:
                actual_lines.setdefault(keys[0], []).append(LineString(actual["points"]))
            else:
                problem("unexpected_track_net_layer_or_width", ident)
        elif actual["kind"] == "circle" and set(actual["layers"]) == {1, 2}:
            vias.append(actual)
        else:
            problem("unexpected_new_copper", ident)
    for key, lines in expected_lines.items():
        expected = unary_union(lines)
        actual = unary_union(actual_lines.get(key, []))
        if (actual.is_empty or not actual.buffer(tolerance).covers(expected)
                or not expected.buffer(tolerance).covers(actual)):
            problem("track_path_mismatch", list(key))

    matched = set()
    for item in vias:
        hole = after_holes.get(item["id"] + ":drill")
        matches = [i for i, v in enumerate(expected_vias) if i not in matched and item["net"] == v["net"]
                   and math.hypot(item["x"] - v["x"], item["y"] - v["y"]) <= tolerance
                   and dimension_matches(item["diameter"], v["diameter"])]
        if (len(matches) != 1 or not hole or not hole["plated"] or hole["net"] != item["net"]
                or hole["kind"] != "circle" or hole["id"] in before_holes
                or math.hypot(hole["x"] - item["x"], hole["y"] - item["y"]) > tolerance
                or not dimension_matches(hole["diameter"], expected_vias[matches[0]]["hole"])):
            problem("new_via_or_drill_mismatch", item["id"])
        else:
            matched.add(matches[0])
    for i in sorted(set(range(len(expected_vias))) - matched):
        problem("missing_planned_via", i)
    for ident in sorted(after_holes.keys() - before_holes.keys() - {v["id"] + ":drill" for v in vias}):
        problem("unexpected_new_drill", ident)
    for route in planned.values():
        if not connected(after, route["net"], route["fromPadId"], route["toPadId"]):
            problem("declared_connection_open", route["id"])
    return dict(schema=SCHEMA, passed=not violations, pcbUuid=after["pcbUuid"], sourceRevision=after["sourceRevision"],
                checkedConnections=len(planned), violations=violations,
                scope="Additive native geometry readback. Run separate native DRC and refreshed CAM copper checks.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("before", "plan", "after"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--tolerance-mm", required=True, type=float)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    paths = [args.before, args.plan, args.after]
    try:
        records = [load_document(path) for path in paths]
        if records[1][0].get("geometryInputSha256") != records[0][1]["sha256"]:
            raise InputError("Plan does not bind the exact saved baseline input")
        result = audit(*(record[0] for record in records), args.tolerance_mm)
        if [load_document(path)[1] for path in paths] != [record[1] for record in records]:
            raise InputError("Input changed during native readback audit")
        write_report(args.out, result, paths)
        print("PASS" if result["passed"] else f"FAIL: {len(result['violations'])} findings")
        return 0 if result["passed"] else 1
    except (ValueError, TypeError, KeyError, OSError, AttributeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
