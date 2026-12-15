"""Read a supported EasyEDA Pro EPRO board into offline routing geometry."""
import argparse
from collections import Counter
from io import BytesIO
import json
import math
from pathlib import Path
import sys
from zipfile import ZipFile, BadZipFile

from build_ground_plane import polygon, shape
from check_copper_connectivity import geometry_dependency, number
from check_layout import load_document, write_report
from check_project_handoff import InputError, records, attributes, sha
from epro_poured import parse_pours, path_points, MARGIN

SCALE = 0.0254
SCHEMA = "easyeda-epro-geometry/v1"
COPPER = (1, 2)
CONTROL = {
    "DOCTYPE", "HEAD", "CANVAS", "LAYER", "LAYER_PHYS", "LAYER_3D", "ACTIVE_LAYER",
    "NET", "RULE", "RULE_SELECTOR", "RULE_TEMPLATE", "PRIMITIVE", "PREFERENCE", "SILK_OPTS",
    "PAD_NET", "PANELIZE", "PANELIZE_STAMP", "PANELIZE_SIDE", "D3_ATTRIBUTE",
}
GRAPHICS = {"LINE", "POLY", "FILL", "ARC", "STRING", "ATTR"}
NON_COPPER = {3, 4, 5, 6, 7, 8, 9, 10, 13, 48, 49, 50, 51, 52}


def mm(value):
    return number(value) * SCALE


def rotate(x, y, degrees):
    angle = math.radians(degrees)
    return x * math.cos(angle) - y * math.sin(angle), x * math.sin(angle) + y * math.cos(angle)


def net(value):
    if not isinstance(value, str):
        raise InputError("Expected explicit net string")
    return value or None


def contour(path):
    if not isinstance(path, list) or len(path) < 9 or path[2] != "L":
        raise InputError("Expected a closed straight-line contour")
    flat = path[:2] + path[3:]
    if len(flat) % 2 or flat[:2] != flat[-2:]:
        raise InputError("Expected a closed straight-line contour")
    points = [[mm(x), mm(y)] for x, y in zip(flat[::2], flat[1::2])]
    polygon(points)
    return points


def pad_geometry(row, ident, name, origin=(0, 0), turn=0, side=1):
    if len(row) < 16 or row[11] != []:
        raise InputError(f"{ident}: unsupported PAD or layer-specific shape")
    layer = row[4]
    if layer not in (1, 2, 12) or row[15] not in (0, 1):
        raise InputError(f"{ident}: unsupported pad layer or plating")
    local_angle = number(row[8])
    mirror = -1 if side == 2 else 1
    x, y = rotate(mm(row[6]), mirror * mm(row[7]), turn)
    x, y = x + origin[0], y + origin[1]
    kind, width, height, *extra = row[10]
    if kind not in ("RECT", "OVAL", "ELLIPSE") or (extra and extra != [0]):
        raise InputError(f"{ident}: unsupported pad shape {kind}")
    width, height = mm(width), mm(height)
    if width <= 0 or height <= 0 or kind == "ELLIPSE" and width != height:
        raise InputError(f"{ident}: unsupported pad dimensions")
    pad_layers = list(COPPER) if layer == 12 else [3 - layer if side == 2 else layer]
    angle = (mirror * local_angle + turn) % 360
    pad = dict(id=ident, kind="pad", net=name, layers=pad_layers,
               x=x, y=y, rotation=angle, width=width, height=height,
               shape={"RECT": "rect", "OVAL": "oval", "ELLIPSE": "circle"}[kind])
    drill = row[9]
    if drill is None or drill == ["ROUND", 0, 0]:
        if layer == 12:
            raise InputError(f"{ident}: multi-layer pad without a recognized drill")
        return pad, None
    if not isinstance(drill, list) or len(drill) != 3 or drill[0] not in ("ROUND", "SLOT") or layer != 12:
        raise InputError(f"{ident}: unsupported drill")
    drill_w, drill_h = mm(drill[1]), mm(drill[2])
    diameter = min(drill_w, drill_h)
    if diameter <= 0 or (drill[0] == "ROUND") != (drill_w == drill_h):
        raise InputError(f"{ident}: invalid drill dimensions")
    ox, oy = rotate(mm(row[12]), mm(row[13]), local_angle)
    ox, oy = rotate(ox, mirror * oy, turn)
    plated = bool(row[15])
    hole = dict(id=ident + ":drill", kind="circle", net=name, x=x + ox, y=y + oy,
                diameter=diameter, plated=plated)
    if drill[0] == "SLOT":
        direction = number(row[14])
        if direction % 90:
            raise InputError(f"{ident}: unsupported slot direction relative to pad")
        delta = abs(drill_w - drill_h) / 2
        sx, sy = rotate(delta, 0, angle + mirror * (direction + (90 if drill_h > drill_w else 0)))
        hole.update(kind="slot", points=[[x + ox - sx, y + oy - sy], [x + ox + sx, y + oy + sy]])
    if not plated:
        if name or drill[0] != "ROUND" or width != diameter or height != diameter or kind != "ELLIPSE" or ox or oy:
            raise InputError(f"{ident}: NPTH with extra copper or offset")
        return None, hole
    return pad, hole


