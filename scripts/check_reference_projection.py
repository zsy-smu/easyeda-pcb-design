"""Screen four-layer outer signal routes against named, adjacent reference copper."""
import argparse
from io import BytesIO
import math
from pathlib import Path
import re
import sys
from zipfile import BadZipFile, ZipFile

from build_ground_plane import polygon
from check_copper_connectivity import geometry_dependency, hole_geometry, render_gerber
from check_layout import load_document, write_report
from check_manufacturing import parse_excellon
from check_project_handoff import InputError, sha
from export_epro_geometry import board_sections, contour, mm

SCHEMA = "easyeda-reference-projection-report/v1"


def validate_zip(z):
    files = z.infolist()
    if (len(files) > 10000 or sum(x.file_size for x in files) > 256*1024*1024
            or len({x.filename for x in files}) != len(files)):
        raise InputError("Oversize archive or duplicate names")


def transitions(rows, refs, drill_features, vias, max_mm):
    """Only count nearby through vias whose annuli contact both declared plane masks."""
    from shapely.geometry import Point
    if type(max_mm) not in (int,float) or not math.isfinite(max_mm) or max_mm<=0:
        raise InputError("Explicit positive return search distance required")
    same=refs[1][1]==refs[2][1]
    sites=[]
    for row in rows:
        if row[0]!="VIA" or not same or row[3]!=refs[1][1]:
            continue
        if len(row) not in (13,14) or row[4] or (len(row)==14 and row[13]!=[]):
            continue
        center=(mm(row[5]),mm(row[6]))
        hole,diameter=mm(row[7]),mm(row[8])
        if not 0<hole<diameter: continue
        hits=[o for o in drill_features if o["b"] is None and math.dist(center,o["a"])<=.001
              and abs(hole-o["diameterMm"])<=.001]
        if len(hits)!=1:continue
        annulus=Point(center).buffer(diameter/2,quad_segs=48).difference(Point(center).buffer(hole/2,quad_segs=48))
        if all(r[2].intersection(annulus).area>1e-8 for r in refs.values()):
            sites.append((row[1],center))
    results=[]
    for v in vias:
        distances=sorted((math.dist(v["xyMm"],pt),key) for key,pt in sites if key!=v["id"])
        distance,ident=distances[0] if distances else (None,None)
        if set(v["observedSignalCopperLayers"])!={1,2}:reason="unverified_signal_faces"
        elif not same:reason="different_reference_nets"
        elif distance is None: reason="no_matched_return_via"
        elif distance>max_mm:reason="outside_declared_distance"
        else:reason="nearby_geometry_only"
        results.append(dict(id=v["id"],net=v["net"],xyMm=v["xyMm"],reason=reason,
                    nearestReturnVia=ident,centerDistanceMm=distance))
    return dict(radiusMm=max_mm,verifiedGeometryCount=len(sites),signals=results,
            limitation="Annular overlap only. No proof of plating, connected planes or return current.")


