#!/usr/bin/env python3
"""Propose an offline cleanup for one ordered, fixed-width PCB track chain."""
from __future__ import annotations

import argparse
from collections import Counter
import json
import math
from pathlib import Path
import sys

from build_ground_plane import polygon, shape
from check_copper_connectivity import Unsupported, geometry_dependency, number
from check_layout import load_document

INPUT_SCHEMA = "easyeda-route-cleanup-input/v1"
OUTPUT_SCHEMA = "easyeda-route-cleanup-candidate/v1"
EPS = 1e-8  # mm, for numerical geometry only
MODES = {"equal-copper", "shorten-ordinary"}


def xy(value):
    if not isinstance(value, list) or len(value) != 2:
        raise Unsupported("Expected an XY point in millimeters")
    return tuple(number(v) for v in value)


def chain(copper, ids, start):
    if not isinstance(ids, list) or not ids or len(set(ids)) != len(ids):
        raise Unsupported("trackIds must identify an ordered, unique, nonempty track chain")
    first = copper[ids[0]]
    layers, net = first["layers"], first["net"]
    if len(layers) != 1 or not isinstance(net, str) or not net.strip():
        raise Unsupported("Chain must use one explicit copper layer and a named net")
    width = number(first["width"], True)
    points = [start]
    for ident in ids:
        obj = copper[ident]
        if (obj["kind"] != "track" or obj["layers"] != layers or obj["net"] != net
                or number(obj["width"], True) != width or obj.get("locked", False) is not False):
            raise Unsupported(f"{ident}: expected an unlocked track on the same net, layer and width")
        part = [xy(p) for p in obj["points"]]
        if len(part) < 2 or any(a == b for a, b in zip(part, part[1:])):
            raise Unsupported(f"{ident}: invalid or zero-length track segment")
        if part[-1] == points[-1]:
            part.reverse()
        if part[0] != points[-1]:
            raise Unsupported(f"{ident}: chain endpoint mismatch, preserve exact source coordinates")
        points.extend(part[1:])
    if len(points) > 96:
        raise Unsupported("Chain exceeds 96 vertices, select a smaller region")
    return points, layers[0], net, width


