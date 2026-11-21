#!/usr/bin/env python3
"""Compare explicitly supplied rigid moves for one PCB functional group."""
from __future__ import annotations

import argparse
from itertools import combinations
import json
from pathlib import Path
import sys

from build_ground_plane import polygon, shape
from check_copper_connectivity import Unsupported, geometry_dependency, number
from check_layout import load_document

INPUT_SCHEMA = "easyeda-group-placement-input/v1"
OUTPUT_SCHEMA = "easyeda-group-placement-report/v1"


def point(value):
    if not isinstance(value, list) or len(value) != 2:
        raise Unsupported("Expected global XY point in mm")
    return tuple(number(v) for v in value)


def indexed(items):
    if not isinstance(items, list):
        raise Unsupported("Expected a list of objects with IDs")
    out = {o["id"]: o for o in items}
    if len(out) != len(items) or any(not isinstance(i, str) or not i.strip() for i in out):
        raise Unsupported("IDs must be unique and nonempty")
    return out


def surfaces(values):
    if not isinstance(values, list) or not values or any(v not in ("TOP", "BOTTOM") for v in values):
        raise Unsupported("Declare occupied TOP and/or BOTTOM surfaces")
    return set(values)


def compare(spec):
    geometry_dependency()
    from shapely.affinity import rotate, translate
    from shapely.geometry import Point

    if not isinstance(spec, dict) or spec.get("schema") != INPUT_SCHEMA or spec.get("unit") != "mm":
        raise Unsupported(f"Expected {INPUT_SCHEMA} and mm")
    if not isinstance(spec["sourceRevision"], str) or not spec["sourceRevision"].strip():
        raise Unsupported("Explicit sourceRevision required")
    board = polygon(spec["board"])
    body_gap = number(spec["bodyGapMm"])
    body_to_pad = number(spec["bodyToPadGapMm"])
    pad_gap = number(spec["padGapMm"])
    edge = number(spec["edgeGapMm"])
    if min(body_gap, body_to_pad, pad_gap, edge) < 0:
        raise Unsupported("Clearances cannot be negative")
    allowed = board.buffer(-edge)
    comps = indexed(spec["components"])
    group = spec["group"]
    if not isinstance(group, list) or not group or len(set(group)) != len(group) or set(group) - comps.keys():
        raise Unsupported("Group must identify existing unique components")
    moving = set(group)
    pivot = point(spec["pivot"])
    candidates = indexed(spec["candidates"])
    if not candidates or len(candidates) > 12:
        raise Unsupported("Supply one to twelve candidate poses including the baseline when applicable")
    bodies, pads, ownership, pad_angles = {}, {}, {}, {}
    for cid, item in comps.items():
        if type(item["locked"]) is not bool or item["locked"] and cid in moving:
            raise Unsupported(f"{cid}: locked components cannot belong to the moving group")
        bodies[cid] = (surfaces(item["bodySurfaces"]), polygon(item["body"]))
        local = indexed(item["pads"])
        if not local or local.keys() & pads.keys():
            raise Unsupported(f"{cid}: supply uniquely identified actual pads")
        for ident, pad in local.items():
            if pad["kind"] != "pad":
                raise Unsupported(f"{ident}: expected actual pad geometry")
            pads[ident] = (surfaces(pad["surfaces"]), shape(pad), Point(number(pad["x"]), number(pad["y"])), pad["net"])
            ownership[ident] = cid
            pad_angles[ident] = number(pad.get("rotation", 0))
        point(item["origin"])
        number(item["angleDeg"])
    pairs = indexed(spec["criticalPairs"])
    for pair in pairs.values():
        a, b = pads[pair["fromPadId"]], pads[pair["toPadId"]]
        if not isinstance(a[3], str) or not a[3] or a[3] != b[3] or pair["fromPadId"] == pair["toPadId"]:
            raise Unsupported("A critical pair needs two distinct pads on the same named net")
        if "maxStraightMm" in pair:
            number(pair["maxStraightMm"], True)
    keepouts = [(ident, surfaces(o["surfaces"]), shape(o)) for ident, o in indexed(spec["keepouts"]).items()]

    constraints = indexed(spec.get("distanceRules", []))
    for ident, rule in constraints.items():
        if not isinstance(rule.get("basis"), str) or not rule["basis"].strip():
            raise Unsupported(f"{ident}: distance rule needs a project or datasheet basis")
        if rule.get("metric") not in ("edge", "anchor") or not {"minimumMm", "maximumMm"} & rule.keys():
            raise Unsupported(f"{ident}: set edge/anchor metric and a minimum or maximum")
        targets = []
        for field in ("a", "b"):
            item = rule[field]
            kind = item["kind"]
            if kind not in ("body", "pad") or item["id"] not in (bodies if kind == "body" else pads):
                raise Unsupported(f"{ident}: distance rule target must exist")
            targets.append((kind, item["id"]))
        if targets[0] == targets[1]:
            raise Unsupported(f"{ident}: distance rule needs distinct targets")
        lower = number(rule.get("minimumMm", 0))
        upper = number(rule["maximumMm"]) if "maximumMm" in rule else None
        if lower < 0 or upper is not None and upper < lower:
            raise Unsupported(f"{ident}: invalid distance range")

    results = []
    for ident, candidate in candidates.items():
        dx, dy = point(candidate["translation"])
        turn = number(candidate["rotationDeg"])
        if turn not in (0, 90, 180, 270):
            raise Unsupported(f"{ident}: use explicit 0/90/180/270 degree rotation")

        def placed(geometry, owner):
            return translate(rotate(geometry, turn, origin=pivot), dx, dy) if owner in moving else geometry

        body = {k: (s, placed(g, k)) for k, (s, g) in bodies.items()}
        pad = {k: (s, placed(g, ownership[k]), placed(p, ownership[k])) for k, (s, g, p, _) in pads.items()}
        violations, nearest = [], {}

        def check_gap(a, b, left, right, minimum, kind):
            gap = left.distance(right)
            if kind not in nearest or gap < nearest[kind]["gapMm"]:
                nearest[kind] = {"objects": [a, b], "gapMm": gap}
            if left.intersects(right) or gap + 1e-9 < minimum:
                violations.append({"kind": kind, "objects": [a, b], "gapMm": gap, "requiredMm": minimum})

        for kind, objects in (("body", body), ("pad", pad)):
            for obj, (side, geometry, *_) in objects.items():
                owner = obj if kind == "body" else ownership[obj]
                if owner not in moving:
                    continue
                if not allowed.covers(geometry):
                    violations.append({"kind": kind + "_edge", "objects": [obj]})
                for name, sides, obstacle in keepouts:
                    if side & sides:
                        check_gap(obj, name, geometry, obstacle, 0, kind + "_keepout")

        for a, b in combinations(body, 2):
            if moving.intersection((a, b)) and body[a][0] & body[b][0]:
                check_gap(a, b, body[a][1], body[b][1], body_gap, "body_to_body")
        for cid, (side, geometry) in body.items():
            for pid, (pside, pgeom, _) in pad.items():
                owner = ownership[pid]
                if cid != owner and moving.intersection((cid, owner)) and side & pside:
                    check_gap(cid, pid, geometry, pgeom, body_to_pad, "body_to_pad")
        for a, b in combinations(pad, 2):
            oa, ob = ownership[a], ownership[b]
            if oa != ob and moving.intersection((oa, ob)) and pad[a][0] & pad[b][0]:
                check_gap(a, b, pad[a][1], pad[b][1], pad_gap, "pad_to_pad")

        distances = {}
        for key, pair in pairs.items():
            gap = pad[pair["fromPadId"]][2].distance(pad[pair["toPadId"]][2])
            distances[key] = gap
            if "maxStraightMm" in pair and gap > pair["maxStraightMm"]:
                violations.append({"kind": "critical_pair_distance", "objects": [key],
                                   "distanceMm": gap, "maximumMm": pair["maxStraightMm"]})
        positions = {}
        for cid in group:
            item = comps[cid]
            x, y = placed(Point(point(item["origin"])), cid).coords[0]
            positions[cid] = {"origin": [x, y], "angleDeg": (item["angleDeg"] + turn) % 360}
        moved_pads = {pid: {"x": center.x, "y": center.y, "rotation": (pad_angles[pid] + turn) % 360}
                      for pid, (_, _, center) in pad.items() if ownership[pid] in moving}
        measurements = []
        for key, rule in constraints.items():
            geometries = []
            for target in (rule["a"], rule["b"]):
                target_id = target["id"]
                if target["kind"] == "pad":
                    geometry = pad[target_id][1 if rule["metric"] == "edge" else 2]
                elif rule["metric"] == "edge":
                    geometry = body[target_id][1]
                else:
                    geometry = placed(Point(point(comps[target_id]["origin"])), target_id)
                geometries.append(geometry)
            gap = geometries[0].distance(geometries[1])
            lower, upper = rule.get("minimumMm", 0), rule.get("maximumMm")
            failed = gap + 1e-9 < lower or upper is not None and gap - 1e-9 > upper
            measurements.append({"ruleId": key, "metric": rule["metric"], "distanceMm": gap,
                                 "basis": rule["basis"], "passed": not failed})
            if failed:
                violations.append({"kind": "placement_distance_rule", "objects": [rule["a"]["id"], rule["b"]["id"]],
                                   "ruleId": key, "distanceMm": gap, "minimumMm": lower, "maximumMm": upper})
        results.append({"id": ident, "status": "REJECTED" if violations else "GEOMETRIC_CANDIDATE",
                        "violations": violations, "straightPairDistancesMm": distances, "closestClearances": nearest,
                        "groupPositions": positions, "movedPadGeometry": moved_pads,
                        "distanceRules": measurements})
    return {"schema": OUTPUT_SCHEMA, "unit": "mm", "sourceRevision": spec["sourceRevision"], "candidates": results,
            "limits": "Planar body/pad/keepout gate only. Trial-route and inspect actual return paths before selecting."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.out.resolve() == args.input.resolve() or args.out.is_symlink() or (args.out.exists() and args.out.stat().st_nlink > 1):
            raise Unsupported("Output must not overwrite/alias input")
        if args.out.exists() and json.loads(args.out.read_text("utf-8")).get("schema") != OUTPUT_SCHEMA:
            raise Unsupported("Refusing to overwrite an unrelated file")
        spec, proof = load_document(args.input)
        result = compare(spec)
        if load_document(args.input)[1] != proof:
            raise Unsupported("Input changed during placement comparison")
        result["inputs"] = {proof["file"]: proof["sha256"]}
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        statuses = {r["id"]: r["status"] for r in result["candidates"]}
        print(json.dumps(statuses, ensure_ascii=False))
        return 0 if "GEOMETRIC_CANDIDATE" in statuses.values() else 1
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