def non_copper_graphic(row):
    layer_index = 3 if row[0] == "STRING" else 4
    return row[0] in GRAPHICS and row[layer_index] in NON_COPPER


def footprint_pads(rows, uuid, exclusions=None):
    pads = {}
    for row in rows:
        kind = row[0]
        if kind == "PAD":
            if row[1] in pads:
                raise InputError(f"{uuid}: duplicate footprint pad {row[1]}")
            pads[row[1]] = row
        elif (exclusions is not None and kind == "FILL" and len(row) == 9
              and not row[3] and row[4] == 12 and row[6] == 0 and len(row[7]) == 1
              and len(row[7][0]) == 4 and row[7][0][0] == "CIRCLE" and row[8] in (0, 1)):
            # Unnamed all-layer circular features may be cutouts. Block on every
            # face, regardless of polarity. Never infer plating or connectivity.
            _, cx, cy, radius = row[7][0]
            if mm(radius) <= 0 or mm(row[5]) < 0:
                raise InputError("Bad footprint exclusion")
            exclusions.append((row[1], mm(cx), mm(cy), 2*mm(radius) + 2*mm(row[5])))
        elif kind in CONTROL or non_copper_graphic(row):
            continue
        else:
            raise InputError(f"{uuid}: unsupported footprint record {kind} on layer {row[4] if len(row) > 4 else '?'}")
    if not pads:
        raise InputError(f"{uuid}: no physical pads in footprint")
    return pads


def board_sections(raw):
    """Some PCB documents start with local copies of edited footprints."""
    try:
        rows = records(raw, "PCB")
    except InputError:
        rows = records(raw, "FOOTPRINT")
    starts = [i for i, row in enumerate(rows) if row[0] == "DOCTYPE"]
    if rows[starts[-1]] != ["DOCTYPE", "PCB", "1.8"]:
        raise InputError("Expected one final PCB 1.8 document")
    embedded = {}
    for first, last in zip(starts, starts[1:]):
        chunk = rows[first:last]
        heads = [r for r in chunk if r[0] == "HEAD"]
        if (chunk[0] != ["DOCTYPE", "FOOTPRINT", "1.8"] or len(heads) != 1
                or len(heads[0]) != 2 or not isinstance(heads[0][1], dict)):
            raise InputError("Unsupported embedded document or ambiguous footprint HEAD")
        uid = heads[0][1].get("uuid")
        if not isinstance(uid, str) or not uid.strip() or uid in embedded:
            raise InputError("Missing or duplicate embedded footprint UUID")
        embedded[uid] = chunk
    return rows[starts[-1]:], embedded


def outline_points(path):
    """Inscribed curves so the routing region never grows at round corners."""
    from shapely.geometry import box, Point
    if isinstance(path, list) and len(path) == 7 and path[0] == "R":
        x, y, w, h, angle, r = map(mm, path[1:])
        if angle or r < 0 or min(w, h) <= 2*r:
            raise InputError("Invalid or rotated rectangle outline")
        region = box(x+r, y-h+r, x+w-r, y-r)
        if r:
            region = region.buffer(r, quad_segs=128)
    elif isinstance(path, list) and len(path) == 4 and path[0] == "CIRCLE":
        x, y, r = map(mm, path[1:])
        if r <= 0:
            raise InputError("Invalid circle outline")
        region = Point(x, y).buffer(r, quad_segs=256)
    else:
        return contour(path)
    return [list(p) for p in region.exterior.coords]