def audit(project, cam, spec, *, capture=None):
    geometry_dependency()
    from shapely.geometry import LineString, Point
    from shapely.ops import unary_union

    if spec.get("schema") != "easyeda-reference-projection-input/v1":
        raise InputError("Expected easyeda-reference-projection-input/v1")
    pcb = spec["pcbUuid"]
    with ZipFile(BytesIO(project)) as z:
        validate_zip(z)
        rows, _ = board_sections(z.read(f"PCB/{pcb}.epcb"))
    stack = [r[1] for r in rows if r[0] == "LAYER_PHYS" and (r[1] in (1, 2) or 15 <= r[1] <= 44)]
    if len(stack) != 4 or len(set(stack)) != 4 or stack[0] != 1 or stack[-1] != 2:
        raise InputError("Expected a saved four-copper-layer physical stack")
    for names in (spec["signals"], spec["drills"], [spec["references"][k]["gerber"] for k in ("1", "2")]):
        if (not isinstance(names, list) or not names or any(not isinstance(s, str) or not s.strip() for s in names)
                or len(set(names)) != len(names)):
            raise InputError("Explicit unique signal, drill and reference file names required")
    nets = set(spec["signals"])
    if not spec["preferredReferenceNet"] or not all(spec["references"][k]["net"] for k in ("1", "2")):
        raise InputError("Explicit signals and preferred reference net required")
    margin = spec["projectionMarginMm"]
    if type(margin) not in (int, float) or not math.isfinite(margin) or margin < 0:
        raise InputError("Invalid projection margin")

    refs, plane_summaries = {}, []
    with ZipFile(BytesIO(cam)) as z:
        validate_zip(z)
        drill_names = set()
        for member in z.infolist():
            if member.is_dir():
                continue
            with z.open(member) as handle:
                header = handle.read(3000).removeprefix(b"\xef\xbb\xbf")
            if (Path(member.filename).suffix.lower() in (".drl", ".xln", ".exc")
                    or re.search(rb"(?m)^\s*M48\s*$", header)):
                drill_names.add(member.filename)
        missing = drill_names.difference(spec["drills"])
        if missing:
            raise InputError("Unlisted CAM drill files: " + ", ".join(sorted(missing)))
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
    if any(r[0] in ("ARC", "POLY", "POUR") and r[3] in nets for r in rows):
        raise InputError("Selected signals use unsupported tracks or pours")
    # Mark drill openings separately, without removing antipads from the review.
    # Restrict the deduction to the actual drill shape at a matching signal VIA.
    own_drills = {n: [] for n in nets}
    for r in rows:
        if r[0] == "VIA" and r[3] in nets:
            matches = [h for h in drill_features if h["b"] is None
                       and math.dist(h["a"], (mm(r[5]), mm(r[6]))) <= 0.001
                       and abs(h["diameterMm"] - mm(r[7])) <= 0.001]
            if len(matches) == 1:
                own_drills[r[3]].append(hole_geometry(matches[0]))
    own_drills = {n: unary_union(v) for n, v in own_drills.items()}
    by_net_layer = {}
    fill_reviews = []
    for r in rows:
        if r[0] == "FILL" and r[3] in nets:
            if r[4] not in refs or r[6] != 0 or len(r[7]) != 1:
                raise InputError("Selected signal FILL is not a supported outer-layer region")
            region = polygon(contour(r[7][0]))
            by_net_layer.setdefault((r[3], r[4]), []).append(region)
            ref_layer, ref_name, plane = refs[r[4]]
            void = region.buffer(margin).difference(plane)
            fill_reviews.append(dict(id=r[1], net=r[3], layer=r[4], referenceLayer=ref_layer,
                                     referenceNet=ref_name, uncoveredMm2=void.area,
                                     gapBoundsMm=list(void.bounds) if not void.is_empty else None))
        if r[0] != "LINE" or r[3] not in nets:
            continue
        layer, name = r[4], r[3]
        if layer not in refs:
            raise InputError("Selected signals route on an inner layer")
        line = LineString([(mm(r[5]), mm(r[6])), (mm(r[7]), mm(r[8]))])
        if not line.length or mm(r[9]) <= 0:
            raise InputError("Degenerate signal LINE")
        by_net_layer.setdefault((name, layer), []).append(line.buffer(mm(r[9]) / 2))
        ref_layer, ref_net, reference = refs[layer]
        footprint = line.buffer(mm(r[9]) / 2 + margin)
        uncovered = footprint.difference(reference)
        gap = line.difference(reference)
        remaining = gap.difference(own_drills[name])
        segments.append(dict(id=r[1], net=name, layer=layer, referenceLayer=ref_layer, referenceNet=ref_net,
                             lengthMm=line.length, gapAlongCenterMm=gap.length,
                             gapOutsideMatchedDrillsMm=remaining.length,
                             gapPathsMm=[list(g.coords) for g in getattr(remaining, "geoms", [remaining])
                                        if g.length > 1e-8],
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
    summary = {}
    for net in sorted(nets):
        lines = [s for s in segments if s["net"] == net]
        switches = [v for v in vias if v["net"] == net]
        summary[net] = dict(segments=len(lines), lengthMm=math.fsum(s["lengthMm"] for s in lines),
            nonPreferredMm=math.fsum(s["lengthMm"] for s in lines if s["referenceNet"] != spec["preferredReferenceNet"]),
            gapAlongCenterMm=math.fsum(s["gapAlongCenterMm"] for s in lines),
            gapOutsideMatchedDrillsMm=math.fsum(s["gapOutsideMatchedDrillsMm"] for s in lines),
            gapSegmentIds=[s["id"] for s in lines if s["gapOutsideMatchedDrillsMm"] > 1e-8],
            referenceChangeViaIds=[v["id"] for v in switches if v["differentReferences"]],
            unverifiedViaIds=[v["id"] for v in switches if len(v["observedSignalCopperLayers"]) != 2])
    issues = (any(r["uncoveredMm2"] > 1e-6 or r["referenceNet"] != spec["preferredReferenceNet"] for r in segments + fill_reviews)
              or any(r["differentReferences"] or len(r["observedSignalCopperLayers"]) != 2 for r in vias))
    scan=None
    if "stitchMaxMm" in spec:
        scan=transitions(rows,refs,drill_features,vias,spec["stitchMaxMm"])
        issues |= any(item["reason"]!="nearby_geometry_only" for item in scan["signals"])
    if capture is not None:
        from export_epro_geometry import extract
        capture.update(extract(project,pcb,reference_masks=refs),camSha256=sha(cam),
                       projectionStatus="REVIEW" if issues else "GEOMETRY_COVERED")
    return dict(schema=SCHEMA, status="REVIEW" if issues else "GEOMETRY_COVERED", pcbUuid=pcb,
                returnScan=scan,
                projectSha256=sha(project), camSha256=sha(cam), physicalCopperOrder=stack,
                projectionMarginMm=margin, preferredReferenceNet=spec["preferredReferenceNet"],
                planes=plane_summaries, segments=segments, signalVias=vias, signalFills=fill_reviews,
                netSummary=summary,
                scope="Named FILL intersected with Gerber, after drilling. No claim of impedance, plane connectivity or return transition quality.")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("project", type=Path)
    p.add_argument("gerber", type=Path)
    p.add_argument("settings", type=Path)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--geometry-out", type=Path, help="Optional new four-layer outer-routing snapshot")
    args = p.parse_args()
    inputs = (args.project, args.gerber, args.settings)
    try:
        project, cam = args.project.read_bytes(), args.gerber.read_bytes()
        spec, digest = load_document(args.settings)
        capture = {} if args.geometry_out else None
        if capture is not None and (args.geometry_out.exists() or args.geometry_out.is_symlink()
                                   or args.geometry_out.resolve()==args.out.resolve()):
            raise InputError("Choose a separate new geometry path")
        result = audit(project, cam, spec, capture=capture)
        if (args.project.read_bytes() != project or args.gerber.read_bytes() != cam
                or load_document(args.settings)[1] != digest):
            raise InputError("Inputs changed during projection")
        write_report(args.out, result, inputs)
        if capture is not None:
            write_report(args.geometry_out, capture, inputs+(args.out,))
        print(f"{result['status']}: {len(result['segments'])} segments, {len(result['signalVias'])} vias")
        return 1 if result["status"] == "REVIEW" else 0
    except (BadZipFile, ValueError, KeyError, TypeError, IndexError, OSError, AttributeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