def shortcuts(a, b, mode):
    """Only H/V/45 shortcuts. Both offsets and the endpoint order are explicit."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    if min(abs(dx), abs(dy)) <= EPS or abs(abs(dx) - abs(dy)) <= EPS:
        yield [a, b]
        return
    if mode == "equal-copper":
        # An existing non-45 straight diagonal can still be coalesced
        # when the later geometry equality check proves that no copper moves.
        yield [a, b]
        return
    step = min(abs(dx), abs(dy))
    sx, sy = math.copysign(step, dx), math.copysign(step, dy)
    yield [a, (a[0] + sx, a[1] + sy), b]
    yield [a, (b[0] - sx, b[1] - sy), b]


def measure(points):
    return {"segments": len(points) - 1, "centerlineMm": sum(math.dist(a, b) for a, b in zip(points, points[1:]))}


def cleanup(spec):
    geometry_dependency()
    from shapely.geometry import LineString, Point, box
    from shapely.ops import unary_union
    from shapely.strtree import STRtree

    if not isinstance(spec, dict) or spec.get("schema") != INPUT_SCHEMA or spec.get("unit") != "mm":
        raise Unsupported(f"Expected {INPUT_SCHEMA} and mm")
    revision, mode = spec["sourceRevision"], spec["mode"]
    if not isinstance(revision, str) or not revision.strip() or mode not in MODES:
        raise Unsupported("Explicit sourceRevision and supported mode required")
    layers = spec["copperLayers"]
    if (not isinstance(layers, list) or not layers or any(type(l) is not int or l <= 0 for l in layers)
            or len(set(layers)) != len(layers)):
        raise Unsupported("Declare the actual copper layer IDs")
    budget = spec.get("maxAttempts", 500)
    if type(budget) is not int or not 1 <= budget <= 5000:
        raise Unsupported("maxAttempts must be between 1 and 5000")
    all_copper = spec["copper"]
    by_id = {o["id"]: o for o in all_copper}
    if len(by_id) != len(all_copper) or any(not isinstance(i, str) or not i for i in by_id):
        raise Unsupported("Every copper object needs a unique nonempty ID")
    ids = spec["trackIds"]
    original, layer, net, width = chain(by_id, ids, xy(spec["start"]))
    id_set = set(ids)
    line = LineString(original)
    if not line.is_simple or line.is_closed:
        raise Unsupported("Use one simple open chain")
    keep_points = [Point(xy(p)) for p in spec.get("protectedPoints", [])]
    if any(line.distance(p) > EPS for p in keep_points):
        raise Unsupported("Protected points must lie on the selected original chain")
    edge = number(spec["edgeClearance"])
    if edge < 0:
        raise Unsupported("Negative board-edge clearance")
    allowed = polygon(spec["board"]).buffer(-edge)
    if "editRegion" in spec:
        allowed = allowed.intersection(polygon(spec["editRegion"]))
    clearances = {n: number(v, True) for n, v in spec["clearanceByNet"].items()}

    def copper_shape(path):
        return unary_union([LineString([a, b]).buffer(width / 2, quad_segs=64)
                            for a, b in zip(path, path[1:])])

    baseline = copper_shape(original)
    foreign, contacts, own = [], [], []
    for item in all_copper:
        item_layers, item_net = item["layers"], item["net"]
        if not item_layers or any(type(l) is not int or l not in layers for l in item_layers):
            raise Unsupported(f"{item['id']}: undeclared copper layer")
        geom = shape(item)
        if layer not in item_layers or item["id"] in id_set:
            continue
        if item_net == net:
            own.append((item["id"], geom))
            contact = geom.intersection(baseline)
            if not contact.is_empty:
                contacts.append((item["id"], contact))
        else:
            foreign.append((item["id"], geom, clearances["NC" if item_net is None else item_net]))
    for kind in ("holes", "keepouts"):
        for i, item in enumerate(spec[kind]):
            clearance = number(item["clearance"])
            if clearance < 0:
                raise Unsupported(f"{kind}[{i}]: negative clearance")
            geom = shape(item)
            if kind == "holes":
                if type(item["plated"]) is not bool:
                    raise Unsupported("Hole plating must be explicit")
                if item["plated"] and item["net"] == net:
                    # Same-net drilled barrels can be intentional contacts. The
                    # adapter still supplies their copper rings separately.
                    continue
                if item["plated"]:
                    clearance = max(clearance, clearances["NC" if item["net"] is None else item["net"]])
            foreign.append((item.get("id", f"{kind}[{i}]"), geom, clearance))
    tree = STRtree([g for _, g, _ in foreign])
    max_gap = max((c for _, _, c in foreign), default=0.0) + EPS
    original_contacts = {name for name, _ in contacts}
    baseline_with_tolerance = baseline.buffer(EPS)

    def obstacles(copper_geom):
        x0, y0, x1, y1 = copper_geom.bounds
        candidates = sorted(tree.query(box(x0-max_gap, y0-max_gap, x1+max_gap, y1+max_gap)))
        for index in candidates:
            name, geom, gap = foreign[index]
            if copper_geom.intersects(geom) or copper_geom.distance(geom) + EPS < gap:
                return name
        return None

    def assess(path):
        replacement = LineString(path)
        if not replacement.is_simple or any(replacement.distance(p) > EPS for p in keep_points):
            return "protected_point_or_self_intersection"
        geom = copper_shape(path)
        if not allowed.covers(geom):
            return "board_edge_or_edit_region"
        blocker = obstacles(geom)
        if blocker is not None:
            return "clearance:" + blocker
        # Preserve the extent of every existing contact, including branches,
        # pad entry, vias, and solid pours, even if supplied as polygons.
        padded = geom.buffer(EPS)
        for name, contact in contacts:
            if not padded.covers(contact):
                return "lost_contact:" + name
        original_contacts = {name for name, _ in contacts}
        for name, other in own:
            if name not in original_contacts and geom.intersects(other):
                return "new_contact:" + name
        if mode == "equal-copper" and not (padded.covers(baseline) and baseline_with_tolerance.covers(geom)):
            return "copper_changed"
        return None

    before = measure(original)
    report = {
        "schema": OUTPUT_SCHEMA, "unit": "mm", "sourceRevision": revision, "mode": mode,
        "status": "UNCHANGED", "reason": None, "sourceTrackIds": ids,
        "replacement": None, "before": before, "after": before,
        "preservedCopperContacts": [name for name, _ in contacts],
        "attempts": 0, "rejected": {}, "normalizedCopperDifferenceMm2": 0.0,
    }
    if not allowed.covers(baseline) or (blocker := obstacles(baseline)) is not None:
        report["reason"] = "baseline_board_edge_or_edit_region" if not allowed.covers(baseline) else "baseline_clearance:" + blocker
        return report

    points, attempts = original, 0
    rejected = Counter()
    while attempts < budget:
        changed = False
        for span in range(len(points) - 1, 1, -1):
            for start in range(len(points) - span):
                end = start + span
                for path in shortcuts(points[start], points[end], mode):
                    if attempts >= budget:
                        break
                    if len(path) >= span + 1:
                        continue
                    candidate = points[:start] + path + points[end + 1:]
                    attempts += 1
                    if measure(candidate)["centerlineMm"] > measure(points)["centerlineMm"] + EPS:
                        rejected["longer_path"] += 1
                        continue
                    reason = assess(candidate)
                    if reason is not None:
                        rejected[reason] += 1
                        continue
                    points, changed = candidate, True
                    break
                if changed or attempts >= budget:
                    break
            if changed or attempts >= budget:
                break
        if not changed:
            break
    report.update(attempts=attempts, rejected=dict(rejected))
    if points == original:
        report["reason"] = "attempt_limit" if attempts >= budget else "no_safe_simplification"
        return report
    if assess(points) is not None:
        raise Unsupported("Final candidate failed geometric recheck")
    report.update(
        status="CANDIDATE", reason="attempt_limit" if attempts >= budget else None, after=measure(points),
        normalizedCopperDifferenceMm2=baseline.symmetric_difference(copper_shape(points)).area,
        replacement={"net": net, "layer": layer, "width": width, "points": [list(p) for p in points]},
    )
    return report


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
        result = cleanup(spec)
        if load_document(args.input)[1] != proof:
            raise Unsupported("Input changed during cleanup")
        result["inputs"] = {proof["file"]: proof["sha256"]}
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({k: result[k] for k in ("status", "reason", "before", "after")}))
        return 0 if result["status"] == "CANDIDATE" else 1
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
