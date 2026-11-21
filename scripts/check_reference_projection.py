"""Screen four-layer outer signal routes against named, adjacent reference copper."""
import argparse
from io import BytesIO
import math
from pathlib import Path
import sys
from zipfile import BadZipFile, ZipFile

from build_ground_plane import polygon
from check_copper_connectivity import geometry_dependency, hole_geometry, render_gerber
from check_layout import load_document, write_report
from check_manufacturing import parse_excellon
from check_project_handoff import InputError, records, sha
from export_epro_geometry import contour, mm

SCHEMA = "easyeda-reference-projection-report/v1"


def audit(project, cam, spec):
    geometry_dependency()
    from shapely.geometry import LineString, Point
    from shapely.ops import unary_union

    if spec.get("schema") != "easyeda-reference-projection-input/v1":
        raise InputError("Expected easyeda-reference-projection-input/v1")
    pcb = spec["pcbUuid"]
    with ZipFile(BytesIO(project)) as z:
        rows = records(z.read(f"PCB/{pcb}.epcb"), "PCB")
    stack = [r[1] for r in rows if r[0] == "LAYER_PHYS" and (r[1] in (1, 2) or 15 <= r[1] <= 44)]
    if len(stack) != 4 or len(set(stack)) != 4 or stack[0] != 1 or stack[-1] != 2:
        raise InputError("Expected a saved four-copper-layer physical stack")
    nets = set(spec["signals"])
    if not nets or not spec["preferredReferenceNet"]:
        raise InputError("Explicit signals and preferred reference net required")
    margin = spec["projectionMarginMm"]
    if not isinstance(margin, (int, float)) or not math.isfinite(margin) or margin < 0:
        raise InputError("Invalid projection margin")

    refs, plane_summaries = {}, []
    with ZipFile(BytesIO(cam)) as z:
        drill_features = []
        for name in spec["drills"]:
            parsed = parse_excellon(z.read(name).decode("utf-8-sig"))
            if parsed["unknown"] or not parsed["ended"]:
                raise InputError("Unverified drill file")
            drill_features.extend(parsed["features"])
        if not drill_features:
            raise InputError("Explicit complete drill inputs are required")
        drills = unary_union([hole_geometry(h) for h in drill_features])
        for signal_layer, ref_layer in ((1, stack[1]), (2, stack[2])):
            selected = spec["references"][str(signal_layer)]
            if selected["layer"] != ref_layer:
                raise InputError("Selected reference layer is not adjacent in physical stack")
            name = selected["net"]
            source = []
            for r in rows:
                if r[0] == "FILL" and r[4] == ref_layer and r[3] == name:
                    if r[6] != 0 or len(r[7]) != 1:
                        raise InputError("Reference FILL has an unsupported style or contour")
                    source.append(polygon(contour(r[7][0])))
                if r[0] == "POUR" and r[4] == ref_layer and r[3] == name:
                    raise InputError("Reference uses dynamic copper outside this audit scope")
            if not source:
                raise InputError(f"No explicit reference FILL for {name} on {ref_layer}")
            material, _ = render_gerber(z.read(selected["gerber"]).decode("utf-8-sig"))
            expected_plane = unary_union(source).difference(drills)
            overlap = expected_plane.intersection(material)
            refs[signal_layer] = (ref_layer, name, overlap)
            plane_summaries.append(dict(layer=ref_layer, net=name, sourceAreaMm2=expected_plane.area,
                                        camOverlapMm2=overlap.area))

    segments, vias = [], []
    if any(r[0] == "ARC" and r[3] in nets for r in rows):
        raise InputError("Selected signals use unsupported curved tracks")
    by_net_layer = {}
    for r in rows:
        if r[0] == "FILL" and r[3] in nets:
            if r[4] not in refs or r[6] != 0 or len(r[7]) != 1:
                raise InputError("Selected signal FILL is not a supported outer-layer region")
            by_net_layer.setdefault((r[3], r[4]), []).append(polygon(contour(r[7][0])))
        if r[0] != "LINE" or r[3] not in nets:
            continue
        layer, name = r[4], r[3]
        if layer not in refs:
            raise InputError("Selected signals route on an inner layer")
        line = LineString([(mm(r[5]), mm(r[6])), (mm(r[7]), mm(r[8]))])
        by_net_layer.setdefault((name, layer), []).append(line.buffer(mm(r[9]) / 2))
        ref_layer, ref_net, reference = refs[layer]
        footprint = line.buffer(mm(r[9]) / 2 + margin)
        uncovered = footprint.difference(reference)
        segments.append(dict(id=r[1], net=name, layer=layer, referenceLayer=ref_layer, referenceNet=ref_net,
                             lengthMm=line.length, gapAlongCenterMm=line.difference(reference).length,
                             uncoveredMm2=uncovered.area,
                             gapBoundsMm=list(uncovered.bounds) if not uncovered.is_empty else None))
    if nets != {r["net"] for r in segments}:
        raise InputError("At least one selected signal is missing routed segments")
    for r in rows:
        if r[0] != "VIA" or r[3] not in nets:
            continue
        point = Point(mm(r[5]), mm(r[6]))
        radius = mm(r[8]) / 2
        touching = [layer for layer in (1, 2)
                    if any(copper.distance(point) < radius for copper in by_net_layer.get((r[3], layer), []))]
        vias.append(dict(id=r[1], net=r[3], xyMm=[point.x, point.y], observedSignalCopperLayers=touching,
                         differentReferences=len(touching) == 2 and refs[1][1] != refs[2][1]))
    issues = (any(r["uncoveredMm2"] > 1e-6 or r["referenceNet"] != spec["preferredReferenceNet"] for r in segments)
              or any(r["differentReferences"] or len(r["observedSignalCopperLayers"]) != 2 for r in vias))
    return dict(schema=SCHEMA, status="REVIEW" if issues else "GEOMETRY_COVERED", pcbUuid=pcb,
                projectSha256=sha(project), camSha256=sha(cam), physicalCopperOrder=stack,
                projectionMarginMm=margin, preferredReferenceNet=spec["preferredReferenceNet"],
                planes=plane_summaries, segments=segments, signalVias=vias,
                scope="Named FILL intersected with Gerber, after drilling. No claim of impedance, plane connectivity or return transition quality.")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("project", type=Path)
    p.add_argument("gerber", type=Path)
    p.add_argument("settings", type=Path)
    p.add_argument("--out", required=True, type=Path)
    args = p.parse_args()
    inputs = (args.project, args.gerber, args.settings)
    try:
        project, cam = args.project.read_bytes(), args.gerber.read_bytes()
        spec, digest = load_document(args.settings)
        result = audit(project, cam, spec)
        if (args.project.read_bytes() != project or args.gerber.read_bytes() != cam
                or load_document(args.settings)[1] != digest):
            raise InputError("Inputs changed during projection")
        write_report(args.out, result, inputs)
        print(f"{result['status']}: {len(result['segments'])} segments, {len(result['signalVias'])} vias")
        return 1 if result["status"] == "REVIEW" else 0
    except (BadZipFile, ValueError, KeyError, TypeError, IndexError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