def extract(data, pcb_id=None, *, reference_masks=None):
    geometry_dependency()
    with ZipFile(BytesIO(data)) as archive:
        files = archive.infolist()
        if len(files) > 10000 or sum(f.file_size for f in files) > 256 * 1024 * 1024:
            raise InputError("Archive exceeds supported inventory budget")
        if len({f.filename for f in files}) != len(files):
            raise InputError("Duplicate ZIP member names")
        if any(f.filename.lower().endswith(".ecop") for f in files):
            raise InputError("Archive contains external pour data that this adapter cannot verify")
        project = json.loads(archive.read("project.json").decode("utf-8-sig"))
        pcbs = project["pcbs"]
        if not isinstance(pcbs, dict) or not pcbs:
            raise InputError("Project has no selectable PCB")
        if pcb_id is None:
            if len(pcbs) != 1:
                raise InputError("Multiple PCBs in project. Supply --pcb with the exact UUID")
            pcb_id = next(iter(pcbs))
        if pcb_id not in pcbs:
            raise InputError("PCB UUID not in project")
        rows, embedded = board_sections(archive.read(f"PCB/{pcb_id}.epcb"))
        if any(f"FOOTPRINT/{uid}.efoo" in archive.NameToInfo for uid in embedded):
            raise InputError("Ambiguous embedded and external footprint UUID")
        attrs = attributes(rows, True)
        components = {r[1]: r for r in rows if r[0] == "COMPONENT"}
        if len(components) != sum(r[0] == "COMPONENT" for r in rows):
            raise InputError("Duplicate component ID")
        active = {r[1] for r in rows if r[0] == "LAYER" and r[4] and r[2] in ("TOP", "BOTTOM", "SIGNAL", "PLANE")}
        physical = [r[1] for r in rows if r[0] == "LAYER_PHYS" and (r[1] in COPPER or 15 <= r[1] <= 44)]
        if reference_masks is not None:
            if active != {1,15,16,2} or physical != [1,15,16,2] or set(reference_masks)!={1,2}:
                raise InputError("Expected adjacent masks for a four-layer board")
            inner_exclusions={15:[],16:[]}
        elif active != set(COPPER) or physical != list(COPPER):
            raise InputError("Only verified two-copper-layer archives are supported")

        copper, holes, outlines = parse_pours(rows, COPPER), [], []
        colored_strings = {r[1] for r in rows if r[0] == "STRING" and non_copper_graphic(r)}
        pad_maps = {ident: {} for ident in components}
        drops = {r[1]: r for r in rows if r[0] == "TEARDROP"}
        attached = {r[1]: r for r in rows if r[0] in ("LINE", "VIA")}
        links = set()
        for row in rows:
            kind = row[0]
            if reference_masks is not None and kind in ("LINE","FILL") and row[4] in (15,16):
                layer=row[4]
                if kind=="LINE":
                    g=shape(dict(kind="track",points=[[mm(row[5]),mm(row[6])],
                              [mm(row[7]),mm(row[8])]],width=mm(row[9])))
                else:
                    if row[6]!=0 or len(row[7])!=1:
                        raise InputError("Unsupported inner contour")
                    g=polygon(contour(row[7][0]))
                if row[3]!=reference_masks[layer-14][1]:
                    inner_exclusions[layer].append(g)
                continue
            if kind == "PAD_NET":
                if len(row) != 6 or row[1] not in pad_maps:
                    raise InputError("Unsupported PAD_NET layout or parent")
                if not row[2] and not row[3]:
                    continue  # Placeholder for non-pad footprint records in this export format.
                mapping = pad_maps[row[1]]
                if row[4] in mapping:
                    raise InputError(f"{row[1]}: duplicate PAD_NET for {row[4]}")
                mapping[row[4]] = row[2], net(row[3])
            elif kind == "LINE" and row[4] in COPPER:
                copper.append(dict(id=row[1], kind="track", net=net(row[3]), layers=[row[4]],
                                   points=[[mm(row[5]), mm(row[6])], [mm(row[7]), mm(row[8])]],
                                   width=mm(row[9]), locked=bool(row[10])))
            elif kind == "VIA":
                if len(row) not in (13, 14) or row[4] or (len(row) == 14 and row[13] != []):
                    raise InputError(f"{row[1]}: unsupported via rule or layer span")
                drill, diameter = mm(row[7]), mm(row[8])
                if not 0 < drill < diameter:
                    raise InputError(f"{row[1]}: invalid via diameters")
                shared = dict(kind="circle", net=net(row[3]), x=mm(row[5]), y=mm(row[6]))
                copper.append(dict(shared, id=row[1], diameter=diameter, layers=list(COPPER)))
                holes.append(dict(shared, id=row[1] + ":drill", diameter=drill, plated=True))
            elif kind == "PAD":
                pad, hole = pad_geometry(row, row[1], net(row[3]))
                if pad:
                    copper.append(pad)
                if hole:
                    holes.append(hole)
            elif kind == "POLY" and row[4] == 11 and not row[3]:
                outlines.append(outline_points(row[6]))
            elif kind == "TEARDROP" and len(row) == 5 and row[3] in COPPER:
                points = path_points(row[4], SCALE)
                if points[0] != points[-1] or not net(row[2]):
                    raise InputError("Open or unnamed TEARDROP")
                polygon(points)
                copper.append(dict(id=row[1], kind="polygon", sourceKind="TEARDROP",
                                   net=row[2], layers=[row[3]], geometryTolerance=MARGIN,
                                   points=[list(p) for p in points]))
            elif kind == "CONNECT" and len(row) == 3 and row[1] in drops:
                drop = drops[row[1]]
                if (row[1] in links or not isinstance(row[2], list) or not row[2]
                        or any(k not in attached or attached[k][3] != drop[2]
                               or (attached[k][0] == "LINE" and attached[k][4] != drop[3])
                               for k in row[2])):
                    raise InputError("Invalid TEARDROP connection")
                links.add(row[1])
            elif kind == "FILL" and row[4] in COPPER:
                if row[6] != 0 or len(row[7]) != 1:
                    raise InputError(f"{row[1]}: unsupported fill style or multiple contours")
                copper.append(dict(id=row[1], kind="polygon", net=net(row[3]),
                                   layers=[row[4]], points=contour(row[7][0])))
            elif kind in CONTROL or kind in ("COMPONENT", "POUR", "POURED") or non_copper_graphic(row):
                continue
            elif kind == "PROP" and len(row) == 3 and row[1] in colored_strings and isinstance(row[2], str) and row[2].startswith("#"):
                continue
            else:
                raise InputError(f"Unsupported board record {kind}: {str(row[1:5])[:140]}")
        if len(outlines) != 1:
            raise InputError("Exactly one supported closed board outline is required")
        cache, placements = {}, {}
        for ident, row in components.items():
            if row[3] not in COPPER:
                raise InputError(f"{ident}: invalid placement side")
            prop = attrs.get(ident, {})
            footprint, ref = prop.get("Footprint"), prop.get("Designator")
            if not isinstance(footprint, str) or not footprint or not isinstance(ref, str) or not ref:
                raise InputError(f"{ident}: missing footprint or designator")
            if footprint not in cache:
                source = embedded.get(footprint)
                if source is None:
                    path = f"FOOTPRINT/{footprint}.efoo"
                    if path not in archive.NameToInfo:
                        raise InputError(f"{ref}: missing footprint {footprint}")
                    source = records(archive.read(path), "FOOTPRINT")
                    if any(r[0] == "DOCTYPE" for r in source[1:]):
                        raise InputError("Unexpected nested external footprint document")
                exclusion = []
                cache[footprint] = footprint_pads(
                    source, footprint, exclusion if reference_masks is not None else None), exclusion
            source_pads, exclusion = cache[footprint]
            assigned = pad_maps[ident]
            named = {key for key, pad in source_pads.items() if pad[5]}
            if named != set(assigned):
                raise InputError(f"{ref}: physical pad IDs and PAD_NET coverage disagree")
            origin, turn = (mm(row[4]), mm(row[5])), number(row[6])
            for uid, cx, cy, diameter in exclusion:
                dx, dy = rotate(cx, -cy if row[3] == 2 else cy, turn)
                copper.append(dict(id=f"{ident}:blocked:{uid}", kind="circle", net=None,
                                   layers=list(COPPER), sourceKind="BLOCKED_ALL_LAYER_FILL",
                                   x=origin[0]+dx, y=origin[1]+dy, diameter=diameter))
            placements[ident] = dict(ref=ref, footprint=footprint, origin=list(origin), layer=row[3],
                                     angleDeg=turn, locked=bool(row[8]) if len(row) == 9 and row[8] in (0, 1) else None)
            for key, row_pad in source_pads.items():
                pin, name = assigned.get(key, ("", None))
                if str(row_pad[5]) != str(pin):
                    raise InputError(f"{ref}: PAD_NET pin number differs for {key}")
                if (reference_masks is not None and row_pad[10][0] == "POLY" and len(row_pad[10]) == 2
                        and row_pad[4] in COPPER and row_pad[8] == 0 and not row_pad[11]
                        and row_pad[9] in (None, ["ROUND", 0, 0])):
                    # Polygon coordinates already use the footprint datum. Keep
                    # these as fixed obstacles, never route to a guessed center.
                    points = []
                    for px, py in contour(row_pad[10][1]):
                        dx, dy = rotate(px, -py if row[3] == 2 else py, turn)
                        points.append([origin[0]+dx, origin[1]+dy])
                    face = row_pad[4] if row[3]==1 else 3-row_pad[4]
                    copper.append(dict(id=f"{ident}:{key}", kind="polygon", net=name, layers=[face],
                                        points=points, ref=ref, pin=pin, sourceKind="FIXED_POLY_PAD"))
                    continue
                pad, hole = pad_geometry(row_pad, f"{ident}:{key}", name, origin, turn, row[3])
                if pad:
                    pad.update(ref=ref, pin=pin, componentId=ident, footprintPadId=key, footprint=footprint)
                    copper.append(pad)
                if hole:
                    hole["componentId"] = ident
                    holes.append(hole)
    all_ids = [item["id"] for item in copper + holes]
    if len(set(all_ids)) != len(all_ids):
        raise InputError("Normalized geometry contains duplicate IDs")
    for item in copper + holes:
        shape(item)
    result=dict(schema=SCHEMA, unit="mm", sourceRevision=sha(data), pcbUuid=pcb_id, copperLayers=list(COPPER),
                board=outlines[0], copper=copper, holes=holes, componentCount=len(components),
                embeddedFootprints=sorted(embedded), placements=placements,
                sourceScope="Archive geometry. Rule limits and assembly keepouts come from the project.")
    if reference_masks is not None:
        from shapely.ops import unary_union
        planes=[]
        for face in (1,2):
            layer,name,region=reference_masks[face]
            if layer!=physical[face]:raise InputError("Wrong physical plane order")
            excludes=inner_exclusions[layer]+[shape(o) for o in copper if len(o["layers"])==2 and o["net"]!=name]
            actual=region.difference(unary_union(excludes))
            pieces=[]
            for poly in getattr(actual,"geoms",[actual]):
                if poly.geom_type!="Polygon" or not poly.area:continue
                pieces.append(dict(kind="polygon",points=list(poly.exterior.coords),
                              voids=[list(r.coords) for r in poly.interiors]))
            if not pieces:raise InputError("No effective reference polygon")
            planes.append(dict(layer=layer,net=name,polygons=pieces))
        result.update(schema="easyeda-four-layer-outer-geometry/v1",copperLayers=physical,
                      innerPlanes=planes,planningOnly=True)
    return result


