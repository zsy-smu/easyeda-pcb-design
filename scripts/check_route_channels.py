"""Measure equal-width track lanes on explicit PCB cross-sections."""
import argparse
import math
from pathlib import Path
import sys

from build_ground_plane import polygon, shape
from check_copper_connectivity import geometry_dependency, number
from check_layout import load_document, write_report
from check_project_handoff import InputError
from plan_group_placement import point, indexed

INPUT = "easyeda-channel-input/v1"
SCHEMA = "easyeda-channel-report/v1"


def intervals(section, geometry):
    from shapely.geometry import Point

    if geometry.is_empty:
        return []
    if geometry.geom_type == "LineString":
        ends = [section.project(Point(geometry.coords[i])) for i in (0, -1)]
        return [sorted(ends)]
    if geometry.geom_type == "Point":
        offset = section.project(geometry)
        return [[offset, offset]]
    return sorted(span for part in geometry.geoms for span in intervals(section, part))


def audit(spec):
    geometry_dependency()
    from shapely.geometry import LineString
    from shapely.ops import unary_union

    if spec.get("schema") != INPUT or spec.get("unit") != "mm" or not spec.get("sourceRevision"):
        raise InputError(f"Expected {INPUT}, mm, and sourceRevision")
    layers = spec["copperLayers"]
    if (not isinstance(layers, list) or not layers or len(layers) != len(set(layers))
            or any(type(layer) is not int or layer < 1 for layer in layers)):
        raise InputError("Provide unique active copper layer IDs")
    board = polygon(spec["board"])
    obstacles = []
    for ident, obj in indexed(spec["obstacles"]).items():
        sides = obj["layers"]
        if not sides or not set(sides).issubset(layers):
            raise InputError(f"{ident}: declare active obstacle layers")
        tolerance = number(obj.get("geometryTolerance", 0))
        if tolerance < 0:
            raise InputError(f"{ident}: negative geometry tolerance")
        obstacles.append((ident, shape(obj), set(sides), tolerance))
    results = []
    sections = indexed(spec["sections"])
    if not sections:
        raise InputError("At least one explicitly chosen cross-section is required")
    for ident, item in sections.items():
        layer = item["layer"]
        width = number(item["widthMm"], True)
        between, margin, edge = (number(item[key]) for key in ("betweenMm", "obstacleGapMm", "edgeGapMm"))
        count = item["requiredLanes"]
        if layer not in layers or min(between, margin, edge) < 0 or type(count) is not int or count < 1:
            raise InputError(f"{ident}: invalid layer, clearances or lane count")
        section = LineString([point(item["from"]), point(item["to"])])
        if section.length <= 1e-8:
            raise InputError(f"{ident}: cross-section endpoints coincide")
        radius = width / 2
        allowed = board.buffer(-edge-radius).intersection(section)
        blocked = [(pid, section.intersection(g.buffer(margin + tol + radius, quad_segs=32)))
                   for pid, g, sides, tol in obstacles if layer in sides]
        spans = intervals(section, allowed.difference(unary_union([g for _, g in blocked])))
        pitch = width + between
        capacity, next_center = 0, 0.0
        for a, b in spans:
            start = max(a, next_center)
            if start > b + 1e-9:
                continue
            fit = 1 + math.floor((max(0, b-start) + 1e-9) / pitch)
            capacity += fit
            next_center = start + fit * pitch
        results.append(dict(id=ident, layer=layer, passed=capacity >= count,
                            lanes=capacity, requiredLanes=count,
                            minimumBundleWidthMm=count * width + (count-1) * between,
                            centerSpansMm=spans, blockingObjects=[pid for pid, g in blocked if not g.is_empty]))
    return dict(schema=SCHEMA, sourceRevision=spec["sourceRevision"], passed=all(r["passed"] for r in results),
                sections=results, scope="One cross-section per result. This does not verify approach, turns, drills or reference planes.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        spec, fingerprint = load_document(args.input)
        result = audit(spec)
        if load_document(args.input)[1] != fingerprint:
            raise InputError("Input changed during channel audit")
        write_report(args.out, result, [args.input])
        print("PASS" if result["passed"] else "INSUFFICIENT_CHANNEL")
        return 0 if result["passed"] else 1
    except (ValueError, KeyError, TypeError, OSError, AttributeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