def route_input(board, settings):
    if not isinstance(settings, dict) or settings.get("schema") != "easyeda-local-route-input/v1":
        raise InputError("Route settings must use easyeda-local-route-input/v1")
    owned = {"unit", "sourceRevision", "pcbUuid", "copperLayers", "board", "copper", "holes"}
    if set(settings) & owned:
        raise InputError("Route settings cannot override archive geometry or identity")
    if not isinstance(settings.get("keepouts"), list):
        raise InputError("Supply explicit keepouts, even if empty")
    npth = number(settings["npthClearance"])
    if npth < 0:
        raise InputError("Negative NPTH clearance")
    result = {key: value for key, value in settings.items() if key != "npthClearance"}
    result.update({key: board[key] for key in owned})
    result["holes"] = [dict(h, clearance=0 if h["plated"] else npth) for h in board["holes"]]
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("--pcb", help="Exact archive PCB UUID, required for multi-board projects")
    parser.add_argument("--route-settings", type=Path, help="Explicit rules and endpoint IDs for the existing router")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    inputs = [args.project]
    try:
        data = args.project.read_bytes()
        board = extract(data, args.pcb)
        report = board
        if args.route_settings:
            inputs.append(args.route_settings)
            settings, proof = load_document(args.route_settings)
            report = route_input(board, settings)
            if load_document(args.route_settings)[1] != proof:
                raise InputError("Routing settings changed during conversion")
        if args.project.read_bytes() != data:
            raise InputError("Project archive changed during conversion")
        write_report(args.out, report, inputs)
        print(json.dumps(dict(pcbUuid=board["pcbUuid"], copper=dict(Counter(o["kind"] for o in board["copper"])),
                              holes=len(board["holes"]), components=board["componentCount"])))
        return 0
    except (BadZipFile, ValueError, KeyError, TypeError, IndexError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
